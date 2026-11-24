"""DJI account client used once at setup to read a station's BLE pair key.

Everything here was recovered from the DJI Home 1.7.5 APK: the account host
``account.dji.com``, the ``*-Mc`` signed common headers, the ``cr-app`` app id,
the Sign-Mc HMAC key, the image-captcha endpoints, ``user_login`` and the Home
API ``/app/api/v1/users/devices/list`` that returns ``pair_info.pair_key``.

The account password is only used for this one call; the member token is
discarded afterwards. Day to day the integration talks BLE only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass

import aiohttp

ACCOUNT_BASE = "https://account.dji.com/apis/apprest/v1"
# Verified with a CN account (token prefix "CN_"): home-api-hz answers first.
HOME_API_HOSTS = (
    "https://home-api-hz.djigate.com",
    "https://home-api.djigate.com",
    "https://home-api-vg.djigate.com",
)
DEVICES_PATH = "/app/api/v1/users/devices/list"

# Sign-Mc HMAC key, taken from the APK's string pool ("43421d0a-..."), together
# with "cr-app", "account.dji.com" and the *-Mc header names found next to it.
SIGN_MC_KEY = "43421d0a-c0bf-4467-9542-3159cc6000cb"
APP_ID = "cr-app"
CLIENT_NAME = "android-1.7.5"
USER_AGENT = "DJIHome/1.7.5 (Android)"

CODE_OK = 0
CODE_IMAGE_CAPTCHA_ERROR = 523
CODE_IMAGE_CAPTCHA_REQUIRED = 524
CODE_CAPTCHA_VERIFY_ERROR = 601
CODE_TICKET_EMPTY = 605
CODE_TICKET_INVALID = 604
CODE_EMAIL_CODE_REQUIRED = 553
CODE_TWO_STEP_REQUIRED = 556
CODE_EMAIL_FREQUENCY_LIMITED = 554
CODE_SMS_REACHED_LIMIT = 508

CAPTCHA_CODES = frozenset(
    {
        CODE_IMAGE_CAPTCHA_ERROR,
        CODE_IMAGE_CAPTCHA_REQUIRED,
        CODE_CAPTCHA_VERIFY_ERROR,
        CODE_TICKET_EMPTY,
        CODE_TICKET_INVALID,
    }
)
TWO_FACTOR_CODES = frozenset({CODE_EMAIL_CODE_REQUIRED, CODE_TWO_STEP_REQUIRED})
RATE_LIMIT_CODES = frozenset({CODE_EMAIL_FREQUENCY_LIMITED, CODE_SMS_REACHED_LIMIT})


class DjiCloudError(Exception):
    """Base error for cloud calls."""


class DjiCloudAuthError(DjiCloudError):
    """The account centre rejected the request."""

    def __init__(self, code: int | None, message: str) -> None:
        super().__init__(f"DJI 账号接口返回 {code}: {message}")
        self.code = code
        self.message = message


class DjiCaptchaRequired(DjiCloudError):
    """Login needs an image captcha (or the submitted one was wrong)."""


class DjiTwoFactorRequired(DjiCloudError):
    """Login needs an email / two-step verification code."""

    def __init__(self, code: int) -> None:
        super().__init__(f"需要邮箱/两步验证码（code {code}）")
        self.code = code


class DjiRateLimited(DjiCloudError):
    """Verification codes are throttled; the user has to wait."""


@dataclass(slots=True)
class DjiCloudDevice:
    """One device row that exposes a local BLE pair key."""

    name: str
    sn: str
    pair_uuid: str
    pair_key: str


def signed_headers(client_name: str, device_id: str) -> dict[str, str]:
    """Build the app's signed ``*-Mc`` headers (base64 HMAC-SHA1 over the parts)."""
    timestamp = str(int(time.time()))
    invoke_id = f"DeviceId-Mc{timestamp}{uuid.uuid4().hex[:6]}"
    material = (
        f"AppId-Mc{APP_ID}"
        f"ClientName-Mc{client_name}"
        f"DeviceId-Mc{device_id}"
        f"InvokeId-Mc{invoke_id}"
        f"Timestamp-Mc{timestamp}"
    )
    signature = base64.b64encode(
        hmac.new(SIGN_MC_KEY.encode(), material.encode(), hashlib.sha1).digest()
    ).decode()
    return {
        "ClientName-Mc": client_name,
        "DeviceId-Mc": device_id,
        "AppId-Mc": APP_ID,
        "Timestamp-Mc": timestamp,
        "InvokeId-Mc": invoke_id,
        "Sign-Mc": signature,
        "X-Risk-Version": "1.0",
        "X-DJI-SDK-Version": "1.0.0",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }


