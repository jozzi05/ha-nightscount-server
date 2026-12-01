"""Nightscout sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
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
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import ATTR_DIRECTION, ATTR_RAW_MGDL, DOMAIN
from .coordinator import NightscoutCoordinator
from .parsers import PREDICTION_HORIZON_MIN, NightscoutData, Prediction

PARALLEL_UPDATES = 0

MMOL_UNIT = "mmol/L"

ValueFn = Callable[[NightscoutData], StateType | datetime]
AttrFn = Callable[[NightscoutData], dict[str, Any]]


class UnitKind(StrEnum):
    """How a sensor's unit / precision follows the Nightscout display unit."""

    FIXED = "fixed"
    GLUCOSE = "glucose"  # mg/dL or mmol/L
    DELTA = "delta"  # like glucose, one more decimal
    ISF = "isf"  # glucose unit per U


@dataclass(frozen=True, kw_only=True)
class NightscoutSensorEntityDescription(SensorEntityDescription):
    """Sensor description with its value / attribute accessors."""

    value_fn: ValueFn
    attr_fn: AttrFn | None = None
    unit_kind: UnitKind = UnitKind.FIXED
    # Stay available with state "unknown" when there is no value, because
    # "nothing" is meaningful (no temporary target running).
    always_available: bool = False


def _glucose_device_class() -> SensorDeviceClass | None:
    """Return glucose device class when supported by this Home Assistant version."""
    return getattr(SensorDeviceClass, "BLOOD_GLUCOSE_CONCENTRATION", None)


def _without_none(attrs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in attrs.items() if v is not None}


def _prediction_attrs(pred: Prediction | None, *, low: bool) -> dict[str, Any]:
    if pred is None:
        return {}
    return {
        "in_minutes": pred.low_in_minutes if low else pred.high_in_minutes,
        "curve": pred.low_curve if low else pred.high_curve,
        "horizon_minutes": PREDICTION_HORIZON_MIN,
        "curves": list(pred.curves),
    }


def _basal_attrs(d: NightscoutData) -> dict[str, Any]:
    if d.basal.temp_active is None:
        return {}
    return {"temp_basal_active": d.basal.temp_active, "source": d.basal.source}


def _temp_target_attrs(d: NightscoutData) -> dict[str, Any]:
    tt = d.treatments.temp_target
    if tt is None:
        return {"active": False}
    return _without_none(
        {
            "active": True,
            "kind": tt.kind,
            "target_bottom": tt.target_bottom,
            "target_top": tt.target_top,
            "reason": tt.reason,
            "started_at": tt.started_at,
            "ends_at": tt.ends_at,
            "insulin_needs_scale_factor": tt.insulin_needs_scale_factor,
        }
    )


def _profile_attrs(d: NightscoutData) -> dict[str, Any]:
    return _without_none(
        {"percentage": d.profile.percentage, "timeshift_hours": d.profile.timeshift_hours}
    )


# Nightscout trend directions -> enum states (translated in en.json).
TREND_STATES: dict[str, str] = {
    "TripleUp": "triple_up",
    "DoubleUp": "double_up",
    "SingleUp": "single_up",
    "FortyFiveUp": "forty_five_up",
    "Flat": "flat",
    "FortyFiveDown": "forty_five_down",
    "SingleDown": "single_down",
    "DoubleDown": "double_down",
    "TripleDown": "triple_down",
    "NONE": "none",
    "NOT COMPUTABLE": "not_computable",
    "RATE OUT OF RANGE": "rate_out_of_range",
}


def _last_bolus_attrs(d: NightscoutData) -> dict[str, Any]:
    b = d.treatments.last_bolus
    if b is None:
        return {}
    return _without_none({"event_type": b.event_type, "bolus_type": b.bolus_type, "at": b.at})


def _last_carbs_attrs(d: NightscoutData) -> dict[str, Any]:
    c = d.treatments.last_carbs
    return _without_none({"event_type": c.event_type, "at": c.at}) if c else {}


