"""Config flow: pair key from the DJI account, or entered by hand."""

from __future__ import annotations

import logging
import os
import re
import time
from functools import partial
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .cloud import (
    DjiCaptchaRequired,
    DjiCloudAuthError,
    DjiCloudClient,
    DjiCloudDevice,
    DjiCloudError,
    DjiRateLimited,
    DjiTwoFactorRequired,
)
from .const import (
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MANUFACTURER_ID,
    MODEL_NAMES,
    normalise_address,
)
from .duml import model_code_from_manufacturer_data, model_from_name, model_name

_LOGGER = logging.getLogger(__name__)

CONF_METHOD = "method"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_CODE = "code"
CONF_REFRESH = "refresh"
CONF_DEVICE = "device"
CONF_MODEL = "model"
CONF_PAIR_KEY = "pair_key"
CONF_SN = "sn"
CONF_NAME = "name"

METHOD_ACCOUNT = "account"
METHOD_MANUAL = "manual_key"

PAIR_KEY_RE = re.compile(r"[0-9a-fA-F]{32}")

# Names that identify a model rather than a single station: they must never be
# used to decide that a newly seen device is already configured.
GENERIC_NAMES = frozenset(
    {name.lower() for name in MODEL_NAMES.values()} | {"dji power", "dji power (ble)"}
)


def _identity_name(value: str | None) -> str | None:
    """Return the advertisement name of a single station, if it carries one.

    DJI advertises either ``DJIPower1000V2-xxxx`` style names or the bare serial
    number, both of which are unique per unit. Model names such as ``DJI Power``
    say nothing about identity, so they are ignored.
    """
    if not value:
        return None
    name = value.strip()
    if len(name) < 6 or name.lower() in GENERIC_NAMES:
        return None
    return name.lower()



def _normalise_pair_key(value: str) -> str:
    key = value.strip().replace(":", "").replace(" ", "").lower()
    if not PAIR_KEY_RE.fullmatch(key):
        raise ValueError("pair_key_invalid")
    return key


def _write_captcha(path: str, payload: bytes) -> None:
    with open(path, "wb") as handle:
        handle.write(payload)


class DjiPowerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Two ways in: DJI account lookup, or a hand-typed pair key."""

    VERSION = 1

    def __init__(self) -> None:
        self._address: str | None = None
        self._name: str | None = None
        self._title: str | None = None
        self._model: int | None = None
        self._method: str | None = None
        self._email: str | None = None
        self._password: str | None = None
        self._token: str | None = None
        self._srandom: str | None = None
        self._pair_key: str | None = None
        self._sn: str | None = None
        self._devices: list[DjiCloudDevice] = []
        self._captcha_path: str = ""
        self._captcha_url: str = ""
        self._captcha_markdown: str = ""

    # -- already configured? ----------------------------------------------
    async def _async_abort_if_configured(
        self, address: str | None, name: str | None = None
    ) -> ConfigFlowResult | None:
        """Abort when this station is already set up, whatever the address case.

        Home Assistant only matches the unique id byte for byte, so an entry
        stored as ``AA:BB`` keeps re-triggering discovery for ``aa:bb``. Older
        entries may also hold a different unique id, which is why the configured
        address itself is compared as well. The advertisement name is the last
        resort: a station can expose more than one BLE endpoint (station and
        dongle) and both advertise the same serial.
        """
        canonical = normalise_address(address)
        if not canonical:
            return None
        await self.async_set_unique_id(canonical)
        self._abort_if_unique_id_configured()

        entries = self._async_current_entries(include_ignore=True, include_disabled=True)
        for entry in entries:
            if canonical in (
                normalise_address(entry.data.get(CONF_ADDRESS)),
                normalise_address(entry.unique_id),
            ):
                _LOGGER.debug("Discovery for %s matches entry %s", canonical, entry.entry_id)
                return self.async_abort(reason="already_configured")

        identity = _identity_name(name)
        if identity:
            for entry in entries:
                known = {
                    _identity_name(entry.data.get(CONF_NAME)),
                    _identity_name(entry.title),
                }
                if identity in known:
                    _LOGGER.debug(
                        "Discovery for %s (%s) matches the name of entry %s",
                        canonical,
                        name,
                        entry.entry_id,
                    )
                    return self.async_abort(reason="already_configured")
        return None

    # -- discovery ---------------------------------------------------------
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """A station advertised; remember who it is, then pick a key source."""
        self._address = (
            normalise_address(discovery_info.address) or discovery_info.address
        )
        self._name = discovery_info.name or None
        self._model = model_code_from_manufacturer_data(
            discovery_info.manufacturer_data.get(MANUFACTURER_ID)
        ) or model_from_name(discovery_info.name)
        self._title = discovery_info.name or model_name(self._model)
        if abort := await self._async_abort_if_configured(
            self._address, discovery_info.name
        ):
            return abort
        self.context["title_placeholders"] = {
            "model": model_name(self._model),
            "address": self._address or "",
        }
        return await self.async_step_method()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manual start: choose how the pair key is obtained."""
        if user_input is not None:
            self._method = user_input[CONF_METHOD]
            if self._method == METHOD_ACCOUNT:
                return await self.async_step_cloud_login()
            return await self.async_step_manual_device()
        return self.async_show_form(step_id="user", data_schema=self._method_schema())

    async def async_step_method(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the key source for a discovered station."""
        if user_input is not None:
            self._method = user_input[CONF_METHOD]
            if self._method == METHOD_ACCOUNT:
                return await self.async_step_cloud_login()
            return await self.async_step_pair_key()
        return self.async_show_form(
            step_id="method",
            data_schema=self._method_schema(),
            description_placeholders={"device": self._title or ""},
        )

    @staticmethod
    def _method_schema() -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(CONF_METHOD, default=METHOD_ACCOUNT): vol.In(
                    {
                        METHOD_ACCOUNT: "用大疆账号自动获取 pair key",
                        METHOD_MANUAL: "手动输入 32 位 pair key",
                    }
                )
            }
        )

    # -- manual path -------------------------------------------------------
    async def async_step_manual_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manual setup needs the BLE address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = normalise_address(user_input[CONF_ADDRESS])
            if not address:
                errors["base"] = "address_invalid"
            else:
                self._address = address
                self._name = (user_input.get(CONF_NAME) or "").strip() or None
                self._model = model_from_name(user_input.get(CONF_NAME))
                self._title = self._name or model_name(self._model)
                if abort := await self._async_abort_if_configured(self._address):
                    return abort
                return await self.async_step_pair_key()
        return self.async_show_form(
            step_id="manual_device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): str,
                    vol.Optional(CONF_NAME, default="DJI Power"): str,
                }
            ),
            errors=errors,
        )

    async def async_step_pair_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect and validate a hand-typed key."""
        errors: dict[str, str] = {}
        assert self._address
        if user_input is not None:
            try:
                self._pair_key = _normalise_pair_key(user_input[CONF_PAIR_KEY])
            except ValueError:
                errors["base"] = "pair_key_invalid"
            else:
                return self._create_entry()
        return self.async_show_form(
            step_id="pair_key",
            data_schema=vol.Schema({vol.Required(CONF_PAIR_KEY): str}),
            description_placeholders={
                "address": self._address,
                "model": model_name(self._model),
            },
            errors=errors,
        )

    # -- account path ------------------------------------------------------
    def _cloud(self) -> DjiCloudClient:
        return DjiCloudClient(async_get_clientsession(self.hass))

    async def async_step_cloud_login(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Email + password; captcha and 2FA are only asked for when DJI demands it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip()
            self._password = user_input[CONF_PASSWORD]
            try:
                self._token = await self._cloud().async_login(self._email, self._password)
            except DjiCaptchaRequired:
                return await self.async_step_cloud_captcha()
            except DjiTwoFactorRequired:
                return await self.async_step_cloud_code()
            except DjiRateLimited:
                errors["base"] = "rate_limited"
            except DjiCloudAuthError as error:
                _LOGGER.debug("DJI login failed: %s", error)
                errors["base"] = "auth_failed"
            except DjiCloudError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_cloud_device()
        return self.async_show_form(
            step_id="cloud_login",
            data_schema=vol.Schema(
                {vol.Required(CONF_EMAIL): str, vol.Required(CONF_PASSWORD): str}
            ),
            description_placeholders={"device": self._title or "DJI Power"},
            errors=errors,
        )

    async def async_step_cloud_captcha(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fetch DJI's captcha image, publish it, ask for the four characters."""
        errors: dict[str, str] = {}
        if user_input is not None and not user_input.get(CONF_REFRESH):
            try:
                ticket = await self._cloud().async_exchange_captcha(
                    self._srandom or "", user_input[CONF_CODE]
                )
                self._token = await self._cloud().async_login(
                    self._email or "", self._password or "", ticket
                )
            except DjiCaptchaRequired:
                errors["base"] = "invalid_captcha"
            except DjiTwoFactorRequired:
                return await self.async_step_cloud_code()
            except DjiRateLimited:
                errors["base"] = "rate_limited"
            except DjiCloudAuthError:
                errors["base"] = "auth_failed"
            except DjiCloudError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_cloud_device()

        if (
            user_input is None
            or user_input.get(CONF_REFRESH)
            or errors.get("base") == "invalid_captcha"
            or not self._captcha_path
        ):
            try:
                self._srandom, png = await self._cloud().async_get_captcha()
            except DjiCloudError:
                return self.async_abort(reason="captcha_unavailable")
            (
                self._captcha_path,
                self._captcha_url,
                self._captcha_markdown,
            ) = await self._async_publish_captcha(png)

        return self.async_show_form(
            step_id="cloud_captcha",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CODE): str,
                    vol.Optional(CONF_REFRESH, default=False): bool,
                }
            ),
            description_placeholders={
                "captcha_image": self._captcha_markdown,
                "captcha_path": self._captcha_path,
                "captcha_url": self._captcha_url.split("?")[0],
            },
            errors=errors,
        )

    async def _async_publish_captcha(self, png: bytes) -> tuple[str, str, str]:
        """Save the captcha under config/ and, if possible, under www/ for a URL.

        Returns ``(config_path, url, markdown)``; the markdown renders the
        picture right inside the setup form.
        """
        config_path = self.hass.config.path("dji_power_ble_captcha.png")
        await self.hass.async_add_executor_job(_write_captcha, config_path, png)
        url = ""
        try:
            www_dir = self.hass.config.path("www", "dji_power_ble")
            await self.hass.async_add_executor_job(
                partial(os.makedirs, www_dir, 0o755, True)
            )
            await self.hass.async_add_executor_job(
                _write_captcha, os.path.join(www_dir, "captcha.png"), png
            )
            url = f"/local/dji_power_ble/captcha.png?t={int(time.time() * 1000)}"
        except OSError:
            _LOGGER.debug("无法写入 config/www，验证码只在 %s", config_path)
        markdown = f"![captcha]({url})" if url else ""
        return config_path, url, markdown

    async def async_step_cloud_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Email / two-step verification code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._token = await self._cloud().async_login(
                    self._email or "",
                    self._password or "",
                    "",
                    email_code=user_input[CONF_CODE].strip(),
                )
            except DjiCaptchaRequired:
                return await self.async_step_cloud_captcha()
            except DjiTwoFactorRequired:
                errors["base"] = "invalid_code"
            except DjiRateLimited:
                errors["base"] = "rate_limited"
            except DjiCloudAuthError:
                errors["base"] = "invalid_code"
            except DjiCloudError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_cloud_device()
        return self.async_show_form(
            step_id="cloud_code",
            data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
            description_placeholders={"email": self._email or ""},
            errors=errors,
        )

    async def async_step_cloud_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the station whose pair key should be used."""
        errors: dict[str, str] = {}
        if not self._token:
            return self.async_abort(reason="not_logged_in")
        if not self._devices:
            try:
                self._devices = await self._cloud().async_list_devices(self._token)
            except DjiCloudError:
                errors["base"] = "cannot_connect"
        if not errors and not self._devices:
            return self.async_abort(reason="no_devices")
        options = {
            str(index): f"{device.name} ({device.sn[-6:] if device.sn else '无 SN'})"
            for index, device in enumerate(self._devices)
        }
        if user_input is not None and not errors:
            device = self._devices[int(user_input[CONF_DEVICE])]
            self._pair_key = _normalise_pair_key(device.pair_key)
            self._sn = device.sn or None
            self._title = self._title or device.name
            if self._address:
                if abort := await self._async_abort_if_configured(self._address):
                    return abort
                return self._create_entry()
            return await self.async_step_cloud_address()
        return self.async_show_form(
            step_id="cloud_device",
            data_schema=vol.Schema({vol.Required(CONF_DEVICE): vol.In(options)})
            if options
            else None,
            description_placeholders={"count": str(len(self._devices))},
            errors=errors,
        )

    async def async_step_cloud_address(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Bind the chosen account device to a BLE address."""
        discovered = [
            info
            for info in async_discovered_service_info(self.hass, connectable=True)
            if info.name and ("DJI" in info.name or info.name.startswith("Power"))
        ]
        if user_input is not None:
            value = user_input[CONF_ADDRESS]
            self._address = normalise_address(value.split("|")[0])
            if abort := await self._async_abort_if_configured(self._address):
                return abort
            return self._create_entry()
        options = {
            f"{info.address}|{info.name}": f"{info.name} ({info.address})"
            for info in discovered
        }
        return self.async_show_form(
            step_id="cloud_address",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(options)})
            if options
            else vol.Schema({vol.Required(CONF_ADDRESS): str}),
            description_placeholders={"device": self._title or ""},
        )

    def _create_entry(self) -> ConfigFlowResult:
        assert self._address and self._pair_key
        self._abort_if_unique_id_configured(updates={CONF_PAIR_KEY: self._pair_key})
        data = {
            CONF_ADDRESS: self._address,
            CONF_PAIR_KEY: self._pair_key,
            CONF_MODEL: self._model,
        }
        if self._name:
            data[CONF_NAME] = self._name
        if self._sn:
            data[CONF_SN] = self._sn
        return self.async_create_entry(
            title=self._title or model_name(self._model), data=data
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return DjiPowerOptionsFlow(config_entry)


class DjiPowerOptionsFlow(OptionsFlow):
    """Only the polling interval is configurable."""

    def __init__(self, config_entry=None) -> None:
        self._entry = config_entry

    @property
    def _config(self):
        return getattr(self, "config_entry", None) or self._entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._config
        if user_input is not None:
            key = (user_input.pop(CONF_PAIR_KEY, "") or "").strip()
            if key:
                try:
                    key = _normalise_pair_key(key)
                except ValueError:
                    errors["base"] = "pair_key_invalid"
                else:
                    if key != entry.data.get(CONF_PAIR_KEY):
                        _LOGGER.debug("replacing the stored pair key")
                        self.hass.config_entries.async_update_entry(
                            entry, data={**entry.data, CONF_PAIR_KEY: key}
                        )
            if not errors:
                return self.async_create_entry(data=user_input)
        current = entry.options.get("poll_interval", DEFAULT_POLL_INTERVAL)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional("poll_interval", default=current): vol.All(
                        int, vol.Range(min=10, max=300)
                    ),
                    vol.Optional(CONF_PAIR_KEY, default=""): str,
                }
            ),
            errors=errors,
        )
