"""Comprehensive unit tests for unified Dreame MCP (S10 Vacuum + FP10 Purifier + Bearer Auth)."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from dreame_mcp.cli import build_parser
from dreame_mcp.client import DREAME_CN_RLC, DREAME_SALT, DreameCloudClient
from dreame_mcp.hw_schedule import parse_hardware_schedules, serialize_hardware_schedules
from dreame_mcp.purifier import FP10Controller, build_default_profile, load_profile, save_profile
from dreame_mcp.scheduler import ScheduleRule, ScheduleStore, run_due_schedules
from dreame_mcp.server import (
    AppRuntime,
    build_http_app,
    delete_schedule,
    get_home_overview,
    list_devices,
    list_schedules,
    mcp,
    purifier_delete_hw_schedule,
    purifier_get_hw_schedules,
    purifier_get_status,
    purifier_restore_hw_schedule,
    purifier_set_mode,
    purifier_toggle_hw_schedule,
    purifier_upsert_hw_schedule,
    raw_get_properties,
    run_schedule_now,
    set_runtime,
    upsert_schedule,
    vacuum_clean_rooms,
    vacuum_control,
    vacuum_get_status,
    vacuum_list_shortcuts,
    vacuum_run_shortcut,
    vacuum_set_mode,
    vacuum_set_setting,
)
from dreame_mcp.vacuum import VacuumController

DID_FP10 = "90001"
DID_S10 = "80001"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("utf-8")


def _make_mock_transport(state: dict[str, Any]) -> httpx.MockTransport:
    """Create a stateful mock Dreame Cloud HTTP transport with both S10 and FP10."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)

        if url.endswith("/dreame-auth/oauth/token"):
            state["last_login_headers"] = dict(request.headers)
            state["last_login_body"] = request.content.decode("utf-8")
            state["login_count"] = state.get("login_count", 0) + 1
            return httpx.Response(
                200,
                json={
                    "access_token": f"tok_{state['login_count']}",
                    "refresh_token": "ref_1",
                    "uid": "u12345",
                    "tenant_id": "000000",
                    "expires_in": 7200,
                },
            )

        if url.endswith("/dreame-user-iot/iotuserbind/device/listV2"):
            if state.pop("force_401_once", False):
                return httpx.Response(401, text="Unauthorized")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "page": {
                            "records": [
                                {
                                    "did": DID_S10,
                                    "model": "dreame.vacuum.r2211o",
                                    "customName": "追觅S10扫地机",
                                    "mac": "11:22:33:44:55:66",
                                    "bindDomain": "cn01.iot.dreame.tech",
                                    "latestStatus": 1,
                                },
                                {
                                    "did": DID_FP10,
                                    "model": "dreame.airp.u2513",
                                    "customName": "客厅追觅FP10",
                                    "mac": "AA:BB:CC:DD:EE:FF",
                                    "bindDomain": "cn01.iot.dreame.tech",
                                    "latestStatus": 1,
                                },
                            ]
                        }
                    },
                },
            )

        if "/device/sendCommand" in url:
            payload = json.loads(request.content.decode("utf-8"))
            did = str(payload["did"])
            cmd = payload["data"]
            method = cmd["method"]
            params = cmd["params"]
            state.setdefault("commands", []).append({"did": did, "method": method, "params": params})
            dev_props: dict[tuple[int, int], Any] = state["props_by_did"].setdefault(did, {})

            if method == "get_properties":
                results = []
                for item in params:
                    key = (item["siid"], item["piid"])
                    if key in dev_props:
                        results.append(
                            {
                                "did": did,
                                "siid": item["siid"],
                                "piid": item["piid"],
                                "code": 0,
                                "value": dev_props[key],
                            }
                        )
                    else:
                        results.append({"siid": item["siid"], "piid": item["piid"], "code": -4001})
                return httpx.Response(200, json={"code": 0, "data": {"result": results}})

            if method == "set_properties":
                results = []
                for item in params:
                    key = (item["siid"], item["piid"])
                    dev_props[key] = item["value"]
                    results.append({"did": did, "siid": item["siid"], "piid": item["piid"], "code": 0})
                return httpx.Response(200, json={"code": 0, "data": {"result": results}})

            if method == "action":
                siid = params["siid"]
                aiid = params["aiid"]
                if did == DID_FP10 and (siid, aiid) == (2, 3):
                    cur = dev_props.get((2, 1), 2)
                    dev_props[(2, 1)] = 1 if cur != 1 else 2
                if did == DID_S10:
                    if (siid, aiid) == (2, 1):
                        dev_props[(2, 1)] = 1  # sweeping
                    elif (siid, aiid) == (2, 2):
                        dev_props[(2, 1)] = 3  # paused
                    elif (siid, aiid) == (3, 1):
                        dev_props[(2, 1)] = 5  # returning
                    elif (siid, aiid) == (15, 1):
                        dev_props[(15, 5)] = 1  # auto_empty active
                return httpx.Response(200, json={"code": 0, "data": {"result": {"code": 0}}})

        return httpx.Response(404, text=f"Unhandled URL: {url}")

    return httpx.MockTransport(handler)


