"""Dreame S10 (and DreameHome `.vacuum.` models) MiOT protocol mapping & controller.

Property and action mappings align with `Tasshack/dreame-vacuum` MiOT specifications.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from .client import DreameAPIError, DreameCloudClient

# Core MiOT property coordinates for Dreame S10 series
VACUUM_STATUS_PROPERTIES: dict[str, tuple[int, int]] = {
    "state": (2, 1),
    "error": (2, 2),
    "battery_level": (3, 1),
    "charging_status": (3, 2),
    "status": (4, 1),
    "cleaning_time": (4, 2),
    "cleaned_area": (4, 3),
    "suction_level": (4, 4),
    "water_volume": (4, 5),
    "water_tank": (4, 6),
    "task_status": (4, 7),
    "carpet_boost": (4, 12),
    "obstacle_avoidance": (4, 21),
    "cleaning_mode": (4, 23),
    "self_wash_base_status": (4, 25),
    "child_lock": (4, 27),
    "tight_mopping": (4, 29),
    "drying_time": (4, 40),
    "mop_wash_level": (4, 46),
    "shortcuts": (4, 48),
    "mop_pad_installed": (4, 53),
    "cleaning_progress": (4, 63),
    "drying_progress": (4, 64),
    "dnd": (5, 1),
    "dnd_start": (5, 2),
    "dnd_end": (5, 3),
    "volume": (7, 1),
    "auto_dust_collecting": (15, 1),
    "auto_empty_frequency": (15, 2),
    "auto_empty_status": (15, 5),
}

VACUUM_CONSUMABLE_PROPERTIES: dict[str, tuple[int, int]] = {
    "main_brush_time_left": (9, 1),
    "main_brush_left": (9, 2),
    "side_brush_time_left": (10, 1),
    "side_brush_left": (10, 2),
    "filter_left": (11, 1),
    "filter_time_left": (11, 2),
    "total_cleaning_time": (12, 2),
    "cleaning_count": (12, 3),
    "total_cleaned_area": (12, 4),
    "sensor_dirty_left": (16, 1),
    "mop_pad_left": (18, 1),
    "silver_ion_left": (19, 2),
    "detergent_left": (20, 1),
    "clean_water_tank_status": (27, 1),
    "dirty_water_tank_status": (27, 2),
    "dust_bag_status": (27, 3),
}

VACUUM_WRITABLE_SETTINGS: dict[str, tuple[int, int, str]] = {
    "volume": (7, 1, "int"),
    "dnd": (5, 1, "bool"),
    "dnd_start": (5, 2, "str"),
    "dnd_end": (5, 3, "str"),
    "child_lock": (4, 27, "bool"),
    "carpet_boost": (4, 12, "bool"),
    "obstacle_avoidance": (4, 21, "bool"),
    "tight_mopping": (4, 29, "bool"),
    "drying_time": (4, 40, "int"),
    "mop_wash_level": (4, 46, "int"),
    "auto_dust_collecting": (15, 1, "bool"),
    "auto_empty_frequency": (15, 2, "int"),
}

STATE_LABELS: dict[int, str] = {
    1: "清扫中 (sweeping)",
    2: "待机 (idle)",
    3: "暂停 (paused)",
    4: "故障 (error)",
    5: "回充中 (returning)",
    6: "充电中 (charging)",
    7: "拖地中 (mopping)",
    8: "烘干拖布中 (drying)",
    9: "洗拖布中 (washing)",
    10: "返回洗拖布中 (returning_to_wash)",
    11: "建图中 (building)",
    12: "扫拖中 (sweeping_and_mopping)",
    13: "充电完成 (charging_completed)",
    14: "固件升级中 (upgrading)",
    21: "洗拖布暂停 (washing_paused)",
    22: "自动集尘中 (auto_emptying)",
    24: "智能充电中 (smart_charging)",
    27: "定点清扫中 (spot_cleaning)",
    28: "返回集尘中 (returning_auto_empty)",
    30: "基站自清洁中 (station_cleaning)",
    97: "执行快捷指令中 (shortcut)",
}

SELF_WASH_BASE_LABELS: dict[int, str] = {
    0: "空闲 (idle)",
    1: "洗拖布中 (washing)",
    2: "烘干中 (drying)",
    3: "返回洗拖布 (returning)",
    4: "洗拖布暂停 (paused)",
    5: "清扫加水 (clean_add_water)",
}

AUTO_EMPTY_LABELS: dict[int, str] = {
    0: "空闲 (idle)",
    1: "集尘中 (active)",
    2: "未执行 (not_performed)",
    3: "返回集尘中 (returning)",
}

CLEANING_MODES: dict[str, dict[str, Any]] = {
    "sweeping": {
        "value": 0,
        "label": "单扫 (sweeping)",
        "aliases": ["sweep", "sweeping", "vacuum", "单扫", "扫地", "只扫", "纯扫"],
    },
    "mopping": {
        "value": 1,
        "label": "单拖 (mopping)",
        "aliases": ["mop", "mopping", "单拖", "拖地", "只拖", "纯拖"],
    },
    "sweeping_and_mopping": {
        "value": 2,
        "label": "扫拖同时 (sweeping_and_mopping)",
        "aliases": ["both", "sweep_and_mop", "sweeping_and_mopping", "扫拖", "扫拖同时", "边扫边拖"],
    },
    "mopping_after_sweeping": {
        "value": 3,
        "label": "先扫后拖 (mopping_after_sweeping)",
        "aliases": ["mop_after_sweep", "mopping_after_sweeping", "先扫后拖"],
    },
}

SUCTION_LEVELS: dict[str, dict[str, Any]] = {
    "quiet": {"value": 0, "label": "安静 (quiet)", "aliases": ["quiet", "silent", "low", "安静", "静音"]},
    "standard": {"value": 1, "label": "标准 (standard)", "aliases": ["standard", "normal", "medium", "标准", "默认"]},
    "strong": {"value": 2, "label": "强劲 (strong)", "aliases": ["strong", "high", "强劲", "强力"]},
    "turbo": {"value": 3, "label": "超强 (turbo)", "aliases": ["turbo", "max", "超强", "最大", "极速"]},
}

WATER_VOLUMES: dict[str, dict[str, Any]] = {
    "low": {"value": 1, "label": "低水量/微湿 (low)", "aliases": ["low", "slightly_dry", "低", "低水量", "微湿"]},
    "medium": {"value": 2, "label": "中水量/适中 (medium)", "aliases": ["medium", "moist", "normal", "中", "中水量", "适中", "标准"]},
    "high": {"value": 3, "label": "高水量/湿润 (high)", "aliases": ["high", "wet", "高", "高水量", "湿润"]},
}


def _resolve_enum(raw: str | int, mapping: dict[str, dict[str, Any]], kind_name: str) -> tuple[str, int]:
    if isinstance(raw, int):
        for key, info in mapping.items():
            if info["value"] == raw:
                return key, raw
        raise ValueError(f"未知的{kind_name}值: {raw}。允许值: {[v['value'] for v in mapping.values()]}")

    text = str(raw).strip()
    if text.lstrip("-").isdigit():
        return _resolve_enum(int(text), mapping, kind_name)

    lowered = text.lower()
    for key, info in mapping.items():
        if lowered == key or lowered == info["label"].lower():
            return key, int(info["value"])
        if lowered in [a.lower() for a in info["aliases"]]:
            return key, int(info["value"])

    choices = ", ".join(f"{k}({info['value']}:{info['label']})" for k, info in mapping.items())
    raise ValueError(f"未知的{kind_name} '{raw}'。可用选项: {choices}")


def _label_for(value: int | None, mapping: dict[str, dict[str, Any]]) -> str:
    if value is None:
        return "未知"
    for info in mapping.values():
        if info["value"] == value:
            return f"{info['label']} ({value})"
    return f"未知 ({value})"


def decode_shortcuts(raw: Any) -> list[dict[str, Any]]:
    """Decode Dreame Vacuum `siid=4, piid=48` shortcuts JSON with Base64 names."""
    if not raw or not isinstance(raw, str):
        return []
    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(items, list):
        return []

    decoded: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict) or "id" not in entry:
            continue
        raw_name = str(entry.get("name", ""))
        name = raw_name
        if raw_name:
            try:
                name = base64.b64decode(raw_name.encode("utf-8")).decode("utf-8")
            except Exception:
                name = raw_name
        state = entry.get("state")
        decoded.append(
            {
                "id": int(entry["id"]),
                "name": name,
                "running": str(state) in ("0", "1") if state is not None else False,
            }
        )
    return decoded


class VacuumController:
    """High-level controller for Dreame S10 (and compatible DreameHome robot vacuums)."""

    def __init__(self, client: DreameCloudClient) -> None:
        self.client = client

    async def get_status(
        self,
        did: str | None = None,
        include_consumables: bool = True,
    ) -> dict[str, Any]:
        device = await self.client.resolve_vacuum(did)
        prop_map = dict(VACUUM_STATUS_PROPERTIES)
        if include_consumables:
            prop_map.update(VACUUM_CONSUMABLE_PROPERTIES)

        coords = list(prop_map.values())
        raw_values = await self.client.get_properties(device.did, coords, host=device.bind_domain)

        parsed: dict[str, Any] = {}
        for name, coord in prop_map.items():
            if coord in raw_values:
                parsed[name] = raw_values[coord]

        state_val = parsed.get("state")
        mode_val = parsed.get("cleaning_mode")
        suction_val = parsed.get("suction_level")
        water_val = parsed.get("water_volume")
        base_val = parsed.get("self_wash_base_status")
        empty_val = parsed.get("auto_empty_status")
        shortcuts = decode_shortcuts(parsed.get("shortcuts"))

        result: dict[str, Any] = {
            "device": device.to_summary(),
            "state": STATE_LABELS.get(state_val, f"未知 ({state_val})") if state_val is not None else "未知",
            "state_value": state_val,
            "error_code": parsed.get("error"),
            "battery_percent": parsed.get("battery_level"),
            "charging_status": parsed.get("charging_status"),
            "cleaning_mode": _label_for(mode_val, CLEANING_MODES),
            "cleaning_mode_value": mode_val,
            "suction_level": _label_for(suction_val, SUCTION_LEVELS),
            "suction_level_value": suction_val,
            "water_volume": _label_for(water_val, WATER_VOLUMES),
            "water_volume_value": water_val,
            "cleaning_time_min": parsed.get("cleaning_time"),
            "cleaned_area_m2": parsed.get("cleaned_area"),
            "cleaning_progress_percent": parsed.get("cleaning_progress"),
            "base_station_status": (
                SELF_WASH_BASE_LABELS.get(base_val, f"未知 ({base_val})") if base_val is not None else None
            ),
            "auto_empty_status": (
                AUTO_EMPTY_LABELS.get(empty_val, f"未知 ({empty_val})") if empty_val is not None else None
            ),
            "drying_progress_percent": parsed.get("drying_progress"),
            "mop_pad_installed": parsed.get("mop_pad_installed"),
            "volume": parsed.get("volume"),
            "dnd": parsed.get("dnd"),
            "dnd_window": (
                f"{parsed.get('dnd_start')} - {parsed.get('dnd_end')}"
                if parsed.get("dnd_start") and parsed.get("dnd_end")
                else None
            ),
            "child_lock": parsed.get("child_lock"),
            "carpet_boost": parsed.get("carpet_boost"),
            "auto_dust_collecting": parsed.get("auto_dust_collecting"),
            "shortcuts": shortcuts,
        }

        if include_consumables:
            result["consumables"] = {
                "main_brush_left_percent": parsed.get("main_brush_left"),
                "side_brush_left_percent": parsed.get("side_brush_left"),
                "filter_left_percent": parsed.get("filter_left"),
                "sensor_dirty_left_percent": parsed.get("sensor_dirty_left"),
                "mop_pad_left_percent": parsed.get("mop_pad_left"),
                "silver_ion_left_percent": parsed.get("silver_ion_left"),
                "detergent_left_percent": parsed.get("detergent_left"),
                "clean_water_tank_status": parsed.get("clean_water_tank_status"),
                "dirty_water_tank_status": parsed.get("dirty_water_tank_status"),
                "dust_bag_status": parsed.get("dust_bag_status"),
                "total_cleaned_area_m2": parsed.get("total_cleaned_area"),
                "total_cleaning_time_min": parsed.get("total_cleaning_time"),
                "cleaning_count": parsed.get("cleaning_count"),
            }

        return result

    async def control(self, action: str, did: str | None = None) -> dict[str, Any]:
        """Run a high-level vacuum/base-station command."""
        device = await self.client.resolve_vacuum(did)
        act = action.strip().lower()

        action_aliases = {
            "start": "start",
            "clean": "start",
            "start_clean": "start",
            "resume": "start",
            "开始": "start",
            "清扫": "start",
            "pause": "pause",
            "暂停": "pause",
            "stop": "stop",
            "停止": "stop",
            "dock": "dock",
            "charge": "dock",
            "home": "dock",
            "return": "dock",
            "return_to_dock": "dock",
            "go_home": "dock",
            "回充": "dock",
            "locate": "locate",
            "find": "locate",
            "寻找": "locate",
            "定位": "locate",
            "wash_mop": "wash_mop",
            "wash": "wash_mop",
            "洗拖布": "wash_mop",
            "pause_wash": "pause_wash",
            "暂停洗拖布": "pause_wash",
            "dry_mop": "dry_mop",
            "dry": "dry_mop",
            "烘干": "dry_mop",
            "烘干拖布": "dry_mop",
            "stop_dry": "stop_dry",
            "停止烘干": "stop_dry",
            "auto_empty": "auto_empty",
            "empty": "auto_empty",
            "集尘": "auto_empty",
            "clear_warning": "clear_warning",
        }
        canonical = action_aliases.get(act)
        if not canonical:
            raise ValueError(
                f"未知扫地机动作 '{action}'。支持: start, pause, stop, dock, locate, wash_mop, pause_wash, dry_mop, stop_dry, auto_empty, clear_warning"
            )

        if canonical == "start":
            res = await self.client.call_action(device.did, 2, 1, host=device.bind_domain)
        elif canonical == "pause":
            res = await self.client.call_action(device.did, 2, 2, host=device.bind_domain)
        elif canonical == "dock":
            res = await self.client.call_action(device.did, 3, 1, host=device.bind_domain)
        elif canonical == "stop":
            res = await self.client.call_action(device.did, 4, 2, host=device.bind_domain)
        elif canonical == "clear_warning":
            res = await self.client.call_action(device.did, 4, 3, host=device.bind_domain)
        elif canonical == "wash_mop":
            res = await self.client.call_action(
                device.did, 4, 4, params=[{"piid": 10, "value": "2,1"}], host=device.bind_domain
            )
        elif canonical == "pause_wash":
            res = await self.client.call_action(
                device.did, 4, 4, params=[{"piid": 10, "value": "1,0"}], host=device.bind_domain
            )
        elif canonical == "dry_mop":
            res = await self.client.call_action(
                device.did, 4, 4, params=[{"piid": 10, "value": "3,1"}], host=device.bind_domain
            )
        elif canonical == "stop_dry":
            res = await self.client.call_action(
                device.did, 4, 4, params=[{"piid": 10, "value": "3,0"}], host=device.bind_domain
            )
        elif canonical == "locate":
            res = await self.client.call_action(device.did, 7, 1, host=device.bind_domain)
        elif canonical == "auto_empty":
            res = await self.client.call_action(device.did, 15, 1, host=device.bind_domain)
        else:
            raise AssertionError(f"Unhandled canonical action: {canonical}")

        return {
            "ok": res.get("ok", False),
            "device": device.to_summary(),
            "action": canonical,
            "result": res,
        }

    async def set_cleaning_options(
        self,
        cleaning_mode: str | int | None = None,
        suction_level: str | int | None = None,
        water_volume: str | int | None = None,
        did: str | None = None,
    ) -> dict[str, Any]:
        """Configure cleaning mode (单扫/单拖/扫拖/先扫后拖), suction level, and/or water volume."""
        if cleaning_mode is None and suction_level is None and water_volume is None:
            raise ValueError("至少需要指定 cleaning_mode、suction_level 或 water_volume 中的一项。")

        device = await self.client.resolve_vacuum(did)
        steps: list[dict[str, Any]] = []

        if cleaning_mode is not None:
            key, val = _resolve_enum(cleaning_mode, CLEANING_MODES, "清扫模式")
            res = await self.client.set_property(device.did, 4, 23, val, host=device.bind_domain)
            steps.append({"step": "cleaning_mode", "key": key, "value": val, "result": res})

        if suction_level is not None:
            key, val = _resolve_enum(suction_level, SUCTION_LEVELS, "吸力档位")
            res = await self.client.set_property(device.did, 4, 4, val, host=device.bind_domain)
            steps.append({"step": "suction_level", "key": key, "value": val, "result": res})

        if water_volume is not None:
            key, val = _resolve_enum(water_volume, WATER_VOLUMES, "水量档位")
            res = await self.client.set_property(device.did, 4, 5, val, host=device.bind_domain)
            steps.append({"step": "water_volume", "key": key, "value": val, "result": res})

        return {
            "ok": all(s["result"].get("ok", False) for s in steps),
            "device": device.to_summary(),
            "steps": steps,
        }

    async def clean_rooms(
        self,
        room_ids: list[int],
        cleaning_times: int = 1,
        suction_level: str | int | None = None,
        water_volume: str | int | None = None,
        did: str | None = None,
    ) -> dict[str, Any]:
        """Start segment/room cleaning for one or more room IDs (MiOT action siid=4, aiid=1, status=18)."""
        if not room_ids:
            raise ValueError("room_ids 不能为空，请至少提供一个房间 ID（整数）。")
        device = await self.client.resolve_vacuum(did)

        fan_val: int | None = None
        water_val: int | None = None
        if suction_level is not None:
            _, fan_val = _resolve_enum(suction_level, SUCTION_LEVELS, "吸力档位")
        if water_volume is not None:
            _, water_val = _resolve_enum(water_volume, WATER_VOLUMES, "水量档位")

        if fan_val is None or water_val is None:
            cur = await self.client.get_properties(device.did, [(4, 4), (4, 5)], host=device.bind_domain)
            if fan_val is None:
                fan_val = int(cur.get((4, 4), 1))
            if water_val is None:
                water_val = int(cur.get((4, 5), 2))

        repeat = max(1, min(3, int(cleaning_times)))
        selects = [[int(rid), repeat, fan_val, water_val, 1] for rid in room_ids]
        spec_json = json.dumps({"selects": selects}, separators=(",", ":"))
        params = [
            {"piid": 1, "value": 18},
            {"piid": 10, "value": spec_json},
        ]
        res = await self.client.call_action(device.did, 4, 1, params=params, host=device.bind_domain)
        return {
            "ok": res.get("ok", False),
            "device": device.to_summary(),
            "room_ids": [int(r) for r in room_ids],
            "cleaning_times": repeat,
            "suction_level": fan_val,
            "water_volume": water_val,
            "result": res,
        }

    async def list_shortcuts(self, did: str | None = None) -> dict[str, Any]:
        """List Dreamehome App shortcuts saved on the S10 (`siid=4, piid=48`)."""
        device = await self.client.resolve_vacuum(did)
        vals = await self.client.get_properties(device.did, [(4, 48)], host=device.bind_domain)
        shortcuts = decode_shortcuts(vals.get((4, 48)))
        return {
            "device": device.to_summary(),
            "count": len(shortcuts),
            "shortcuts": shortcuts,
        }

    async def run_shortcut(self, shortcut: str | int, did: str | None = None) -> dict[str, Any]:
        """Run a Dreamehome App shortcut by integer ID or Chinese/English name."""
        device = await self.client.resolve_vacuum(did)
        shortcut_id: int | None = None
        matched_name: str | None = None

        if isinstance(shortcut, int) or (isinstance(shortcut, str) and shortcut.strip().isdigit()):
            shortcut_id = int(str(shortcut).strip())
        else:
            query = str(shortcut).strip().lower()
            info = await self.list_shortcuts(did=device.did)
            for item in info["shortcuts"]:
                if item["name"].strip().lower() == query:
                    shortcut_id = int(item["id"])
                    matched_name = item["name"]
                    break
            if shortcut_id is None:
                for item in info["shortcuts"]:
                    if query in item["name"].strip().lower():
                        shortcut_id = int(item["id"])
                        matched_name = item["name"]
                        break
            if shortcut_id is None:
                raise DreameAPIError(
                    f"未找到名称匹配 '{shortcut}' 的快捷指令。当前可用: {info['shortcuts']}"
                )

        params = [
            {"piid": 1, "value": 25},
            {"piid": 10, "value": str(shortcut_id)},
        ]
        res = await self.client.call_action(device.did, 4, 1, params=params, host=device.bind_domain)
        return {
            "ok": res.get("ok", False),
            "device": device.to_summary(),
            "shortcut_id": shortcut_id,
            "shortcut_name": matched_name,
            "result": res,
        }

    async def set_setting(self, setting: str, value: Any, did: str | None = None) -> dict[str, Any]:
        """Update a named S10 setting (volume, dnd, child_lock, carpet_boost, drying_time, etc.)."""
        device = await self.client.resolve_vacuum(did)
        key = setting.strip().lower()
        if key not in VACUUM_WRITABLE_SETTINGS:
            raise ValueError(
                f"未知扫地机设置项 '{setting}'。支持项: {sorted(VACUUM_WRITABLE_SETTINGS.keys())}"
            )
        siid, piid, val_type = VACUUM_WRITABLE_SETTINGS[key]
        coerced: Any = value
        if val_type == "bool":
            if isinstance(value, str):
                coerced = value.strip().lower() in ("1", "true", "on", "yes", "开")
            else:
                coerced = bool(value)
        elif val_type == "int":
            coerced = int(value)
        elif val_type == "str":
            coerced = str(value)

        res = await self.client.set_property(device.did, siid, piid, coerced, host=device.bind_domain)
        return {
            "ok": res.get("ok", False),
            "device": device.to_summary(),
            "setting": key,
            "siid": siid,
            "piid": piid,
            "value": coerced,
            "result": res,
        }
