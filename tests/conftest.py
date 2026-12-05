"""Test configuration for the Wahoo WFTNP integration."""

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    enable_custom_integrations,
    mock_bluetooth,
    request,
):
    """Enable all integration in tests"""
    if request.node.path.name == "test_wftnp.py":
        request.getfixturevalue("socket_enabled")
    yield
