"""Sensors for DJI Power stations."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, INTERFACE_TYPES
from .coordinator import DjiPowerCoordinator
from .entity import DjiPowerEntity


@dataclasses.dataclass(frozen=True, kw_only=True)
class DjiSensorDescription(SensorEntityDescription):
    """Sensor description with a value extractor."""

    value_fn: Callable[[dict[str, Any]], Any]


def _duration(state: dict[str, Any], time_type: int) -> int | None:
    value = state.get("duration_min")
    if state.get("time_type") != time_type or value is None:
        return None
    return value


def _accessory_input(state: dict[str, Any], form: str) -> int:
    total = 0
    for interface in state.get("interfaces") or []:
        for row in interface.get("accessory_inputs") or []:
            if row.get("form") == form:
                total += int(row.get("input_w") or 0)
    return total


SENSORS: tuple[DjiSensorDescription, ...] = (
    DjiSensorDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("battery_percent"),
    ),
    DjiSensorDescription(
        key="remaining_time",
        translation_key="remaining_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        icon="mdi:timer-outline",
        value_fn=lambda s: _duration(s, 2) or _duration(s, 0),
    ),
    DjiSensorDescription(
        key="recharging_time",
        translation_key="recharging_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        icon="mdi:battery-clock",
        value_fn=lambda s: _duration(s, 1),
    ),
    DjiSensorDescription(
        key="input_power",
        translation_key="input_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("input_total_w"),
    ),
    DjiSensorDescription(
        key="output_power",
        translation_key="output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("output_total_w"),
    ),
    DjiSensorDescription(
        key="charge_input_power",
        translation_key="charge_input_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("charge_input_w"),
    ),
    DjiSensorDescription(
        key="ac_output_power",
        translation_key="ac_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("ac_output_w"),
    ),
    DjiSensorDescription(
        key="usb_a_output_power",
        translation_key="usb_a_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("usb_a_output_w"),
    ),
    DjiSensorDescription(
        key="usb_c_output_power",
        translation_key="usb_c_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("usb_c_output_w"),
    ),
    DjiSensorDescription(
        key="sdc_output_power",
        translation_key="sdc_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("sdc_output_w"),
    ),
    DjiSensorDescription(
        key="sdc_lite_output_power",
        translation_key="sdc_lite_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("sdc_lite_output_w"),
    ),
    DjiSensorDescription(
        key="cigarette_output_power",
        translation_key="cigarette_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("cigarette_output_w"),
    ),
    DjiSensorDescription(
        key="xt60_output_power",
        translation_key="xt60_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("xt60_output_w"),
    ),
    DjiSensorDescription(
        key="grid_output_power",
        translation_key="grid_output_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.get("grid_output_w"),
    ),
    DjiSensorDescription(
        key="solar_input_power",
        translation_key="solar_input_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:solar-power",
        value_fn=lambda s: _accessory_input(s, "solar"),
    ),
    DjiSensorDescription(
        key="car_input_power",
        translation_key="car_input_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:car-electric",
        value_fn=lambda s: _accessory_input(s, "car"),
    ),
    DjiSensorDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("temperature"),
    ),
    DjiSensorDescription(
        key="battery_cycle_count",
        translation_key="battery_cycle_count",
        icon="mdi:battery-sync",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("battery_cycle_count"),
    ),
    DjiSensorDescription(
        key="capacity",
        translation_key="capacity",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("capacity_wh"),
    ),
    DjiSensorDescription(
        key="firmware",
        translation_key="firmware",
        icon="mdi:chip",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("firmware"),
    ),
    DjiSensorDescription(
        key="dongle_firmware",
        translation_key="dongle_firmware",
        icon="mdi:wifi",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("dongle_firmware"),
    ),
    DjiSensorDescription(
        key="timezone_offset",
        translation_key="timezone_offset",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.get("timezone_offset"),
    ),
    DjiSensorDescription(
        key="station_rules",
        translation_key="station_rules",
        icon="mdi:format-list-numbered",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: len(s["station_rules"]) if s.get("station_rules") is not None else None,
    ),
    DjiSensorDescription(
        key="meter_phase",
        translation_key="meter_phase",
        icon="mdi:meter-electric",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.get("meter_phase"),
    ),
)


class DjiSensor(DjiPowerEntity, SensorEntity):
    """Description driven sensor."""

    entity_description: DjiSensorDescription

    def __init__(self, coordinator: DjiPowerCoordinator, description: DjiSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._attr_translation_key = description.translation_key

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data or {})

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key == "station_rules":
            return {"rules": self.coordinator.data.get("station_rules")}
        return None


class DjiExpansionPackSensor(DjiPowerEntity, SensorEntity):
    """Battery/cycle/temperature sensors for one expansion pack.

    The entity stays registered even while the pack is unplugged (the pack
    list is empty then); only the link state decides availability and a
    detached pack simply reports unknown.
    """

    _attr_has_entity_name = False

    def __init__(
        self,
        coordinator: DjiPowerCoordinator,
        serial: str,
        seq: int,
        field: str,
        name: str,
        *,
        device_class: SensorDeviceClass | None = None,
        unit: str | None = None,
    ) -> None:
        super().__init__(coordinator, f"pack_{serial}_{field}")
        self._serial = serial
        self._seq = seq
        self._field = field
        self._attr_name = name
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        self._attr_state_class = SensorStateClass.MEASUREMENT

    def _pack(self) -> dict[str, Any] | None:
        for pack in self.coordinator.data.get("expansion_batteries") or []:
            if pack.get("serial_number") == self._serial:
                return pack
        return None

    @property
    def native_value(self) -> Any:
        pack = self._pack()
        return None if pack is None else pack.get(self._field)


class DjiPortSensor(DjiPowerEntity, SensorEntity):
    """Per-port power sensor created from telemetry."""

    _attr_has_entity_name = False
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: DjiPowerCoordinator, type_name: str, seq: int, direction: str) -> None:
        super().__init__(coordinator, f"port_{type_name}_{seq}_{direction}")
        self._type = type_name
        self._seq = seq
        self._direction = direction
        self._attr_name = f"{type_name.upper()} 口{seq} {'输出' if direction == 'output' else '输入'}功率"

    @property
    def native_value(self) -> Any:
        for interface in self.coordinator.data.get("interfaces") or []:
            if interface.get("type") == self._type and interface.get("seq") == self._seq:
                return interface.get(f"{self._direction}_w")
        # The port exists whether or not the station mentions it in the
        # current telemetry frame; a missing row means nothing is flowing.
        return 0


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DjiPowerCoordinator = hass.data[DOMAIN][entry.entry_id]
    # Ports physically exist even when nothing is plugged in, so every
    # description is created; idle ports simply report 0 W.
    async_add_entities([DjiSensor(coordinator, desc) for desc in SENSORS])

    known_packs: set[str] = set()
    known_ports: set[tuple[int, int]] = set()

    @callback
    def _add_dynamic() -> None:
        new_entities: list[SensorEntity] = []
        # collect_packs/collect_ports merge live data with the persisted
        # inventory, so entities come back after a restart even when the
        # station currently reports no load on the port.
        for serial, seq in coordinator.collect_packs().items():
            if serial in known_packs:
                continue
            known_packs.add(serial)
            label = f"加电包{seq}"
            new_entities += [
                DjiExpansionPackSensor(
                    coordinator, serial, seq, "battery_percent",
                    f"{label} 电量", device_class=SensorDeviceClass.BATTERY, unit=PERCENTAGE,
                ),
                DjiExpansionPackSensor(
                    coordinator, serial, seq, "temperature",
                    f"{label} 温度", device_class=SensorDeviceClass.TEMPERATURE,
                    unit=UnitOfTemperature.CELSIUS,
                ),
                DjiExpansionPackSensor(
                    coordinator, serial, seq, "cycle_count", f"{label} 循环次数",
                ),
                DjiExpansionPackSensor(
                    coordinator, serial, seq, "rated_capacity_wh", f"{label} 额定容量",
                    device_class=SensorDeviceClass.ENERGY_STORAGE, unit=UnitOfEnergy.WATT_HOUR,
                ),
                DjiExpansionPackSensor(
                    coordinator, serial, seq, "firmware", f"{label} 固件",
                ),
            ]
        for code, seq in sorted(coordinator.collect_ports()):
            if (code, seq) in known_ports:
                continue
            type_name = INTERFACE_TYPES.get(code)
            if not type_name or type_name == "unknown":
                continue
            known_ports.add((code, seq))
            for direction in ("output", "input"):
                new_entities.append(DjiPortSensor(coordinator, type_name, seq, direction))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_dynamic))
    _add_dynamic()
