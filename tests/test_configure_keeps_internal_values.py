#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_configure_keeps_internal_values.py
# Description: Saving the Configure dialog must not roll back what the plugin wrote into its
#              own prefs while the dialog was open: the watchdog's cycle counters and spacing
#              timer, the controller it learned, the relays deleted, and the timestamp switch.
#              The dialog hands back the values it opened with, keys of its own or not.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import pytest


@pytest.fixture
def opened(plug):
    """A plug whose Configure dialog has just been opened on its prefs."""
    plug.pluginPrefs = {"mqtt_broker_host": "192.168.1.10", "mqtt_broker_port": "1883",
                        "watchdog_enabled": True, "watchdog_plug_device": "123",
                        "watchdog_max_cycles": "3", "discovered_gateway_id": "18:000001",
                        "wd_cycle_day": "2026-12-06", "wd_cycles_today": "0",
                        "wd_last_cycle_ts": "0", "timestampEnabled": True}
    plug._read_prefs()
    snapshot = dict(plug.pluginPrefs)
    return plug, snapshot


def _save(plug, values):
    """The dialog's values replace the prefs, then Indigo calls closedPrefsConfigUi."""
    plug.pluginPrefs = dict(values)
    plug.closedPrefsConfigUi(plug.pluginPrefs, False)


def test_a_watchdog_cycle_made_while_the_dialog_was_open_survives_the_save(opened):
    plug, snapshot = opened
    plug.wd_cycle_day, plug.wd_cycles_today, plug.wd_last_cycle_ts = "2026-12-07", 1, 1765100000.0
    plug._persist_watchdog_state()
    _save(plug, snapshot)
    assert (plug.wd_cycle_day, plug.wd_cycles_today, plug.wd_last_cycle_ts) == (
        "2026-12-07", 1, 1765100000.0), "the spacing timer and daily count were rolled back"
    assert plug.pluginPrefs["wd_cycles_today"] == "1"
    assert plug.pluginPrefs["wd_last_cycle_ts"] == "1765100000.0"
    assert plug.pluginPrefs["wd_cycle_day"] == "2026-12-07"


def test_a_relay_deleted_while_the_dialog_was_open_stays_deleted(opened):
    plug, snapshot = opened
    plug.ignored_relays.add("13:111111")
    plug._save_ignored_relays()
    _save(plug, snapshot)
    assert "13:111111" in plug.ignored_relays
    assert plug.pluginPrefs["ignoredRelays"] == "13:111111"


def test_a_controller_learned_while_the_dialog_was_open_stays_saved(opened):
    plug, snapshot = opened
    plug.controller_id = "01:222222"
    plug._persist_controller_id("01:222222")
    _save(plug, snapshot)
    assert plug.controller_id == "01:222222"
    assert plug.pluginPrefs["controller_id"] == "01:222222"


def test_the_timestamp_switch_flipped_while_the_dialog_was_open_stays_flipped(opened):
    plug, snapshot = opened
    plug.menuToggleTimestamps()
    assert plug.timestamp_enabled is False
    _save(plug, snapshot)
    assert plug.pluginPrefs["timestampEnabled"] is False


def test_the_timestamp_switch_is_saved_at_once(opened):
    """Heating review B9: the menu switch saves the prefs straight away, so it is not lost
    when the plugin host stops without the flush at shutdown."""
    from unittest.mock import MagicMock
    plug, _snapshot = opened
    plug.savePluginPrefs = MagicMock()
    plug.menuToggleTimestamps()
    plug.savePluginPrefs.assert_called_once_with()
    assert plug.pluginPrefs["timestampEnabled"] is False


def test_the_timestamp_switch_is_staged_before_it_is_saved(opened):
    """Heating review B10 (B9 audit, M9b): the save must already see the new value. Saved
    before the value is staged, it writes the old one and the switch is lost all the same."""
    plug, _snapshot = opened
    seen = []
    plug.savePluginPrefs = lambda: seen.append(plug.pluginPrefs["timestampEnabled"])
    plug.menuToggleTimestamps()
    assert seen == [False]


def test_a_timestamp_switch_that_cannot_be_saved_still_flips(opened):
    plug, _snapshot = opened
    plug.savePluginPrefs = lambda: 1 / 0
    plug.menuToggleTimestamps()
    assert plug.timestamp_enabled is False
    assert plug.pluginPrefs["timestampEnabled"] is False


def test_a_dialog_that_hands_back_only_its_own_fields_loses_nothing(opened):
    plug, snapshot = opened
    plug.wd_cycle_day, plug.wd_cycles_today, plug.wd_last_cycle_ts = "2026-12-07", 2, 1765100000.0
    plug._persist_watchdog_state()
    fields_only = {k: v for k, v in snapshot.items()
                   if not k.startswith("wd_") and k not in ("timestampEnabled",)}
    _save(plug, fields_only)
    assert plug.wd_cycles_today == 2
    assert plug.pluginPrefs["wd_cycles_today"] == "2"


def test_what_the_person_changed_still_takes_effect(opened):
    plug, snapshot = opened
    _save(plug, dict(snapshot, watchdog_max_cycles="5"))
    assert plug.wd_max_cycles == 5


def test_a_cancelled_dialog_changes_nothing(opened):
    plug, snapshot = opened
    plug.wd_cycles_today = 1
    plug.closedPrefsConfigUi(snapshot, True)
    assert plug.wd_cycles_today == 1


def test_the_put_back_values_are_assigned_to_the_plugin_prefs(opened, monkeypatch):
    """Indigo hands out a fresh prefs object each time it is read, so changing the one
    read in place keeps nothing: the put-back must assign it back."""
    plug, snapshot = opened
    plug.wd_cycles_today = 2
    store = {"prefs": dict(snapshot)}
    monkeypatch.setattr(type(plug), "pluginPrefs",
                        property(lambda self: dict(store["prefs"]),
                                 lambda self, value: store.update(prefs=dict(value))),
                        raising=False)
    plug.closedPrefsConfigUi(dict(snapshot), False)
    assert store["prefs"]["wd_cycles_today"] == "2"
