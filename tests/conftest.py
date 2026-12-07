#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    conftest.py
# Description: pytest fixtures + a minimal `indigo` / `paho` stub so plugin.py can be
#              imported and its pure logic exercised with no live Indigo server or gateway.
# Author:      CliveS & Claude Opus 4.8
# Date:        26-06-2026
# Version:     1.0

import enum
import os
import sys
import time
import types
from unittest.mock import MagicMock

import pytest

# --- Locate the bundle's Server Plugin dir (repo-relative, works in CI too) ---
_HERE          = os.path.dirname(os.path.abspath(__file__))
SERVER_PLUGIN  = os.path.abspath(
    os.path.join(_HERE, "..", "RAMSES_ESP.indigoPlugin", "Contents", "Server Plugin")
)


def _make_indigo_stub():
    """Build a stand-in `indigo` module with just enough surface for import + unit tests."""
    ind = types.ModuleType("indigo")

    class _PluginBase:
        class StopThread(Exception):
            pass

        def __init__(self, plugin_id, display_name, version, prefs):
            self.pluginId          = plugin_id
            self.pluginDisplayName = display_name
            self.pluginVersion     = version
            self.pluginPrefs       = prefs
            self.logger            = MagicMock()

        def sleep(self, _seconds):
            # Tests override this where the timing matters (e.g. StopThread injection).
            return None

        def deviceStartComm(self, dev):
            return None

        def deviceStopComm(self, dev):
            return None

    ind.PluginBase = _PluginBase
    ind.Dict       = dict
    ind.List       = list

    ind.kHvacMode = types.SimpleNamespace(
        Off=0, Heat=1, Cool=2, HeatCool=3, ProgramHeat=4, ProgramCool=5, ProgramHeatCool=6)
    ind.kThermostatAction = types.SimpleNamespace(
        SetHeatSetpoint=1, IncreaseHeatSetpoint=2, DecreaseHeatSetpoint=3,
        SetHvacMode=4, RequestStatusAll=5, RequestSetpoints=6,
        RequestTemperatures=7, RequestMode=8, RequestEquipmentState=9)
    ind.kProtocol      = types.SimpleNamespace(Plugin="plugin")
    ind.kSensorAction  = types.SimpleNamespace(
        TurnOff=0, TurnOn=1, Toggle=2, RequestStatus=3)
    ind.kStateImageSel = MagicMock()

    ind.server       = MagicMock()
    # Assigned outright, not left to MagicMock's on-demand child: the autouse fixture below
    # monkeypatches it, and pytest 9.2's undo deletes an attribute that was never in the
    # object's own __dict__, which would leave every later test without it.
    ind.server.getInstallFolderPath = MagicMock(name="getInstallFolderPath")
    ind.devices      = MagicMock()
    ind.variables    = MagicMock()
    ind.device       = MagicMock()
    ind.activePlugin = MagicMock()
    return ind


# Stub indigo + paho BEFORE importing plugin (plugin.py does `class Plugin(indigo.PluginBase)`).
sys.modules["indigo"] = _make_indigo_stub()

class FakeCallbackAPIVersion(enum.Enum):
    """Stands in for paho 2.x's CallbackAPIVersion.

    It has to be present and it has to be an ENUM: on a bare ModuleType stub,
    `mqtt.CallbackAPIVersion.VERSION2` raises AttributeError, which would hide
    the very mistake these tests exist to catch.
    """
    VERSION1 = 1
    VERSION2 = 2


class FakeReasonCode:
    """paho 2.x ReasonCode, as far as the callbacks care.

    Deliberately paho-free — the suite must run in CI with nothing installed,
    and the real class is only reachable once Indigo has pip'd the bundle.
    """

    def __init__(self, value, name):
        self.value = value
        self._name = name

    @property
    def is_failure(self):
        return self.value >= 0x80

    def __str__(self):
        return self._name


RC_SUCCESS       = FakeReasonCode(0, "Success")
RC_NOT_AUTHORIZED = FakeReasonCode(135, "Not authorized")
RC_DISCONNECTED  = FakeReasonCode(0, "Normal disconnection")
RC_KEEPALIVE     = FakeReasonCode(141, "Keep alive timeout")

_paho        = types.ModuleType("paho")
_paho_mqtt   = types.ModuleType("paho.mqtt")
_paho_client = types.ModuleType("paho.mqtt.client")
_paho_client.Client             = MagicMock
_paho_client.CallbackAPIVersion = FakeCallbackAPIVersion
_paho_client.ReasonCode         = FakeReasonCode
sys.modules["paho"]            = _paho
sys.modules["paho.mqtt"]       = _paho_mqtt
sys.modules["paho.mqtt.client"] = _paho_client

# An empty IndigoSecrets, in place before the plugin loads. plugin.py puts the Indigo folder
# on sys.path and reads its credentials from IndigoSecrets.py there, so on the Indigo Mac the
# suite read the real file and behaved unlike CI, which has none: a test passed here and
# failed there. With this stand-in each `from IndigoSecrets import X` falls back to its
# default everywhere, and a test that needs a broker or a key sets a made-up one itself.
sys.modules["IndigoSecrets"] = types.ModuleType("IndigoSecrets")

sys.path.insert(0, SERVER_PLUGIN)

import plugin as ramses_plugin   # noqa: E402  (import after stubs are in place)


@pytest.fixture
def rp():
    """The imported plugin module (exposes Plugin + module-level constants)."""
    return ramses_plugin


@pytest.fixture
def plug():
    """A Plugin instance backed by the stubbed indigo and an empty prefs dict."""
    p = ramses_plugin.Plugin("uk.co.clives.ramses.esp", "RAMSES ESP", "1.4.0", {})
    p.logger = MagicMock()
    return p


@pytest.fixture(autouse=True)
def install_folder(tmp_path, monkeypatch):
    """Indigo's install folder, pointed at a scratch folder for every test.

    The plugin keeps its state files (the valve record, the record of settings it has
    sent) under <install>/Preferences/Plugins/<bundle id>/. With the bare stub, a test
    that reached one built a folder tree named after a MagicMock in whatever folder
    pytest ran from, the clone included. Now nothing a test writes leaves tmp_path."""
    folder = tmp_path / "indigo-install"
    folder.mkdir()
    monkeypatch.setattr(ramses_plugin.indigo.server, "getInstallFolderPath",
                        lambda: str(folder))
    return folder


@pytest.fixture
def london():
    """Run the test in house time, Europe/London, whatever zone the host is in.

    The plugin works in the Mac's own local time, and the house is in London. A test of
    the nights the clocks change, or of a time shown in house time, must give the same
    answer wherever the suite runs: GitHub's runners are on UTC, and a London-only answer
    there can hide the very fault the test is for."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/London"
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()
