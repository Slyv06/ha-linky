"""Smoke tests for the Home Assistant integration wiring."""

import asyncio
import json
from pathlib import Path
import struct

from custom_components.ha_linky import (
    CONFIG_SCHEMA,
    LinkyCoordinator,
    _async_register_services,
)
from custom_components.ha_linky.config_flow import LinkyConfigFlow, LinkyOptionsFlow
from custom_components.ha_linky.const import DOMAIN, SERVICE_RESET, SERVICE_SYNC
from custom_components.ha_linky.statistics import statistic_id
from homeassistant.core import HomeAssistant

COMPONENT_DIR = Path(__file__).resolve().parent.parent / "custom_components" / DOMAIN


def test_manifest_and_translations():
    manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text())
    assert manifest["domain"] == DOMAIN
    assert manifest["config_flow"] is True
    assert manifest["dependencies"] == ["recorder"]
    assert manifest["requirements"] == []
    assert list(manifest) == sorted(manifest, key=lambda k: (k != "domain", k != "name", k))
    for name in ("strings.json", "translations/en.json", "translations/fr.json"):
        data = json.loads((COMPONENT_DIR / name).read_text())
        assert "config" in data and "options" in data

    icon = COMPONENT_DIR / "brand" / "icon.png"
    data = icon.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    assert (width, height) == (256, 256)


def test_statistic_ids_compatible_with_app():
    assert statistic_id("18435095771264", False) == "linky:18435095771264"
    assert statistic_id("18435095771264", True) == "linky_prod:18435095771264"
    assert statistic_id("18435095771264", False, True) == "linky:18435095771264_cost"


def test_config_flow_classes():
    assert LinkyConfigFlow.VERSION == 1
    assert LinkyConfigFlow.async_get_options_flow(None).__class__ is LinkyOptionsFlow


def test_services_registration(tmp_path):
    async def _run():
        hass = HomeAssistant(str(tmp_path))
        _async_register_services(hass)
        assert hass.services.has_service(DOMAIN, SERVICE_SYNC)
        assert hass.services.has_service(DOMAIN, SERVICE_RESET)
        # Idempotent
        _async_register_services(hass)
        await hass.async_stop()

    asyncio.run(_run())


def test_config_schema():
    assert CONFIG_SCHEMA is not None
    assert LinkyCoordinator is not None
