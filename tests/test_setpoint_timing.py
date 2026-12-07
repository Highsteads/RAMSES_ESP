#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_setpoint_timing.py
# Description: The timing of the paced setpoint queue. Pacing, resends and the give-up
#              clock run on the monotonic clock, so the Mac's clock being set back cannot
#              stall them; an end time is compared as a real moment, so the hour the
#              clocks go back cannot make a timed setting look finished; a renewal that
#              arrives as the give-up clock runs out still goes out once; and a setting
#              dropped unconfirmed says why, naming the room.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

OURS    = "01:123456"
GATEWAY = "18:123456"
LONDON  = ZoneInfo("Europe/London")


class FakeZone:
    def __init__(self, zone=7, name="Bedroom 3 Radiator"):
        self.id, self.name, self.address, self.enabled = 1000 + zone, name, str(zone), True
        self.deviceTypeId = "ramsesZoneThermostat"
        self.states = {"zoneControllerId": OURS, "setpointHeat": 20.0,
                       "zoneMode": "schedule", "zoneOverrideUntil": ""}

    def updateStatesOnServer(self, states, clearErrorState=True):
        for s in states:
            self.states[s["key"]] = s["value"]


@pytest.fixture
def clocks(plug, rp, monkeypatch):
    """A plugin whose wall clock and monotonic clock the test moves separately."""
    wall = [1_800_000_000.0]
    mono = [5_000.0]
    monkeypatch.setattr(rp.time, "time", lambda: wall[0])
    monkeypatch.setattr(rp.time, "monotonic", lambda: mono[0])
    plug.mqtt_connected = True
    plug.gateway_online = True
    plug.gateway_id     = GATEWAY
    plug.controller_id  = OURS
    plug.mqtt_client    = MagicMock()
    plug.mqtt_client.publish.return_value = SimpleNamespace(rc=0)
    zones = {z: FakeZone(z, f"Room {z}") for z in range(12)}
    monkeypatch.setattr(plug, "_find_zone_device", lambda z: zones.get(z))
    return plug, wall, mono, zones


def _published(plug):
    return [c.args[1] for c in plug.mqtt_client.publish.call_args_list]


