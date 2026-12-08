"""Binary sensor for Power Outage Monitor."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from . import OutageTracker
from .const import DOMAIN, EVENT_OUTAGE

PULSE_SECONDS = 60
REFRESH_SECONDS = 30


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the binary sensor."""
    tracker: OutageTracker = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([OutageProblemBinarySensor(tracker)])


class OutageProblemBinarySensor(BinarySensorEntity):
    """Problem sensor that pulses ON for 60 s after each power outage."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "problem"
    _attr_has_entity_name = True
    _attr_icon = "mdi:power-plug-off"

    def __init__(self, tracker: OutageTracker) -> None:
        """Initialize the sensor."""
        self._tracker = tracker
        self._attr_unique_id = f"{tracker.entry.entry_id}_problem"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, tracker.entry.entry_id)},
            name=tracker.entry.title,
            manufacturer="superfactsheet",
            sw_version="1.4.1",
        )
        self._outage_until = 0.0

    async def async_added_to_hass(self) -> None:
        """Subscribe to tracker updates and refresh periodically."""
        self.async_on_remove(self._tracker.subscribe(self._refresh))
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                lambda now: self._refresh(),
                timedelta(seconds=REFRESH_SECONDS),
            )
        )
        self._refresh()

    @callback
    def _refresh(self, *_args) -> None:
        event = self._tracker.last_event(EVENT_OUTAGE)
        if event:
            try:
                detected = datetime.fromisoformat(event["detected_at"]).timestamp()
            except (KeyError, ValueError):
                detected = 0.0
            self._outage_until = max(self._outage_until, detected + PULSE_SECONDS)
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        """ON while the 60 s pulse after an outage is active."""
        return dt_util.utcnow().timestamp() < self._outage_until

    @property
    def extra_state_attributes(self) -> dict:
        """Expose counters and history."""
        last_outage = self._tracker.last_event(EVENT_OUTAGE)
        history = [
            {
                "type": event["type"],
                "detected_at": event["detected_at"],
                "boot_pc": event["boot_pc"],
                "boot_router": event["boot_router"],
                "start_estimate": event.get("start_estimate"),
                "end_estimate": event.get("end_estimate"),
                "duration_estimate_s": event.get("duration_estimate_s"),
                "confirmed_by": event.get("confirmed_by"),
            }
            for event in self._tracker.data["events"][:10]
        ]
        return {
            "total_coupures": self._tracker.data["outage_count"],
            "total_redemarrages_pc": self._tracker.data["pc_reboot_count"],
            "total_redemarrages_routeur": self._tracker.data["router_reboot_count"],
            "evenement_en_attente": self._tracker.data.get("pending") is not None,
            "derniere_coupure": last_outage["detected_at"] if last_outage else None,
            "derniere_coupure_boot_pc": last_outage["boot_pc"] if last_outage else None,
            "derniere_coupure_boot_routeur": (
                last_outage["boot_router"] if last_outage else None
            ),
            "derniere_coupure_debut": (
                last_outage.get("start_estimate") if last_outage else None
            ),
            "derniere_coupure_fin": (
                last_outage.get("end_estimate") if last_outage else None
            ),
            "derniere_coupure_confirmee": (
                last_outage.get("confirmed_by") if last_outage else None
            ),
            "historique": history,
        }
