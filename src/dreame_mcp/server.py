"""Unified Dreame MCP server for Dreame S10 Robot Vacuum and FP10 Pet Air Purifier.

Supports stdio, Streamable HTTP (recommended for Grok Bot / remote MCP), and SSE transports,
with optional Bearer token authentication (`MCP_AUTH_TOKEN`) for safe remote exposure.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import sys
import uuid
from contextlib import asynccontextmanager
from typing import Any

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer

from .client import DeviceKind, DreameAPIError, DreameCloudClient
from .hw_schedule import (
    delete_hw_schedule,
    read_hw_schedules,
    restore_hw_schedule,
    toggle_hw_schedule,
    upsert_hw_schedule,
)
from .purifier import DeviceProfile, FP10Controller, load_profile, save_profile
from .scheduler import (
    ScheduleRule,
    ScheduleStore,
    execute_schedule_rule,
    normalize_weekdays,
    run_scheduler_loop,
    validate_time_str,
)
from .vacuum import VacuumController

load_dotenv()

logging.basicConfig(
    level=os.getenv("DREAME_LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
_LOGGER = logging.getLogger(__name__)


class AppRuntime:
    """Lazy-initialized runtime shared across all MCP tool calls."""

    def __init__(
        self,
        client: DreameCloudClient | None = None,
        profile: DeviceProfile | None = None,
        store: ScheduleStore | None = None,
    ) -> None:
        self._client = client
        self._profile = profile
        self._store = store or ScheduleStore()

    @property
    def profile(self) -> DeviceProfile:
        if self._profile is None:
            self._profile = load_profile()
        return self._profile

    def reload_profile(self) -> DeviceProfile:
        self._profile = load_profile()
        return self._profile

    @property
    def store(self) -> ScheduleStore:
        return self._store

    def get_client(self) -> DreameCloudClient:
        if self._client is None:
            self._client = DreameCloudClient.from_env()
        return self._client

    def get_purifier(self) -> FP10Controller:
        return FP10Controller(self.get_client(), self.profile)

    def get_vacuum(self) -> VacuumController:
        return VacuumController(self.get_client())

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()


_runtime = AppRuntime()


def set_runtime(runtime: AppRuntime) -> None:
    """Replace global runtime (primarily for unit tests)."""
    global _runtime
    _runtime = runtime


@asynccontextmanager
async def _lifespan(_server: MCPServer):
    scheduler_task: asyncio.Task[None] | None = None
    stop_event = asyncio.Event()

    enable_scheduler = os.getenv("DREAME_ENABLE_SCHEDULER", "1").strip().lower() not in ("0", "false", "no")
    if enable_scheduler and os.getenv("DREAME_USERNAME") and os.getenv("DREAME_PASSWORD"):
        scheduler_task = asyncio.create_task(
            run_scheduler_loop(
                _runtime.get_purifier(),
                _runtime.store,
                stop_event=stop_event,
                vacuum=_runtime.get_vacuum(),
            )
        )

    try:
        yield
    finally:
        stop_event.set()
        if scheduler_task is not None:
            scheduler_task.cancel()
            try:
                await scheduler_task
            except asyncio.CancelledError:
                pass
        await _runtime.aclose()


mcp = MCPServer(
    "dreame-mcp",
    instructions=(
        "追觅全屋设备统一控制 MCP 服务，支持通过同一个 Dreamehome 账号同时管理："
        "1) 追觅 S10 扫地机器人（状态、电量、耗材、全屋清扫/暂停/停止/回充/定位、洗拖布/烘干/自动集尘、模式/吸力/水量、指定房间清扫、执行 App 快捷指令）；"
        "2) 追觅 FP10 浮毛空气净化器（状态、PM2.5、滤芯寿命、模式/风速/电源/灯光/音量、固件原生高级定时 siid=6 piid=2）；"
        "3) 跨设备总览、底层 MiOT 读写调试，以及支持扫地机与空净的本地定时任务。"
    ),
    lifespan=_lifespan,
)


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


# ── Whole-home discovery & overview ────────────────────────────────────────


@mcp.tool()
async def list_devices() -> str:
    """列出 Dreamehome 账号下所有追觅设备（包含 did、model、device_type、名称与在线状态）。"""
    client = _runtime.get_client()
    devices = await client.get_devices(use_cache=False)
    return _dump({"count": len(devices), "devices": [d.to_summary() for d in devices]})


@mcp.tool()
async def get_home_overview() -> str:
    """一键获取家中追觅 S10 扫地机 + FP10 除毛净化器的汇总状态，适合回答“家里设备现在怎么样”。"""
    overview: dict[str, Any] = {}

    try:
        overview["vacuum"] = await _runtime.get_vacuum().get_status(include_consumables=False)
    except Exception as ex:
        overview["vacuum"] = {"error": str(ex)}

    try:
        overview["purifier"] = await _runtime.get_purifier().get_status()
    except Exception as ex:
        overview["purifier"] = {"error": str(ex)}

    return _dump(overview)


# ── Dreame S10 Robot Vacuum tools ──────────────────────────────────────────


@mcp.tool()
async def vacuum_get_status(
    include_consumables: bool = True,
    did: str | None = None,
) -> str:
    """获取追觅 S10 扫地机当前状态：工作状态、电量、清扫模式/吸力/水量、基站洗烘集尘状态、快捷指令列表与耗材寿命。"""
    status = await _runtime.get_vacuum().get_status(did=did, include_consumables=include_consumables)
    return _dump(status)


@mcp.tool()
async def vacuum_control(action: str, did: str | None = None) -> str:
    """控制追觅 S10 扫地机及基站执行动作。

    Args:
        action: 动作名称，支持：
            - 'start' / '开始' / '清扫': 开始或恢复全屋清扫
            - 'pause' / '暂停': 暂停当前任务
            - 'stop' / '停止': 停止当前任务
            - 'dock' / '回充': 返回基站充电
            - 'locate' / '寻找': 播报定位语音（我在这里）
            - 'wash_mop' / '洗拖布': 立即清洗拖布
            - 'pause_wash': 暂停洗拖布
            - 'dry_mop' / '烘干': 启动烘干拖布
            - 'stop_dry': 停止烘干拖布
            - 'auto_empty' / '集尘': 立即启动自动集尘
            - 'clear_warning': 清除告警
        did: 可选设备 DID，留空自动匹配 S10 扫地机。
    """
    result = await _runtime.get_vacuum().control(action=action, did=did)
    return _dump(result)


@mcp.tool()
async def vacuum_set_mode(
    cleaning_mode: str | None = None,
    suction_level: str | None = None,
    water_volume: str | None = None,
    did: str | None = None,
) -> str:
    """设置追觅 S10 清扫模式、吸力档位和/或拖地水量。

    Args:
        cleaning_mode: '单扫'/'sweeping'(0)、'单拖'/'mopping'(1)、'扫拖'/'sweeping_and_mopping'(2)、'先扫后拖'/'mopping_after_sweeping'(3)。
        suction_level: '安静'/'quiet'(0)、'标准'/'standard'(1)、'强劲'/'strong'(2)、'超强'/'turbo'(3)。
        water_volume: '低'/'微湿'/'low'(1)、'中'/'适中'/'medium'(2)、'高'/'湿润'/'high'(3)。
        did: 可选设备 DID。
    """
    result = await _runtime.get_vacuum().set_cleaning_options(
        cleaning_mode=cleaning_mode,
        suction_level=suction_level,
        water_volume=water_volume,
        did=did,
    )
    return _dump(result)


@mcp.tool()
async def vacuum_clean_rooms(
    room_ids: list[int],
    cleaning_times: int = 1,
    suction_level: str | None = None,
    water_volume: str | None = None,
    did: str | None = None,
) -> str:
    """指定房间 ID 让追觅 S10 进行选区清扫。

    Args:
        room_ids: 房间分区 ID 列表（整数），例如 [1, 3]。
        cleaning_times: 清扫次数（1-3，默认 1）。
        suction_level: 可选吸力档位（安静/标准/强劲/超强），留空沿用当前吸力。
        water_volume: 可选水量档位（低/中/高），留空沿用当前水量。
        did: 可选设备 DID。
    """
    result = await _runtime.get_vacuum().clean_rooms(
        room_ids=room_ids,
        cleaning_times=cleaning_times,
        suction_level=suction_level,
        water_volume=water_volume,
        did=did,
    )
    return _dump(result)


@mcp.tool()
async def vacuum_list_shortcuts(did: str | None = None) -> str:
    """读取追觅 App 中为 S10 配置好的快捷指令列表（如“打扫客厅”、“只清猫砂盆周围”）。"""
    result = await _runtime.get_vacuum().list_shortcuts(did=did)
    return _dump(result)


@mcp.tool()
async def vacuum_run_shortcut(shortcut: str, did: str | None = None) -> str:
    """按名称或整数 ID 运行追觅 S10 的 App 快捷指令（推荐先调用 vacuum_list_shortcuts 查看名称）。"""
    result = await _runtime.get_vacuum().run_shortcut(shortcut=shortcut, did=did)
    return _dump(result)


@mcp.tool()
async def vacuum_set_setting(setting: str, value: Any, did: str | None = None) -> str:
    """修改追觅 S10 附加设置（volume 音量、dnd 勿扰开关、dnd_start/dnd_end、child_lock 童锁、carpet_boost 地毯增压、obstacle_avoidance 避障、tight_mopping 精细拖地、drying_time 烘干时长、mop_wash_level 洗布强度、auto_dust_collecting 自动集尘、auto_empty_frequency 集尘频率）。"""
    result = await _runtime.get_vacuum().set_setting(setting=setting, value=value, did=did)
    return _dump(result)


# ── Dreame FP10 Pet Air Purifier tools ─────────────────────────────────────


@mcp.tool()
async def purifier_get_status(did: str | None = None) -> str:
    """获取追觅 FP10 除毛净化器当前状态：开关、运行模式、风速、PM2.5、空气质量、滤芯寿命、固件原生定时等。"""
    status = await _runtime.get_purifier().get_status(did=did)
    return _dump(status)


@mcp.tool()
async def purifier_list_modes() -> str:
    """查看 FP10 支持的模式名称、别名和整数值映射（可通过 fp10_profile.json 自定义校准）。"""
    profile = _runtime.reload_profile()
    return _dump(
        {
            "model": profile.model,
            "fan_speed_range": [profile.fan_speed_min, profile.fan_speed_max],
            "modes": profile.modes,
        }
    )


@mcp.tool()
async def purifier_set_mode(
    mode: str,
    fan_speed: int | None = None,
    ensure_on: bool = True,
    did: str | None = None,
) -> str:
    """切换追觅 FP10 运行模式。

    Args:
        mode: 模式名称或整数，例如 '智能'/'ai'(0)、'强力'/'strong'(1)、'睡眠'/'sleep'(2)、'手动'/'custom'(3)、'宠物'/'浮毛'/'pet'(4)。
        fan_speed: 可选，同时设置风速档位（默认 1-5）。
        ensure_on: 当前处于待机时是否自动先开机（默认 True）。
        did: 可选设备 DID，留空自动匹配 FP10。
    """
    result = await _runtime.get_purifier().set_mode(
        mode=mode, fan_speed=fan_speed, ensure_on=ensure_on, did=did
    )
    return _dump(result)


@mcp.tool()
async def purifier_set_fan_speed(
    speed: int,
    switch_to_custom: bool = True,
    did: str | None = None,
) -> str:
    """设置追觅 FP10 风速档位（默认范围 1-5）。"""
    result = await _runtime.get_purifier().set_fan_speed(
        speed=speed, switch_to_custom=switch_to_custom, did=did
    )
    return _dump(result)


@mcp.tool()
async def purifier_set_power(
    state: str,
    soft_off: bool = False,
    did: str | None = None,
) -> str:
    """控制追觅 FP10 开关机（'on' / 'off' / 'toggle'；soft_off=True 时关机改为最低风速睡眠以防深度待机断网）。"""
    result = await _runtime.get_purifier().set_power(state=state, soft_off=soft_off, did=did)
    return _dump(result)


@mcp.tool()
async def purifier_set_setting(setting: str, value: Any, did: str | None = None) -> str:
    """设置 FP10 附加项（light_control 指示灯、voice_volume 语音音量、keypress_tone 按键音、countdown_timer 倒计时等）。"""
    result = await _runtime.get_purifier().set_setting(setting=setting, value=value, did=did)
    return _dump(result)


@mcp.tool()
async def purifier_update_mode_mapping(
    mode_key: str,
    value: int,
    label: str | None = None,
    aliases: list[str] | None = None,
) -> str:
    """将校准后的 FP10 模式整数值保存到本地 fp10_profile.json。"""
    profile = _runtime.reload_profile()
    existing = dict(profile.modes.get(mode_key, {}))
    existing["value"] = int(value)
    if label:
        existing["label"] = label
    elif "label" not in existing:
        existing["label"] = mode_key
    if aliases is not None:
        existing["aliases"] = aliases
    elif "aliases" not in existing:
        existing["aliases"] = [mode_key]
    profile.modes[mode_key] = existing
    saved_path = save_profile(profile)
    _runtime.reload_profile()
    return _dump({"ok": True, "saved_to": str(saved_path), "mode_key": mode_key, "entry": existing})


# ── FP10 firmware native hardware schedules (`siid=6, piid=2`) ─────────────


@mcp.tool()
async def purifier_get_hw_schedules(did: str | None = None) -> str:
    """读取 FP10 固件本体保存的原生高级定时规则（siid=6, piid=2），电脑关机设备也能按点自动切模式。"""
    result = await read_hw_schedules(_runtime.get_client(), _runtime.reload_profile(), did=did)
    return _dump(result)


@mcp.tool()
async def purifier_upsert_hw_schedule(
    name: str,
    time: str,
    mode: str,
    enabled: bool = True,
    repeat_mask: str = "01111111",
    fan_speed: int = 0,
    action_type: int = 2,
    did: str | None = None,
) -> str:
    """直接向 FP10 固件（siid=6, piid=2）新增或按名称更新一条原生高级定时切换模式规则（写入前自动备份）。"""
    result = await upsert_hw_schedule(
        _runtime.get_client(),
        _runtime.reload_profile(),
        name=name,
        time=time,
        mode=mode,
        enabled=enabled,
        repeat_mask=repeat_mask,
        fan_speed=fan_speed,
        action_type=action_type,
        did=did,
    )
    return _dump(result)


@mcp.tool()
async def purifier_toggle_hw_schedule(
    name: str,
    enabled: bool,
    did: str | None = None,
) -> str:
    """按名称启用或暂停 FP10 固件中的某一条原生高级定时规则（写入前自动备份）。"""
    result = await toggle_hw_schedule(
        _runtime.get_client(),
        _runtime.reload_profile(),
        name=name,
        enabled=enabled,
        did=did,
    )
    return _dump(result)


@mcp.tool()
async def purifier_delete_hw_schedule(name: str, did: str | None = None) -> str:
    """按名称从 FP10 固件（siid=6, piid=2）删除一条原生高级定时规则（写入前自动备份）。"""
    result = await delete_hw_schedule(
        _runtime.get_client(),
        _runtime.reload_profile(),
        name=name,
        did=did,
    )
    return _dump(result)


@mcp.tool()
async def purifier_restore_hw_schedule(
    raw_override: str | None = None,
    did: str | None = None,
) -> str:
    """从最近一次自动备份（hardware_schedule_backup.json）或指定原始字符串恢复 FP10 固件定时规则。"""
    result = await restore_hw_schedule(
        _runtime.get_client(),
        _runtime.reload_profile(),
        raw_override=raw_override,
        did=did,
    )
    return _dump(result)


# ── Generic low-level MiOT tools (works for S10, FP10, or any DID) ─────────


@mcp.tool()
async def probe_device_properties(
    device_type: DeviceKind | None = None,
    max_siid: int = 12,
    max_piid: int = 15,
    did: str | None = None,
) -> str:
    """扫描任意追觅设备（指定 device_type='vacuum'/'purifier' 或 did）全部可读 MiOT 属性。"""
    client = _runtime.get_client()
    device = await client.resolve_device(did=did, device_type=device_type)
    found = await client.probe_properties(
        device.did, host=device.bind_domain, max_siid=max_siid, max_piid=max_piid
    )
    return _dump({"device": device.to_summary(), "count": len(found), "properties": found})


@mcp.tool()
async def raw_get_properties(
    properties: list[dict[str, int]],
    device_type: DeviceKind | None = None,
    did: str | None = None,
) -> str:
    """底层接口：批量读取任意追觅设备的 MiOT 属性，例如 [{"siid": 2, "piid": 1}]。"""
    client = _runtime.get_client()
    device = await client.resolve_device(did=did, device_type=device_type)
    coords = [(int(p["siid"]), int(p["piid"])) for p in properties]
    values = await client.get_properties(device.did, coords, host=device.bind_domain)
    return _dump(
        {
            "device": device.to_summary(),
            "values": [{"siid": s, "piid": p, "value": v} for (s, p), v in sorted(values.items())],
        }
    )


@mcp.tool()
async def raw_set_property(
    siid: int,
    piid: int,
    value: Any,
    device_type: DeviceKind | None = None,
    did: str | None = None,
) -> str:
    """底层接口：向任意追觅设备的 MiOT 属性 (siid, piid) 写入值。"""
    client = _runtime.get_client()
    device = await client.resolve_device(did=did, device_type=device_type)
    res = await client.set_property(device.did, siid, piid, value, host=device.bind_domain)
    return _dump({"device": device.to_summary(), "result": res})


@mcp.tool()
async def raw_call_action(
    siid: int,
    aiid: int,
    params: list[Any] | None = None,
    device_type: DeviceKind | None = None,
    did: str | None = None,
) -> str:
    """底层接口：调用任意追觅设备的 MiOT Action (siid, aiid)。"""
    client = _runtime.get_client()
    device = await client.resolve_device(did=did, device_type=device_type)
    res = await client.call_action(device.did, siid, aiid, params=params, host=device.bind_domain)
    return _dump({"device": device.to_summary(), "result": res})


# ── Unified local schedule rules (`schedules.json`) ────────────────────────


@mcp.tool()
async def list_schedules() -> str:
    """列出所有本地定时规则（支持 FP10 净化器与 S10 扫地机）。"""
    rules = _runtime.store.load()
    return _dump({"store": str(_runtime.store.path), "count": len(rules), "schedules": [r.to_dict() for r in rules]})


@mcp.tool()
async def upsert_schedule(
    name: str,
    time: str,
    target: str = "purifier",
    weekdays: list[int] | None = None,
    enabled: bool = True,
    # FP10 purifier options
    mode: str | None = None,
    fan_speed: int | None = None,
    power: str | None = None,
    soft_off: bool = False,
    light_control: str | int | None = None,
    child_lock: bool | None = None,
    # S10 vacuum options
    vacuum_action: str | None = None,
    cleaning_mode: str | None = None,
    suction_level: str | None = None,
    water_volume: str | None = None,
    room_ids: list[int] | None = None,
    cleaning_times: int = 1,
    shortcut: str | None = None,
    # Generic raw fallback
    raw_properties: list[dict[str, Any]] | None = None,
    raw_action: dict[str, Any] | None = None,
    rule_id: str | None = None,
    did: str | None = None,
) -> str:
    """新增或更新一条本地定时规则（target='purifier' 控制 FP10，target='vacuum' 控制 S10）。"""
    chosen_target = target.strip().lower()
    if chosen_target not in ("purifier", "vacuum"):
        raise ValueError("target 必须是 'purifier' 或 'vacuum'")

    if chosen_target == "purifier":
        if (
            mode is None
            and fan_speed is None
            and power is None
            and light_control is None
            and child_lock is None
            and not raw_properties
            and not raw_action
        ):
            raise ValueError("purifier 规则至少需要指定一项动作（mode/fan_speed/power/light_control/raw_properties/raw_action）。")
        if mode is not None:
            _runtime.reload_profile().resolve_mode(mode)
    else:
        if (
            vacuum_action is None
            and cleaning_mode is None
            and suction_level is None
            and water_volume is None
            and not room_ids
            and shortcut is None
            and not raw_properties
            and not raw_action
        ):
            raise ValueError("vacuum 规则至少需要指定一项动作（vacuum_action/room_ids/shortcut/cleaning_mode/suction_level/water_volume）。")

    normalized_time = validate_time_str(time)
    normalized_days = normalize_weekdays(weekdays)
    rid = (rule_id or "").strip() or uuid.uuid4().hex[:8]
    existing = _runtime.store.get(rid)

    rule = ScheduleRule(
        id=rid,
        name=name.strip(),
        time=normalized_time,
        target=chosen_target,
        enabled=enabled,
        weekdays=normalized_days,
        did=did,
        power=power,
        soft_off=soft_off,
        mode=mode,
        fan_speed=fan_speed,
        light_control=light_control,
        child_lock=child_lock,
        vacuum_action=vacuum_action,
        cleaning_mode=cleaning_mode,
        suction_level=suction_level,
        water_volume=water_volume,
        room_ids=[int(r) for r in (room_ids or [])],
        cleaning_times=cleaning_times,
        shortcut=shortcut,
        raw_properties=raw_properties or [],
        raw_action=raw_action,
        last_run_slot=existing.last_run_slot if existing else None,
        last_run_ok=existing.last_run_ok if existing else None,
        last_run_message=existing.last_run_message if existing else None,
    )
    saved = _runtime.store.upsert(rule)
    return _dump({"ok": True, "schedule": saved.to_dict()})


@mcp.tool()
async def delete_schedule(rule_id: str) -> str:
    """删除指定 ID 的本地定时规则。"""
    deleted = _runtime.store.delete(rule_id.strip())
    return _dump({"ok": deleted, "rule_id": rule_id})


@mcp.tool()
async def run_schedule_now(rule_id: str) -> str:
    """立即手动触发一次指定 ID 的本地定时规则。"""
    rule = _runtime.store.get(rule_id.strip())
    if not rule:
        raise DreameAPIError(f"未找到定时规则 ID={rule_id}")
    outcome = await execute_schedule_rule(_runtime.get_purifier(), rule, vacuum=_runtime.get_vacuum())
    return _dump(outcome)


# ── Optional Bearer token ASGI wrapper for remote Grok Bot HTTP/SSE access ─


class BearerTokenAuthASGI:
    """Lightweight ASGI middleware enforcing `Authorization: Bearer <token>`."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode("utf-8")

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        auth_header = b""
        for k, v in scope.get("headers", ()):
            if k.lower() == b"authorization":
                auth_header = v
                break

        if not hmac.compare_digest(auth_header, self._expected):
            body = b'{"error":"Unauthorized: missing or invalid Bearer token"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b'Bearer realm="dreame-mcp"'),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


