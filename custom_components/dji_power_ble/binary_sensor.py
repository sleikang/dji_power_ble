"""Binary sensors for DJI Power stations."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import DjiPowerCoordinator
from .entity import DjiPowerEntity


class DjiBinarySensor(DjiPowerEntity, BinarySensorEntity):
    """Boolean derived from station state."""

    def __init__(
        self,
        coordinator: DjiPowerCoordinator,
        key: str,
        name: str,
        value_fn,
        *,
        device_class: BinarySensorDeviceClass | None = None,
        icon: str | None = None,
    ) -> None:
        super().__init__(coordinator, key)
        self._attr_name = name
        self._value_fn = value_fn
        self._attr_device_class = device_class
        self._attr_icon = icon

    @property
    def is_on(self) -> bool | None:
        return self._value_fn(self.coordinator.data or {})


def _charging(state: dict[str, Any]) -> bool | None:
    time_type = state.get("time_type")
    if time_type is None:
        return None
    input_w = state.get("input_total_w")
    if time_type == 1:
        return True
    return False


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DjiPowerCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            DjiBinarySensor(
                coordinator,
                "charging",
                "充电中",
                _charging,
                device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
            ),
            DjiBinarySensor(
                coordinator,
                "ac_output",
                "交流输出开启",
                lambda s: s.get("ac_enabled"),
                device_class=BinarySensorDeviceClass.POWER,
            ),
            DjiBinarySensor(
                coordinator,
                "cloud",
                "云端已连接",
                lambda s: s.get("cloud_connected"),
                device_class=BinarySensorDeviceClass.CONNECTIVITY,
            ),
            DjiBinarySensor(
                coordinator,
                "maintenance_charging",
                "电池维护充电中",
                lambda s: s.get("maintenance_charging"),
                icon="mdi:battery-heart-variant",
            ),
        ]
    )
