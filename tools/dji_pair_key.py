#!/usr/bin/env python3
"""Fetch DJI Power BLE pair keys from your DJI account, outside Home Assistant.

Usage:
    python dji_pair_key.py                 # prompts for email / password
    python dji_pair_key.py --email you@example.com

Requires `requests` (pip install requests). The pair key is printed together
with the serial number; paste it into the Home Assistant config flow.

Only the pair-key lookup uses the cloud. After this runs, delete the terminal
history if you typed the password there.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import os
import sys
import time
import uuid
from pathlib import Path

try:
    import requests
except ImportError:  # pragma: no cover - guidance only
    sys.exit("请先安装 requests：pip install requests")

ACCOUNT_BASE = "https://account.dji.com/apis/apprest/v1"
HOME_API_HOSTS = (
    "https://home-api-hz.djigate.com",
    "https://home-api.djigate.com",
    "https://home-api-vg.djigate.com",
)
DEVICES_PATH = "/app/api/v1/users/devices/list"
SIGN_MC_KEY = "43421d0a-c0bf-4467-9542-3159cc6000cb"
APP_ID = "cr-app"
CLIENT_NAME = "android-1.7.5"
USER_AGENT = "DJIHome/1.7.5 (Android)"
TIMEOUT = 20


def signed_headers(device_id: str) -> dict[str, str]:
    """Build the app's signed common headers."""
    timestamp = str(int(time.time()))
    invoke_id = f"DeviceId-Mc{timestamp}{uuid.uuid4().hex[:6]}"
    material = (
        f"AppId-Mc{APP_ID}"
        f"ClientName-Mc{CLIENT_NAME}"
        f"DeviceId-Mc{device_id}"
        f"InvokeId-Mc{invoke_id}"
        f"Timestamp-Mc{timestamp}"
    )
    signature = base64.b64encode(
        hmac.new(SIGN_MC_KEY.encode(), material.encode(), hashlib.sha1).digest()
    ).decode()
    return {
        "ClientName-Mc": CLIENT_NAME,
        "DeviceId-Mc": device_id,
        "AppId-Mc": APP_ID,
        "Timestamp-Mc": timestamp,
        "InvokeId-Mc": invoke_id,
        "Sign-Mc": signature,
        "X-Risk-Version": "1.0",
        "X-DJI-SDK-Version": "1.0.0",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }


def post(device_id: str, action: str, data: dict[str, str]) -> dict:
    headers = signed_headers(device_id)
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    response = requests.post(
        f"{ACCOUNT_BASE}/{action}", headers=headers, data=data, timeout=TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def fetch_captcha(device_id: str) -> tuple[str, Path]:
    """Download DJI's image captcha so the user can read it."""
    srandom = uuid.uuid4().hex
    headers = signed_headers(device_id)
    response = requests.get(
        f"{ACCOUNT_BASE}/vcode?srandom={srandom}", headers=headers, timeout=TIMEOUT
    )
    response.raise_for_status()
    path = Path("dji_captcha.png").resolve()
    path.write_bytes(response.content)
    return srandom, path


def login(device_id: str, email: str, password: str) -> str:
    """Log in, handling the image captcha and optional email code."""
    body = {"userName": email, "password": password, "captchaTicket": ""}
    payload = post(device_id, "user_login", body)
    code = payload.get("code")
    # 605 "ticket empty" / 604 "ticket invalid" / 52x / 601 all mean: solve a captcha.
    if code in (523, 524, 601, 604, 605):
        ticket = ""
        for _ in range(3):
            srandom, path = fetch_captcha(device_id)
            print(f"验证码图片已保存到：{path}")
            if os.name == "nt":
                try:
                    os.startfile(path)  # noqa: S606 - convenience on Windows
                except OSError:
                    pass
            typed = input("请输入图片中的 4 个字符：").strip()
            result = post(
                device_id,
                "validate_captcha",
                {
                    "captchaType": "imageCaptcha",
                    "captchaModule": "AppLogin",
                    "verificationCode": typed,
                    "srandom": srandom,
                },
            )
            path.unlink(missing_ok=True)
            if result.get("code") == 0:
                ticket = (result.get("data") or {}).get("captchaTicket", "")
                break
            print(f"验证码不正确（{result.get('message')}），换一张重试。")
        else:
            sys.exit("验证码连续输错，请稍后再试。")
        body["captchaTicket"] = ticket
        payload = post(device_id, "user_login", body)
        code = payload.get("code")
    if code in (553, 556):
        body["emailCode"] = input("请输入邮箱/两步验证码：").strip()
        body["verificationCode"] = body["emailCode"]
        payload = post(device_id, "user_login", body)
        code = payload.get("code")
    if code != 0:
        sys.exit(f"登录失败（{code}）：{payload.get('message')}")
    token = (payload.get("data") or {}).get("token")
    if not token:
        sys.exit("登录成功但响应里没有 token，DJI 可能改了接口。")
    return token


def list_devices(token: str) -> list[dict]:
    """Return every device row that exposes a pair key."""
    found: list[dict] = []
    for host in HOME_API_HOSTS:
        try:
            response = requests.get(
                f"{host}{DEVICES_PATH}",
                headers={"x-member-token": token, "User-Agent": USER_AGENT},
                timeout=TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError):
            continue
        data = payload.get("data") or {}
        for bucket in ("dy_devices", "cr_devices"):
            for entry in data.get(bucket) or []:
                base = entry.get("base_info") or {}
                pair = entry.get("pair_info") or {}
                if pair.get("pair_key"):
                    found.append(
                        {
                            "name": base.get("name") or "DJI Power",
                            "sn": base.get("sn") or "",
                            "pair_key": pair["pair_key"],
                        }
                    )
        if found:
            break
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", help="大疆账号邮箱")
    args = parser.parse_args()
    email = args.email or input("大疆账号邮箱：").strip()
    password = getpass.getpass("密码（输入时不显示）：")
    device_id = f"dji-home-{uuid.uuid4().hex[:16]}"
    token = login(device_id, email, password)
    devices = list_devices(token)
    if not devices:
        print("该账号下没有可获取本地密钥的设备。")
        return 1
    print("\n找到以下设备：")
    for device in devices:
        print(f"  名称 : {device['name']}")
        print(f"  SN   : {device['sn']}")
        print(f"  key  : {device['pair_key']}")
        print()
    print("把 key 填进 Home Assistant 集成配置页的『本地配对密钥』即可。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
