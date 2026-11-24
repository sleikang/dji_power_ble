"""Number entities for DJI Power stations."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPower, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, RULE_ENERGY_SAVER, RULE_GRID_TIED
from .coordinator import DjiPowerCoordinator
from .entity import DjiPowerEntity, hide_by_default


class DjiChargeLimitNumber(DjiPowerEntity, NumberEntity):
    """Recharge or discharge percentage limit."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 1
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:battery-arrow-up"

    def __init__(self, coordinator: DjiPowerCoordinator, field: str, name: str) -> None:
        super().__init__(coordinator, field)
        self._field = field
        self._attr_name = name

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.data.get("charge_limits_valid"))

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.get(self._field)

    @property
    def native_min_value(self) -> float:
        return self.coordinator.data.get(f"{self._field}_min", 1)

    @property
    def native_max_value(self) -> float:
        return self.coordinator.data.get(f"{self._field}_max", 100)

    async def async_set_native_value(self, value: float) -> None:
        field = "recharge" if self._field == "recharge_limit" else "discharge"
        await self.coordinator.async_set_charge_limit(**{field: int(value)})


class DjiReserveNumber(DjiPowerEntity, NumberEntity):
    """Backup reserve level."""

    _attr_name = "备电保留电量"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_step = 1
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:battery-lock"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "reserve_level")

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.data.get("reserve_available"))

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.get("reserve_percent")

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_reserve(percent=int(value))


class DjiEcoPowerNumber(DjiPowerEntity, NumberEntity):
    """Off-peak charging, manual recharge or manual discharge power."""

    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_native_step = 10
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: DjiPowerCoordinator, field: str, name: str) -> None:
        super().__init__(coordinator, f"eco_{field}")
        self._field = field
        self._attr_name = name
        self._attr_icon = "mdi:flash"

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        if not super().available or not data.get("eco_available"):
            return False
        rules = data.get("station_rules") or []
        if self._field == "off_peak_charge_power":
            return RULE_ENERGY_SAVER in rules and data.get(self._field) is not None
        return (
            RULE_ENERGY_SAVER in rules
            and RULE_GRID_TIED in rules
            and data.get("energy_saver_mode") == "time_of_use"
            and data.get("power_adjustment") == "manual"
            and data.get(self._field) is not None
        )

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.get(self._field)

    @property
    def native_min_value(self) -> float:
        bounds = self.coordinator.data.get(f"{self._field}_bounds") or (0, 0)
        return bounds[0]

    @property
    def native_max_value(self) -> float:
        bounds = self.coordinator.data.get(f"{self._field}_bounds") or (0, 0)
        return bounds[1]

    async def async_set_native_value(self, value: float) -> None:
        key = "off_peak_power" if self._field == "off_peak_charge_power" else self._field
        await self.coordinator.async_set_eco(**{key: int(value)})


class DjiTimeoutNumber(DjiPowerEntity, NumberEntity):
    """Screen / device timeout in seconds (0 means never)."""

    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_native_step = 30
    _attr_native_min_value = 0
    _attr_native_max_value = 86400
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:monitor-off"

    def __init__(self, coordinator: DjiPowerCoordinator, field: str, name: str) -> None:
        super().__init__(coordinator, field)
        self._field = field
        self._attr_name = name

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.get(self._field)

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_display(**{self._field: int(value)})


class DjiLampBrightnessNumber(DjiPowerEntity, NumberEntity):
    """Lamp brightness."""

    _attr_name = "照明亮度"
    _attr_native_min_value = 10
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:brightness-6"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "lamp_brightness")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.get("lamp") is not None

    @property
    def native_value(self) -> float | None:
        lamp = self.coordinator.data.get("lamp") or {}
        return lamp.get("lamp_brightness")

    async def async_set_native_value(self, value: float) -> None:
        lamp = self.coordinator.data.get("lamp") or {}
        state = "on" if lamp.get("lamp_state") in ("on", "sos") else "off"
        await self.coordinator.async_set_lamp(state=state, brightness=int(value))


