"""Unified CLI for Dreame S10 vacuum, FP10 purifier, firmware schedules, local scheduler, and MCP server."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .client import DreameCloudClient
from .hw_schedule import (
    delete_hw_schedule,
    read_hw_schedules,
    restore_hw_schedule,
    toggle_hw_schedule,
    upsert_hw_schedule,
)
from .purifier import FP10Controller, load_profile, save_profile
from .scheduler import (
    ScheduleRule,
    ScheduleStore,
    execute_schedule_rule,
    run_due_schedules,
    run_scheduler_loop,
)
from .vacuum import VacuumController

load_dotenv()


def _parse_value(raw: str) -> Any:
    low = raw.strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


# ── Whole-home commands ────────────────────────────────────────────────────


async def _cmd_devices(_args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        devices = await client.get_devices()
        _print_json([d.to_summary() for d in devices])


async def _cmd_overview(_args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        out: dict[str, Any] = {}
        try:
            out["vacuum"] = await VacuumController(client).get_status(include_consumables=False)
        except Exception as ex:
            out["vacuum"] = {"error": str(ex)}
        try:
            out["purifier"] = await FP10Controller(client, load_profile()).get_status()
        except Exception as ex:
            out["purifier"] = {"error": str(ex)}
        _print_json(out)


# ── Vacuum (S10) commands ──────────────────────────────────────────────────


async def _cmd_vacuum_status(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await VacuumController(client).get_status(did=args.did, include_consumables=not args.brief))


async def _cmd_vacuum_control(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await VacuumController(client).control(action=args.action, did=args.did))


async def _cmd_vacuum_mode(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await VacuumController(client).set_cleaning_options(
                cleaning_mode=args.cleaning_mode,
                suction_level=args.suction,
                water_volume=args.water,
                did=args.did,
            )
        )


async def _cmd_vacuum_rooms(args: argparse.Namespace) -> None:
    room_ids = [int(x.strip()) for x in args.rooms.split(",") if x.strip()]
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await VacuumController(client).clean_rooms(
                room_ids=room_ids,
                cleaning_times=args.times,
                suction_level=args.suction,
                water_volume=args.water,
                did=args.did,
            )
        )


async def _cmd_vacuum_shortcuts(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await VacuumController(client).list_shortcuts(did=args.did))


async def _cmd_vacuum_run_shortcut(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await VacuumController(client).run_shortcut(args.shortcut, did=args.did))


async def _cmd_vacuum_setting(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await VacuumController(client).set_setting(args.setting, _parse_value(args.value), did=args.did)
        )


# ── Purifier (FP10) commands ───────────────────────────────────────────────


async def _cmd_fp10_status(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await FP10Controller(client, load_profile()).get_status(did=args.did))


def _cmd_fp10_modes(_args: argparse.Namespace) -> None:
    profile = load_profile()
    _print_json(
        {
            "model": profile.model,
            "fan_speed_range": [profile.fan_speed_min, profile.fan_speed_max],
            "modes": profile.modes,
        }
    )


async def _cmd_fp10_set_mode(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await FP10Controller(client, load_profile()).set_mode(
                mode=args.mode,
                fan_speed=args.speed,
                ensure_on=not args.no_ensure_on,
                did=args.did,
            )
        )


async def _cmd_fp10_set_speed(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await FP10Controller(client, load_profile()).set_fan_speed(
                speed=args.speed,
                switch_to_custom=not args.no_custom,
                did=args.did,
            )
        )


async def _cmd_fp10_set_power(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await FP10Controller(client, load_profile()).set_power(
                state=args.state, soft_off=args.soft_off, did=args.did
            )
        )


async def _cmd_fp10_set_setting(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await FP10Controller(client, load_profile()).set_setting(
                setting=args.setting, value=_parse_value(args.value), did=args.did
            )
        )


# ── FP10 firmware native schedules ─────────────────────────────────────────


async def _cmd_hw_schedules(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await read_hw_schedules(client, load_profile(), did=args.did))


async def _cmd_hw_upsert(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await upsert_hw_schedule(
                client,
                load_profile(),
                name=args.name,
                time=args.time,
                mode=args.mode,
                enabled=not args.disabled,
                repeat_mask=args.repeat_mask,
                fan_speed=args.speed,
                action_type=args.action_type,
                did=args.did,
            )
        )


async def _cmd_hw_toggle(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(
            await toggle_hw_schedule(
                client, load_profile(), name=args.name, enabled=args.enabled, did=args.did
            )
        )


async def _cmd_hw_delete(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await delete_hw_schedule(client, load_profile(), name=args.name, did=args.did))


async def _cmd_hw_restore(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        _print_json(await restore_hw_schedule(client, load_profile(), raw_override=args.raw, did=args.did))


# ── Low-level MiOT commands (for any Dreame device) ────────────────────────


async def _cmd_get_prop(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        dev = await client.resolve_device(did=args.did, device_type=args.device_type)
        vals = await client.get_properties(dev.did, [(args.siid, args.piid)], host=dev.bind_domain)
        _print_json({"device": dev.to_summary(), "siid": args.siid, "piid": args.piid, "value": vals.get((args.siid, args.piid))})


async def _cmd_set_prop(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        dev = await client.resolve_device(did=args.did, device_type=args.device_type)
        res = await client.set_property(dev.did, args.siid, args.piid, _parse_value(args.value), host=dev.bind_domain)
        _print_json({"device": dev.to_summary(), "result": res})


async def _cmd_action(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        dev = await client.resolve_device(did=args.did, device_type=args.device_type)
        params = json.loads(args.params) if args.params else []
        res = await client.call_action(dev.did, args.siid, args.aiid, params=params, host=dev.bind_domain)
        _print_json({"device": dev.to_summary(), "result": res})


async def _cmd_probe(args: argparse.Namespace) -> None:
    async with DreameCloudClient.from_env() as client:
        dev = await client.resolve_device(did=args.did, device_type=args.device_type)
        print(f"正在扫描设备: {dev.name} ({dev.model}, did={dev.did}) ...", file=sys.stderr)
        props = await client.probe_properties(
            dev.did, host=dev.bind_domain, max_siid=args.max_siid, max_piid=args.max_piid
        )
        payload = {"device": dev.to_summary(), "count": len(props), "properties": props}
        if args.save:
            out = Path(args.save)
            out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"扫描结果已保存到: {out}", file=sys.stderr)
        _print_json(payload)


async def _cmd_calibrate_modes(args: argparse.Namespace) -> None:
    profile = load_profile()
    mode_prop = profile.get_prop("mode")
    speed_prop = profile.get_prop("fan_speed")
    assert mode_prop is not None

    async with DreameCloudClient.from_env() as client:
        dev = await client.resolve_purifier(args.did)
        profile.model = dev.model
        print(f"已连接设备: {dev.name} ({dev.model}, did={dev.did})")
        print("请在 App 中切换模式后输入模式 key（如 ai/strong/sleep/custom/pet），输入 done 保存退出。\n")

        watch_coords = [(mode_prop.siid, mode_prop.piid)]
        if speed_prop:
            watch_coords.append((speed_prop.siid, speed_prop.piid))

        while True:
            key = input("模式 key (或输入 done 保存退出): ").strip()
            if not key or key.lower() == "done":
                break
            vals = await client.get_properties(dev.did, watch_coords, host=dev.bind_domain)
            mode_val = vals.get((mode_prop.siid, mode_prop.piid))
            speed_val = vals.get((speed_prop.siid, speed_prop.piid)) if speed_prop else None
            if mode_val is None:
                print("  ⚠️ 未读取到 mode 属性 (siid=2, piid=3)。")
                continue
            label = input(f"  读到 mode={mode_val}, fan_speed={speed_val}。中文名称（默认 {key}）: ").strip() or key
            existing = dict(profile.modes.get(key, {}))
            aliases = list(dict.fromkeys([*(existing.get("aliases") or []), key, label]))
            profile.modes[key] = {"value": int(mode_val), "label": label, "aliases": aliases}
            print(f"  ✅ 已记录: {key} -> {mode_val} ({label})\n")

        saved = save_profile(profile)
        print(f"校准配置已保存到: {saved}")


# ── Local scheduler commands ───────────────────────────────────────────────


def _cmd_schedules(_args: argparse.Namespace) -> None:
    store = ScheduleStore()
    rules = store.load()
    _print_json({"store": str(store.path), "count": len(rules), "schedules": [r.to_dict() for r in rules]})


def _cmd_del_schedule(args: argparse.Namespace) -> None:
    store = ScheduleStore()
    _print_json({"ok": store.delete(args.rule_id), "rule_id": args.rule_id})


async def _cmd_run_schedule(args: argparse.Namespace) -> None:
    store = ScheduleStore()
    rule = store.get(args.rule_id)
    if not rule:
        _print_json({"ok": False, "error": f"未找到定时规则 ID={args.rule_id}"})
        sys.exit(1)
    async with DreameCloudClient.from_env() as client:
        purifier = FP10Controller(client, load_profile())
        vacuum = VacuumController(client)
        _print_json(await execute_schedule_rule(purifier, rule, vacuum=vacuum))


async def _cmd_scheduler(args: argparse.Namespace) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    store = ScheduleStore()
    async with DreameCloudClient.from_env() as client:
        purifier = FP10Controller(client, load_profile())
        vacuum = VacuumController(client)
        if args.once:
            outcomes = await run_due_schedules(purifier, store, vacuum=vacuum)
            _print_json({"executed": len(outcomes), "outcomes": outcomes})
            return
        await run_scheduler_loop(purifier, store, poll_interval_seconds=args.interval, vacuum=vacuum)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dreame",
        description="追觅全屋设备管理 CLI & MCP（支持 S10 扫地机 + FP10 除毛空气净化器）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Whole-home
    sub.add_parser("devices", help="列出账号下所有追觅设备")
    sub.add_parser("overview", help="一键查看 S10 扫地机 + FP10 净化器状态总览")

    # S10 Vacuum
    p_vs = sub.add_parser("vacuum-status", help="查看 S10 扫地机状态")
    p_vs.add_argument("--brief", action="store_true", help="跳过耗材信息以加快查询")
    p_vs.add_argument("--did", default=None)

    p_vc = sub.add_parser("vacuum-control", help="控制 S10（start/pause/stop/dock/locate/wash_mop/dry_mop/auto_empty）")
    p_vc.add_argument("action")
    p_vc.add_argument("--did", default=None)

    p_vm = sub.add_parser("vacuum-mode", help="设置 S10 清扫模式、吸力和水量")
    p_vm.add_argument("--cleaning-mode", default=None, help="单扫/单拖/扫拖/先扫后拖")
    p_vm.add_argument("--suction", default=None, help="安静/标准/强劲/超强")
    p_vm.add_argument("--water", default=None, help="低/中/高")
    p_vm.add_argument("--did", default=None)

    p_vr = sub.add_parser("vacuum-rooms", help="让 S10 清扫指定房间 ID（逗号分隔）")
    p_vr.add_argument("rooms", help="例如 1,3")
    p_vr.add_argument("--times", type=int, default=1)
    p_vr.add_argument("--suction", default=None)
    p_vr.add_argument("--water", default=None)
    p_vr.add_argument("--did", default=None)

    p_vsh = sub.add_parser("vacuum-shortcuts", help="列出 S10 App 快捷指令")
    p_vsh.add_argument("--did", default=None)

    p_vrs = sub.add_parser("vacuum-run-shortcut", help="按名称或 ID 执行 S10 App 快捷指令")
    p_vrs.add_argument("shortcut")
    p_vrs.add_argument("--did", default=None)

    p_vset = sub.add_parser("vacuum-setting", help="修改 S10 设置（volume/dnd/child_lock 等）")
    p_vset.add_argument("setting")
    p_vset.add_argument("value")
    p_vset.add_argument("--did", default=None)

    # FP10 Purifier
    p_fs = sub.add_parser("fp10-status", help="查看 FP10 除毛净化器状态")
    p_fs.add_argument("--did", default=None)

    sub.add_parser("fp10-modes", help="查看 FP10 支持的模式映射")

    p_fm = sub.add_parser("fp10-mode", help="切换 FP10 运行模式")
    p_fm.add_argument("mode")
    p_fm.add_argument("--speed", type=int, default=None)
    p_fm.add_argument("--no-ensure-on", action="store_true")
    p_fm.add_argument("--did", default=None)

    p_fsp = sub.add_parser("fp10-speed", help="设置 FP10 风速档位")
    p_fsp.add_argument("speed", type=int)
    p_fsp.add_argument("--no-custom", action="store_true")
    p_fsp.add_argument("--did", default=None)

    p_fpw = sub.add_parser("fp10-power", help="开关 FP10（on/off/toggle）")
    p_fpw.add_argument("state", choices=["on", "off", "toggle"])
    p_fpw.add_argument("--soft-off", action="store_true")
    p_fpw.add_argument("--did", default=None)

    p_fset = sub.add_parser("fp10-setting", help="修改 FP10 设置项")
    p_fset.add_argument("setting")
    p_fset.add_argument("value")
    p_fset.add_argument("--did", default=None)

    p_cal = sub.add_parser("fp10-calibrate", help="交互式校准 FP10 模式整数值")
    p_cal.add_argument("--did", default=None)

    # FP10 firmware native schedules
    p_hw = sub.add_parser("hw-schedules", help="读取 FP10 固件原生高级定时 (siid=6, piid=2)")
    p_hw.add_argument("--did", default=None)

    p_hw_up = sub.add_parser("hw-upsert", help="新增/更新 FP10 固件原生高级定时（自动备份）")
    p_hw_up.add_argument("--name", required=True)
    p_hw_up.add_argument("--time", required=True)
    p_hw_up.add_argument("--mode", required=True)
    p_hw_up.add_argument("--speed", type=int, default=0)
    p_hw_up.add_argument("--repeat-mask", default="01111111")
    p_hw_up.add_argument("--action-type", type=int, default=2)
    p_hw_up.add_argument("--disabled", action="store_true")
    p_hw_up.add_argument("--did", default=None)

    p_hw_tog = sub.add_parser("hw-toggle", help="启用或暂停 FP10 固件原生定时")
    p_hw_tog.add_argument("--name", required=True)
    tg = p_hw_tog.add_mutually_exclusive_group(required=True)
    tg.add_argument("--enabled", action="store_true", dest="enabled")
    tg.add_argument("--disabled", action="store_false", dest="enabled")
    p_hw_tog.add_argument("--did", default=None)

    p_hw_del = sub.add_parser("hw-delete", help="删除 FP10 固件原生定时")
    p_hw_del.add_argument("--name", required=True)
    p_hw_del.add_argument("--did", default=None)

    p_hw_res = sub.add_parser("hw-restore", help="从备份恢复 FP10 固件原生定时")
    p_hw_res.add_argument("--raw", default=None)
    p_hw_res.add_argument("--did", default=None)

    # Raw MiOT
    p_gp = sub.add_parser("get-prop", help="底层读取 MiOT 属性")
    p_gp.add_argument("siid", type=int)
    p_gp.add_argument("piid", type=int)
    p_gp.add_argument("--device-type", choices=["vacuum", "purifier"], default=None)
    p_gp.add_argument("--did", default=None)

    p_sp = sub.add_parser("set-prop", help="底层写入 MiOT 属性")
    p_sp.add_argument("siid", type=int)
    p_sp.add_argument("piid", type=int)
    p_sp.add_argument("value")
    p_sp.add_argument("--device-type", choices=["vacuum", "purifier"], default=None)
    p_sp.add_argument("--did", default=None)

    p_ac = sub.add_parser("action", help="底层调用 MiOT Action")
    p_ac.add_argument("siid", type=int)
    p_ac.add_argument("aiid", type=int)
    p_ac.add_argument("--params", default=None)
    p_ac.add_argument("--device-type", choices=["vacuum", "purifier"], default=None)
    p_ac.add_argument("--did", default=None)

    p_pr = sub.add_parser("probe", help="扫描设备全部可读 MiOT 属性")
    p_pr.add_argument("--device-type", choices=["vacuum", "purifier"], default=None)
    p_pr.add_argument("--max-siid", type=int, default=12)
    p_pr.add_argument("--max-piid", type=int, default=15)
    p_pr.add_argument("--save", default=None)
    p_pr.add_argument("--did", default=None)

    # Local scheduler
    sub.add_parser("schedules", help="列出所有本地定时规则")
    p_del = sub.add_parser("del-schedule", help="删除本地定时规则")
    p_del.add_argument("rule_id")
    p_run = sub.add_parser("run-schedule", help="立即执行一次指定本地定时规则")
    p_run.add_argument("rule_id")
    p_sched = sub.add_parser("scheduler", help="启动本地后台定时调度守护进程")
    p_sched.add_argument("--once", action="store_true")
    p_sched.add_argument("--interval", type=float, default=15.0)

    # MCP server
    p_mcp = sub.add_parser("mcp", help="启动统一 MCP 服务（支持 stdio / streamable-http / sse 与 Bearer 鉴权）")
    p_mcp.add_argument("--transport", choices=["stdio", "streamable-http", "sse"], default="stdio")
    p_mcp.add_argument("--host", default="127.0.0.1")
    p_mcp.add_argument("--port", type=int, default=8000)
    p_mcp.add_argument("--auth-token", default=None, help="HTTP/SSE Bearer 鉴权 Token（也可通过 MCP_AUTH_TOKEN 环境变量配置）")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "mcp":
        from .server import run_server

        run_server(
            transport=args.transport,
            host=args.host,
            port=args.port,
            auth_token=args.auth_token,
        )
        return

    sync_handlers = {
        "fp10-modes": _cmd_fp10_modes,
        "schedules": _cmd_schedules,
        "del-schedule": _cmd_del_schedule,
    }
    if args.command in sync_handlers:
        sync_handlers[args.command](args)
        return

    async_handlers = {
        "devices": _cmd_devices,
        "overview": _cmd_overview,
        "vacuum-status": _cmd_vacuum_status,
        "vacuum-control": _cmd_vacuum_control,
        "vacuum-mode": _cmd_vacuum_mode,
        "vacuum-rooms": _cmd_vacuum_rooms,
        "vacuum-shortcuts": _cmd_vacuum_shortcuts,
        "vacuum-run-shortcut": _cmd_vacuum_run_shortcut,
        "vacuum-setting": _cmd_vacuum_setting,
        "fp10-status": _cmd_fp10_status,
        "fp10-mode": _cmd_fp10_set_mode,
        "fp10-speed": _cmd_fp10_set_speed,
        "fp10-power": _cmd_fp10_set_power,
        "fp10-setting": _cmd_fp10_set_setting,
        "fp10-calibrate": _cmd_calibrate_modes,
        "hw-schedules": _cmd_hw_schedules,
        "hw-upsert": _cmd_hw_upsert,
        "hw-toggle": _cmd_hw_toggle,
        "hw-delete": _cmd_hw_delete,
        "hw-restore": _cmd_hw_restore,
        "get-prop": _cmd_get_prop,
        "set-prop": _cmd_set_prop,
        "action": _cmd_action,
        "probe": _cmd_probe,
        "run-schedule": _cmd_run_schedule,
        "scheduler": _cmd_scheduler,
    }
    try:
        asyncio.run(async_handlers[args.command](args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
