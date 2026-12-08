"""Config flow for Power Outage Monitor."""

from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_BOOT_DELTA,
    CONF_PC_ENTITY,
    CONF_ROUTER_ENTITY,
    CONF_WINDOW,
    DEFAULT_BOOT_DELTA,
    DEFAULT_WINDOW,
    DOMAIN,
)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME, default="Power Outage Monitor"): str,
        vol.Required(CONF_PC_ENTITY): EntitySelector(
            EntitySelectorConfig(domain="sensor")
        ),
        vol.Required(CONF_ROUTER_ENTITY): EntitySelector(
            EntitySelectorConfig(domain="sensor")
        ),
        vol.Optional(CONF_WINDOW, default=DEFAULT_WINDOW): NumberSelector(
            NumberSelectorConfig(
                min=60,
                max=86400,
                step=60,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="s",
            )
        ),
        vol.Optional(CONF_BOOT_DELTA, default=DEFAULT_BOOT_DELTA): NumberSelector(
            NumberSelectorConfig(
                min=10,
                max=600,
                step=10,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="s",
            )
        ),
    }
)


class PowerOutageMonitorConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        """Ask for the two uptime sensors and the thresholds."""
        if user_input is not None:
            await self.async_set_unique_id(
                f"{user_input[CONF_PC_ENTITY]}|{user_input[CONF_ROUTER_ENTITY]}"
            )
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=user_input[CONF_NAME], data=user_input)
        return self.async_show_form(step_id="user", data_schema=DATA_SCHEMA)