class DjiCarChargerNumber(DjiPowerEntity, NumberEntity):
    """One car-charger numeric setting."""

    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: DjiPowerCoordinator,
        identity: tuple[int, int, int],
        field: str,
        name: str,
        *,
        unit: str,
        step: float,
    ) -> None:
        super().__init__(coordinator, f"car_{identity[0]}_{identity[1]}_{field}")
        self._identity = identity
        self._field = field
        self._attr_name = name
        self._attr_native_unit_of_measurement = unit
        self._attr_native_step = step
        self._attr_icon = "mdi:car-electric"

    def _charger(self) -> dict[str, int] | None:
        for charger in self.coordinator.data.get("car_chargers") or []:
            if (
                charger["interface_type"], charger["seq"], charger["type"]
            ) == self._identity:
                return charger
        return None

    @property
    def available(self) -> bool:
        charger = self._charger()
        return super().available and charger is not None and charger.get("switch") == 1

    @property
    def native_value(self) -> float | None:
        charger = self._charger()
        if charger is None:
            return None
        scale = 100 if self._field.startswith("v_") else 1
        return charger.get(f"{self._field}_value", 0) / scale

    @property
    def native_min_value(self) -> float:
        charger = self._charger() or {}
        scale = 100 if self._field.startswith("v_") else 1
        return charger.get(f"{self._field}_min", 0) / scale

    @property
    def native_max_value(self) -> float:
        charger = self._charger() or {}
        scale = 100 if self._field.startswith("v_") else 1
        return charger.get(f"{self._field}_max", 0) / scale

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_car_charger(self._identity, **{self._number_key: value})

    @property
    def _number_key(self) -> str:
        return {
            "p_from_car": "recharge_power_w",
            "p_to_car": "charge_power_w",
            "v_from_car": "minimum_voltage_v",
            "v_to_car": "charge_voltage_v",
            "v_auto": "auto_voltage_v",
        }[self._field]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DjiPowerCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[NumberEntity] = [
        DjiChargeLimitNumber(coordinator, "recharge_limit", "充电上限"),
        DjiChargeLimitNumber(coordinator, "discharge_limit", "放电下限"),
        DjiReserveNumber(coordinator),
        DjiEcoPowerNumber(coordinator, "off_peak_charge_power", "谷时充电功率"),
        DjiEcoPowerNumber(coordinator, "recharge_power", "手动充电功率"),
        DjiEcoPowerNumber(coordinator, "discharge_power", "手动放电功率"),
        DjiTimeoutNumber(coordinator, "screen_timeout", "屏幕息屏时间"),
        DjiTimeoutNumber(coordinator, "device_timeout", "整机休眠时间"),
        DjiLampBrightnessNumber(coordinator),
    ]
    capabilities = {
        "recharge_limit": "charge_limit",
        "discharge_limit": "charge_limit",
        "reserve_level": "reserve",
        "eco_off_peak_charge_power": "eco",
        "eco_recharge_power": "eco",
        "eco_discharge_power": "eco",
        "lamp_brightness": "lamp",
    }
    for entity in entities:
        requirement = capabilities.get(entity._key)
        if requirement and not coordinator.capability(requirement):
            hide_by_default(entity)
    async_add_entities(entities)

    known: set[tuple[tuple[int, int, int], str]] = set()

    @callback
    def _add_dynamic() -> None:
        new_entities: list[NumberEntity] = []
        for charger in coordinator.data.get("car_chargers") or []:
            identity = (charger["interface_type"], charger["seq"], charger["type"])
            if charger["type"] not in (3, 4):
                continue
            for field, label, unit, step in (
                ("p_from_car", "车到电源功率", UnitOfPower.WATT, 1),
                ("p_to_car", "电源到车功率", UnitOfPower.WATT, 1),
                ("v_from_car", "车到电源电压", "V", 0.01),
                ("v_to_car", "电源到车电压", "V", 0.01),
                ("v_auto", "自动切换阈值电压", "V", 0.01),
            ):
                if (identity, field) in known:
                    continue
                known.add((identity, field))
                new_entities.append(
                    DjiCarChargerNumber(
                        coordinator, identity, field,
                        f"车载充电器 {identity[0]}-{identity[1]} {label}",
                        unit=unit, step=step,
                    )
                )
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_dynamic))
    _add_dynamic()
