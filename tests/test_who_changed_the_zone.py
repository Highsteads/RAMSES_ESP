#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_who_changed_the_zone.py
# Description: Two ways a zone's change could be put down to the wrong cause. When the
#              controller's setpoint report moves a zone to a value no mode report has
#              explained and the plugin did not send, the plugin asks the controller for
#              that zone's mode (at most once in ten minutes, paced with the settings) and
#              leaves who changed it, and when, alone until the answer comes. And a
#              setting the controller holds at a room's own limit is recognised as the
#              plugin's, cleared, and said once.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

OURS    = "01:123456"
GATEWAY = "18:123456"
ASK_7   = f"RQ --- {GATEWAY} {OURS} --:------ 2349 002 0700"   # zone, then 00 (B9)
STAMP   = 1_799_990_000


class FakeZone:
    def __init__(self, zone, name):
        self.id, self.name, self.address, self.enabled = 1000 + zone, name, str(zone), True
        self.states = {"zoneControllerId": OURS, "setpointHeat": 20.0,
                       "zoneMode": "permanent override", "zoneOverrideUntil": "",
                       "setpointSource": "indigo", "setpointChangedAt": "2027-01-15 05:13:20",
                       "setpointChangedAtEpoch": STAMP}

    def updateStatesOnServer(self, states, clearErrorState=True):
        for s in states:
            self.states[s["key"]] = s["value"]


