"""Shared fixtures."""

import pytest


@pytest.fixture
def evaluator_hass(recorder_mock, enable_custom_integrations, hass):
    """Home Assistant with a test recorder and custom integrations enabled.

    The recorder must be requested before hass, so this order matters.
    """
    return hass
