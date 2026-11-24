"""Switch entities for DJI Power stations."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, PORT_SWITCH_TYPES, RULE_AUTO_RESUME, RULE_ENERGY_SAVER
from .coordinator import DjiPowerCoordinator
from .entity import DjiPowerEntity, hide_by_default

PORT_LABELS = {
    "ac": "交流输出",
    "usb_a": "USB-A",
    "usb_c": "USB-C",
    "sdc": "SDC",
    "sdc_lite": "SDC Lite",
    "cigarette": "车充口",
    "xt60": "XT60",
}


class DjiAcSwitch(DjiPowerEntity, SwitchEntity):
    """Main AC output."""

    _attr_name = "交流输出"
    _attr_device_class = SwitchDeviceClass.OUTLET

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "ac_switch")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.get("ac_enabled")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_ac(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_ac(False)


class DjiPortSwitch(DjiPowerEntity, SwitchEntity):
    """One reported port switch row."""

    _attr_device_class = SwitchDeviceClass.OUTLET

    def __init__(
        self, coordinator: DjiPowerCoordinator, interface_type: int, seq: int, label: str
    ) -> None:
        super().__init__(coordinator, f"port_switch_{interface_type}_{seq}")
        self._type = interface_type
        self._seq = seq
        self._attr_name = f"{label} 口{seq}"

    def _row(self) -> dict[str, Any] | None:
        for row in self.coordinator.data.get("power_switch_rows") or []:
            if row.get("type") == self._type and row.get("seq") == self._seq:
                return row
        return None

    @property
    def is_on(self) -> bool | None:
        row = self._row()
        return None if row is None else row.get("enabled")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_port(self._type, self._seq, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_port(self._type, self._seq, False)


class DjiReserveSwitch(DjiPowerEntity, SwitchEntity):
    """Backup reserve switch."""

    _attr_name = "备电保留"
    _attr_icon = "mdi:battery-lock"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "reserve_switch")

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.data.get("reserve_available"))

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.get("reserve_enabled")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_reserve(enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_reserve(enabled=False)


class DjiEcoSwitch(DjiPowerEntity, SwitchEntity):
    """Energy Saver peak/off-peak switch."""

    _attr_icon = "mdi:transmission-tower"

    def __init__(self, coordinator: DjiPowerCoordinator, field: str, name: str) -> None:
        super().__init__(coordinator, f"eco_{field}")
        self._field = field
        self._attr_name = name

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return super().available and bool(data.get("eco_available")) and (
            RULE_ENERGY_SAVER in (data.get("station_rules") or [])
        )

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.get(self._field)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_eco(**{self._field.replace("_enabled", ""): True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_eco(**{self._field.replace("_enabled", ""): False})


class DjiAutoResumeSwitch(DjiPowerEntity, SwitchEntity):
    """Energy Saver auto resume."""

    _attr_name = "自动恢复"
    _attr_icon = "mdi:restart"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "auto_resume")

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return (
            super().available
            and data.get("auto_resume_enabled") is not None
            and RULE_AUTO_RESUME in (data.get("station_rules") or [])
        )

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.get("auto_resume_enabled")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_eco(auto_resume=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_eco(auto_resume=False)


class DjiLampSwitch(DjiPowerEntity, SwitchEntity):
    """Station lamp."""

    _attr_name = "照明灯"
    _attr_icon = "mdi:lightbulb"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "lamp_switch")

    def _lamp(self) -> dict[str, Any] | None:
        return self.coordinator.data.get("lamp")

    @property
    def available(self) -> bool:
        return super().available and self._lamp() is not None

    @property
    def is_on(self) -> bool | None:
        lamp = self._lamp()
        if not lamp:
            return None
        return lamp.get("lamp_state") in ("on", "sos")

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = (self._lamp() or {}).get("lamp_brightness") or 100
        await self.coordinator.async_set_lamp(state="on", brightness=max(1, int(brightness)))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_lamp(state="off")


class DjiCarChargerSwitch(DjiPowerEntity, SwitchEntity):
    """Enable/disable one car charger."""

    _attr_device_class = SwitchDeviceClass.OUTLET

    def __init__(self, coordinator: DjiPowerCoordinator, charger: dict[str, int]) -> None:
        identity = (charger["interface_type"], charger["seq"], charger["type"])
        super().__init__(coordinator, f"car_charger_{identity[0]}_{identity[1]}_{identity[2]}")
        self._identity = identity
        self._attr_name = f"车载充电器 {identity[0]}-{identity[1]}"

    def _charger(self) -> dict[str, int] | None:
        for charger in self.coordinator.data.get("car_chargers") or []:
            if (
                charger["interface_type"], charger["seq"], charger["type"]
            ) == self._identity:
                return charger
        return None

    @property
    def is_on(self) -> bool | None:
        charger = self._charger()
        return None if charger is None else charger.get("switch") == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_car_charger(self._identity, enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_car_charger(self._identity, enabled=False)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DjiPowerCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SwitchEntity] = [
        DjiAcSwitch(coordinator),
        DjiReserveSwitch(coordinator),
        DjiEcoSwitch(coordinator, "peak_discharge_enabled", "峰时放电"),
        DjiEcoSwitch(coordinator, "off_peak_charge_enabled", "谷时充电"),
        DjiAutoResumeSwitch(coordinator),
        DjiLampSwitch(coordinator),
    ]
    capabilities = {
        "reserve_switch": "reserve",
        "eco_peak_discharge_enabled": "eco",
        "eco_off_peak_charge_enabled": "eco",
        "auto_resume": "rules",
        "lamp_switch": "lamp",
    }
    for entity in entities:
        requirement = capabilities.get(entity._key)
        if requirement and not coordinator.capability(requirement):
            hide_by_default(entity)
    async_add_entities(entities)

    known_ports: set[tuple[int, int]] = set()
    known_chargers: set[tuple[int, int, int]] = set()

    @callback
    def _add_dynamic() -> None:
        new_entities: list[SwitchEntity] = []
        for row in coordinator.data.get("power_switch_rows") or []:
            identity = (row["type"], row["seq"])
            if identity == (2, 1) or identity in known_ports:
                continue
            if row["type"] not in PORT_SWITCH_TYPES:
                continue
            known_ports.add(identity)
            new_entities.append(
                DjiPortSwitch(
                    coordinator, row["type"], row["seq"],
                    PORT_LABELS.get(PORT_SWITCH_TYPES[row["type"]], f"端口{row['type']}"),
                )
            )
        for charger in coordinator.data.get("car_chargers") or []:
            identity = (charger["interface_type"], charger["seq"], charger["type"])
            if identity in known_chargers or charger["type"] not in (3, 4):
                continue
            known_chargers.add(identity)
            new_entities.append(DjiCarChargerSwitch(coordinator, charger))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_dynamic))
    _add_dynamic()
