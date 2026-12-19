"""The config flow builds its form schemas with probatio."""

import probatio

from custom_components.omada_open_api import config_flow


def test_config_flow_uses_probatio() -> None:
    """Home Assistant types data_schema as a probatio schema, not voluptuous."""
    assert config_flow.vol is probatio
