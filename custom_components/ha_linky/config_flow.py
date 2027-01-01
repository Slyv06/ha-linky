"""Config flow for the Marketplace integration probe."""

import voluptuous as vol

from homeassistant import config_entries


class LinkyConfigFlow(config_entries.ConfigFlow, domain="ha_linky"):
    """Handle a config flow for Linky."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        """Handle the initial step."""
        if user_input is not None:
            return self.async_create_entry(title="Linky", data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required("token"): str}),
        )
