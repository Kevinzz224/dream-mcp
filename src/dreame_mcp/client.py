"""Async Dreamehome Cloud API client shared by Dreame vacuums (S10) and air purifiers (FP10)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx

_LOGGER = logging.getLogger(__name__)

DREAME_SALT = "RAylYC%fmSKp7%Tq"
DREAME_USER_AGENT = "Dreame_Smarthome/2.1.9 (iPhone; iOS 18.4.1; Scale/3.00)"
DREAME_AUTH_BASIC = "Basic ZHJlYW1lX2FwcHYxOkFQXmR2QHpAU1FZVnhOODg="
DREAME_TENANT_ID = "000000"
DREAME_CN_RLC = "1c80b3787b2266776bcdc481f37d8fa42ba10a30af81a6df-1"

SUPPORTED_COUNTRIES = ("cn", "us", "eu", "sg", "kr", "ru")

DeviceKind = Literal["purifier", "vacuum", "other"]


class DreameAPIError(RuntimeError):
    """Raised when Dreame Cloud API login or device communication fails."""


def classify_device_kind(model: str, name: str = "") -> DeviceKind:
    """Classify a Dreamehome cloud device as purifier, vacuum, or other."""
    m = model.lower()
    n = name.lower()
    if ".airp." in m or "fp10" in m or "ap10" in m or "pm10" in m or "fp10" in n:
        return "purifier"
    if ".vacuum." in m or "vacuum" in m or "扫地" in name or "s10" in n:
        return "vacuum"
    return "other"


@dataclass
class DeviceInfo:
    """Normalized metadata for a Dreamehome cloud device."""

    did: str
    model: str
    name: str
    mac: str
    bind_domain: str | None
    online: bool | None
    device_type: DeviceKind
    raw: dict[str, Any]

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> DeviceInfo:
        model = str(record.get("model", "unknown"))
        display_name = str(
            record.get("customName")
            or (record.get("deviceInfo") or {}).get("displayName")
            or model
            or "Unknown Dreame Device"
        )
        return cls(
            did=str(record["did"]),
            model=model,
            name=display_name,
            mac=str(record.get("mac", "")),
            bind_domain=record.get("bindDomain"),
            online=record.get("latestStatus") == 1 if "latestStatus" in record else record.get("online"),
            device_type=classify_device_kind(model, display_name),
            raw=record,
        )

    def to_summary(self) -> dict[str, Any]:
        return {
            "did": self.did,
            "model": self.model,
            "name": self.name,
            "device_type": self.device_type,
            "mac": self.mac,
            "bind_domain": self.bind_domain,
            "online": self.online,
        }


class DreameCloudClient:
    """Async client for Dreamehome Cloud API (`*.iot.dreame.tech:13267`)."""

    def __init__(
        self,
        username: str,
        password: str,
        country: str = "cn",
        timeout: float = 12.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._username = username.strip()
        self._password = password
        self._country = country.strip().lower() or "cn"
        self._timeout = timeout
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=timeout)

        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._uid: str | None = None
        self._tenant_id: str = DREAME_TENANT_ID
        self._token_expire: float = 0.0
        self._cmd_id: int = 1
        self._lock = asyncio.Lock()
        self._device_cache: list[DeviceInfo] | None = None

    @classmethod
    def from_env(cls) -> DreameCloudClient:
        username = os.getenv("DREAME_USERNAME", "").strip()
        password = os.getenv("DREAME_PASSWORD", "")
        country = os.getenv("DREAME_COUNTRY", "cn").strip().lower()
        if not username or not password:
            raise DreameAPIError(
                "未配置 Dreamehome 账号密码。请设置环境变量 DREAME_USERNAME 和 DREAME_PASSWORD（或在 .env 文件中配置）。"
            )
        return cls(username=username, password=password, country=country)

    @property
    def api_url(self) -> str:
        return f"https://{self._country}.iot.dreame.tech:13267"

    @property
    def logged_in(self) -> bool:
        return self._access_token is not None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> DreameCloudClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _next_id(self) -> int:
        self._cmd_id = (self._cmd_id % 65000) + 1
        return self._cmd_id

    def _base_auth_headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": DREAME_USER_AGENT,
            "Authorization": DREAME_AUTH_BASIC,
            "Tenant-Id": self._tenant_id,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "*/*",
        }
        if self._country == "cn":
            headers["Dreame-Rlc"] = DREAME_CN_RLC
        return headers

    def _api_headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": DREAME_USER_AGENT,
            "Authorization": DREAME_AUTH_BASIC,
            "Tenant-Id": self._tenant_id,
            "Dreame-Auth": self._access_token or "",
            "Content-Type": "application/json",
            "Accept": "*/*",
        }
        if self._country == "cn":
            headers["Dreame-Rlc"] = DREAME_CN_RLC
        return headers

    async def login(self) -> bool:
        """Authenticate with Dreamehome cloud via username/password."""
        url = f"{self.api_url}/dreame-auth/oauth/token"
        pw_hash = hashlib.md5((self._password + DREAME_SALT).encode("utf-8")).hexdigest()
        encoded_user = quote(self._username, safe="")
        data = (
            f"platform=IOS&scope=all&grant_type=password"
            f"&username={encoded_user}&password={pw_hash}&type=account"
        )
        headers = self._base_auth_headers()
        headers["Tenant-Id"] = DREAME_TENANT_ID

        try:
            resp = await self._client.post(url, headers=headers, content=data, timeout=self._timeout)
        except httpx.HTTPError as ex:
            raise DreameAPIError(f"连接追觅云端失败 ({self.api_url}): {ex}") from ex

        if resp.status_code != 200:
            raise DreameAPIError(
                f"追觅云端登录失败 (HTTP {resp.status_code}): {resp.text[:300]}"
            )

        result = resp.json()
        if "access_token" not in result:
            raise DreameAPIError(f"追觅云端登录返回异常: {result}")

        self._access_token = result["access_token"]
        self._refresh_token = result.get("refresh_token")
        self._uid = result.get("uid")
        self._tenant_id = str(result.get("tenant_id", DREAME_TENANT_ID))
        self._token_expire = time.time() + int(result.get("expires_in", 3600)) - 180
        _LOGGER.info("Logged in to Dreame Cloud (%s), uid=%s", self._country, self._uid)
        return True

    async def ensure_logged_in(self) -> None:
        """Login or refresh access token if expired."""
        async with self._lock:
            if not self._access_token:
                await self.login()
                return
            if self._refresh_token and time.time() >= self._token_expire:
                refreshed = await self._refresh_login()
                if not refreshed:
                    await self.login()

    async def _refresh_login(self) -> bool:
        if not self._refresh_token:
            return False
        url = f"{self.api_url}/dreame-auth/oauth/token"
        data = (
            f"platform=IOS&scope=all&grant_type=refresh_token"
            f"&refresh_token={quote(self._refresh_token, safe='')}"
        )
        try:
            resp = await self._client.post(
                url, headers=self._base_auth_headers(), content=data, timeout=self._timeout
            )
            if resp.status_code == 200:
                result = resp.json()
                if "access_token" in result:
                    self._access_token = result["access_token"]
                    self._refresh_token = result.get("refresh_token", self._refresh_token)
                    self._token_expire = time.time() + int(result.get("expires_in", 3600)) - 180
                    return True
        except httpx.HTTPError as ex:
            _LOGGER.warning("Dreame token refresh failed: %s", ex)
        return False

    async def get_devices(self, use_cache: bool = False) -> list[DeviceInfo]:
        """Fetch all bound devices under this Dreamehome account."""
        if use_cache and self._device_cache is not None:
            return self._device_cache

        await self.ensure_logged_in()
        url = f"{self.api_url}/dreame-user-iot/iotuserbind/device/listV2"
        resp = await self._client.post(url, headers=self._api_headers(), json={}, timeout=self._timeout)
        if resp.status_code == 401:
            await self.login()
            resp = await self._client.post(url, headers=self._api_headers(), json={}, timeout=self._timeout)
        if resp.status_code != 200:
            raise DreameAPIError(f"获取设备列表失败 (HTTP {resp.status_code}): {resp.text[:300]}")

        body = resp.json()
        if body.get("code") != 0 or "data" not in body:
            raise DreameAPIError(f"获取设备列表返回错误: {body}")

        records = body["data"].get("page", {}).get("records", [])
        devices = [DeviceInfo.from_record(r) for r in records]
        self._device_cache = devices
        return devices

    async def _get_devices_nonempty(self) -> list[DeviceInfo]:
        devices = await self.get_devices(use_cache=True)
        if not devices:
            devices = await self.get_devices(use_cache=False)
        if not devices:
            raise DreameAPIError("该 Dreamehome 账号下未找到任何已绑定设备。")
        return devices

    async def resolve_device(
        self,
        did: str | None = None,
        device_type: DeviceKind | None = None,
    ) -> DeviceInfo:
        """Resolve any Dreame device by DID or device_type ('purifier' | 'vacuum')."""
        target_did = (did or "").strip()
        if not target_did:
            if device_type == "purifier":
                return await self.resolve_purifier()
            if device_type == "vacuum":
                return await self.resolve_vacuum()

        devices = await self._get_devices_nonempty()
        if target_did:
            for dev in devices:
                if dev.did == target_did:
                    return dev
            # Refresh cache once in case a device was newly bound
            devices = await self.get_devices(use_cache=False)
            for dev in devices:
                if dev.did == target_did:
                    return dev
            raise DreameAPIError(
                f"未找到 DID={target_did} 的设备。账号下可用设备: {[d.to_summary() for d in devices]}"
            )

        if len(devices) == 1:
            return devices[0]
        raise DreameAPIError(
            f"账号下有多台设备，请指定 did 或 device_type ('vacuum' / 'purifier')。可用设备: {[d.to_summary() for d in devices]}"
        )

    async def resolve_purifier(self, did: str | None = None) -> DeviceInfo:
        """Find target air purifier (FP10) by explicit DID, env DREAME_FP10_DID/DREAME_DID, or auto-detection."""
        target_did = (did or os.getenv("DREAME_FP10_DID", "") or os.getenv("DREAME_DID", "")).strip()
        devices = await self._get_devices_nonempty()

        if target_did:
            for dev in devices:
                if dev.did == target_did:
                    return dev
            raise DreameAPIError(
                f"未找到 DID={target_did} 的净化器设备。账号下可用设备: {[d.to_summary() for d in devices]}"
            )

        for dev in devices:
            if "fp10" in dev.model.lower() or "fp10" in dev.name.lower():
                return dev
        purifiers = [d for d in devices if d.device_type == "purifier" or ".airp." in d.model.lower()]
        if purifiers:
            return purifiers[0]

        raise DreameAPIError(
            f"未找到追觅空气净化器 (.airp.) 设备。账号下现有设备: {[d.to_summary() for d in devices]}"
        )

    async def resolve_vacuum(self, did: str | None = None) -> DeviceInfo:
        """Find target robot vacuum (S10) by explicit DID, env DREAME_VACUUM_DID, or auto-detection."""
        target_did = (did or os.getenv("DREAME_VACUUM_DID", "")).strip()
        devices = await self._get_devices_nonempty()

        if target_did:
            for dev in devices:
                if dev.did == target_did:
                    return dev
            raise DreameAPIError(
                f"未找到 DID={target_did} 的扫地机设备。账号下可用设备: {[d.to_summary() for d in devices]}"
            )

        for dev in devices:
            if ".vacuum." in dev.model.lower() and "s10" in dev.name.lower():
                return dev
        vacuums = [d for d in devices if d.device_type == "vacuum" or ".vacuum." in d.model.lower()]
        if vacuums:
            return vacuums[0]

        raise DreameAPIError(
            f"未找到追觅扫地机器人 (.vacuum.) 设备。账号下现有设备: {[d.to_summary() for d in devices]}"
        )

    async def send_command(
        self,
        did: str,
        method: str,
        params: Any,
        host: str | None = None,
    ) -> Any:
        """Send a MiOT command (`get_properties`, `set_properties`, `action`) via Dreame Cloud."""
        await self.ensure_logged_in()
        host_prefix = f"-{host.split('.')[0]}" if host else ""
        url = f"{self.api_url}/dreame-iot-com{host_prefix}/device/sendCommand"
        cmd_id = self._next_id()
        payload = {
            "did": str(did),
            "id": cmd_id,
            "data": {
                "did": str(did),
                "id": cmd_id,
                "method": method,
                "params": params,
            },
        }
        resp = await self._client.post(
            url, headers=self._api_headers(), json=payload, timeout=self._timeout
        )
        if resp.status_code == 401:
            await self.login()
            resp = await self._client.post(
                url, headers=self._api_headers(), json=payload, timeout=self._timeout
            )

        if resp.status_code != 200:
            raise DreameAPIError(f"指令 {method} 执行失败 (HTTP {resp.status_code}): {resp.text[:300]}")

        body = resp.json()
        if body.get("code") != 0:
            raise DreameAPIError(f"云端拒绝指令 {method}: {body}")

        data = body.get("data")
        if isinstance(data, dict) and "result" in data:
            return data["result"]
        if body.get("success"):
            return {"code": 0}
        return data

    async def get_properties(
        self,
        did: str,
        props: list[tuple[int, int]],
        host: str | None = None,
        batch_size: int = 10,
    ) -> dict[tuple[int, int], Any]:
        """Read multiple (siid, piid) properties in safe batches."""
        values: dict[tuple[int, int], Any] = {}
        for idx in range(0, len(props), batch_size):
            batch = props[idx : idx + batch_size]
            params = [{"did": str(did), "siid": s, "piid": p} for s, p in batch]
            result = await self.send_command(did, "get_properties", params, host=host)
            if isinstance(result, list):
                for item in result:
                    if item.get("code", -1) == 0 and "value" in item:
                        values[(int(item["siid"]), int(item["piid"]))] = item["value"]
        return values

    async def set_properties(
        self,
        did: str,
        props: list[dict[str, Any]],
        host: str | None = None,
    ) -> list[dict[str, Any]]:
        """Write one or more properties: [{'siid': 2, 'piid': 3, 'value': 2}]."""
        params = [
            {
                "did": str(did),
                "siid": int(p["siid"]),
                "piid": int(p["piid"]),
                "value": p["value"],
            }
            for p in props
        ]
        result = await self.send_command(did, "set_properties", params, host=host)
        if isinstance(result, list):
            return result
        if isinstance(result, dict):
            return [result]
        return []

    async def set_property(
        self,
        did: str,
        siid: int,
        piid: int,
        value: Any,
        host: str | None = None,
    ) -> dict[str, Any]:
        """Write a single MiOT property and return the raw response entry."""
        results = await self.set_properties(
            did, [{"siid": siid, "piid": piid, "value": value}], host=host
        )
        if not results:
            return {"siid": siid, "piid": piid, "code": -1, "ok": False}
        entry = dict(results[0])
        entry["ok"] = entry.get("code", -1) == 0
        return entry

    async def call_action(
        self,
        did: str,
        siid: int,
        aiid: int,
        params: list[Any] | None = None,
        host: str | None = None,
    ) -> dict[str, Any]:
        """Invoke a MiOT action (siid, aiid)."""
        payload = {"did": str(did), "siid": int(siid), "aiid": int(aiid), "in": params or []}
        result = await self.send_command(did, "action", payload, host=host)
        if isinstance(result, dict):
            return {**result, "ok": result.get("code", -1) == 0}
        return {"result": result, "ok": bool(result)}

    async def probe_properties(
        self,
        did: str,
        host: str | None = None,
        max_siid: int = 12,
        max_piid: int = 15,
        delay_seconds: float = 0.15,
    ) -> list[dict[str, Any]]:
        """Systematically scan readable (siid, piid) properties on any Dreame device."""
        found: list[dict[str, Any]] = []
        for siid in range(1, max_siid + 1):
            batch = [(siid, piid) for piid in range(1, max_piid + 1)]
            for idx in range(0, len(batch), 10):
                sub = batch[idx : idx + 10]
                params = [{"did": str(did), "siid": s, "piid": p} for s, p in sub]
                try:
                    result = await self.send_command(did, "get_properties", params, host=host)
                except DreameAPIError as ex:
                    _LOGGER.warning("Probe batch siid=%s failed: %s", siid, ex)
                    continue
                if isinstance(result, list):
                    for item in result:
                        if item.get("code", -1) == 0 and item.get("value") is not None:
                            found.append(
                                {
                                    "siid": int(item["siid"]),
                                    "piid": int(item["piid"]),
                                    "value": item["value"],
                                    "type": type(item["value"]).__name__,
                                }
                            )
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
        return found
