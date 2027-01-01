"""Config flow for HA Linky."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector
from homeassistant.util.yaml import parse_yaml

from . import validate_costs
from .api import validate_token
from .const import (
    CONF_COSTS,
    CONF_NAME,
    CONF_PRM,
    CONF_PRODUCTION,
    CONF_TOKEN,
    DEFAULT_NAME,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class LinkyConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a Linky meter."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            prm = user_input[CONF_PRM].strip()
            name = user_input.get(CONF_NAME, DEFAULT_NAME).strip() or DEFAULT_NAME
            production = bool(user_input.get(CONF_PRODUCTION, False))

            for entry in self._async_current_entries():
                if (
                    entry.data.get(CONF_PRM) == prm
                    and bool(entry.data.get(CONF_PRODUCTION, False)) == production
                ):
                    return self.async_abort(reason="already_configured")

            try:
                validate_token(token, prm)
                if not prm.isdecimal():
                    raise ValueError("PRM")
            except ValueError as exc:
                errors["base"] = "invalid_prm" if "PRM" in str(exc) else "invalid_token"
            else:
                return self.async_create_entry(
                    title=f"{name} ({'production' if production else 'consommation'})",
                    data={
                        CONF_TOKEN: token,
                        CONF_PRM: prm,
                        CONF_NAME: name,
                        CONF_PRODUCTION: production,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TOKEN): str,
                    vol.Required(CONF_PRM): str,
                    vol.Optional(CONF_NAME, default=DEFAULT_NAME): str,
                    vol.Optional(CONF_PRODUCTION, default=False): bool,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        """Return the options flow."""
        return LinkyOptionsFlow()


class LinkyOptionsFlow(config_entries.OptionsFlow):
    """Handle options for an existing Linky meter."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Configure the meter name, token and cost rules."""
        errors: dict[str, str] = {}
        current = {**self.config_entry.data, **self.config_entry.options}
        costs_yaml = _dump_costs(current.get(CONF_COSTS) or [])

        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            name = user_input.get(CONF_NAME, DEFAULT_NAME).strip() or DEFAULT_NAME
            try:
                validate_token(token, current[CONF_PRM])
            except ValueError:
                errors["base"] = "invalid_token"
            else:
                try:
                    raw_costs = parse_yaml(user_input.get(CONF_COSTS) or "")
                    costs = validate_costs(raw_costs or [])
                except Exception:  # noqa: BLE001
                    errors["base"] = "invalid_costs"
                else:
                    return self.async_create_entry(
                        title="",
                        data={
                            CONF_NAME: name,
                            CONF_TOKEN: token,
                            CONF_COSTS: costs,
                        },
                    )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_NAME, default=current.get(CONF_NAME, DEFAULT_NAME)): str,
                    vol.Required(CONF_TOKEN, default=current.get(CONF_TOKEN, "")): str,
                    vol.Optional(CONF_COSTS, default=costs_yaml): selector.TextSelector(
                        selector.TextSelectorConfig(multiline=True)
                    ),
                }
            ),
            errors=errors,
        )


def _dump_costs(costs: list[dict[str, Any]]) -> str:
    """Serialize cost rules for the YAML editor."""
    lines: list[str] = []
    for cost in costs:
        for index, (key, value) in enumerate(cost.items()):
            prefix = "- " if index == 0 else "  "
            lines.append(f"{prefix}{key}: {value!r}")
    return "\n".join(lines)
