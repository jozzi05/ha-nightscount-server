"""Nightscout sensors."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_DIRECTION, ATTR_RAW_MGDL, DOMAIN
from .coordinator import NightscoutCoordinator
from .parsers import NightscoutData

PARALLEL_UPDATES = 0


def _glucose_device_class() -> SensorDeviceClass | None:
    """Return glucose device class when supported by this Home Assistant version."""
    return getattr(SensorDeviceClass, "BLOOD_GLUCOSE_CONCENTRATION", None)


GLUCOSE_DESCRIPTION = SensorEntityDescription(
    key="glucose",
    translation_key="glucose",
    state_class=SensorStateClass.MEASUREMENT,
    device_class=_glucose_device_class(),
)

DELTA_DESCRIPTION = SensorEntityDescription(
    key="delta",
    translation_key="delta",
    state_class=SensorStateClass.MEASUREMENT,
)

IOB_DESCRIPTION = SensorEntityDescription(
    key="iob",
    translation_key="iob",
    native_unit_of_measurement="U",
    suggested_display_precision=2,
    state_class=SensorStateClass.MEASUREMENT,
)

COB_DESCRIPTION = SensorEntityDescription(
    key="cob",
    translation_key="cob",
    native_unit_of_measurement="g",
    suggested_display_precision=1,
    state_class=SensorStateClass.MEASUREMENT,
)

LAST_READING_DESCRIPTION = SensorEntityDescription(
    key="last_reading",
    translation_key="last_reading",
    device_class=SensorDeviceClass.TIMESTAMP,
)

PROFILE_DESCRIPTION = SensorEntityDescription(
    key="active_profile",
    translation_key="active_profile",
)

RESERVOIR_DESCRIPTION = SensorEntityDescription(
    key="reservoir",
    translation_key="reservoir",
    native_unit_of_measurement="U",
    suggested_display_precision=1,
    state_class=SensorStateClass.MEASUREMENT,
)

PUMP_BATTERY_DESCRIPTION = SensorEntityDescription(
    key="pump_battery",
    translation_key="pump_battery",
    native_unit_of_measurement="%",
    state_class=SensorStateClass.MEASUREMENT,
)

CANNULA_DESCRIPTION = SensorEntityDescription(
    key="cannula_changed",
    translation_key="cannula_changed",
    device_class=SensorDeviceClass.TIMESTAMP,
)

SENSOR_STARTED_DESCRIPTION = SensorEntityDescription(
    key="sensor_started",
    translation_key="sensor_started",
    device_class=SensorDeviceClass.TIMESTAMP,
)


# --- Extended sensors (values in NightscoutData.values) --------------------

# Keys whose value is a glucose value in the Nightscout display unit.
GLUCOSE_VALUE_KEYS = frozenset(
    {
        "eventual_bg",
        "predicted_min",
        "predicted_max",
        "algorithm_target",
        "profile_target_low",
        "profile_target_high",
        "temp_target",
        "threshold_low",
        "threshold_target_low",
        "threshold_target_high",
        "threshold_high",
    }
)
# Keys in glucose unit per unit of insulin.
ISF_KEYS = frozenset({"algorithm_isf", "profile_isf"})
# Keys that stay available (state unknown) when there is no value, because "none"
# is meaningful (no temp target running).
ALWAYS_AVAILABLE_KEYS = frozenset({"temp_target"})

_M = SensorStateClass.MEASUREMENT
_TS = SensorDeviceClass.TIMESTAMP
_DIAG = EntityCategory.DIAGNOSTIC

EXTENDED_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    # IOB split (total stays on the existing ``iob`` sensor)
    SensorEntityDescription(key="iob_bolus", translation_key="iob_bolus", native_unit_of_measurement="U", suggested_display_precision=2, state_class=_M),
    SensorEntityDescription(key="iob_basal", translation_key="iob_basal", native_unit_of_measurement="U", suggested_display_precision=2, state_class=_M),
    # CGM
    SensorEntityDescription(key="trend", translation_key="trend"),
    SensorEntityDescription(key="cgm_device", translation_key="cgm_device", entity_category=_DIAG),
    # Loop / algorithm
    SensorEntityDescription(key="loop_last_run", translation_key="loop_last_run", device_class=_TS),
    SensorEntityDescription(key="eventual_bg", translation_key="eventual_bg", state_class=_M),
    SensorEntityDescription(key="predicted_min", translation_key="predicted_min", state_class=_M),
    SensorEntityDescription(key="predicted_max", translation_key="predicted_max", state_class=_M),
    SensorEntityDescription(key="insulin_required", translation_key="insulin_required", native_unit_of_measurement="U", suggested_display_precision=2, state_class=_M),
    SensorEntityDescription(key="sensitivity_ratio", translation_key="sensitivity_ratio", suggested_display_precision=2, state_class=_M),
    SensorEntityDescription(key="algorithm_isf", translation_key="algorithm_isf", suggested_display_precision=1, state_class=_M),
    SensorEntityDescription(key="algorithm_target", translation_key="algorithm_target", state_class=_M),
    # Basal
    SensorEntityDescription(key="basal_current", translation_key="basal_current", native_unit_of_measurement="U/h", suggested_display_precision=2, state_class=_M),
    SensorEntityDescription(key="basal_scheduled", translation_key="basal_scheduled", native_unit_of_measurement="U/h", suggested_display_precision=2, state_class=_M),
    SensorEntityDescription(key="temp_basal_remaining", translation_key="temp_basal_remaining", native_unit_of_measurement=UnitOfTime.MINUTES, device_class=SensorDeviceClass.DURATION, state_class=_M),
    # Profile (scheduled now)
    SensorEntityDescription(key="profile_isf", translation_key="profile_isf", suggested_display_precision=1),
    SensorEntityDescription(key="profile_carb_ratio", translation_key="profile_carb_ratio", native_unit_of_measurement="g/U", suggested_display_precision=1),
    SensorEntityDescription(key="profile_target_low", translation_key="profile_target_low"),
    SensorEntityDescription(key="profile_target_high", translation_key="profile_target_high"),
    SensorEntityDescription(key="profile_dia", translation_key="profile_dia", native_unit_of_measurement=UnitOfTime.HOURS, entity_category=_DIAG),
    SensorEntityDescription(key="temp_target", translation_key="temp_target"),
    # Treatments
    SensorEntityDescription(key="last_bolus", translation_key="last_bolus", native_unit_of_measurement="U", suggested_display_precision=2),
    SensorEntityDescription(key="last_bolus_at", translation_key="last_bolus_at", device_class=_TS),
    SensorEntityDescription(key="last_carbs", translation_key="last_carbs", native_unit_of_measurement="g"),
    SensorEntityDescription(key="last_carbs_at", translation_key="last_carbs_at", device_class=_TS),
    SensorEntityDescription(key="insulin_changed", translation_key="insulin_changed", device_class=_TS),
    SensorEntityDescription(key="pump_battery_changed", translation_key="pump_battery_changed", device_class=_TS),
    SensorEntityDescription(key="last_announcement", translation_key="last_announcement"),
    # Devices
    SensorEntityDescription(key="uploader_battery", translation_key="uploader_battery", native_unit_of_measurement=PERCENTAGE, device_class=SensorDeviceClass.BATTERY, state_class=_M),
    SensorEntityDescription(key="pump_status", translation_key="pump_status", entity_category=_DIAG),
    # Nightscout thresholds
    SensorEntityDescription(key="threshold_low", translation_key="threshold_low", entity_category=_DIAG),
    SensorEntityDescription(key="threshold_target_low", translation_key="threshold_target_low", entity_category=_DIAG),
    SensorEntityDescription(key="threshold_target_high", translation_key="threshold_target_high", entity_category=_DIAG),
    SensorEntityDescription(key="threshold_high", translation_key="threshold_high", entity_category=_DIAG),
)


def _extended_value_fn(key: str) -> Callable[[NightscoutData], StateType | datetime]:
    return lambda d: d.values.get(key)


def _extended_avail_fn(key: str) -> Callable[[NightscoutData], bool]:
    if key in ALWAYS_AVAILABLE_KEYS:
        return lambda d: True
    return lambda d: d.values.get(key) is not None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Nightscout sensors."""
    coordinator: NightscoutCoordinator = hass.data[DOMAIN][entry.entry_id]

    specs: list[
        tuple[
            SensorEntityDescription,
            Callable[[NightscoutData], StateType | datetime],
            Callable[[NightscoutData], bool],
        ]
    ] = [
        (GLUCOSE_DESCRIPTION, lambda d: d.glucose, lambda d: d.glucose is not None),
        (DELTA_DESCRIPTION, lambda d: d.delta, lambda d: d.delta is not None),
        (IOB_DESCRIPTION, lambda d: d.iob, lambda d: d.iob is not None),
        (COB_DESCRIPTION, lambda d: d.cob, lambda d: d.cob is not None),
        (
            LAST_READING_DESCRIPTION,
            lambda d: d.last_reading_at,
            lambda d: d.last_reading_at is not None,
        ),
        (
            PROFILE_DESCRIPTION,
            lambda d: d.active_profile,
            lambda d: d.active_profile is not None,
        ),
        (RESERVOIR_DESCRIPTION, lambda d: d.reservoir, lambda d: d.reservoir is not None),
        (
            PUMP_BATTERY_DESCRIPTION,
            lambda d: d.pump_battery_percent,
            lambda d: d.pump_battery_percent is not None,
        ),
        (
            CANNULA_DESCRIPTION,
            lambda d: d.cannula_changed_at,
            lambda d: d.cannula_changed_at is not None,
        ),
        (
            SENSOR_STARTED_DESCRIPTION,
            lambda d: d.sensor_started_at,
            lambda d: d.sensor_started_at is not None,
        ),
    ]

    specs.extend(
        (desc, _extended_value_fn(desc.key), _extended_avail_fn(desc.key))
        for desc in EXTENDED_DESCRIPTIONS
    )

    async_add_entities(
        NightscoutSensor(coordinator, entry, desc, value_fn, avail_fn)
        for desc, value_fn, avail_fn in specs
    )