def extract_devices(payload: dict) -> list[DjiCloudDevice]:
    """Pull devices that carry ``pair_info.pair_key`` out of the devices list."""
    devices: list[DjiCloudDevice] = []
    data = payload.get("data") or {}
    for bucket in ("dy_devices", "cr_devices"):
        for entry in data.get(bucket) or []:
            if not isinstance(entry, dict):
                continue
            base = entry.get("base_info") or {}
            pair = entry.get("pair_info") or {}
            key = pair.get("pair_key")
            if not isinstance(key, str) or len(key) < 16:
                continue
            devices.append(
                DjiCloudDevice(
                    name=base.get("name") or "DJI Power",
                    sn=base.get("sn") or "",
                    pair_uuid=pair.get("pair_uuid") or "",
                    pair_key=key,
                )
            )
    return devices


class DjiCloudClient:
    """Minimal async DJI account client."""

    def __init__(self, session: aiohttp.ClientSession, *, timeout: float = 20.0) -> None:
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._client_name = CLIENT_NAME
        self._device_id = f"dji-home-{uuid.uuid4().hex[:16]}"

    async def _post(self, action: str, data: dict[str, str]) -> dict:
        headers = signed_headers(self._client_name, self._device_id)
        try:
            async with self._session.post(
                f"{ACCOUNT_BASE}/{action}",
                headers=headers,
                data=data,
                timeout=self._timeout,
            ) as response:
                response.raise_for_status()
                return await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            raise DjiCloudError("无法连接大疆账号服务器") from error

    async def async_get_captcha(self) -> tuple[str, bytes]:
        """Return ``(srandom, png_bytes)`` for DJI's own image captcha."""
        srandom = uuid.uuid4().hex
        headers = signed_headers(self._client_name, self._device_id)
        headers.pop("Content-Type", None)
        try:
            async with self._session.get(
                f"{ACCOUNT_BASE}/vcode?srandom={srandom}",
                headers=headers,
                timeout=self._timeout,
            ) as response:
                response.raise_for_status()
                return srandom, await response.read()
        except (aiohttp.ClientError, TimeoutError) as error:
            raise DjiCloudError("获取验证码图片失败") from error

    async def async_exchange_captcha(self, srandom: str, code: str) -> str:
        """Exchange a typed image code for a captchaTicket."""
        response = await self._post(
            "validate_captcha",
            {
                "captchaType": "imageCaptcha",
                "captchaModule": "AppLogin",
                "verificationCode": code.strip(),
                "srandom": srandom,
            },
        )
        if response.get("code") != CODE_OK:
            raise DjiCaptchaRequired(response.get("message") or "验证码不正确")
        ticket = (response.get("data") or {}).get("captchaTicket")
        if not ticket:
            raise DjiCloudAuthError(response.get("code"), "服务器未返回 captchaTicket")
        return ticket

    async def async_login(
        self,
        email: str,
        password: str,
        captcha_ticket: str = "",
        *,
        email_code: str | None = None,
    ) -> str:
        """Return the member token, or raise the matching typed error."""
        body = {"userName": email, "password": password, "captchaTicket": captcha_ticket}
        if email_code:
            body["emailCode"] = email_code
            body["verificationCode"] = email_code
        response = await self._post("user_login", body)
        code = response.get("code")
        if code in TWO_FACTOR_CODES:
            raise DjiTwoFactorRequired(code)
        if code in RATE_LIMIT_CODES:
            raise DjiRateLimited(response.get("message") or "验证码请求过于频繁")
        if code in CAPTCHA_CODES:
            raise DjiCaptchaRequired(response.get("message") or "需要图片验证码")
        if code != CODE_OK:
            raise DjiCloudAuthError(code, response.get("message") or "登录失败")
        token = (response.get("data") or {}).get("token")
        if not isinstance(token, str) or not token:
            fields = ", ".join(sorted(response.get("data") or {})) or "none"
            raise DjiCloudAuthError(code, f"登录响应里没有 token（字段：{fields}）")
        return token

    async def async_list_devices(self, token: str) -> list[DjiCloudDevice]:
        """Query every regional Home API host until one returns devices."""
        last_error: Exception | None = None
        for host in HOME_API_HOSTS:
            try:
                async with self._session.get(
                    f"{host}{DEVICES_PATH}",
                    headers={
                        "x-member-token": token,
                        "User-Agent": USER_AGENT,
                        "Accept": "application/json",
                    },
                    timeout=self._timeout,
                ) as response:
                    response.raise_for_status()
                    payload = await response.json(content_type=None)
            except (aiohttp.ClientError, TimeoutError, ValueError) as error:
                last_error = error
                continue
            devices = extract_devices(payload)
            if devices:
                return devices
        if last_error is not None:
            raise DjiCloudError("读取设备列表失败") from last_error
        return []
