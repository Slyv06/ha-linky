"""Shared fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _enable_custom_integrations(request):
    if "hass" in request.fixturenames:
        request.getfixturevalue("recorder_mock")
        request.getfixturevalue("enable_custom_integrations")


@pytest.fixture(scope="session", autouse=True)
def mock_bluetooth_adapters():
    """Skip the plugin's Bluetooth mock, which breaks with recent habluetooth releases."""
