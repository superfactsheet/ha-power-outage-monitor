"""Power Outage Monitor: tell real power cuts apart from device reboots.

Logic: both the mini PC and the router expose an uptime sensor. Each uptime
value is converted to a boot timestamp. When a boot timestamp moves forward by
more than ``boot_delta`` seconds, that device rebooted:

- mini PC rebooted and router booted within ``window`` seconds of it:
  everything lost power at the same time, it is a real power outage;
- mini PC rebooted but the router did not: mini PC only reboot (update,
  manual restart, crash);
- router rebooted but the mini PC did not: router only reboot.

Deferred classification: right after a power cut, Home Assistant starts with
the mini PC while the router may not be reachable yet, so the router uptime
sensor still shows a stale reading. In that case the mini PC event is kept
pending and reclassified once the router sensor updates (if the router boot
falls within ``window`` of the mini PC boot, it is a power outage). A pending
event is finalized as a mini PC reboot after ``PENDING_TIMEOUT_SECONDS``.

A restart of Home Assistant alone changes neither boot timestamp and is
therefore ignored. State is persisted with HA ``Store`` and survives restarts
and power cuts.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import issue_registry as ir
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
    EVENT_ROUTER_REBOOT,
    MAX_EVENTS,
    PENDING_TIMEOUT_SECONDS,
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


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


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
            "last_boot_router": None,
            "last_seen": None,
            "last_seen_router": None,
            "events": [],
            "pending": None,
            "outage_count": 0,
            "pc_reboot_count": 0,
            "router_reboot_count": 0,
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

    def _router_reading_fresh(self, boot_pc: float) -> bool:
        """True if the router sensor was updated after the given PC boot.

        A restored/stale state has an old ``last_updated``, meaning the router
        was not reachable when the PC booted (typical right after a power cut).
        """
        state = self.hass.states.get(self.router_entity)
        return state is not None and state.last_updated.timestamp() > boot_pc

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

    def _push_event(self, event: dict) -> None:
        self.data["events"].insert(0, event)
        self.data["events"] = self.data["events"][:MAX_EVENTS]

    def last_event(self, event_type: str | None = None) -> dict | None:
        """Return the most recent event, optionally filtered by type."""
        for event in self.data["events"]:
            if event_type is None or event["type"] == event_type:
                return event
        return None

    def _moved(self, boot: float | None, last: float | None) -> bool:
        return boot is not None and last is not None and boot - last > self.boot_delta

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
                self.hass, [self.pc_entity], self._async_sensor_changed
            )
        )
        self._unsubs.append(
            async_track_state_change_event(
                self.hass, [self.router_entity], self._async_sensor_changed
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
    def _async_sensor_changed(self, event: Event) -> None:
        # Light check on every sensor change (duration sensors tick every
        # second): only register/resolve events, never save here.
        self.hass.async_create_task(self._async_light_check(dt_util.utcnow()))

    @callback
    def _async_heartbeat(self, now: datetime) -> None:
        self.hass.async_create_task(self._async_evaluate(now, persist=True))

    @callback
    def _async_startup_check(self, now: datetime) -> None:
        self.hass.async_create_task(self._async_evaluate(now, persist=True))

    async def _async_light_check(self, now: datetime) -> None:
        if await self._async_check_pending(now):
            return
        boot_pc = self._boot_pc(now)
        boot_router = self._boot_router(now)
        if self._moved(boot_pc, self.data["last_boot_pc"]):
            await self._async_handle_pc_boot(boot_pc, now)
        elif self.data.get("pending") is None and self._moved(
            boot_router, self.data["last_boot_router"]
        ):
            await self._async_register_router_event(boot_router, boot_pc, now)

    async def _async_evaluate(self, now: datetime, persist: bool) -> None:
        """Full evaluation: resolve pending events, register events, bookkeep."""
        if await self._async_check_pending(now):
            return
        boot_pc = self._boot_pc(now)
        boot_router = self._boot_router(now)
        if self._moved(boot_pc, self.data["last_boot_pc"]):
            await self._async_handle_pc_boot(boot_pc, now)
            return
        if self.data.get("pending") is None and self._moved(
            boot_router, self.data["last_boot_router"]
        ):
            await self._async_register_router_event(boot_router, boot_pc, now)
            return
        changed = False
        if boot_pc is not None and (
            self.data["last_boot_pc"] is None
            or abs(boot_pc - self.data["last_boot_pc"]) > 1
        ):
            self.data["last_boot_pc"] = boot_pc
            changed = True
        if boot_router is not None and (
            self.data["last_boot_router"] is None
            or abs(boot_router - self.data["last_boot_router"]) > 1
        ):
            self.data["last_boot_router"] = boot_router
            changed = True
        self.data["last_seen"] = now.timestamp()
        self.data["last_seen_router"] = now.timestamp()
        if persist or changed:
            await self._async_save()
        self._notify()

    # ------------------------------------------------------------------
    # event handling
    # ------------------------------------------------------------------
    async def _async_handle_pc_boot(self, boot_pc: float, now: datetime) -> None:
        """A mini PC boot moved: classify now or defer if router is stale."""
        existing = self.data.get("pending")
        if existing and existing.get("boot_pc_epoch") != boot_pc:
            # A previous pending event never resolved: close it as PC reboot.
            await self._async_finalize_pc_event(
                existing["boot_pc_epoch"],
                self._boot_router(now),
                now,
                EVENT_PC_REBOOT,
                detected_at=existing.get("detected_at"),
            )
        boot_router = self._boot_router(now)
        if boot_router is not None and abs(boot_pc - boot_router) <= self.window:
            await self._async_finalize_pc_event(boot_pc, boot_router, now, EVENT_OUTAGE)
            return
        if boot_router is not None and self._router_reading_fresh(boot_pc):
            # Router reading is up to date and the router did not boot with
            # the PC: plain mini PC reboot.
            await self._async_finalize_pc_event(boot_pc, boot_router, now, EVENT_PC_REBOOT)
            return
        # Router reading missing or stale (HA just started after a power cut
        # and the router has not reconnected yet): defer classification.
        last_seen = self.data.get("last_seen")
        self.data["pending"] = {
            "boot_pc": _iso(boot_pc),
            "boot_pc_epoch": boot_pc,
            "detected_at": now.isoformat(),
            "detected_epoch": now.timestamp(),
            "boot_router": _iso(boot_router),
            "start_estimate": _iso(last_seen),
        }
        self.data["last_boot_pc"] = boot_pc
        self.data["last_seen"] = now.timestamp()
        await self._async_save()
        self._notify()
        _LOGGER.info(
            "Power Outage Monitor: PC boot at %s kept pending (router reading missing/stale)",
            _iso(boot_pc),
        )

    async def _async_check_pending(self, now: datetime) -> bool:
        """Resolve a pending mini PC event once the router reading is usable."""
        pending = self.data.get("pending")
        if not pending or pending.get("boot_pc_epoch") is None:
            return False
        boot_pc = pending["boot_pc_epoch"]
        boot_router = self._boot_router(now)
        if boot_router is not None and abs(boot_pc - boot_router) <= self.window:
            await self._async_finalize_pc_event(
                boot_pc, boot_router, now, EVENT_OUTAGE, detected_at=pending.get("detected_at")
            )
            return True
        if boot_router is not None and self._router_reading_fresh(boot_pc):
            await self._async_finalize_pc_event(
                boot_pc, boot_router, now, EVENT_PC_REBOOT, detected_at=pending.get("detected_at")
            )
            return True
        if now.timestamp() - pending.get("detected_epoch", now.timestamp()) > PENDING_TIMEOUT_SECONDS:
            await self._async_finalize_pc_event(
                boot_pc, boot_router, now, EVENT_PC_REBOOT, detected_at=pending.get("detected_at")
            )
            return True
        return False

    async def _async_finalize_pc_event(
        self,
        boot_pc: float,
        boot_router: float | None,
        now: datetime,
        event_type: str,
        detected_at: str | None = None,
    ) -> None:
        """Persist a classified mini PC event (outage or PC only reboot)."""
        last_seen = self.data.get("last_seen")
        event = {
            "type": event_type,
            "detected_at": detected_at or now.isoformat(),
            "boot_pc": _iso(boot_pc),
            "boot_router": _iso(boot_router),
            "start_estimate": _iso(last_seen),
            "duration_estimate_s": round(boot_pc - last_seen) if last_seen else None,
        }
        self._push_event(event)
        if event_type == EVENT_OUTAGE:
            self.data["outage_count"] += 1
            if boot_router is not None:
                # Both devices booted together: consume the router boot too,
                # so it is not counted again as a router only reboot.
                self.data["last_boot_router"] = boot_router
        else:
            self.data["pc_reboot_count"] += 1
        self.data["pending"] = None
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

    async def _async_register_router_event(
        self, boot_router: float, boot_pc: float | None, now: datetime
    ) -> None:
        """Record a router only reboot (router update, manual restart...)."""
        last_seen = self.data.get("last_seen_router")
        event = {
            "type": EVENT_ROUTER_REBOOT,
            "detected_at": now.isoformat(),
            "boot_router": _iso(boot_router),
            "boot_pc": _iso(boot_pc),
            "start_estimate": _iso(last_seen),
            "duration_estimate_s": round(boot_router - last_seen) if last_seen else None,
        }
        self._push_event(event)
        self.data["router_reboot_count"] += 1
        self.data["last_boot_router"] = boot_router
        self.data["last_seen_router"] = now.timestamp()
        await self._async_save()
        self._notify()
        _LOGGER.info(
            "Power Outage Monitor: event=%s boot_router=%s boot_pc=%s",
            event["type"],
            event["boot_router"],
            event["boot_pc"],
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Power Outage Monitor from a config entry."""
    tracker = OutageTracker(hass, entry)
    await tracker.async_setup()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = tracker
    if not tracker.data.get("dashboard_issue_shown"):
        ir.async_create_issue(
            hass,
            DOMAIN,
            "dashboard_example",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            learn_more_url=(
                "https://github.com/superfactsheet/ha-power-outage-monitor"
                "/blob/main/examples/dashboard.yaml"
            ),
            translation_key="dashboard_example",
        )
        tracker.data["dashboard_issue_shown"] = True
        await tracker._async_save()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        tracker: OutageTracker = hass.data[DOMAIN].pop(entry.entry_id)
        await tracker.async_shutdown()
    return unload_ok
