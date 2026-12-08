"""Constants for the Power Outage Monitor integration."""

DOMAIN = "power_outage_monitor"

CONF_PC_ENTITY = "pc_sensor"
CONF_ROUTER_ENTITY = "router_sensor"
CONF_WINDOW = "window_seconds"
CONF_BOOT_DELTA = "boot_delta_seconds"

DEFAULT_WINDOW = 1800
DEFAULT_BOOT_DELTA = 60
MAX_EVENTS = 100
PENDING_TIMEOUT_SECONDS = 3600

EVENT_OUTAGE = "outage"
EVENT_PC_REBOOT = "pc_reboot"
EVENT_ROUTER_REBOOT = "router_reboot"

# An outage is only recorded when the router uptime rollback confirms it.
CONFIRMED_BY_ROUTER_ROLLBACK = "router_uptime_rollback"