def _announcement_attrs(d: NightscoutData) -> dict[str, Any]:
    a = d.treatments.announcement
    return _without_none({"at": a.at, "entered_by": a.entered_by}) if a else {}


def _uploader_attrs(d: NightscoutData) -> dict[str, Any]:
    dev = d.devices
    return _without_none(
        {"charging": dev.uploader_charging, "device": dev.uploader_device, "app": dev.uploader_app}
    )


_M = SensorStateClass.MEASUREMENT
_TS = SensorDeviceClass.TIMESTAMP
_DIAG = EntityCategory.DIAGNOSTIC
_U = "U"
Desc = NightscoutSensorEntityDescription

SENSORS: tuple[NightscoutSensorEntityDescription, ...] = (
    # --- Glucose
    Desc(
        key="glucose",
        state_class=_M,
        device_class=_glucose_device_class(),
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.cgm.glucose,
        attr_fn=lambda d: _without_none(
            {ATTR_DIRECTION: d.cgm.direction, ATTR_RAW_MGDL: d.cgm.raw_mgdl}
        ),
    ),
    Desc(key="delta", state_class=_M, unit_kind=UnitKind.DELTA, value_fn=lambda d: d.cgm.delta),
    Desc(
        key="trend",
        device_class=SensorDeviceClass.ENUM,
        options=list(TREND_STATES.values()),
        value_fn=lambda d: TREND_STATES.get(d.cgm.direction or ""),
    ),
    Desc(
        key="last_reading",
        device_class=_TS,
        value_fn=lambda d: d.cgm.last_reading_at,
        attr_fn=lambda d: _without_none({"stale": d.cgm.stale, "status_code": d.cgm.status_code}),
    ),
    Desc(
        key="cgm_device",
        entity_registry_enabled_default=False,
        entity_category=_DIAG,
        value_fn=lambda d: d.cgm.device,
    ),
    # --- Insulin / carbs on board
    Desc(
        key="iob",
        native_unit_of_measurement=_U,
        suggested_display_precision=2,
        state_class=_M,
        value_fn=lambda d: d.iob.total,
    ),
    Desc(
        key="iob_bolus",
        native_unit_of_measurement=_U,
        suggested_display_precision=2,
        state_class=_M,
        value_fn=lambda d: d.iob.bolus,
    ),
    Desc(
        key="iob_basal",
        native_unit_of_measurement=_U,
        suggested_display_precision=2,
        state_class=_M,
        value_fn=lambda d: d.iob.basal,
    ),
    Desc(
        key="cob",
        native_unit_of_measurement="g",
        suggested_display_precision=1,
        state_class=_M,
        value_fn=lambda d: d.cob,
    ),
    # --- Loop / algorithm
    Desc(
        key="loop_last_run",
        device_class=_TS,
        value_fn=lambda d: d.loop.last_run,
        attr_fn=lambda d: _without_none(
            {"stale": d.loop.stale, "algorithm": d.loop.algorithm, "reason": d.loop.reason}
        ),
    ),
    Desc(
        key="eventual_bg",
        state_class=_M,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.loop.eventual_bg,
    ),
    Desc(
        key="predicted_min",
        state_class=_M,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.loop.predicted_low,
        attr_fn=lambda d: _prediction_attrs(d.loop.prediction, low=True),
    ),
    Desc(
        key="predicted_max",
        state_class=_M,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.loop.predicted_high,
        attr_fn=lambda d: _prediction_attrs(d.loop.prediction, low=False),
    ),
    Desc(
        key="insulin_required",
        native_unit_of_measurement=_U,
        suggested_display_precision=2,
        state_class=_M,
        value_fn=lambda d: d.loop.insulin_required,
    ),
    Desc(
        key="sensitivity_ratio",
        suggested_display_precision=2,
        state_class=_M,
        value_fn=lambda d: d.loop.sensitivity_ratio,
    ),
    Desc(
        key="algorithm_isf",
        suggested_display_precision=1,
        state_class=_M,
        unit_kind=UnitKind.ISF,
        value_fn=lambda d: d.loop.isf,
    ),
    Desc(
        key="algorithm_target",
        state_class=_M,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.loop.target,
    ),
    # --- Basal
    Desc(
        key="basal_current",
        native_unit_of_measurement="U/h",
        suggested_display_precision=2,
        state_class=_M,
        value_fn=lambda d: d.basal.current,
        attr_fn=_basal_attrs,
    ),
    Desc(
        key="basal_scheduled",
        native_unit_of_measurement="U/h",
        suggested_display_precision=2,
        state_class=_M,
        value_fn=lambda d: d.basal.scheduled,
    ),
    Desc(
        key="temp_basal_remaining",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=_M,
        value_fn=lambda d: d.basal.temp_remaining,
    ),
    # --- Profile (scheduled now)
    Desc(key="active_profile", value_fn=lambda d: d.active_profile, attr_fn=_profile_attrs),
    Desc(
        key="profile_isf",
        suggested_display_precision=1,
        unit_kind=UnitKind.ISF,
        value_fn=lambda d: d.profile.isf,
    ),
    Desc(
        key="profile_carb_ratio",
        native_unit_of_measurement="g/U",
        suggested_display_precision=1,
        value_fn=lambda d: d.profile.carb_ratio,
    ),
    Desc(
        key="profile_target_low",
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.profile.target_low,
    ),
    Desc(
        key="profile_target_high",
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.profile.target_high,
    ),
    Desc(
        key="profile_dia",
        entity_registry_enabled_default=False,
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=_DIAG,
        value_fn=lambda d: d.profile.dia,
    ),
    Desc(
        key="temp_target",
        unit_kind=UnitKind.GLUCOSE,
        always_available=True,
        value_fn=lambda d: d.treatments.temp_target.value if d.treatments.temp_target else None,
        attr_fn=_temp_target_attrs,
    ),
    # --- Treatments
    Desc(
        key="last_bolus",
        native_unit_of_measurement=_U,
        suggested_display_precision=2,
        value_fn=lambda d: d.treatments.last_bolus.amount if d.treatments.last_bolus else None,
        attr_fn=_last_bolus_attrs,
    ),
    Desc(
        key="last_bolus_at",
        device_class=_TS,
        value_fn=lambda d: d.treatments.last_bolus.at if d.treatments.last_bolus else None,
    ),
    Desc(
        key="last_carbs",
        native_unit_of_measurement="g",
        value_fn=lambda d: d.treatments.last_carbs.amount if d.treatments.last_carbs else None,
        attr_fn=_last_carbs_attrs,
    ),
    Desc(
        key="last_carbs_at",
        device_class=_TS,
        value_fn=lambda d: d.treatments.last_carbs.at if d.treatments.last_carbs else None,
    ),
    Desc(
        key="last_announcement",
        value_fn=lambda d: d.treatments.announcement.text if d.treatments.announcement else None,
        attr_fn=_announcement_attrs,
    ),
    # --- Device changes
    Desc(
        key="cannula_changed",
        device_class=_TS,
        value_fn=lambda d: d.treatments.cannula_changed_at,
    ),
    Desc(
        key="sensor_started",
        device_class=_TS,
        value_fn=lambda d: d.treatments.sensor_started_at,
    ),
    Desc(
        key="insulin_changed",
        device_class=_TS,
        value_fn=lambda d: d.treatments.insulin_changed_at,
    ),
    Desc(
        key="pump_battery_changed",
        device_class=_TS,
        value_fn=lambda d: d.treatments.pump_battery_changed_at,
    ),
    # --- Devices
    Desc(
        key="reservoir",
        native_unit_of_measurement=_U,
        suggested_display_precision=1,
        state_class=_M,
        value_fn=lambda d: d.devices.reservoir,
    ),
    Desc(
        key="pump_battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=_M,
        value_fn=lambda d: d.devices.pump_battery,
    ),
    Desc(
        key="uploader_battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=_M,
        value_fn=lambda d: d.devices.uploader_battery,
        attr_fn=_uploader_attrs,
    ),
    Desc(
        key="pump_status",
        entity_registry_enabled_default=False,
        entity_category=_DIAG,
        value_fn=lambda d: d.devices.pump_status,
    ),
    # --- Nightscout thresholds
    Desc(
        key="threshold_low",
        entity_registry_enabled_default=False,
        entity_category=_DIAG,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.thresholds.low,
    ),
    Desc(
        key="threshold_target_low",
        entity_registry_enabled_default=False,
        entity_category=_DIAG,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.thresholds.target_low,
    ),
    Desc(
        key="threshold_target_high",
        entity_registry_enabled_default=False,
        entity_category=_DIAG,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.thresholds.target_high,
    ),
    Desc(
        key="threshold_high",
        entity_registry_enabled_default=False,
        entity_category=_DIAG,
        unit_kind=UnitKind.GLUCOSE,
        value_fn=lambda d: d.thresholds.high,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Nightscout sensors."""
    coordinator: NightscoutCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(NightscoutSensor(coordinator, entry, desc) for desc in SENSORS)


class NightscoutSensor(CoordinatorEntity[NightscoutCoordinator], SensorEntity):
    """Representation of a Nightscout sensor."""

    entity_description: NightscoutSensorEntityDescription
    _attr_has_entity_name = True
    # These change with every reading / loop run and are only useful live.
    _unrecorded_attributes = frozenset({"reason", "in_minutes", "curve", "curves", "raw_mgdl"})

    def __init__(
        self,
        coordinator: NightscoutCoordinator,
        entry: ConfigEntry,
        description: NightscoutSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._config_entry = entry
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        # The friendly name comes from translations (``translation_key``).
        self._attr_translation_key = description.key
        # Keep the short entity_id (``sensor.<title>_<key>``) that earlier
        # versions produced when the key was used as the name; existing
        # installs keep theirs through the entity registry anyway.
        self.entity_id = f"sensor.{slugify(f'{entry.title} {description.key}')}"

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Units follow the Nightscout display unit for glucose-valued sensors."""
        data = self.coordinator.data
        kind = self.entity_description.unit_kind
        if data is None or kind == UnitKind.FIXED:
            return self.entity_description.native_unit_of_measurement
        if kind == UnitKind.ISF:
            return f"{data.glucose_unit}/U"
        return data.glucose_unit

    @property
    def suggested_display_precision(self) -> int | None:
        """Precision follows the display unit for glucose-valued sensors."""
        data = self.coordinator.data
        kind = self.entity_description.unit_kind
        if data is None or kind == UnitKind.FIXED:
            return self.entity_description.suggested_display_precision
        mmol = data.glucose_unit == MMOL_UNIT
        if kind in (UnitKind.DELTA, UnitKind.ISF):
            return 2 if mmol else 1
        return 1 if mmol else 0

    @property
    def native_value(self) -> StateType | datetime:
        """Return sensor state."""
        data = self.coordinator.data
        return None if data is None else self.entity_description.value_fn(data)

    @property
    def available(self) -> bool:
        """Available when the last poll worked and Nightscout has this value.

        A failed poll makes everything unavailable instead of showing the last
        values as current (``CoordinatorEntity.available``).
        """
        if not super().available:
            return False
        data = self.coordinator.data
        if data is None:
            return False
        if self.entity_description.always_available:
            return True
        return self.entity_description.value_fn(data) is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Per-sensor details (direction, prediction timing, uploader info...)."""
        data = self.coordinator.data
        attr_fn = self.entity_description.attr_fn
        if data is None or attr_fn is None:
            return {}
        return attr_fn(data)

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        version = self.coordinator.data.nightscout_version if self.coordinator.data else None
        return DeviceInfo(
            identifiers={(DOMAIN, self._config_entry.entry_id)},
            name=self._config_entry.title,
            manufacturer="Nightscout",
            model="Nightscout",
            sw_version=version,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=self.coordinator.base_url,
        )