def build_http_app(
    transport: str = "streamable-http",
    *,
    host: str = "127.0.0.1",
    auth_token: str | None = None,
    stateless_http: bool = True,
    allow_external_hosts: bool = True,
) -> Any:
    """Build Starlette/ASGI app for Streamable HTTP or SSE with optional Bearer auth."""
    from mcp.server.transport_security import TransportSecuritySettings

    security = TransportSecuritySettings(enable_dns_rebinding_protection=not allow_external_hosts)
    if transport == "sse":
        app: Any = mcp.sse_app(host=host, transport_security=security)
    else:
        app = mcp.streamable_http_app(
            host=host,
            stateless_http=stateless_http,
            transport_security=security,
        )

    token = (auth_token if auth_token is not None else os.getenv("MCP_AUTH_TOKEN", "")).strip()
    if token:
        _LOGGER.info("MCP Bearer token authentication enabled.")
        app = BearerTokenAuthASGI(app, token)
    return app


def run_server(
    transport: str | None = None,
    host: str | None = None,
    port: int | None = None,
    auth_token: str | None = None,
) -> None:
    chosen = (transport or os.getenv("MCP_TRANSPORT", "stdio")).strip().lower()
    bind_host = host or os.getenv("MCP_HOST", "127.0.0.1")
    bind_port = int(port or os.getenv("MCP_PORT", "8000"))

    if chosen in ("http", "streamable-http", "sse"):
        import uvicorn

        normalized = "sse" if chosen == "sse" else "streamable-http"
        stateless = os.getenv("MCP_STATELESS_HTTP", "1").strip().lower() not in ("0", "false", "no")
        app = build_http_app(
            normalized,
            host=bind_host,
            auth_token=auth_token,
            stateless_http=stateless,
        )
        uvicorn.run(app, host=bind_host, port=bind_port)
    else:
        mcp.run(transport="stdio")


def main() -> None:
    run_server()


if __name__ == "__main__":
    main()
