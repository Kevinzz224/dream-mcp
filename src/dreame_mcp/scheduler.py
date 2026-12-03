"""Unified local persistent schedule engine for Dreame FP10 purifier and S10 vacuum."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .purifier import FP10Controller
from .vacuum import VacuumController

_LOGGER = logging.getLogger(__name__)

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

WEEKDAY_NAMES = {
    0: "周一",
    1: "周二",
    2: "周三",
    3: "周四",
    4: "周五",
    5: "周六",
    6: "周日",
}


def validate_time_str(time_str: str) -> str:
    value = time_str.strip()
    if not _TIME_RE.match(value):
        raise ValueError(f"时间格式无效 '{time_str}'，请使用 24 小时制 HH:MM（例如 08:00、22:30）。")
    return value


def normalize_weekdays(weekdays: list[int] | None) -> list[int]:
    """Normalize weekday list (0=Mon .. 6=Sun). Empty list means every day."""
    if not weekdays:
        return []
    cleaned = sorted({int(d) for d in weekdays})
    for d in cleaned:
        if d < 0 or d > 6:
            raise ValueError(f"星期编号无效 {d}，允许范围 0-6（0=周一，6=周日）。")
    return cleaned


@dataclass
class ScheduleRule:
    """A recurring local schedule rule targeting either FP10 purifier or S10 vacuum."""

    id: str
    name: str
    time: str  # HH:MM (local time, 24h)
    target: str = "purifier"  # "purifier" | "vacuum"
    enabled: bool = True
    weekdays: list[int] = field(default_factory=list)
    did: str | None = None

    # Purifier (FP10) fields
    power: str | None = None  # "on" | "off" | "toggle"
    soft_off: bool = False
    mode: str | int | None = None
    fan_speed: int | None = None
    light_control: str | int | None = None
    child_lock: bool | None = None

    # Vacuum (S10) fields
    vacuum_action: str | None = None  # start / dock / wash_mop / dry_mop / auto_empty / clean_rooms / run_shortcut
    cleaning_mode: str | int | None = None
    suction_level: str | int | None = None
    water_volume: str | int | None = None
    room_ids: list[int] = field(default_factory=list)
    cleaning_times: int = 1
    shortcut: str | int | None = None

    # Generic raw MiOT fallback
    raw_properties: list[dict[str, Any]] = field(default_factory=list)
    raw_action: dict[str, Any] | None = None

    # Runtime bookkeeping
    last_run_slot: str | None = None
    last_run_ok: bool | None = None
    last_run_message: str | None = None

    def is_due(self, now: datetime) -> bool:
        if not self.enabled:
            return False
        if self.weekdays and now.weekday() not in self.weekdays:
            return False
        if now.strftime("%H:%M") != self.time:
            return False
        return self.last_run_slot != now.strftime("%Y-%m-%d %H:%M")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ScheduleRule:
        target = str(data.get("target") or "purifier").strip().lower()
        if target not in ("purifier", "vacuum"):
            raise ValueError(f"target 必须是 'purifier' 或 'vacuum'，收到: {target!r}")
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=str(data.get("name") or "未命名定时"),
            time=validate_time_str(str(data["time"])),
            target=target,
            enabled=bool(data.get("enabled", True)),
            weekdays=normalize_weekdays(data.get("weekdays")),
            did=data.get("did") or None,
            power=data.get("power") or None,
            soft_off=bool(data.get("soft_off", False)),
            mode=data.get("mode") if data.get("mode") != "" else None,
            fan_speed=int(data["fan_speed"]) if data.get("fan_speed") is not None else None,
            light_control=data.get("light_control"),
            child_lock=data.get("child_lock"),
            vacuum_action=data.get("vacuum_action") or None,
            cleaning_mode=data.get("cleaning_mode") if data.get("cleaning_mode") != "" else None,
            suction_level=data.get("suction_level") if data.get("suction_level") != "" else None,
            water_volume=data.get("water_volume") if data.get("water_volume") != "" else None,
            room_ids=[int(r) for r in (data.get("room_ids") or [])],
            cleaning_times=int(data.get("cleaning_times") or 1),
            shortcut=data.get("shortcut") if data.get("shortcut") != "" else None,
            raw_properties=list(data.get("raw_properties") or []),
            raw_action=data.get("raw_action"),
            last_run_slot=data.get("last_run_slot"),
            last_run_ok=data.get("last_run_ok"),
            last_run_message=data.get("last_run_message"),
        )


def get_schedules_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path:
        return Path(explicit_path)
    return Path(os.getenv("DREAME_SCHEDULES_FILE", "schedules.json"))


class ScheduleStore:
    """JSON-backed persistence for ScheduleRule items."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = get_schedules_path(path)

    def load(self) -> list[ScheduleRule]:
        if not self.path.exists():
            return []
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        items = raw.get("schedules", []) if isinstance(raw, dict) else raw
        return [ScheduleRule.from_dict(item) for item in items]

    def save(self, rules: list[ScheduleRule]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schedules": [r.to_dict() for r in rules]}
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def get(self, rule_id: str) -> ScheduleRule | None:
        for r in self.load():
            if r.id == rule_id:
                return r
        return None

    def upsert(self, rule: ScheduleRule) -> ScheduleRule:
        rules = self.load()
        replaced = False
        for i, existing in enumerate(rules):
            if existing.id == rule.id:
                rules[i] = rule
                replaced = True
                break
        if not replaced:
            rules.append(rule)
        self.save(rules)
        return rule

    def delete(self, rule_id: str) -> bool:
        rules = self.load()
        kept = [r for r in rules if r.id != rule_id]
        if len(kept) == len(rules):
            return False
        self.save(kept)
        return True


async def execute_schedule_rule(
    purifier: FP10Controller,
    rule: ScheduleRule,
    vacuum: VacuumController | None = None,
) -> dict[str, Any]:
    """Execute all configured actions in a ScheduleRule against FP10 or S10."""
    results: list[dict[str, Any]] = []
    did = rule.did

    if rule.target == "vacuum":
        vac = vacuum or VacuumController(purifier.client)
        if rule.cleaning_mode is not None or rule.suction_level is not None or rule.water_volume is not None:
            res = await vac.set_cleaning_options(
                cleaning_mode=rule.cleaning_mode,
                suction_level=rule.suction_level,
                water_volume=rule.water_volume,
                did=did,
            )
            results.append({"step": "vacuum_options", "result": res})

        if rule.shortcut is not None or rule.vacuum_action == "run_shortcut":
            if rule.shortcut is None:
                raise ValueError("vacuum_action='run_shortcut' 需要提供 shortcut 名称或 ID。")
            res = await vac.run_shortcut(rule.shortcut, did=did)
            results.append({"step": "vacuum_shortcut", "result": res})
        elif rule.room_ids or rule.vacuum_action == "clean_rooms":
            res = await vac.clean_rooms(
                rule.room_ids,
                cleaning_times=rule.cleaning_times,
                suction_level=rule.suction_level,
                water_volume=rule.water_volume,
                did=did,
            )
            results.append({"step": "vacuum_clean_rooms", "result": res})
        elif rule.vacuum_action:
            res = await vac.control(rule.vacuum_action, did=did)
            results.append({"step": f"vacuum_{rule.vacuum_action}", "result": res})

        if rule.raw_properties:
            device = await vac.client.resolve_vacuum(did)
            raw_res = await vac.client.set_properties(device.did, rule.raw_properties, host=device.bind_domain)
            ok = bool(raw_res) and all(item.get("code", -1) == 0 for item in raw_res)
            results.append({"step": "raw_properties", "result": {"ok": ok, "raw": raw_res}})

        if rule.raw_action:
            device = await vac.client.resolve_vacuum(did)
            act_res = await vac.client.call_action(
                device.did,
                int(rule.raw_action["siid"]),
                int(rule.raw_action["aiid"]),
                params=rule.raw_action.get("params") or [],
                host=device.bind_domain,
            )
            results.append({"step": "raw_action", "result": act_res})
    else:
        if rule.power:
            res = await purifier.set_power(rule.power, soft_off=rule.soft_off, did=did)
            results.append({"step": "power", "result": res})

        if rule.mode is not None:
            ensure_on = rule.power != "off"
            res = await purifier.set_mode(
                rule.mode,
                fan_speed=rule.fan_speed,
                ensure_on=ensure_on,
                did=did,
            )
            results.append({"step": "mode", "result": res})
        elif rule.fan_speed is not None:
            res = await purifier.set_fan_speed(rule.fan_speed, did=did)
            results.append({"step": "fan_speed", "result": res})

        if rule.light_control is not None:
            res = await purifier.set_setting("light_control", rule.light_control, did=did)
            results.append({"step": "light_control", "result": res})

        if rule.child_lock is not None:
            res = await purifier.set_setting("child_lock", rule.child_lock, did=did)
            results.append({"step": "child_lock", "result": res})

        if rule.raw_properties:
            device = await purifier.client.resolve_purifier(did)
            raw_res = await purifier.client.set_properties(device.did, rule.raw_properties, host=device.bind_domain)
            ok = bool(raw_res) and all(item.get("code", -1) == 0 for item in raw_res)
            results.append({"step": "raw_properties", "result": {"ok": ok, "raw": raw_res}})

        if rule.raw_action:
            device = await purifier.client.resolve_purifier(did)
            act_res = await purifier.client.call_action(
                device.did,
                int(rule.raw_action["siid"]),
                int(rule.raw_action["aiid"]),
                params=rule.raw_action.get("params") or [],
                host=device.bind_domain,
            )
            results.append({"step": "raw_action", "result": act_res})

    ok = bool(results) and all(r["result"].get("ok", False) for r in results)
    return {
        "ok": ok,
        "rule_id": rule.id,
        "rule_name": rule.name,
        "target": rule.target,
        "executed_at": datetime.now().isoformat(timespec="seconds"),
        "steps": results,
    }


async def run_due_schedules(
    purifier: FP10Controller,
    store: ScheduleStore,
    now: datetime | None = None,
    vacuum: VacuumController | None = None,
) -> list[dict[str, Any]]:
    current = now or datetime.now()
    slot = current.strftime("%Y-%m-%d %H:%M")
    rules = store.load()
    outcomes: list[dict[str, Any]] = []
    dirty = False

    for rule in rules:
        if not rule.is_due(current):
            continue
        _LOGGER.info("Executing due %s schedule '%s' (%s) at %s", rule.target, rule.name, rule.id, slot)
        try:
            outcome = await execute_schedule_rule(purifier, rule, vacuum=vacuum)
            rule.last_run_slot = slot
            rule.last_run_ok = outcome["ok"]
            rule.last_run_message = "ok" if outcome["ok"] else json.dumps(outcome["steps"], ensure_ascii=False)[:200]
            outcomes.append(outcome)
        except Exception as ex:
            _LOGGER.exception("Schedule '%s' (%s) failed: %s", rule.name, rule.id, ex)
            rule.last_run_slot = slot
            rule.last_run_ok = False
            rule.last_run_message = str(ex)
            outcomes.append({"ok": False, "rule_id": rule.id, "rule_name": rule.name, "error": str(ex)})
        dirty = True

    if dirty:
        store.save(rules)

    return outcomes


async def run_scheduler_loop(
    purifier: FP10Controller,
    store: ScheduleStore,
    poll_interval_seconds: float = 15.0,
    stop_event: asyncio.Event | None = None,
    vacuum: VacuumController | None = None,
) -> None:
    _LOGGER.info("Dreame unified local scheduler started (store=%s, interval=%ss)", store.path, poll_interval_seconds)
    while True:
        if stop_event and stop_event.is_set():
            break
        try:
            await run_due_schedules(purifier, store, vacuum=vacuum)
        except Exception as ex:
            _LOGGER.warning("Scheduler tick error: %s", ex)
        try:
            if stop_event:
                await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_seconds)
                break
            await asyncio.sleep(poll_interval_seconds)
        except asyncio.TimeoutError:
            continue
        except asyncio.CancelledError:
            break
