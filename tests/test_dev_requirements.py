"""The development requirements fit the Home Assistant version the tests run against."""

from importlib.metadata import version
from pathlib import Path

import homeassistant


def test_habluetooth_is_the_version_home_assistant_names() -> None:
    """Fixtures of the test package patch its internals; another version breaks every test at setup."""
    constraints = Path(homeassistant.__file__).with_name("package_constraints.txt")
    wanted = f"habluetooth=={version('habluetooth')}"
    assert wanted in constraints.read_text(encoding="utf-8").splitlines(), (
        "Set habluetooth in requirements_dev.txt to the version in Home Assistant's package_constraints.txt"
    )
