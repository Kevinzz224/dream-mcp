<img src="assets/icon.svg" width="64" height="64" alt="">

# 追觅全屋设备管理 MCP (`dreame-mcp`)

通过同一个 **Dreamehome** 账号，统一管理 **追觅 S10 扫地机器人** 与 **追觅 FP10 宠物除毛空气净化器** 的 MCP Server + CLI + 定时调度工具，专门为 **Grok Bot**（以及 Claude / Cursor / OpenClaw 等 Agent）远程或本地控设备设计。

## 支持能力

### 1. 全屋总览与底层调试
- `list_devices`：列出 Dreamehome 账号下所有设备（自动识别 `vacuum` / `purifier`）。
- `get_home_overview`：一键汇总 S10 扫地机 + FP10 除毛净化器状态。
- `probe_device_properties` / `raw_get_properties` / `raw_set_property` / `raw_call_action`：支持对 S10 或 FP10 读写任意 MiOT `(siid, piid/aiid)`。

### 2. 追觅 S10 扫地机器人 (`vacuum_*`)
- `vacuum_get_status`：状态、电量、模式/吸力/水量、基站洗烘集尘状态、App 快捷指令、主刷/边刷/滤网/拖布耗材寿命。
- `vacuum_control`：开始清扫(`start`)、暂停(`pause`)、停止(`stop`)、回充(`dock`)、定位发声(`locate`)、洗拖布(`wash_mop`)、暂停洗拖布(`pause_wash`)、烘干(`dry_mop`)、停止烘干(`stop_dry`)、自动集尘(`auto_empty`)。
- `vacuum_set_mode`：设置清扫模式（单扫/单拖/扫拖/先扫后拖）、吸力（安静/标准/强劲/超强）、水量（低/中/高）。
- `vacuum_clean_rooms`：按房间 ID 选区清扫（支持次数/吸力/水量）。
- `vacuum_list_shortcuts` / `vacuum_run_shortcut`：读取并按中文名直接触发你在追觅 App 里建好的快捷指令（如“清扫客厅”“清理猫砂盆附近”）。
- `vacuum_set_setting`：音量、勿扰时段、童锁、地毯增压、精细拖地、烘干时长、自动集尘等。

### 3. 追觅 FP10 除毛空气净化器 (`purifier_*`)
- `purifier_get_status` / `purifier_list_modes` / `purifier_set_mode` / `purifier_set_fan_speed` / `purifier_set_power` / `purifier_set_setting` / `purifier_update_mode_mapping`。
- **固件原生高级定时（`siid=6, piid=2`，电脑关机照常生效，写入前自动备份）**：
  `purifier_get_hw_schedules` / `purifier_upsert_hw_schedule` / `purifier_toggle_hw_schedule` / `purifier_delete_hw_schedule` / `purifier_restore_hw_schedule`。

### 4. 统一本地定时 (`schedules.json`)
- `list_schedules` / `upsert_schedule` / `delete_schedule` / `run_schedule_now`：同时支持 `target="purifier"` 与 `target="vacuum"`。

---

## 快速安装与验证

### 1. 安装依赖
使用 `uv` 或 Python 虚拟环境均可：

```bash
# 方式 A：使用项目虚拟环境
.venv/bin/pip install -e ".[dev]"

# 方式 B：使用 uv
uv sync --extra dev
```

### 2. 配置账号（`.env`）

```bash
cp .env.example .env
```

编辑 `.env`：
```env
DREAME_USERNAME=你的追觅手机号或邮箱
DREAME_PASSWORD=你的追觅密码
DREAME_COUNTRY=cn

# 如果通过公网给 Grok Bot 远程调用，请务必设置一个随机长 Token
MCP_AUTH_TOKEN=换成一个高强度随机字符串
```

> 注意：如果之前是用微信/Apple 快捷登录追觅 App，请先在 App「我的 -> 账号与安全」里设置独立登录密码。

### 3. 用 CLI 先验证两台设备在线

```bash
.venv/bin/dreame devices
.venv/bin/dreame overview
.venv/bin/dreame vacuum-shortcuts
.venv/bin/dreame hw-schedules
```

---

## 接入 Grok Bot

### 场景 A：Grok 官方 API / Grok Connectors 远程 MCP（Streamable HTTP + Bearer 鉴权）

1. 启动 Streamable HTTP MCP 服务（已内置 `Authorization: Bearer <MCP_AUTH_TOKEN>` 校验，并兼容反向代理 Host 头）：
   ```bash
   MCP_AUTH_TOKEN="你的随机Token" .venv/bin/dreame mcp \
     --transport streamable-http --host 127.0.0.1 --port 8000
   ```
2. 用 **Cloudflare Tunnel**（或 Nginx + HTTPS）把 `http://127.0.0.1:8000` 映射到公网 HTTPS 域名，例如 `https://dreame-mcp.yourdomain.com/mcp`。
3. 在 **xAI Grok API**（或 Grok Connectors）中配置远程 MCP：
   ```json
   {
     "server_url": "https://dreame-mcp.yourdomain.com/mcp",
     "server_label": "dreame_home",
     "server_description": "Manage Dreame S10 robot vacuum and FP10 pet air purifier",
     "authorization": "Bearer 你的随机Token"
   }
   ```

### 场景 B：自托管 Grok Bot / 本地 MCP 客户端（`stdio` 或内网 HTTP）

如果你的 Grok Bot 跑在同一台机器/局域网内（如自建 Telegram/Discord Bot 或 OpenClaw），直接用 `stdio` 启动即可，不需要暴露公网：

```json
{
  "mcpServers": {
    "dreame": {
      "command": "/home/kevinzz224/.t3/projects/project/.venv/bin/dreame-mcp"
    }
  }
}
```
