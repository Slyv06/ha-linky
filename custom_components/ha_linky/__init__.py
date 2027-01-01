"""Marketplace integration probe for HA Linky."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType

DOMAIN = "ha_linky"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the probe integration."""
    hass.data.setdefault(DOMAIN, {})
    return True
