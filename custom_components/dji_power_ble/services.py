"""Services for the DJI Power BLE integration."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

SERVICE_SET_TIME_PERIODS = "set_time_periods"

_PERIOD = vol.Schema(
    {
        vol.Required("type"): vol.In(["peak", "off_peak"]),
        vol.Optional("days"): vol.All(cv.ensure_list, [vol.In(
            ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        )]),
        vol.Required("start"): cv.string,
        vol.Required("end"): cv.string,
    }
)

SCHEMA = vol.Schema(
    {
        vol.Required("address"): cv.string,
        vol.Required("periods"): vol.All(cv.ensure_list, [_PERIOD]),
    }
)


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register integration services once."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_TIME_PERIODS):
        return

    async def _set_time_periods(call: ServiceCall) -> None:
        order = call.data["address"].upper()
        for coordinator in hass.data[DOMAIN].values():
            if coordinator.client.address.upper() == order:
                await coordinator.async_set_time_periods(call.data["periods"])
                return
        raise ValueError(f"unknown DJI Power station {call.data['address']}")

    hass.services.async_register(
        DOMAIN, SERVICE_SET_TIME_PERIODS, _set_time_periods, schema=SCHEMA
    )
