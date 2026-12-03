"""Parser, serializer, and cloud CRUD helpers for Dreame FP10 firmware schedules (`siid=6, piid=2`)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .client import DreameAPIError, DreameCloudClient
from .purifier import DeviceProfile

_TIME_MASK_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]{8})$")
_TIME_ONLY_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_BACKUP_PATH = "hardware_schedule_backup.json"


@dataclass
class HardwareScheduleEntry:
    """Single firmware-resident schedule item from siid=6, piid=2."""

    name: str
    enabled: bool
    time: str  # HH:MM
    repeat_mask: str = "01111111"
    action_type: int = 2
    action_param1: int = 0
    mode_value: int = 0
    fan_speed: int = 0
    extra_fields: tuple[str, str, str, str] = ("-1", "0", "-1", "-1")

    def serialize(self) -> str:
        if not self.name or "|" in self.name:
            raise ValueError("硬件定时名称不能为空且不能包含 '|' 字符。")
        if not _TIME_ONLY_RE.match(self.time):
            raise ValueError(f"时间格式无效 '{self.time}'，应为 HH:MM。")
        if not re.match(r"^[01]{8}$", self.repeat_mask):
            raise ValueError(f"repeat_mask 格式无效 '{self.repeat_mask}'，应为 8 位 0/1 字符串（如 01111111）。")
        action_spec = f"{self.action_type}-{self.action_param1}-{self.mode_value}-{self.fan_speed}"
        f3, f4, f5, f6 = self.extra_fields
        return "|".join(
            [
                self.name,
                "1" if self.enabled else "0",
                f"{self.time}-{self.repeat_mask}",
                f3,
                f4,
                f5,
                f6,
                action_spec,
            ]
        )

    def to_dict(self, profile: DeviceProfile | None = None) -> dict[str, Any]:
        return {
            "name": self.name,
            "enabled": self.enabled,
            "time": self.time,
            "repeat_mask": self.repeat_mask,
            "action_type": self.action_type,
            "mode_value": self.mode_value,
            "mode_label": profile.mode_label(self.mode_value) if profile else str(self.mode_value),
            "fan_speed": self.fan_speed,
            "raw": self.serialize(),
        }


def parse_hardware_schedules(raw: str | None) -> list[HardwareScheduleEntry]:
    if not raw or not str(raw).strip():
        return []
    entries: list[HardwareScheduleEntry] = []
    for chunk in str(raw).strip().split("||"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split("|")
        if len(parts) != 8:
            raise ValueError(f"无法解析硬件定时条目（字段数不是 8）: {chunk!r}")

        name = parts[0]
        enabled = parts[1] == "1"
        m = _TIME_MASK_RE.match(parts[2])
        if not m:
            raise ValueError(f"无法解析硬件定时时间字段: {parts[2]!r}")
        time_str = f"{m.group(1)}:{m.group(2)}"
        repeat_mask = m.group(3)

        action_parts = parts[7].split("-")
        if len(action_parts) != 4:
            raise ValueError(f"无法解析硬件定时动作字段: {parts[7]!r}")
        action_type, p1, mode_val, speed_val = (int(x) for x in action_parts)

        entries.append(
            HardwareScheduleEntry(
                name=name,
                enabled=enabled,
                time=time_str,
                repeat_mask=repeat_mask,
                action_type=action_type,
                action_param1=p1,
                mode_value=mode_val,
                fan_speed=speed_val,
                extra_fields=(parts[3], parts[4], parts[5], parts[6]),
            )
        )
    return entries


def serialize_hardware_schedules(entries: list[HardwareScheduleEntry]) -> str:
    return "||".join(entry.serialize() for entry in entries)


def backup_hardware_schedule_string(raw: str, backup_path: str | Path = DEFAULT_BACKUP_PATH) -> Path:
    path = Path(backup_path)
    history: list[dict[str, str]] = []
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, list):
                history = existing
        except Exception:
            history = []
    history.append({"saved_at": datetime.now().isoformat(timespec="seconds"), "raw": raw})
    path.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def load_latest_backup(backup_path: str | Path = DEFAULT_BACKUP_PATH) -> dict[str, str]:
    path = Path(backup_path)
    if not path.exists():
        raise FileNotFoundError(f"未找到固件定时备份文件: {path}")
    history = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(history, list) or not history:
        raise ValueError(f"备份文件为空或格式无效: {path}")
    return history[-1]


async def read_hw_schedules(
    client: DreameCloudClient,
    profile: DeviceProfile,
    did: str | None = None,
) -> dict[str, Any]:
    device = await client.resolve_purifier(did)
    hw_prop = profile.get_prop("hardware_schedule")
    if not hw_prop:
        raise DreameAPIError("Profile 缺少 hardware_schedule 属性配置。")
    vals = await client.get_properties(device.did, [(hw_prop.siid, hw_prop.piid)], host=device.bind_domain)
    raw = str(vals.get((hw_prop.siid, hw_prop.piid), "") or "")
    entries = parse_hardware_schedules(raw)
    return {
        "device": device.to_summary(),
        "raw": raw,
        "count": len(entries),
        "schedules": [e.to_dict(profile) for e in entries],
    }


async def upsert_hw_schedule(
    client: DreameCloudClient,
    profile: DeviceProfile,
    *,
    name: str,
    time: str,
    mode: str | int,
    enabled: bool = True,
    repeat_mask: str = "01111111",
    fan_speed: int = 0,
    action_type: int = 2,
    did: str | None = None,
    backup_path: str | Path = DEFAULT_BACKUP_PATH,
) -> dict[str, Any]:
    device = await client.resolve_purifier(did)
    hw_prop = profile.get_prop("hardware_schedule")
    if not hw_prop:
        raise DreameAPIError("Profile 缺少 hardware_schedule 属性配置。")

    _, mode_val = profile.resolve_mode(mode)
    vals = await client.get_properties(device.did, [(hw_prop.siid, hw_prop.piid)], host=device.bind_domain)
    old_raw = str(vals.get((hw_prop.siid, hw_prop.piid), "") or "")
    saved_backup = backup_hardware_schedule_string(old_raw, backup_path=backup_path)

    entries = parse_hardware_schedules(old_raw)
    new_entry = HardwareScheduleEntry(
        name=name.strip(),
        enabled=enabled,
        time=time.strip(),
        repeat_mask=repeat_mask.strip(),
        action_type=int(action_type),
        mode_value=mode_val,
        fan_speed=int(fan_speed),
    )
    new_entry.serialize()

    replaced = False
    for idx, existing in enumerate(entries):
        if existing.name == new_entry.name:
            entries[idx] = new_entry
            replaced = True
            break
    if not replaced:
        entries.append(new_entry)

    new_raw = serialize_hardware_schedules(entries)
    res = await client.set_property(
        device.did, hw_prop.siid, hw_prop.piid, new_raw, host=device.bind_domain
    )
    return {
        "ok": res.get("ok", False),
        "device": device.to_summary(),
        "backup_file": str(saved_backup),
        "new_raw": new_raw,
        "schedules": [e.to_dict(profile) for e in entries],
        "result": res,
    }


async def toggle_hw_schedule(
    client: DreameCloudClient,
    profile: DeviceProfile,
    *,
    name: str,
    enabled: bool,
    did: str | None = None,
    backup_path: str | Path = DEFAULT_BACKUP_PATH,
) -> dict[str, Any]:
    device = await client.resolve_purifier(did)
    hw_prop = profile.get_prop("hardware_schedule")
    if not hw_prop:
        raise DreameAPIError("Profile 缺少 hardware_schedule 属性配置。")

    vals = await client.get_properties(device.did, [(hw_prop.siid, hw_prop.piid)], host=device.bind_domain)
    old_raw = str(vals.get((hw_prop.siid, hw_prop.piid), "") or "")
    entries = parse_hardware_schedules(old_raw)

    target_name = name.strip()
    matched = False
    for entry in entries:
        if entry.name == target_name:
            entry.enabled = bool(enabled)
            matched = True
            break
    if not matched:
        return {
            "ok": False,
            "message": f"未找到名为 '{name}' 的固件定时规则",
            "schedules": [e.to_dict(profile) for e in entries],
        }

    saved_backup = backup_hardware_schedule_string(old_raw, backup_path=backup_path)
    new_raw = serialize_hardware_schedules(entries)
    res = await client.set_property(
        device.did, hw_prop.siid, hw_prop.piid, new_raw, host=device.bind_domain
    )
    return {
        "ok": res.get("ok", False),
        "device": device.to_summary(),
        "backup_file": str(saved_backup),
        "new_raw": new_raw,
        "schedules": [e.to_dict(profile) for e in entries],
        "result": res,
    }


async def delete_hw_schedule(
    client: DreameCloudClient,
    profile: DeviceProfile,
    *,
    name: str,
    did: str | None = None,
    backup_path: str | Path = DEFAULT_BACKUP_PATH,
) -> dict[str, Any]:
    device = await client.resolve_purifier(did)
    hw_prop = profile.get_prop("hardware_schedule")
    if not hw_prop:
        raise DreameAPIError("Profile 缺少 hardware_schedule 属性配置。")

    vals = await client.get_properties(device.did, [(hw_prop.siid, hw_prop.piid)], host=device.bind_domain)
    old_raw = str(vals.get((hw_prop.siid, hw_prop.piid), "") or "")
    entries = parse_hardware_schedules(old_raw)

    target_name = name.strip()
    kept = [e for e in entries if e.name != target_name]
    if len(kept) == len(entries):
        return {
            "ok": False,
            "message": f"未找到名为 '{name}' 的固件定时规则",
            "schedules": [e.to_dict(profile) for e in entries],
        }

    saved_backup = backup_hardware_schedule_string(old_raw, backup_path=backup_path)
    new_raw = serialize_hardware_schedules(kept)
    res = await client.set_property(
        device.did, hw_prop.siid, hw_prop.piid, new_raw, host=device.bind_domain
    )
    return {
        "ok": res.get("ok", False),
        "device": device.to_summary(),
        "backup_file": str(saved_backup),
        "new_raw": new_raw,
        "schedules": [e.to_dict(profile) for e in kept],
        "result": res,
    }


async def restore_hw_schedule(
    client: DreameCloudClient,
    profile: DeviceProfile,
    *,
    raw_override: str | None = None,
    did: str | None = None,
    backup_path: str | Path = DEFAULT_BACKUP_PATH,
) -> dict[str, Any]:
    device = await client.resolve_purifier(did)
    hw_prop = profile.get_prop("hardware_schedule")
    if not hw_prop:
        raise DreameAPIError("Profile 缺少 hardware_schedule 属性配置。")

    if raw_override is not None:
        target_raw = raw_override
        source = "explicit_raw"
    else:
        latest = load_latest_backup(backup_path)
        target_raw = latest["raw"]
        source = f"backup@{latest.get('saved_at', '?')}"

    entries = parse_hardware_schedules(target_raw)
    res = await client.set_property(
        device.did, hw_prop.siid, hw_prop.piid, target_raw, host=device.bind_domain
    )
    return {
        "ok": res.get("ok", False),
        "source": source,
        "device": device.to_summary(),
        "restored_raw": target_raw,
        "schedules": [e.to_dict(profile) for e in entries],
        "result": res,
    }