@pytest.fixture
def house(plug, rp, monkeypatch):
    """Twelve rooms, a working gateway, and clocks the test moves."""
    wall = [1_800_000_000.0]
    mono = [5_000.0]
    monkeypatch.setattr(rp.time, "time", lambda: wall[0])
    monkeypatch.setattr(rp.time, "monotonic", lambda: mono[0])
    plug.controller_id  = OURS
    plug.gateway_id     = GATEWAY
    plug.gateway_online = True
    plug.mqtt_connected = True
    plug.mqtt_client    = MagicMock()
    plug.mqtt_client.publish.return_value = SimpleNamespace(rc=0)
    zones = {z: FakeZone(z, f"Room {z}") for z in range(12)}
    monkeypatch.setattr(plug, "_find_zone_device", lambda z: zones.get(z))
    for name in ("_publish_gateway_status", "_publish_trv_states", "_publish_relay_states"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, "_watchdog_tick", lambda *_a: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    monkeypatch.setattr(plug, "_check_gateway_deaf", lambda _n: None)
    monkeypatch.setattr(plug, "_mqtt_watch", lambda _n: None)
    plug._zone_names_requested = True

    def later(seconds):
        wall[0] += seconds
        mono[0] += seconds

    return plug, zones, later, wall


def _sent(plug):
    return [json.loads(c.args[1])["msg"] for c in plug.mqtt_client.publish.call_args_list]


def _asks(plug):
    return [m for m in _sent(plug) if m.startswith("RQ") and " 2349 " in m]


def _hear(plug, opcode, payload, verb="I"):
    """A frame from our controller: a broadcast, or a reply to the gateway."""
    if verb == "RP":
        route = f"{OURS} {GATEWAY} --:------"
    else:
        route = f"{OURS} --:------ {OURS}"
    plug._parse_ramses_message(f"045 {verb} --- {route} {opcode} {len(payload) // 2:03d} "
                               f"{payload}", "")


def _warnings(plug):
    return [c.args[0] for c in plug.logger.warning.call_args_list]


def _infos(plug):
    return [c.args[0] for c in plug.logger.info.call_args_list]


def _shown_at_20(plug):
    """Zone 7's own mode report, matching what its device already shows."""
    _hear(plug, "2349", "0707D002FFFFFF")
    plug._main_loop_pass()


# ==========================================================================
# Finding 19: a change whose mode report was missed
# ==========================================================================

def test_a_change_no_mode_report_explained_asks_for_the_zone_mode(house):
    plug, zones, _later, _wall = house
    _shown_at_20(plug)
    _hear(plug, "2309", "0708FC")                # 23.0, and no mode report for it
    plug._main_loop_pass()
    dev = zones[7]
    assert dev.states["setpointHeat"] == pytest.approx(23.0)
    assert _asks(plug) == [ASK_7]
    # Who changed it, and when, wait for the answer.
    assert dev.states["setpointSource"] == "indigo"
    assert dev.states["setpointChangedAtEpoch"] == STAMP
    assert dev.states["zoneMode"] == "permanent override"


def test_the_answer_is_judged_like_any_mode_report(house):
    plug, zones, later, wall = house
    _shown_at_20(plug)
    _hear(plug, "2309", "0708FC")
    plug._main_loop_pass()
    later(2)
    _hear(plug, "2349", "0708FC02FFFFFF", verb="RP")
    plug._main_loop_pass()
    dev = zones[7]
    assert dev.states["setpointSource"] == "manual"
    assert dev.states["setpointChangedAtEpoch"] == int(wall[0])
    assert any("from outside Indigo" in s for s in _infos(plug))


def test_a_setting_the_plugin_sent_does_not_ask(house):
    plug, zones, later, _wall = house
    _shown_at_20(plug)
    assert plug._validate_and_publish_setpoint(zones[7], 23.0, "set") == (True, "")
    later(1)
    _hear(plug, "2309", "0708FC")
    plug._main_loop_pass()
    # An ask would wait for the 5 s gap after our send, so give it the time to go
    # before saying none went (07-12-2026, audit of batch B2, N2).
    later(6)
    plug._main_loop_pass()
    assert _asks(plug) == []


def test_the_value_the_last_mode_report_gave_does_not_ask(house):
    plug, _zones, _later, _wall = house
    _shown_at_20(plug)
    _hear(plug, "2349", "0708FC02FFFFFF")        # a change by hand, reported
    plug._main_loop_pass()
    _hear(plug, "2309", "0708FC")                # and then the setpoint report of it
    plug._main_loop_pass()
    assert _asks(plug) == []


@pytest.mark.parametrize("mode_report_first", [True, False])
def test_a_setpoint_report_that_moves_nothing_does_not_ask(house, mode_report_first):
    plug, _zones, _later, _wall = house
    if mode_report_first:
        _shown_at_20(plug)
    _hear(plug, "2309", "0707D0")
    plug._main_loop_pass()
    assert _asks(plug) == []


def test_a_zone_is_asked_about_at_most_once_in_ten_minutes(house):
    plug, _zones, later, _wall = house
    _shown_at_20(plug)
    _hear(plug, "2309", "0708FC")                # 23
    plug._main_loop_pass()
    later(60)
    _hear(plug, "2309", "070960")                # 24, still no mode report
    plug._main_loop_pass()
    assert len(_asks(plug)) == 1
    later(600)
    _hear(plug, "2309", "0709C4")                # 25
    plug._main_loop_pass()
    assert len(_asks(plug)) == 2


def test_a_mode_report_heard_before_the_ask_goes_cancels_it(house):
    plug, zones, later, _wall = house
    plug._validate_and_publish_setpoint(zones[3], 21.0, "set")   # just sent: the gap holds
    _shown_at_20(plug)
    _hear(plug, "2309", "0708FC")
    plug._main_loop_pass()
    assert _asks(plug) == []                     # waiting its turn
    _hear(plug, "2349", "0708FC02FFFFFF")        # the report arrives after all
    plug._main_loop_pass()
    later(6)
    plug._main_loop_pass()
    assert _asks(plug) == []


def test_the_ask_waits_behind_settings_already_waiting(house):
    plug, zones, later, _wall = house
    plug._validate_and_publish_setpoint(zones[3], 21.0, "set")   # sent at once
    plug._validate_and_publish_setpoint(zones[4], 21.0, "set")   # waits its turn
    _shown_at_20(plug)
    _hear(plug, "2309", "0708FC")
    plug._main_loop_pass()
    later(5)
    plug._main_loop_pass()
    later(5)
    plug._main_loop_pass()
    sent = _sent(plug)
    assert [m.split()[0] for m in sent] == ["W", "W", "RQ"]
    assert sent[1].endswith("2349 007 04083402FFFFFF")
    assert sent[2] == ASK_7


def test_no_ask_goes_while_the_gateway_is_offline(house):
    plug, _zones, later, _wall = house
    _shown_at_20(plug)
    plug.gateway_online = False
    _hear(plug, "2309", "0708FC")
    plug._main_loop_pass()
    later(30)
    plug._main_loop_pass()
    assert _asks(plug) == []


def test_an_ask_that_could_not_go_for_two_minutes_is_dropped(house):
    plug, _zones, later, _wall = house
    _shown_at_20(plug)
    plug.mqtt_connected = False
    _hear(plug, "2309", "0708FC")
    plug._main_loop_pass()
    later(121)
    plug._main_loop_pass()
    plug.mqtt_connected = True
    later(5)
    plug._main_loop_pass()
    assert _asks(plug) == []


# ==========================================================================
# Finding 79: a setting the controller holds at the room's own limit
# ==========================================================================

def _until(wall, minutes=120):
    return (datetime.fromtimestamp(wall[0]).replace(second=0, microsecond=0)
            + timedelta(minutes=minutes))


def _timed(setpoint_hex, until, zone=7):
    return (f"{zone:02X}{setpoint_hex}04FFFFFF{until.minute:02X}{until.hour:02X}"
            f"{until.day:02X}{until.month:02X}{until.year:04X}")


def test_a_setting_evohome_holds_at_the_rooms_highest_is_ours(house):
    plug, zones, later, wall = house
    until = _until(wall)
    assert plug._validate_and_publish_setpoint(zones[7], 22.0, "set", until=until) == (True, "")
    later(1)
    _hear(plug, "2349", _timed("0834", until))   # 21.0 with our mode and end, at once
    plug._main_loop_pass()
    dev = zones[7]
    assert plug.pending_setpoints == {}, "our command was left to be sent again"
    assert dev.states["setpointSource"] == "indigo"
    assert dev.states["setpointHeat"] == pytest.approx(21.0)
    said = [w for w in _warnings(plug) if "'Room 7'" in w]
    assert len(said) == 1, _warnings(plug)
    assert "above 21 degrees" in said[0] and "22" in said[0]
    assert not any("from outside Indigo" in s for s in _infos(plug))


def test_the_same_limit_is_said_once(house):
    plug, zones, later, wall = house
    for _hour in range(2):
        until = _until(wall)
        plug._validate_and_publish_setpoint(zones[7], 22.0, "set", until=until)
        later(1)
        _hear(plug, "2349", _timed("0834", until))
        plug._main_loop_pass()
        assert zones[7].states["setpointSource"] == "indigo"
        later(3600)
    assert len([w for w in _warnings(plug) if "'Room 7'" in w]) == 1


def test_a_setting_evohome_holds_at_the_rooms_lowest_is_ours(house):
    plug, zones, later, _wall = house
    assert plug._validate_and_publish_setpoint(zones[7], 8.0, "set") == (True, "")
    later(1)
    _hear(plug, "2349", "0704B002FFFFFF")        # 12.0, permanent, at once
    plug._main_loop_pass()
    assert plug.pending_setpoints == {}
    assert zones[7].states["setpointSource"] == "indigo"
    said = [w for w in _warnings(plug) if "'Room 7'" in w]
    assert len(said) == 1 and "below 12 degrees" in said[0] and "8" in said[0]


def test_the_same_report_minutes_after_the_send_is_a_change_by_hand(house):
    """Someone who turns a valve while our setting is still waiting keeps our end time.
    Only an answer within seconds of our send is the controller holding a limit."""
    plug, zones, later, wall = house
    until = _until(wall)
    plug._validate_and_publish_setpoint(zones[7], 22.0, "set", until=until)
    later(120)
    _hear(plug, "2349", _timed("0834", until))
    plug._main_loop_pass()
    assert zones[7].states["setpointSource"] == "manual"
    assert not [w for w in _warnings(plug) if "'Room 7'" in w]


@pytest.mark.parametrize("timed", [False, True])
def test_a_late_report_of_an_earlier_setting_is_not_a_limit(house, timed):
    """Two settings of ours a few seconds apart, and the report of the first heard just
    after the second went out: that is the first setting landing late, not Evohome holding
    the room at a limit. The second stays waiting, to be sent again if it was lost, and
    nothing is said. Timed settings sent in the same minute share an end time, so they
    are covered too (07-12-2026, audit of batch B2, N1)."""
    plug, zones, later, wall = house
    until = _until(wall) if timed else None
    assert plug._validate_and_publish_setpoint(zones[7], 21.0, "set", until=until) == (True, "")
    later(5)
    assert plug._validate_and_publish_setpoint(zones[7], 22.0, "set", until=until) == (True, "")
    assert len([m for m in _sent(plug) if m.startswith("W")]) == 2, "both went out"
    later(1)
    _hear(plug, "2349", _timed("0834", until) if timed else "07083402FFFFFF")   # 21.0
    plug._main_loop_pass()
    assert 7 in plug.pending_setpoints, "our 22 was dropped as if Evohome had held the room"
    assert plug.pending_setpoints[7]["sp"] == pytest.approx(22.0)
    assert not [w for w in _warnings(plug) if "'Room 7'" in w]
    assert zones[7].states["setpointSource"] == "indigo"
