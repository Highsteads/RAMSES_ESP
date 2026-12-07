#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_sent_record_survives_restart.py
# Description: The record of settings the plugin has sent in the last fifteen minutes is
#              kept in a file beside the valve record, so a restart between a setting
#              leaving and the controller reporting it back does not turn the plugin's
#              own setting into "a change made by hand". Old entries are dropped on
#              reading, and a damaged file is ignored with one line.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

OURS      = "01:123456"
GATEWAY   = "18:123456"
BUNDLE_ID = "uk.co.clives.ramses.esp"


class FakeZone:
    def __init__(self):
        self.id, self.name, self.address, self.enabled = 1000007, "Bedroom 3 Radiator", "7", True
        self.states = {"zoneControllerId": OURS, "setpointHeat": 18.0,
                       "zoneMode": "schedule", "zoneOverrideUntil": "",
                       "setpointSource": "timetable"}

    def updateStatesOnServer(self, states, clearErrorState=True):
        for s in states:
            self.states[s["key"]] = s["value"]


def _ready(plugin, dev, monkeypatch):
    plugin.controller_id  = OURS
    plugin.gateway_id     = GATEWAY
    plugin.gateway_online = True
    plugin.mqtt_connected = True
    plugin.mqtt_client    = MagicMock()
    plugin.mqtt_client.publish.return_value = SimpleNamespace(rc=0)
    monkeypatch.setattr(plugin, "_find_zone_device", lambda z: dev)
    return plugin


def _restarted(rp, dev, monkeypatch):
    """A second plugin instance, as after a restart, started the way Indigo starts it."""
    again = rp.Plugin(BUNDLE_ID, "RAMSES ESP", "1.4.0", {})
    again.logger = MagicMock()
    again.startup()          # the stub's indigo.devices.iter() finds no devices
    return _ready(again, dev, monkeypatch)


def _record_file(install_folder):
    return install_folder / "Preferences" / "Plugins" / BUNDLE_ID / "sent_history.json"


def _echo(plugin, setpoint, until):
    plugin._apply_mode_update(7, {"mode": "temporary override", "until": until,
                                  "setpoint": setpoint, "ts": "", "controller_id": OURS})


def test_the_echo_of_a_setting_sent_before_a_restart_is_still_ours(plug, rp, monkeypatch):
    """Sent at 21:59:50, restarted at 22:00:00, the controller's report drained after:
    it was called a change made by hand, and EvoHomeControl held the room for an hour."""
    dev = FakeZone()
    _ready(plug, dev, monkeypatch)
    until = datetime.now().replace(second=0, microsecond=0) + timedelta(minutes=121)
    assert plug._validate_and_publish_setpoint(dev, 21.0, "set", until=until) == (True, "")
    plug.shutdown()
    again = _restarted(rp, dev, monkeypatch)
    _echo(again, 21.0, until.strftime("%Y-%m-%d %H:%M"))
    assert dev.states["setpointSource"] == "indigo"
    said = [c.args[0] for c in again.logger.info.call_args_list]
    assert not any("from outside Indigo" in s for s in said), said


def test_the_record_is_written_when_a_setting_leaves(plug, monkeypatch, install_folder):
    """Written at once, not only at shutdown: a plugin that is killed still has it."""
    dev = FakeZone()
    _ready(plug, dev, monkeypatch)
    plug._validate_and_publish_setpoint(dev, 21.0, "set")
    saved = json.loads(_record_file(install_folder).read_text(encoding="utf-8"))
    assert saved["zones"]["7"][0][0] == 21.0


def test_a_change_by_hand_after_a_restart_is_still_by_hand(plug, rp, monkeypatch):
    dev = FakeZone()
    _ready(plug, dev, monkeypatch)
    until = datetime.now().replace(second=0, microsecond=0) + timedelta(minutes=121)
    plug._validate_and_publish_setpoint(dev, 21.0, "set", until=until)
    again = _restarted(rp, dev, monkeypatch)
    _echo(again, 23.5, "2026-12-08 06:30")
    assert dev.states["setpointSource"] == "manual"


def test_settings_older_than_the_window_are_dropped_on_reading(plug, rp, monkeypatch,
                                                               install_folder):
    path = _record_file(install_folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    path.write_text(json.dumps({"zones": {
        "7": [[19.0, now - rp.SOURCE_WINDOW_SECONDS - 60, None],
              [21.0, now - 30, "2026-12-07 23:59"]],
        "3": [[18.0, now - 3600, None]],
    }}), encoding="utf-8")
    again = _restarted(rp, FakeZone(), monkeypatch)
    assert [entry[0] for entry in again._sent_history[7]] == [21.0]
    assert again._sent_history[7][0][2] == datetime(2026, 12, 7, 23, 59)
    assert again._sent_log[7][0] == 21.0
    assert 3 not in again._sent_history


@pytest.mark.parametrize("content", ["{not json", "[1, 2, 3]",
                                     '{"zones": {"7": [["warm", "soon", 5]]}}'])
def test_a_damaged_record_is_ignored_with_one_line(rp, monkeypatch, install_folder, content):
    path = _record_file(install_folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    again = _restarted(rp, FakeZone(), monkeypatch)
    assert again._sent_history == {}
    said = [c.args[0] for c in again.logger.warning.call_args_list]
    assert len([s for s in said if "sent" in s and "ignored" in s]) == 1, said


def test_no_record_at_all_is_said_nothing_about(rp, monkeypatch):
    again = _restarted(rp, FakeZone(), monkeypatch)
    assert again._sent_history == {}
    said = [c.args[0] for c in again.logger.warning.call_args_list]
    assert not [s for s in said if "sent" in s], said


def test_the_record_is_kept_under_the_install_folder_only(plug, monkeypatch, install_folder,
                                                          tmp_path):
    dev = FakeZone()
    _ready(plug, dev, monkeypatch)
    plug._validate_and_publish_setpoint(dev, 21.0, "set")
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files == [_record_file(install_folder)]