def _default_state() -> dict[str, Any]:
    shortcuts_json = json.dumps(
        [
            {"id": 25, "name": _b64("清扫客厅"), "state": "2"},
            {"id": 26, "name": _b64("清理猫砂盆附近"), "state": "2"},
        ]
    )
    return {
        "props_by_did": {
            DID_S10: {
                (2, 1): 6,  # charging
                (2, 2): 0,
                (3, 1): 98,  # battery 98%
                (3, 2): 1,
                (4, 1): 6,
                (4, 2): 42,
                (4, 3): 55,
                (4, 4): 1,  # standard suction
                (4, 5): 2,  # medium water
                (4, 23): 2,  # sweeping_and_mopping
                (4, 25): 0,  # base idle
                (4, 48): shortcuts_json,
                (5, 1): True,
                (5, 2): "22:00",
                (5, 3): "08:00",
                (7, 1): 70,
                (9, 2): 85,  # main brush
                (10, 2): 76,  # side brush
                (11, 1): 60,  # filter
                (15, 1): True,
                (15, 5): 0,
            },
            DID_FP10: {
                (2, 1): 2,  # standby
                (2, 3): 4,  # pet mode
                (2, 4): 3,
                (3, 4): 1,
                (3, 5): 15,
                (4, 1): 90,
                (6, 2): "宠物净化|1|09:00-01111111|-1|0|-1|-1|2-0-4-0||睡眠|1|22:00-01111111|-1|0|-1|-1|2-0-2-0",
            },
        },
        "force_401_once": True,
    }


@pytest.mark.asyncio
async def test_multi_device_login_discovery_and_controls() -> None:
    state = _default_state()
    async with httpx.AsyncClient(transport=_make_mock_transport(state)) as http_client:
        client = DreameCloudClient("13800138000", "secret123", country="cn", http_client=http_client)
        devices = await client.get_devices()
        assert len(devices) == 2
        assert {d.did: d.device_type for d in devices} == {DID_S10: "vacuum", DID_FP10: "purifier"}
        assert state["last_login_headers"]["dreame-rlc"] == DREAME_CN_RLC
        expected_hash = hashlib.md5(("secret123" + DREAME_SALT).encode()).hexdigest()
        assert f"password={expected_hash}" in state["last_login_body"]

        # S10 status + actions + mode + rooms + shortcuts
        vac = VacuumController(client)
        st = await vac.get_status()
        assert st["device"]["did"] == DID_S10
        assert st["battery_percent"] == 98
        assert st["consumables"]["main_brush_left_percent"] == 85
        assert [s["name"] for s in st["shortcuts"]] == ["清扫客厅", "清理猫砂盆附近"]

        r_mode = await vac.set_cleaning_options(cleaning_mode="先扫后拖", suction_level="强劲", water_volume="高")
        assert r_mode["ok"] is True
        assert state["props_by_did"][DID_S10][(4, 23)] == 3
        assert state["props_by_did"][DID_S10][(4, 4)] == 2
        assert state["props_by_did"][DID_S10][(4, 5)] == 3

        r_rooms = await vac.clean_rooms([1, 3], cleaning_times=2)
        assert r_rooms["ok"] is True
        last_cmd = state["commands"][-1]
        assert last_cmd["did"] == DID_S10 and last_cmd["method"] == "action"
        assert last_cmd["params"]["siid"] == 4 and last_cmd["params"]["aiid"] == 1
        assert last_cmd["params"]["in"][0] == {"piid": 1, "value": 18}
        assert json.loads(last_cmd["params"]["in"][1]["value"]) == {"selects": [[1, 2, 2, 3, 1], [3, 2, 2, 3, 1]]}

        r_sc = await vac.run_shortcut("猫砂盆")
        assert r_sc["ok"] is True
        assert r_sc["shortcut_id"] == 26
        assert state["commands"][-1]["params"]["in"] == [
            {"piid": 1, "value": 25},
            {"piid": 10, "value": "26"},
        ]

        # Base station wash / dry / auto_empty / dock
        for act in ("wash_mop", "pause_wash", "dry_mop", "stop_dry", "auto_empty", "start", "pause", "dock", "locate"):
            res = await vac.control(act)
            assert res["ok"] is True

        # FP10 auto-wake and switch mode
        fp10 = FP10Controller(client, build_default_profile())
        fp_res = await fp10.set_mode("睡眠", fan_speed=1)
        assert fp_res["ok"] is True
        assert state["props_by_did"][DID_FP10][(2, 1)] == 1
        assert state["props_by_did"][DID_FP10][(2, 3)] == 2
        assert state["props_by_did"][DID_FP10][(2, 4)] == 1


