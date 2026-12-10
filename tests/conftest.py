"""Test fixtures for RunWithMe.

The metric, route and waypoint tests need only ``homeassistant`` importable.
The tests that drive a real instance additionally need
``pytest-homeassistant-custom-component``, and skip themselves without it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

# The plugin registers itself through a setuptools entry point, so it is active
# whenever it is installed; it must not be listed in pytest_plugins here.
HAS_HA_TEST_HARNESS = (
    importlib.util.find_spec("pytest_homeassistant_custom_component") is not None
)

if HAS_HA_TEST_HARNESS and sys.platform == "win32":
    # The harness blocks sockets in a pytest_runtest_setup hook to keep tests
    # offline, allowing only AF_UNIX. On Windows asyncio builds its event
    # loop's self-pipe with socket.socketpair(), which is AF_INET there, so the
    # block stops any event loop from being created and every async test errors
    # out during setup. Re-enabling it afterwards is not possible: fixtures are
    # resolved inside the same hook, after the block is in place.
    #
    # So on Windows only, neutralise the block. Linux and CI keep the offline
    # guarantee, which is where it matters.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(request: pytest.FixtureRequest) -> None:
    """Load custom_components when the Home Assistant test harness is active."""
    if request.config.pluginmanager.hasplugin("homeassistant"):
        request.getfixturevalue("enable_custom_integrations")


@pytest.fixture(autouse=True)
def clean_run_data(request: pytest.FixtureRequest):
    """Remove the integration's data directory around each test.

    The harness's config directory lives inside site-packages and persists
    between runs, so imported routes and saved runs would otherwise leak from
    one test to the next.
    """
    if not request.config.pluginmanager.hasplugin("homeassistant"):
        yield
        return

    import shutil

    from pytest_homeassistant_custom_component.common import get_test_config_dir

    path = Path(get_test_config_dir("run_with_me"))
    shutil.rmtree(path, ignore_errors=True)
    yield
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(name="entry_data")
def entry_data_fixture() -> dict[str, str]:
    """Minimal config entry data."""
    from custom_components.run_with_me.const import (
        CONF_RUNNER_NAME,
        CONF_TRACKED_ENTITY,
    )

    return {
        CONF_RUNNER_NAME: "Tester",
        CONF_TRACKED_ENTITY: "device_tracker.tester_phone",
    }
