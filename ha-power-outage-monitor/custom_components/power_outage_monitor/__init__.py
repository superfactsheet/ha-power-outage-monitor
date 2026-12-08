"""Power Outage Monitor: tell real power cuts apart from mini PC reboots.

Logic: both the mini PC and the router expose an uptime sensor. Each uptime
value is converted to a boot timestamp. When the mini PC boot timestamp moves
forward by more than ``boot_delta`` seconds, the mini PC rebooted. If the mini
PC and the router booted within ``window`` seconds of each other, everything
lost power at the same time: it is a real power outage. Otherwise it is a mini
PC only reboot (update, manual restart, crash). A restart of Home Assistant
alone changes neither boot timestamp and is therefore ignored.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BOOT_DELTA,
    CONF_PC_ENTITY,
    CONF_ROUTER_ENTITY,
    CONF_WINDOW,
    DEFAULT_BOOT_DELTA,
    DEFAULT_WINDOW,
    DOMAIN,
    EVENT_OUTAGE,
    EVENT_PC_REBOOT,
    MAX_EVENTS,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["binary_sensor", "sensor"]

STORE_VERSION = 1
HEARTBEAT_SECONDS = 60
STARTUP_DELAY_SECONDS = 45
EPOCH_THRESHOLD = 1_000_000_000  # numeric states above this are epoch seconds, not durations


def _hms_to_seconds(text: str) -> float | None:
    """Parse 'HH:MM:SS' or 'MM:SS' into seconds."""
    parts = text.strip().split(":")
    if not 1 < len(parts) <= 3:
        return None
    try:
        nums = [float(part) for part in parts]
    except ValueError:
        return None
    seconds = 0.0
    for num in nums:
        seconds = seconds * 60 + num
    return seconds


def parse_duration_to_seconds(raw: str) -> float | None:
    """Parse '58643', '58 643', '16:23:11' or '2 days, 3:04:05' into seconds."""
    cleaned = raw.strip().replace(" ", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        pass
    match = re.match(
        r"^(?:(\d+)\s*days?,)?\s*(\d+:\d+(?::\d+(?:\.\d+)?)?)$",
        raw.strip(),
        re.IGNORECASE,
    )
    if match:
        days = float(match.group(1)) if match.group(1) else 0.0
        hms = _hms_to_seconds(match.group(2))
        if hms is None:
            return None
        return days * 86400 + hms
    return None


def state_to_boot_epoch(state: State | None, now: datetime) -> float | None:
    """Return the boot epoch (unix seconds) implied by an uptime sensor state.

    Handles timestamp device_class sensors (ISO datetime state = boot time),
    duration sensors (seconds, 'HH:MM:SS' or 'X days, HH:MM:SS' = uptime)
    and raw epoch-second sensors.
    """
    if state is None or state.state in ("unknown", "unavailable", ""):
        return None
    raw = state.state.strip()
    # ISO datetime (timestamp device_class): the state IS the boot time.
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is not None:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    # Numeric state.
    try:
        value = float(raw.replace(" ", ""))
    except ValueError:
        value = None
    if value is not None:
        if value >= EPOCH_THRESHOLD:
            return value  # already an epoch timestamp in seconds
        return now.timestamp() - value  # duration in seconds since boot
    # Duration string such as '16:23:11' or '2 days, 3:04:05'.
    seconds = parse_duration_to_seconds(raw)
    if seconds is not None:
        return now.timestamp() - seconds
    return None


class OutageTracker:
    """Tracks mini PC and router boots and classifies reboot events."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the tracker."""
        self.hass = hass
        self.entry = entry
        self.pc_entity = entry.data[CONF_PC_ENTITY]
        self.router_entity = entry.data[CONF_ROUTER_ENTITY]
        self.window = int(entry.data.get(CONF_WINDOW, DEFAULT_WINDOW))
        self.boot_delta = int(entry.data.get(CONF_BOOT_DELTA, DEFAULT_BOOT_DELTA))
        self.store = Store(hass, STORE_VERSION, f"{DOMAIN}_{entry.entry_id}")
        self.data: dict = {
            "last_boot_pc": None,
            "last_seen": None,
            "events": [],
            "outage_count": 0,
            "pc_reboot_count": 0,
        }
        self._unsubs: list = []
        self._listeners: list = []

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _boot_pc(self, now: datetime) -> float | None:
        return state_to_boot_epoch(self.hass.states.get(self.pc_entity), now)

    def _boot_router(self, now: datetime) -> float | None:
        return state_to_boot_epoch(self.hass.states.get(self.router_entity), now)

    def subscribe(self, listener) -> callable:
        """Subscribe to data updates; returns an unsubscribe callable."""
        self._listeners.append(listener)

        def _unsub() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _unsub

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def _async_save(self) -> None:
        result = self.store.async_save(dict(self.data))
        if asyncio.iscoroutine(result):
            await result

    def last_event(self, event_type: str | None = None) -> dict | None:
        """Return the most recent event, optionally filtered by type."""
        for event in self.data["events"]:
            if event_type is None or event["type"] == event_type:
                return event
        return None

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    async def async_setup(self) -> None:
        """Load persisted state and start listeners."""
        saved = await self.store.async_load()
        if isinstance(saved, dict):
            for key in self.data:
                if saved.get(key) is not None:
                    self.data[key] = saved[key]
        self._unsubs.append(
            async_track_state_change_event(
                self.hass, [self.pc_entity], self._async_pc_state_changed
            )
        )
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._async_heartbeat, timedelta(seconds=HEARTBEAT_SECONDS)
            )
        )
        self._unsubs.append(
            async_call_later(self.hass, STARTUP_DELAY_SECONDS, self._async_startup_check)
        )

    async def async_shutdown(self) -> None:
        """Stop all listeners."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    # ------------------------------------------------------------------
    # detection
    # ------------------------------------------------------------------
    @callback
    def _async_pc_state_changed(self, event: Event) -> None:
        now = dt_util.utcnow()
        boot_pc = self._boot_pc(now)
        if boot_pc is None:
            return
        self.hass.async_create_task(self._async_check_boot(boot_pc, now))

    @callback
    def _async_heartbeat(self, now: datetime) -> None:
        self.hass.async_create_task(self._async_heartbeat_task(now))

    @callback
    def _async_startup_check(self, now: datetime) -> None:
        self.hass.async_create_task(self._async_startup_check_task(now))

    async def _async_check_boot(self, boot_pc: float, now: datetime) -> None:
        """React to a mini PC sensor change: detect a reboot if boot moved."""
        if (
            self.data["last_boot_pc"] is not None
            and boot_pc - self.data["last_boot_pc"] > self.boot_delta
        ):
            await self._async_register_event(boot_pc, now)

    async def _async_heartbeat_task(self, now: datetime) -> None:
        boot_pc = self._boot_pc(now)
        if boot_pc is None:
            return
        if self.data["last_boot_pc"] is None:
            self.data["last_boot_pc"] = boot_pc
        elif boot_pc - self.data["last_boot_pc"] > self.boot_delta:
            await self._async_register_event(boot_pc, now)
            return
        self.data["last_seen"] = now.timestamp()
        await self._async_save()
        self._notify()

    async def _async_startup_check_task(self, now: datetime) -> None:
        """Catch a reboot that happened while Home Assistant was down."""
        boot_pc = self._boot_pc(now)
        if boot_pc is None:
            return
        if (
            self.data["last_boot_pc"] is not None
            and boot_pc - self.data["last_boot_pc"] > self.boot_delta
        ):
            await self._async_register_event(boot_pc, now)
        else:
            self.data["last_boot_pc"] = boot_pc
            self.data["last_seen"] = now.timestamp()
            await self._async_save()
            self._notify()

    async def _async_register_event(self, boot_pc: float, now: datetime) -> None:
        """Classify and persist a mini PC reboot as outage or PC reboot."""
        boot_router = self._boot_router(now)
        is_outage = boot_router is not None and abs(boot_pc - boot_router) <= self.window
        last_seen = self.data.get("last_seen")
        event = {
            "type": EVENT_OUTAGE if is_outage else EVENT_PC_REBOOT,
            "detected_at": now.isoformat(),
            "boot_pc": datetime.fromtimestamp(boot_pc, tz=timezone.utc).isoformat(),
            "boot_router": (
                datetime.fromtimestamp(boot_router, tz=timezone.utc).isoformat()
                if boot_router is not None
                else None
            ),
            "start_estimate": (
                datetime.fromtimestamp(last_seen, tz=timezone.utc).isoformat()
                if last_seen
                else None
            ),
            "duration_estimate_s": round(boot_pc - last_seen) if last_seen else None,
        }
        self.data["events"].insert(0, event)
        self.data["events"] = self.data["events"][:MAX_EVENTS]
        if is_outage:
            self.data["outage_count"] += 1
        else:
            self.data["pc_reboot_count"] += 1
        self.data["last_boot_pc"] = boot_pc
        self.data["last_seen"] = now.timestamp()
        await self._async_save()
        self._notify()
        _LOGGER.info(
            "Power Outage Monitor: event=%s boot_pc=%s boot_router=%s",
            event["type"],
            event["boot_pc"],
            event["boot_router"],
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Power Outage Monitor from a config entry."""
    tracker = OutageTracker(hass, entry)
    await tracker.async_setup()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = tracker
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        tracker: OutageTracker = hass.data[DOMAIN].pop(entry.entry_id)
        await tracker.async_shutdown()
    return unload_ok