class NightscoutSensor(CoordinatorEntity[NightscoutCoordinator], SensorEntity):
    """Representation of a Nightscout sensor."""

    _attr_has_entity_name = True
    # The algorithm's reason text changes every loop run; keep it out of history.
    _unrecorded_attributes = frozenset({"reason"})

    def __init__(
        self,
        coordinator: NightscoutCoordinator,
        entry: ConfigEntry,
        description: SensorEntityDescription,
        value_fn: Callable[[NightscoutData], StateType | datetime],
        available_fn: Callable[[NightscoutData], bool],
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._config_entry = entry
        self._value_fn = value_fn
        self._available_fn = available_fn
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        # Short slug (e.g. `_iob`) for entity_id; translation_key still drives UI labels.
        self._attr_name = description.key

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Dynamic units for glucose-related sensors."""
        data = self.coordinator.data
        if data is None:
            return self.entity_description.native_unit_of_measurement
        key = self.entity_description.key
        if key in ("glucose", "delta") or key in GLUCOSE_VALUE_KEYS:
            return data.glucose_unit
        if key in ISF_KEYS:
            return f"{data.glucose_unit}/U"
        return self.entity_description.native_unit_of_measurement

    @property
    def suggested_display_precision(self) -> int | None:
        """Precision for glucose vs mg/dL."""
        data = self.coordinator.data
        if data is None:
            return self.entity_description.suggested_display_precision
        key = self.entity_description.key
        if key == "glucose":
            return 1 if data.glucose_unit == "mmol/L" else 0
        if key == "delta":
            return 2 if data.glucose_unit == "mmol/L" else 1
        if key in GLUCOSE_VALUE_KEYS:
            return 1 if data.glucose_unit == "mmol/L" else 0
        return self.entity_description.suggested_display_precision

    @property
    def native_value(self) -> StateType | datetime:
        """Return sensor state."""
        data = self.coordinator.data
        if data is None:
            return None
        return self._value_fn(data)

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        data = self.coordinator.data
        if data is None:
            return False
        return self._available_fn(data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Extra attributes (glucose direction / raw value, or per-sensor details)."""
        data = self.coordinator.data
        if data is None:
            return {}
        if self.entity_description.key != "glucose":
            return dict(data.attributes.get(self.entity_description.key, {}))
        attrs: dict[str, Any] = {}
        if data.direction:
            attrs[ATTR_DIRECTION] = data.direction
        if data.raw_mgdl is not None:
            attrs[ATTR_RAW_MGDL] = data.raw_mgdl
        return attrs

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        version = None
        if self.coordinator.data and self.coordinator.data.nightscout_version:
            version = self.coordinator.data.nightscout_version
        return DeviceInfo(
            identifiers={(DOMAIN, self._config_entry.entry_id)},
            name=self._config_entry.title,
            manufacturer="Nightscout",
            model=version or "Nightscout",
            configuration_url=self.coordinator.base_url,
        )
