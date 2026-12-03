"""Dreame FP10 Pet Air Purifier (dreame.airp.u2513) MiOT profile & controller."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .client import DreameAPIError, DreameCloudClient


@dataclass(frozen=True)
class PropertyRef:
    """Reference to a MiOT property (siid, piid)."""

    siid: int
    piid: int
    label: str = ""


@dataclass(frozen=True)
class ActionRef:
    """Reference to a MiOT action (siid, aiid)."""

    siid: int
    aiid: int
    label: str = ""


DEFAULT_PROPERTIES: dict[str, dict[str, Any]] = {
    # siid 1: Device Info (verified on dreame.airp.u2513 FP10)
    "firmware_version": {"siid": 1, "piid": 4, "label": "固件版本"},
    "serial_number": {"siid": 1, "piid": 5, "label": "序列号"},
    # siid 2: Air purifier control
    "power": {"siid": 2, "piid": 1, "label": "电源状态 (1=开机, 2=待机)"},
    "mode": {"siid": 2, "piid": 3, "label": "运行模式 (0=智能, 1=强力, 2=睡眠, 3=手动, 4=宠物净化)"},
    "fan_speed": {"siid": 2, "piid": 4, "label": "风速档位"},
    "light_control": {"siid": 2, "piid": 6, "label": "指示灯/氛围灯"},
    "keypress_tone": {"siid": 2, "piid": 7, "label": "按键音"},
    # siid 3: Environment sensors
    "air_quality_level": {"siid": 3, "piid": 4, "label": "空气质量等级"},
    "pm25": {"siid": 3, "piid": 5, "label": "PM2.5 (µg/m³)"},
    "pm25_display": {"siid": 3, "piid": 13, "label": "屏幕 PM2.5 读数"},
    # siid 4: Filter
    "filter_life": {"siid": 4, "piid": 1, "label": "滤芯剩余寿命 (%)"},
    "filter_days_left": {"siid": 4, "piid": 2, "label": "滤芯剩余天数"},
    "filter_hours_used": {"siid": 4, "piid": 3, "label": "滤芯已使用小时数"},
    # siid 6: Device settings (verified on dreame.airp.u2513 FP10)
    "timezone": {"siid": 6, "piid": 1, "label": "时区"},
    "hardware_schedule": {"siid": 6, "piid": 2, "label": "固件原生高级定时规则"},
    "device_location": {"siid": 6, "piid": 3, "label": "设备位置"},
    "voice_volume": {"siid": 6, "piid": 6, "label": "语音音量"},
    "voice_interaction": {"siid": 6, "piid": 7, "label": "语音交互"},
    "countdown_timer": {"siid": 6, "piid": 8, "label": "倒计时关机 (小时)"},
}

DEFAULT_ACTIONS: dict[str, dict[str, Any]] = {
    "toggle_power": {"siid": 2, "aiid": 3, "label": "电源切换"},
    "reset_filter": {"siid": 4, "aiid": 1, "label": "重置滤芯寿命"},
}

DEFAULT_MODES: dict[str, dict[str, Any]] = {
    "ai": {
        "value": 0,
        "label": "智能净化 (AI/自动)",
        "aliases": ["auto", "ai", "smart", "自动", "智能", "智能净化", "ai净化"],
    },
    "strong": {
        "value": 1,
        "label": "强力净化",
        "aliases": ["strong", "turbo", "high", "强力", "强力净化", "急速", "强劲"],
    },
    "sleep": {
        "value": 2,
        "label": "睡眠模式",
        "aliases": ["sleep", "quiet", "night", "comfort", "睡眠", "睡眠模式", "睡眠净化", "静音", "舒适"],
    },
    "custom": {
        "value": 3,
        "label": "自定义/手动风速",
        "aliases": ["custom", "manual", "自定义", "手动", "自定义模式"],
    },
    "pet": {
        "value": 4,
        "label": "宠物/浮毛模式",
        "aliases": ["pet", "fur", "hair", "宠物", "宠物模式", "宠物净化", "浮毛", "浮毛模式", "吸毛"],
    },
}

DEFAULT_LIGHT_OPTIONS: dict[str, int] = {
    "off": -1,
    "blue": 0,
    "orange": 1,
    "green": 2,
}


@dataclass
class DeviceProfile:
    """Loaded MiOT profile for a Dreame FP10 / air purifier."""

    model: str = "dreame.airp.u2513"
    fan_speed_min: int = 1
    fan_speed_max: int = 5
    power_on_value: int = 1
    power_off_value: int = 2
    power_use_toggle_action: bool = True
    soft_off_mode: str = "sleep"
    soft_off_speed: int = 1
    properties: dict[str, PropertyRef] = field(default_factory=dict)
    actions: dict[str, ActionRef] = field(default_factory=dict)
    modes: dict[str, dict[str, Any]] = field(default_factory=dict)
    light_options: dict[str, int] = field(default_factory=dict)
    extra_poll_properties: list[PropertyRef] = field(default_factory=list)

    def get_prop(self, name: str) -> PropertyRef | None:
        return self.properties.get(name)

    def get_action(self, name: str) -> ActionRef | None:
        return self.actions.get(name)

    def resolve_mode(self, mode: str | int) -> tuple[str, int]:
        if isinstance(mode, int):
            for key, info in self.modes.items():
                if info["value"] == mode:
                    return key, mode
            return f"mode_{mode}", mode

        raw = str(mode).strip()
        if raw.lstrip("-").isdigit():
            return self.resolve_mode(int(raw))

        lowered = raw.lower()
        for key, info in self.modes.items():
            if lowered == key.lower() or lowered == str(info.get("label", "")).lower():
                return key, int(info["value"])
            aliases = [str(a).lower() for a in info.get("aliases", [])]
            if lowered in aliases:
                return key, int(info["value"])

        available = ", ".join(
            f"{k}({info['value']}:{info.get('label', k)})"
            for k, info in self.modes.items()
        )
        raise ValueError(f"未知模式 '{mode}'。可用模式: {available}，或直接传入整数模式值。")

    def mode_label(self, value: int | None) -> str:
        if value is None:
            return "未知"
        for key, info in self.modes.items():
            if info["value"] == value:
                return f"{info.get('label', key)} ({key}={value})"
        return f"未知模式 ({value})"

    def all_poll_properties(self) -> list[tuple[str, PropertyRef]]:
        items = list(self.properties.items())
        for idx, extra in enumerate(self.extra_poll_properties):
            items.append((extra.label or f"extra_{idx}", extra))
        return items

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "fan_speed_min": self.fan_speed_min,
            "fan_speed_max": self.fan_speed_max,
            "power_on_value": self.power_on_value,
            "power_off_value": self.power_off_value,
            "power_use_toggle_action": self.power_use_toggle_action,
            "soft_off_mode": self.soft_off_mode,
            "soft_off_speed": self.soft_off_speed,
            "properties": {
                k: {"siid": v.siid, "piid": v.piid, "label": v.label}
                for k, v in self.properties.items()
            },
            "actions": {
                k: {"siid": v.siid, "aiid": v.aiid, "label": v.label}
                for k, v in self.actions.items()
            },
            "modes": self.modes,
            "light_options": self.light_options,
            "extra_poll_properties": [
                {"siid": p.siid, "piid": p.piid, "label": p.label}
                for p in self.extra_poll_properties
            ],
        }


def build_default_profile() -> DeviceProfile:
    return DeviceProfile(
        properties={
            k: PropertyRef(v["siid"], v["piid"], v.get("label", ""))
            for k, v in DEFAULT_PROPERTIES.items()
        },
        actions={
            k: ActionRef(v["siid"], v["aiid"], v.get("label", ""))
            for k, v in DEFAULT_ACTIONS.items()
        },
        modes={k: dict(v) for k, v in DEFAULT_MODES.items()},
        light_options=dict(DEFAULT_LIGHT_OPTIONS),
    )


def get_profile_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path:
        return Path(explicit_path)
    return Path(os.getenv("DREAME_PROFILE_FILE", "fp10_profile.json"))


def load_profile(path: str | Path | None = None) -> DeviceProfile:
    """Load default profile and merge any overrides from fp10_profile.json if it exists."""
    profile = build_default_profile()
    file_path = get_profile_path(path)
    if not file_path.exists():
        return profile

    data = json.loads(file_path.read_text(encoding="utf-8"))
    if "model" in data:
        profile.model = str(data["model"])
    if "fan_speed_min" in data:
        profile.fan_speed_min = int(data["fan_speed_min"])
    if "fan_speed_max" in data:
        profile.fan_speed_max = int(data["fan_speed_max"])
    if "power_on_value" in data:
        profile.power_on_value = int(data["power_on_value"])
    if "power_off_value" in data:
        profile.power_off_value = int(data["power_off_value"])
    if "power_use_toggle_action" in data:
        profile.power_use_toggle_action = bool(data["power_use_toggle_action"])
    if "soft_off_mode" in data:
        profile.soft_off_mode = str(data["soft_off_mode"])
    if "soft_off_speed" in data:
        profile.soft_off_speed = int(data["soft_off_speed"])

    for k, v in data.get("properties", {}).items():
        if v is None:
            profile.properties.pop(k, None)
        else:
            profile.properties[k] = PropertyRef(int(v["siid"]), int(v["piid"]), str(v.get("label", "")))

    for k, v in data.get("actions", {}).items():
        if v is None:
            profile.actions.pop(k, None)
        else:
            profile.actions[k] = ActionRef(int(v["siid"]), int(v["aiid"]), str(v.get("label", "")))

    if "modes" in data and isinstance(data["modes"], dict):
        merged = dict(profile.modes)
        for k, v in data["modes"].items():
            if v is None:
                merged.pop(k, None)
            else:
                merged[k] = v
        profile.modes = merged

    if "light_options" in data and isinstance(data["light_options"], dict):
        profile.light_options = {str(k): int(v) for k, v in data["light_options"].items()}

    if "extra_poll_properties" in data and isinstance(data["extra_poll_properties"], list):
        profile.extra_poll_properties = [
            PropertyRef(int(p["siid"]), int(p["piid"]), str(p.get("label", "")))
            for p in data["extra_poll_properties"]
        ]

    return profile


def save_profile(profile: DeviceProfile, path: str | Path | None = None) -> Path:
    file_path = get_profile_path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(
        json.dumps(profile.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return file_path


class FP10Controller:
    """High-level controller for Dreame FP10 Pet Air Purifier."""

    def __init__(
        self,
        client: DreameCloudClient,
        profile: DeviceProfile | None = None,
    ) -> None:
        self.client = client
        self.profile = profile or load_profile()

    async def get_status(self, did: str | None = None) -> dict[str, Any]:
        device = await self.client.resolve_purifier(did)
        poll_items = self.profile.all_poll_properties()
        coords = [(ref.siid, ref.piid) for _, ref in poll_items]
        raw_values = await self.client.get_properties(device.did, coords, host=device.bind_domain)

        parsed: dict[str, Any] = {}
        for name, ref in poll_items:
            if (ref.siid, ref.piid) in raw_values:
                parsed[name] = raw_values[(ref.siid, ref.piid)]

        power_val = parsed.get("power")
        mode_val = parsed.get("mode")

        return {
            "device": device.to_summary(),
            "firmware_version": parsed.get("firmware_version"),
            "is_on": power_val == self.profile.power_on_value if power_val is not None else None,
            "power_raw": power_val,
            "mode": self.profile.mode_label(mode_val),
            "mode_value": mode_val,
            "fan_speed": parsed.get("fan_speed"),
            "pm25": parsed.get("pm25"),
            "pm25_display": parsed.get("pm25_display"),
            "air_quality_level": parsed.get("air_quality_level"),
            "filter_life_percent": parsed.get("filter_life"),
            "filter_days_left": parsed.get("filter_days_left"),
            "filter_hours_used": parsed.get("filter_hours_used"),
            "light_control": parsed.get("light_control"),
            "countdown_timer_hours": parsed.get("countdown_timer"),
            "hardware_schedule": parsed.get("hardware_schedule"),
            "all_properties": parsed,
        }

    async def set_mode(
        self,
        mode: str | int,
        fan_speed: int | None = None,
        ensure_on: bool = True,
        did: str | None = None,
    ) -> dict[str, Any]:
        device = await self.client.resolve_purifier(did)
        mode_key, mode_value = self.profile.resolve_mode(mode)
        mode_prop = self.profile.get_prop("mode")
        if not mode_prop:
            raise DreameAPIError("Profile 缺少 mode 属性配置。")

        steps: list[dict[str, Any]] = []
        if ensure_on:
            power_prop = self.profile.get_prop("power")
            if power_prop:
                current = await self.client.get_properties(
                    device.did, [(power_prop.siid, power_prop.piid)], host=device.bind_domain
                )
                cur_power = current.get((power_prop.siid, power_prop.piid))
                if cur_power is not None and cur_power != self.profile.power_on_value:
                    power_res = await self.set_power("on", did=device.did)
                    steps.append({"step": "ensure_power_on", "result": power_res})

        mode_res = await self.client.set_property(
            device.did, mode_prop.siid, mode_prop.piid, mode_value, host=device.bind_domain
        )
        steps.append({"step": "set_mode", "mode": mode_key, "value": mode_value, "result": mode_res})

        if fan_speed is not None:
            speed_prop = self.profile.get_prop("fan_speed")
            if not speed_prop:
                raise DreameAPIError("Profile 缺少 fan_speed 属性配置。")
            clamped = max(self.profile.fan_speed_min, min(self.profile.fan_speed_max, int(fan_speed)))
            speed_res = await self.client.set_property(
                device.did, speed_prop.siid, speed_prop.piid, clamped, host=device.bind_domain
            )
            steps.append({"step": "set_fan_speed", "fan_speed": clamped, "result": speed_res})

        ok = all(s["result"].get("ok", False) for s in steps)
        return {
            "ok": ok,
            "device": device.to_summary(),
            "mode": self.profile.mode_label(mode_value),
            "mode_key": mode_key,
            "mode_value": mode_value,
            "fan_speed": fan_speed,
            "steps": steps,
        }

    async def set_fan_speed(
        self,
        speed: int,
        switch_to_custom: bool = True,
        did: str | None = None,
    ) -> dict[str, Any]:
        device = await self.client.resolve_purifier(did)
        speed_prop = self.profile.get_prop("fan_speed")
        if not speed_prop:
            raise DreameAPIError("Profile 缺少 fan_speed 属性配置。")

        clamped = max(self.profile.fan_speed_min, min(self.profile.fan_speed_max, int(speed)))
        steps: list[dict[str, Any]] = []

        if switch_to_custom and "custom" in self.profile.modes:
            mode_prop = self.profile.get_prop("mode")
            if mode_prop:
                custom_val = int(self.profile.modes["custom"]["value"])
                mres = await self.client.set_property(
                    device.did, mode_prop.siid, mode_prop.piid, custom_val, host=device.bind_domain
                )
                steps.append({"step": "set_custom_mode", "result": mres})

        sres = await self.client.set_property(
            device.did, speed_prop.siid, speed_prop.piid, clamped, host=device.bind_domain
        )
        steps.append({"step": "set_fan_speed", "fan_speed": clamped, "result": sres})
        return {
            "ok": all(s["result"].get("ok", False) for s in steps),
            "device": device.to_summary(),
            "fan_speed": clamped,
            "steps": steps,
        }

    async def set_power(
        self,
        state: str,
        soft_off: bool = False,
        did: str | None = None,
    ) -> dict[str, Any]:
        device = await self.client.resolve_purifier(did)
        action_name = state.strip().lower()
        if action_name not in ("on", "off", "toggle"):
            raise ValueError("state 必须是 'on'、'off' 或 'toggle'")

        if action_name == "off" and soft_off:
            return await self.set_mode(
                self.profile.soft_off_mode,
                fan_speed=self.profile.soft_off_speed,
                ensure_on=False,
                did=device.did,
            )

        toggle_action = self.profile.get_action("toggle_power")
        power_prop = self.profile.get_prop("power")

        if action_name == "toggle":
            if not toggle_action:
                raise DreameAPIError("Profile 未配置 toggle_power action。")
            res = await self.client.call_action(
                device.did, toggle_action.siid, toggle_action.aiid, host=device.bind_domain
            )
            return {"ok": res.get("ok", False), "device": device.to_summary(), "action": "toggle", "result": res}

        desired_val = self.profile.power_on_value if action_name == "on" else self.profile.power_off_value

        if self.profile.power_use_toggle_action and toggle_action and power_prop:
            current = await self.client.get_properties(
                device.did, [(power_prop.siid, power_prop.piid)], host=device.bind_domain
            )
            cur_val = current.get((power_prop.siid, power_prop.piid))
            if cur_val == desired_val:
                return {
                    "ok": True,
                    "device": device.to_summary(),
                    "state": action_name,
                    "already_in_state": True,
                }
            res = await self.client.call_action(
                device.did, toggle_action.siid, toggle_action.aiid, host=device.bind_domain
            )
            return {"ok": res.get("ok", False), "device": device.to_summary(), "state": action_name, "result": res}

        if not power_prop:
            raise DreameAPIError("Profile 缺少 power 属性配置。")
        res = await self.client.set_property(
            device.did, power_prop.siid, power_prop.piid, desired_val, host=device.bind_domain
        )
        return {"ok": res.get("ok", False), "device": device.to_summary(), "state": action_name, "result": res}

    async def set_setting(
        self,
        setting: str,
        value: Any,
        did: str | None = None,
    ) -> dict[str, Any]:
        device = await self.client.resolve_purifier(did)
        key = setting.strip().lower()
        prop = self.profile.get_prop(key)
        if not prop:
            raise ValueError(
                f"未知设置项 '{setting}'。支持项: {sorted(self.profile.properties.keys())}"
            )

        coerced = value
        if key == "light_control" and isinstance(value, str):
            low = value.strip().lower()
            if low in self.profile.light_options:
                coerced = self.profile.light_options[low]
            elif low.lstrip("-").isdigit():
                coerced = int(low)
        elif key in ("child_lock", "keypress_tone", "aux_mode", "voice_interaction") and isinstance(value, bool):
            coerced = 1 if value else 0

        res = await self.client.set_property(
            device.did, prop.siid, prop.piid, coerced, host=device.bind_domain
        )
        return {
            "ok": res.get("ok", False),
            "device": device.to_summary(),
            "setting": key,
            "siid": prop.siid,
            "piid": prop.piid,
            "value": coerced,
            "result": res,
        }