@pytest.mark.asyncio
async def test_unified_scheduler_purifier_and_vacuum(tmp_path: Path) -> None:
    state = _default_state()
    state["force_401_once"] = False
    store = ScheduleStore(tmp_path / "schedules.json")
    store.upsert(
        ScheduleRule(
            id="s10_morning",
            name="工作日10点清扫猫砂盆",
            time="10:00",
            target="vacuum",
            weekdays=[0, 1, 2, 3, 4],
            suction_level="强劲",
            shortcut="清理猫砂盆附近",
        )
    )
    store.upsert(
        ScheduleRule(
            id="fp10_morning",
            name="工作日10点开浮毛模式",
            time="10:00",
            target="purifier",
            weekdays=[0, 1, 2, 3, 4],
            mode="浮毛",
        )
    )

    async with httpx.AsyncClient(transport=_make_mock_transport(state)) as http_client:
        client = DreameCloudClient("user@example.com", "pw", country="cn", http_client=http_client)
        fp10 = FP10Controller(client, build_default_profile())
        vac = VacuumController(client)

        sunday = datetime(2026, 11, 29, 10, 0)
        assert await run_due_schedules(fp10, store, now=sunday, vacuum=vac) == []

        monday = datetime(2026, 11, 30, 10, 0)
        outcomes = await run_due_schedules(fp10, store, now=monday, vacuum=vac)
        assert len(outcomes) == 2
        assert all(o["ok"] for o in outcomes)
        assert state["props_by_did"][DID_S10][(4, 4)] == 2
        assert state["props_by_did"][DID_FP10][(2, 1)] == 1
        assert state["props_by_did"][DID_FP10][(2, 3)] == 4

        # Same minute must not double-fire
        assert await run_due_schedules(fp10, store, now=monday, vacuum=vac) == []


