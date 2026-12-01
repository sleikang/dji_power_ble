"""Select entities for DJI Power stations."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CAR_CHARGER_MODES, DOMAIN, RULE_ENERGY_SAVER, RULE_GRID_TIED
from .coordinator import DjiPowerCoordinator
from .entity import DjiPowerEntity, hide_by_default

MODE_LABELS = {
    "disabled": "关闭",
    "scheduled": "分时计划",
    "self_consumption": "自发自用",
    "time_of_use": "分时电价",
}
ADJUSTMENT_LABELS = {"automatic": "自动", "manual": "手动"}
UNIT_LABELS = {"celsius": "摄氏度", "fahrenheit": "华氏度"}
CHARGE_MODE_LABELS = {"auto": "自动", "recharge": "车给电源充电", "charge": "电源给车充电"}


class DjiEcoModeSelect(DjiPowerEntity, SelectEntity):
    """Energy Saver mode selector."""

    _attr_name = "节能模式"
    _attr_icon = "mdi:leaf"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "eco_mode")

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.supports("eco")
            and self.coordinator.supports(f"rule:{RULE_ENERGY_SAVER}")
        )

    @property
    def options(self) -> list[str]:
        data = self.coordinator.data
        options = ["disabled", "scheduled"]
        if RULE_GRID_TIED in (data.get("station_rules") or []):
            options += ["self_consumption", "time_of_use"]
        return options

    @property
    def current_option(self) -> str | None:
        return self.coordinator.data.get("energy_saver_mode")

    async def async_select_option(self, option: str) -> None:
        if option not in self.options:
            raise ValueError(f"unsupported energy saver mode {option}")
        await self.coordinator.async_set_eco(mode=option)


class DjiPowerAdjustmentSelect(DjiPowerEntity, SelectEntity):
    """Grid-tied power adjustment method."""

    _attr_name = "功率调节方式"
    _attr_icon = "mdi:tune"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "power_adjustment")

    @property
    def available(self) -> bool:
        if not super().available or not self.coordinator.supports("eco"):
            return False
        if not self.coordinator.supports(f"rule:{RULE_GRID_TIED}"):
            return False
        # A missing mode record must not hide the entity; any known mode other
        # than time-of-use genuinely has no power adjustment method.
        return self.coordinator.data.get("energy_saver_mode") in (None, "time_of_use")

    @property
    def options(self) -> list[str]:
        return ["automatic", "manual"]

    @property
    def current_option(self) -> str | None:
        return self.coordinator.data.get("power_adjustment")

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_eco(power_adjustment=option)


class DjiTemperatureUnitSelect(DjiPowerEntity, SelectEntity):
    """Display temperature unit."""

    _attr_name = "温度单位"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:thermometer"

    def __init__(self, coordinator: DjiPowerCoordinator) -> None:
        super().__init__(coordinator, "temperature_unit")

    @property
    def available(self) -> bool:
        # Only an explicitly unrecognised unit hides the selector; a missing
        # display record leaves the entity in place with an unknown value.
        return super().available and self.coordinator.data.get("temperature_unit") != "unknown"

    @property
    def options(self) -> list[str]:
        return list(UNIT_LABELS)

    @property
    def current_option(self) -> str | None:
        return self.coordinator.data.get("temperature_unit")

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_display(temperature_unit=option)


class DjiCarChargerModeSelect(DjiPowerEntity, SelectEntity):
    """Car charger operation mode."""

    _attr_name = "模式"
    _attr_icon = "mdi:swap-horizontal"

    def __init__(self, coordinator: DjiPowerCoordinator, identity: tuple[int, int, int]) -> None:
        super().__init__(coordinator, f"car_mode_{identity[0]}_{identity[1]}")
        self._identity = identity
        self._attr_name = f"车载充电器 {identity[0]}-{identity[1]} 模式"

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
    def options(self) -> list[str]:
        return list(CHARGE_MODE_LABELS)

    @property
    def current_option(self) -> str | None:
        charger = self._charger()
        return None if charger is None else CAR_CHARGER_MODES.get(charger.get("mode"))

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_car_charger(self._identity, mode=option)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DjiPowerCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SelectEntity] = [
        DjiEcoModeSelect(coordinator),
        DjiPowerAdjustmentSelect(coordinator),
        DjiTemperatureUnitSelect(coordinator),
    ]
    capabilities = {
        "eco_mode": "eco",
        "power_adjustment": "eco",
    }
    for entity in entities:
        requirement = capabilities.get(entity._key)
        if requirement and not coordinator.capability(requirement):
            hide_by_default(entity)
    async_add_entities(entities)

    known: set[tuple[int, int, int]] = set()

    @callback
    def _add_dynamic() -> None:
        new_entities = []
        for identity in sorted(coordinator.collect_car_chargers()):
            if identity in known or identity[2] not in (3, 4):
                continue
            known.add(identity)
            new_entities.append(DjiCarChargerModeSelect(coordinator, identity))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_dynamic))
    _add_dynamic()
