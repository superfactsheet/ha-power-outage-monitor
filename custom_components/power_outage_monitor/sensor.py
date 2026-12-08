"""Sensors for Power Outage Monitor."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import OutageTracker
from .const import DOMAIN, EVENT_OUTAGE


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors."""
    tracker: OutageTracker = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            LastOutageStartSensor(tracker),
            LastOutageDurationSensor(tracker),
            OutageCountSensor(tracker),
            PcRebootCountSensor(tracker),
            RouterRebootCountSensor(tracker),
        ]
    )


class _TrackerSensor(SensorEntity):
    """Base sensor that refreshes when the tracker changes."""

    _attr_has_entity_name = True

    def __init__(
        self, tracker: OutageTracker, translation_key: str, suffix: str, icon: str
    ) -> None:
        """Initialize the sensor."""
        self._tracker = tracker
        self._attr_translation_key = translation_key
        self._attr_unique_id = f"{tracker.entry.entry_id}_{suffix}"
        self._attr_icon = icon
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, tracker.entry.entry_id)},
            name=tracker.entry.title,
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to tracker updates."""
        self.async_on_remove(self._tracker.subscribe(self._refresh))

    @callback
    def _refresh(self, *_args) -> None:
        self.async_write_ha_state()


class LastOutageStartSensor(_TrackerSensor):
    """Start of the last power outage, from the mini PC information.

    The start is the last heartbeat HA recorded on the mini PC before the
    gap (persisted, frozen while the outage was pending confirmation).
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, tracker: OutageTracker) -> None:
        """Initialize the sensor."""
        super().__init__(tracker, "last_outage_start", "last_outage_start", "mdi:flash-off")

    @property
    def native_value(self) -> datetime | None:
        """Return the PC-based start of the last outage."""
        event = self._tracker.last_event(EVENT_OUTAGE)
        if not event:
            return None
        raw = event.get("start_estimate") or event["detected_at"]
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None


class LastOutageDurationSensor(_TrackerSensor):
    """Duration of the last power outage in minutes, from the mini PC information.

    The duration runs from the last PC heartbeat before the gap to the PC
    boot timestamp computed from the PC uptime sensor (power back).
    """

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, tracker: OutageTracker) -> None:
        """Initialize the sensor."""
        super().__init__(
            tracker, "last_outage_duration", "last_outage_duration", "mdi:timer-off"
        )

    @property
    def native_value(self) -> float | None:
        """Return the PC-based duration of the last outage in minutes."""
        event = self._tracker.last_event(EVENT_OUTAGE)
        if not event or event.get("duration_estimate_s") is None:
            return None
        return round(event["duration_estimate_s"] / 60, 1)


class OutageCountSensor(_TrackerSensor):
    """Total number of detected power outages."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, tracker: OutageTracker) -> None:
        """Initialize the sensor."""
        super().__init__(tracker, "outage_count", "outage_count", "mdi:flash-off")

    @property
    def native_value(self) -> int:
        """Return the outage count."""
        return self._tracker.data["outage_count"]


class PcRebootCountSensor(_TrackerSensor):
    """Total number of detected mini PC only reboots."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, tracker: OutageTracker) -> None:
        """Initialize the sensor."""
        super().__init__(tracker, "pc_reboot_count", "pc_reboot_count", "mdi:restart")

    @property
    def native_value(self) -> int:
        """Return the mini PC reboot count."""
        return self._tracker.data["pc_reboot_count"]


class RouterRebootCountSensor(_TrackerSensor):
    """Total number of detected router only reboots."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, tracker: OutageTracker) -> None:
        """Initialize the sensor."""
        super().__init__(
            tracker, "router_reboot_count", "router_reboot_count", "mdi:router-wireless"
        )

    @property
    def native_value(self) -> int:
        """Return the router reboot count."""
        return self._tracker.data["router_reboot_count"]