@pytest.mark.asyncio
async def test_all_mcp_tools_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    state = _default_state()
    state["force_401_once"] = False
    async with httpx.AsyncClient(transport=_make_mock_transport(state)) as http_client:
        client = DreameCloudClient("user@example.com", "pw", country="cn", http_client=http_client)
        store = ScheduleStore(tmp_path / "schedules.json")
        set_runtime(AppRuntime(client=client, profile=build_default_profile(), store=store))

        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        expected = {
            "list_devices",
            "get_home_overview",
            "vacuum_get_status",
            "vacuum_control",
            "vacuum_set_mode",
            "vacuum_clean_rooms",
            "vacuum_list_shortcuts",
            "vacuum_run_shortcut",
            "vacuum_set_setting",
            "purifier_get_status",
            "purifier_list_modes",
            "purifier_set_mode",
            "purifier_set_fan_speed",
            "purifier_set_power",
            "purifier_set_setting",
            "purifier_update_mode_mapping",
            "purifier_get_hw_schedules",
            "purifier_upsert_hw_schedule",
            "purifier_toggle_hw_schedule",
            "purifier_delete_hw_schedule",
            "purifier_restore_hw_schedule",
            "probe_device_properties",
            "raw_get_properties",
            "raw_set_property",
            "raw_call_action",
            "list_schedules",
            "upsert_schedule",
            "delete_schedule",
            "run_schedule_now",
        }
        assert names == expected

        devs = json.loads(await list_devices())
        assert devs["count"] == 2

        overview = json.loads(await get_home_overview())
        assert overview["vacuum"]["battery_percent"] == 98
        assert overview["purifier"]["pm25"] == 15

        assert json.loads(await vacuum_get_status())["device"]["did"] == DID_S10
        assert json.loads(await vacuum_control(action="洗拖布"))["ok"] is True
        assert json.loads(await vacuum_set_mode(cleaning_mode="扫拖", suction_level="超强"))["ok"] is True
        assert json.loads(await vacuum_clean_rooms(room_ids=[2], cleaning_times=1))["ok"] is True
        assert json.loads(await vacuum_list_shortcuts())["count"] == 2
        assert json.loads(await vacuum_run_shortcut(shortcut="清扫客厅"))["shortcut_id"] == 25
        assert json.loads(await vacuum_set_setting(setting="volume", value=50))["ok"] is True
        assert state["props_by_did"][DID_S10][(7, 1)] == 50

        assert json.loads(await purifier_get_status())["pm25"] == 15
        assert json.loads(await purifier_set_mode(mode="智能"))["ok"] is True

        # Raw MiOT can target either vacuum or purifier cleanly
        raw_vac = json.loads(await raw_get_properties(properties=[{"siid": 3, "piid": 1}], device_type="vacuum"))
        assert raw_vac["device"]["did"] == DID_S10
        assert raw_vac["values"][0]["value"] == 98

        # FP10 hardware schedules CRUD + restore
        hw = json.loads(await purifier_get_hw_schedules())
        assert hw["count"] == 2
        assert json.loads(await purifier_upsert_hw_schedule(name="强力", time="12:30", mode="强力"))["ok"] is True
        assert json.loads(await purifier_toggle_hw_schedule(name="强力", enabled=False))["ok"] is True
        assert json.loads(await purifier_delete_hw_schedule(name="强力"))["ok"] is True
        assert json.loads(await purifier_restore_hw_schedule())["ok"] is True

        # Local schedule for vacuum via MCP tool
        created = json.loads(
            await upsert_schedule(name="每天中午回充", time="12:00", target="vacuum", vacuum_action="dock")
        )
        rid = created["schedule"]["id"]
        assert len(json.loads(await list_schedules())["schedules"]) == 1
        assert json.loads(await run_schedule_now(rule_id=rid))["ok"] is True
        assert json.loads(await delete_schedule(rule_id=rid))["ok"] is True


def test_http_bearer_token_auth_middleware() -> None:
    from starlette.testclient import TestClient

    app = build_http_app("streamable-http", auth_token="grok-secret-token-123")
    with TestClient(app) as client:
        # Missing Authorization header -> 401
        r1 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert r1.status_code == 401

        # Wrong token -> 401
        r2 = client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong-token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        assert r2.status_code == 401

        # Valid token passes middleware and completes real MCP Streamable HTTP initialize
        r3 = client.post(
            "/mcp",
            headers={
                "Authorization": "Bearer grok-secret-token-123",
                "Accept": "application/json, text/event-stream",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "grok-test", "version": "1.0"},
                },
            },
        )
        assert r3.status_code == 200
        assert "dreame-mcp" in r3.text


def test_profile_and_hardware_schedule_and_cli_parse(tmp_path: Path) -> None:
    profile_path = tmp_path / "fp10_profile.json"
    p = build_default_profile()
    p.modes["pet"] = {"value": 5, "label": "浮毛强吸", "aliases": ["浮毛", "pet"]}
    save_profile(p, profile_path)
    loaded = load_profile(profile_path)
    assert loaded.resolve_mode("浮毛") == ("pet", 5)

    raw = "宠物净化|1|09:00-01111111|-1|0|-1|-1|2-0-4-0||睡眠|1|22:00-01111111|-1|0|-1|-1|2-0-2-0"
    assert serialize_hardware_schedules(parse_hardware_schedules(raw)) == raw

    parser = build_parser()
    assert parser.parse_args(["overview"]).command == "overview"
    assert parser.parse_args(["vacuum-control", "dock"]).action == "dock"
    assert parser.parse_args(["vacuum-rooms", "1,3", "--times", "2"]).rooms == "1,3"
    assert parser.parse_args(["fp10-mode", "睡眠", "--speed", "1"]).mode == "睡眠"
    m = parser.parse_args(["mcp", "--transport", "streamable-http", "--port", "8765", "--auth-token", "abc"])
    assert m.transport == "streamable-http" and m.port == 8765 and m.auth_token == "abc"