def _quiet_loop(plug, monkeypatch):
    """Stub everything in the main loop that would reach Indigo or start a thread."""
    for name in ("_publish_gateway_status", "_publish_trv_states", "_publish_relay_states"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, "_watchdog_tick", lambda *_a: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    monkeypatch.setattr(plug, "_check_gateway_deaf", lambda _n: None)
    monkeypatch.setattr(plug, "_mqtt_watch", lambda _n: None)
    plug._zone_names_requested = True


# ==========================================================================
# Finding 72: the Mac's clock set back must not stall the sends
# ==========================================================================

def test_a_clock_set_back_does_not_hold_up_the_next_send(clocks):
    plug, wall, mono, _zones = clocks
    assert plug._queue_setpoint(0, 21.0)
    assert len(_published(plug)) == 1
    wall[0] -= 3600                     # NTP corrects a clock an hour fast
    mono[0] += 5
    assert plug._queue_setpoint(1, 21.0)
    assert len(_published(plug)) == 2, "the second room waited for the wall clock"


def test_a_clock_set_back_does_not_hold_up_a_resend(clocks, monkeypatch):
    plug, wall, mono, _zones = clocks
    _quiet_loop(plug, monkeypatch)
    plug._queue_setpoint(0, 21.0)
    wall[0] -= 3600
    mono[0] += 20                       # past the 15 s resend interval
    plug._main_loop_pass()
    assert len(_published(plug)) == 2, "the unconfirmed command was not sent again"


def test_a_report_after_a_clock_set_back_still_confirms(clocks, monkeypatch):
    plug, wall, mono, _zones = clocks
    _quiet_loop(plug, monkeypatch)
    plug._queue_setpoint(7, 21.0)
    wall[0] -= 3600
    mono[0] += 2
    payload = "07083402FFFFFF"           # zone 7, 21.0, permanent: our command, echoed
    plug._parse_ramses_message(f"045 I --- {OURS} --:------ {OURS} 2349 007 {payload}",
                               "2026-12-07T10:00:00+00:00")
    plug._main_loop_pass()
    assert 7 not in plug.pending_setpoints, "the echo was taken as heard before the send"


# ==========================================================================
# Finding 73: the hour the clocks go back
# ==========================================================================

def _action(dev, **props):
    return SimpleNamespace(deviceId=dev.id, props=props)


def test_a_short_setting_just_before_the_clocks_go_back_still_goes_out(clocks, london):
    """30 minutes from 01:45 BST on 25-Oct-2026 ends at 01:16 GMT, the second 01:16 of
    the night. Compared as a wall-clock reading, 01:16 is before 01:45, so the setting
    was dropped as finished before it was ever sent."""
    plug, wall, _mono, zones = clocks
    wall[0] = datetime(2026, 10, 25, 1, 45, tzinfo=LONDON).timestamp()
    result = plug.action_set_temporary_setpoint(_action(zones[7], setpoint="21", minutes="30"),
                                                zones[7])
    assert result == {"accepted": True, "reason": ""}
    sent = _published(plug)
    assert len(sent) == 1
    # minute 0x10, hour 0x01, 25 (0x19) October (0x0A) 2026 (0x07EA): the wire has no fold
    assert sent[0].endswith('1001190A07EA"}')
    assert plug.pending_setpoints[7]["until"].fold == 1


def test_a_pending_setting_is_kept_until_its_real_end(clocks, london):
    plug, wall, mono, _zones = clocks
    wall[0] = datetime(2026, 10, 25, 1, 45, tzinfo=LONDON).timestamp()
    until = plug._end_after_minutes(wall[0], 30)          # the second 01:16
    plug._queue_setpoint(7, 21.0, until)
    wall[0] += 120
    mono[0] += 120
    plug._retry_setpoints(mono[0])
    assert 7 in plug.pending_setpoints, "dropped as past its end an hour early"


def test_an_end_time_in_the_repeated_hour_is_read_as_the_coming_one(clocks, london):
    """At 01:10 GMT (the second 01:10), an end of 01:30 means twenty minutes from now.
    Read as the first 01:30 it was already in the past and the setting was refused."""
    plug, wall, _mono, zones = clocks
    wall[0] = datetime(2026, 10, 25, 1, 10, fold=1, tzinfo=LONDON).timestamp()
    result = plug.action_set_temporary_setpoint(
        _action(zones[7], setpoint="21", until="2026-10-25 01:30"), zones[7])
    assert result == {"accepted": True, "reason": ""}
    until = plug.pending_setpoints[7]["until"]
    assert until.timestamp() - wall[0] == 20 * 60


def test_an_end_time_in_the_past_is_still_refused(clocks, london):
    plug, wall, _mono, zones = clocks
    wall[0] = datetime(2026, 12, 7, 12, 0, tzinfo=LONDON).timestamp()
    result = plug.action_set_temporary_setpoint(
        _action(zones[7], setpoint="21", until="2026-12-07 11:00"), zones[7])
    assert result == {"accepted": False, "reason": "the end time must be in the next 366 days"}
    assert _published(plug) == []


def test_an_end_time_more_than_a_year_away_is_still_refused(clocks, london):
    plug, wall, _mono, zones = clocks
    wall[0] = datetime(2026, 12, 7, 12, 0, tzinfo=LONDON).timestamp()
    result = plug.action_set_temporary_setpoint(
        _action(zones[7], setpoint="21", until="2028-01-01 00:00"), zones[7])
    assert result["accepted"] is False


# ==========================================================================
# Findings 67 and 110: a renewal as the give-up clock runs out
# ==========================================================================

def test_a_renewal_after_the_give_up_time_is_sent_once_and_accepted(clocks):
    """The command has gone unconfirmed for 301 s and the main loop has not yet given it
    up. The renewal used to be given up before it was sent, and the caller was told it
    'could not be queued for the gateway'."""
    plug, wall, mono, zones = clocks
    until = datetime.fromtimestamp(wall[0]) + timedelta(hours=2)
    assert plug._validate_and_publish_setpoint(zones[0], 22.0, "set", until=until) == (True, "")
    wall[0] += 301
    mono[0] += 301
    renewal = until + timedelta(minutes=5)
    assert plug._validate_and_publish_setpoint(zones[0], 22.0, "set", until=renewal) == (True, "")
    assert len(_published(plug)) == 2, "the renewal never left"
    wall[0] += 5
    mono[0] += 5
    plug._retry_setpoints(mono[0])
    assert 0 not in plug.pending_setpoints
    assert "not confirmed" in plug.logger.warning.call_args.args[0]


def test_a_renewal_inside_the_give_up_time_keeps_the_old_clock(clocks):
    plug, wall, mono, zones = clocks
    until = datetime.fromtimestamp(wall[0]) + timedelta(hours=2)
    plug._queue_setpoint(0, 22.0, until)
    first = plug.pending_setpoints[0]["first"]
    mono[0] += 200
    wall[0] += 200
    plug._queue_setpoint(0, 22.0, until + timedelta(minutes=5))
    assert plug.pending_setpoints[0]["budget_first"] == first


# ==========================================================================
# Finding 68: a dropped setting says why, and names the room
# ==========================================================================

def _warnings(plug):
    return [c.args[0] for c in plug.logger.warning.call_args_list]


def test_a_setting_held_back_by_an_offline_gateway_says_so(clocks):
    plug, wall, mono, _zones = clocks
    plug._queue_setpoint(0, 21.0)
    plug._queue_setpoint(1, 21.0)          # accepted, waiting its turn
    plug.gateway_online = False            # then the gateway drops out
    wall[0] += 121
    mono[0] += 121
    plug._retry_setpoints(mono[0])
    assert 1 not in plug.pending_setpoints
    said = [w for w in _warnings(plug) if "'Room 1'" in w]
    assert said, _warnings(plug)
    assert "never sent" in said[0] and "the gateway is offline" in said[0]


def test_a_setting_held_back_by_a_deaf_gateway_says_so(clocks):
    plug, wall, mono, _zones = clocks
    plug._queue_setpoint(0, 21.0)
    plug._queue_setpoint(1, 21.0)
    plug.gateway_deaf = True
    plug._deaf_reason = "controller"
    wall[0] += 121
    mono[0] += 121
    plug._retry_setpoints(mono[0])
    said = [w for w in _warnings(plug) if "'Room 1'" in w]
    assert said and "not hearing the Evohome controller" in said[0]


def test_a_setting_whose_end_time_passed_unconfirmed_says_so(clocks, london):
    plug, wall, mono, _zones = clocks
    wall[0] = datetime(2026, 12, 7, 14, 0, tzinfo=LONDON).timestamp()
    plug._queue_setpoint(0, 21.0, datetime(2026, 12, 7, 14, 2))
    wall[0] += 180
    mono[0] += 180
    plug._retry_setpoints(mono[0])
    assert 0 not in plug.pending_setpoints
    said = [w for w in _warnings(plug) if "'Room 0'" in w]
    assert said, _warnings(plug)
    assert "2:02pm" in said[0] and "Evohome" in said[0]
    assert "Zone 0" not in said[0]
