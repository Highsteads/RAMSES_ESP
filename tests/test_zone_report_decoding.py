#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_zone_report_decoding.py
# Description: What the controller's zone reports are turned into. RAMSES's "no
#              reading" values and figures no room can have are not written as readings;
#              a zone name padded with 0x7F is no name; a new zone device is not shown
#              0 degrees and "schedule" before anything has been heard; the moment a
#              temperature was last reported is the Mac's, not the gateway's clock; and a
#              2309 and a 2349 heard in the same five seconds are each applied as what
#              they are.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

OURS    = "01:123456"
GATEWAY = "18:123456"


def _frame(opcode, payload, verb="I", sender=OURS):
    """A RAMSES line split into fields, the way _parse_ramses_message does it."""
    return ["045", verb, "---", sender, "--:------", OURS, opcode,
            f"{len(payload) // 2:03d}", payload]


class FakeZone:
    def __init__(self, states=None):
        self.id, self.name, self.address, self.enabled = 1000007, "Bedroom 3 Radiator", "7", True
        self.states = {"zoneControllerId": OURS, "setpointHeat": 20.0,
                       "zoneMode": "schedule", "zoneOverrideUntil": ""}
        self.states.update(states or {})

    def updateStatesOnServer(self, states, clearErrorState=True):
        for s in states:
            self.states[s["key"]] = s["value"]


@pytest.fixture
def heard(plug):
    plug.controller_id = OURS
    return plug


@pytest.fixture
def zone(plug, monkeypatch):
    dev = FakeZone()
    plug.controller_id  = OURS
    plug.gateway_id     = GATEWAY
    plug.gateway_online = True
    plug.mqtt_connected = True
    plug.mqtt_client    = MagicMock()
    plug.mqtt_client.publish.return_value = SimpleNamespace(rc=0)
    monkeypatch.setattr(plug, "_find_zone_device", lambda z: dev if z == 7 else None)
    for name in ("_publish_gateway_status", "_publish_trv_states", "_publish_relay_states"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, "_watchdog_tick", lambda *_a: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    monkeypatch.setattr(plug, "_check_gateway_deaf", lambda _n: None)
    monkeypatch.setattr(plug, "_mqtt_watch", lambda _n: None)
    plug._zone_names_requested = True
    return plug, dev


def _debugs(plug):
    return [c.args[0] for c in plug.logger.debug.call_args_list]


# ==========================================================================
# Finding 74: values that are not readings
# ==========================================================================

@pytest.mark.parametrize("raw", ["7FFF", "7EFF", "31FF"])
def test_the_no_reading_values_decode_as_nothing(plug, raw):
    assert plug._parse_temp_bytes(f"07{raw}", 1) is None


@pytest.mark.parametrize("raw", ["7EFF", "31FF"])
def test_a_room_temperature_that_is_no_reading_is_not_taken(heard, raw):
    payload = f"07{raw}0807D0"                   # zone 7 no reading, zone 8 at 20.0
    heard._parse_opcode_30c9(_frame("30C9", payload), payload, "ts")
    assert 7 not in heard.pending_updates
    assert heard.pending_updates[8]["temp"] == pytest.approx(20.0)


@pytest.mark.parametrize("raw", ["2000", "1771", "F82F"])     # 81.92, 60.01, -20.01
def test_a_room_temperature_no_room_can_have_is_dropped(heard, raw):
    payload = f"07{raw}"
    heard._parse_opcode_30c9(_frame("30C9", payload), payload, "ts")
    assert 7 not in heard.pending_updates
    assert heard._last_ctl_temp_time == 0.0, "an impossible figure counted as the feed working"


@pytest.mark.parametrize("raw, value", [("1770", 60.0), ("F830", -20.0)])
def test_the_edges_of_the_temperature_range_are_still_readings(heard, raw, value):
    payload = f"07{raw}"
    heard._parse_opcode_30c9(_frame("30C9", payload), payload, "ts")
    assert heard.pending_updates[7]["temp"] == pytest.approx(value)


def test_an_impossible_temperature_is_said_once_per_zone_and_value(heard):
    payload = "072000"                           # 81.92 degrees
    for _ in range(3):
        heard._parse_opcode_30c9(_frame("30C9", payload), payload, "ts")
    lines = [d for d in _debugs(heard) if "81.92" in d]
    assert len(lines) == 1 and "Zone 7" in lines[0]


@pytest.mark.parametrize("raw", ["7EFF", "31FF", "012C", "0FA0"])   # no reading, 3.0, 40.0
def test_a_setpoint_that_is_no_reading_or_impossible_is_not_taken(heard, raw):
    payload = f"07{raw}"
    heard._parse_opcode_2309(_frame("2309", payload), payload, "ts")
    assert 7 not in heard.pending_updates


@pytest.mark.parametrize("raw", ["7EFF", "31FF", "00C8"])            # no reading, 2.0
def test_a_mode_report_with_an_impossible_setpoint_keeps_only_its_mode(heard, raw):
    payload = f"07{raw}02FFFFFF"
    heard._parse_opcode_2349(_frame("2349", payload), payload, "ts")
    rec = heard.pending_updates[7]
    assert rec["mode"] == "permanent override"
    assert "mode_setpoint" not in rec and "setpoint" not in rec


def test_the_edges_of_the_setpoint_range_are_still_readings(heard):
    payload = "0701F4" + "080DAC"                # 5.0 and 35.0
    heard._parse_opcode_2309(_frame("2309", payload), payload, "ts")
    assert heard.pending_updates[7]["setpoint"] == pytest.approx(5.0)
    assert heard.pending_updates[8]["setpoint"] == pytest.approx(35.0)


# ==========================================================================
# Finding 76: a zone name padded with 0x7F
# ==========================================================================

def _name_payload(zone, name_bytes):
    return f"{zone:02X}00" + name_bytes.hex().upper()


def test_a_name_made_only_of_padding_is_no_name(heard):
    payload = _name_payload(3, b"\x7f" * 20)
    heard._parse_opcode_0004(_frame("0004", payload, verb="RP"), payload, "ts")
    assert heard.pending_zone_names == {}


def test_a_name_padded_with_0x7f_is_cut_at_the_padding(heard):
    payload = _name_payload(3, b"Study" + b"\x7f" * 15)
    heard._parse_opcode_0004(_frame("0004", payload, verb="RP"), payload, "ts")
    assert heard.pending_zone_names == {3: "Study"}


def test_a_name_padded_with_nulls_still_reads(heard):
    payload = _name_payload(0, b"Living Room" + b"\x00" * 9)
    heard._parse_opcode_0004(_frame("0004", payload, verb="RP"), payload, "ts")
    assert heard.pending_zone_names == {0: "Living Room"}


@pytest.mark.parametrize("pad", [b"\x00", b"\x7f"])
def test_a_name_ends_at_its_first_padding_byte(heard, pad):
    """What follows the padding is not part of the name, even if it looks like text."""
    payload = _name_payload(2, b"Bed" + pad + b"room 3" + pad * 10)
    heard._parse_opcode_0004(_frame("0004", payload, verb="RP"), payload, "ts")
    assert heard.pending_zone_names == {2: "Bed"}


def test_control_characters_are_left_out_of_a_name(heard):
    payload = _name_payload(4, b"Hall\x01way" + b"\x00" * 12)
    heard._parse_opcode_0004(_frame("0004", payload, verb="RP"), payload, "ts")
    assert heard.pending_zone_names == {4: "Hallway"}


def test_a_name_for_a_domain_code_is_not_taken(heard):
    payload = _name_payload(0xFC, b"Relay" + b"\x00" * 15)
    heard._parse_opcode_0004(_frame("0004", payload, verb="RP"), payload, "ts")
    assert heard.pending_zone_names == {}


# ==========================================================================
# Finding 77: a new zone device
# ==========================================================================

def test_a_new_zone_device_is_not_shown_readings_nobody_heard(plug, monkeypatch):
    written = []
    monkeypatch.setattr(plug, "_write_states", lambda dev, states: written.extend(states))
    monkeypatch.setattr(plug, "_get_or_create_folder", lambda _name: 1)
    dev = plug._create_zone_device(5, OURS)
    assert dev is not None
    keys = {s["key"]: s["value"] for s in written}
    assert "temperatureInput1" not in keys
    assert "setpointHeat" not in keys
    assert keys["zoneMode"] == "unknown"


def test_the_first_mode_report_on_a_new_device_is_not_called_a_change(zone):
    plug, dev = zone
    dev.states = {"zoneControllerId": OURS, "zoneMode": "unknown"}
    plug._apply_mode_update(7, {"mode": "permanent override", "until": "", "setpoint": 21.0,
                                "ts": "", "controller_id": OURS})
    assert dev.states["zoneMode"] == "permanent override"
    assert "setpointSource" not in dev.states
    said = [c.args[0] for c in plug.logger.info.call_args_list]
    assert not any("from outside Indigo" in s for s in said), said


def test_after_the_first_report_a_change_is_judged_as_before(zone):
    plug, dev = zone
    dev.states = {"zoneControllerId": OURS, "zoneMode": "unknown"}
    plug._apply_mode_update(7, {"mode": "schedule", "until": "", "setpoint": 18.0,
                                "ts": "", "controller_id": OURS})
    plug._apply_mode_update(7, {"mode": "permanent override", "until": "", "setpoint": 22.0,
                                "ts": "", "controller_id": OURS})
    assert dev.states["setpointSource"] == "manual"


# ==========================================================================
# Finding 80: when a temperature was last reported is the Mac's time
# ==========================================================================

def test_the_last_reported_time_is_when_the_mac_heard_it(zone, rp, monkeypatch, london):
    plug, dev = zone
    mac_now = datetime(2026, 12, 7, 14, 0, 5).timestamp()
    monkeypatch.setattr(rp.time, "time", lambda: mac_now)
    # The gateway's clock is three hours fast.
    plug._parse_ramses_message(f"045 I --- {OURS} --:------ {OURS} 30C9 003 0707D0",
                               "2026-12-07T17:00:05+00:00")
    plug._main_loop_pass()
    assert dev.states["temperatureInput1"] == pytest.approx(20.0)
    assert dev.states["temperatureSeenEpoch"] == int(mac_now)
    assert dev.states["temperatureSeen"] == "2026-12-07 14:00:05"


# ==========================================================================
# Finding 81: a 2309 and a 2349 heard in the same pass
# ==========================================================================

def _until(minutes=120):
    return datetime.now().replace(second=0, microsecond=0) + timedelta(minutes=minutes)


def _hear(plug, opcode, payload):
    plug._parse_ramses_message(f"045 I --- {OURS} --:------ {OURS} {opcode} "
                               f"{len(payload) // 2:03d} {payload}", "")


def _timed_payload(setpoint_hex, until):
    return (f"07{setpoint_hex}04FFFFFF{until.minute:02X}{until.hour:02X}{until.day:02X}"
            f"{until.month:02X}{until.year:04X}")


def test_a_mode_report_is_judged_on_its_own_temperature(zone):
    """Our 21 confirmed by a 2349, then a 2309 at 21.5 before the drain: the 2309's
    temperature used to stand in for the 2349's, so our own echo read as a change by
    hand, and the confirmation path for the 2309 never ran."""
    plug, dev = zone
    until = _until()
    assert plug._validate_and_publish_setpoint(dev, 21.0, "set", until=until) == (True, "")
    _hear(plug, "2349", _timed_payload("0834", until))     # 21.0, our end time
    _hear(plug, "2309", "070866")                            # 21.5, heard after it
    plug._main_loop_pass()
    assert plug.pending_setpoints == {}, "our command was not confirmed"
    assert dev.states["setpointSource"] == "indigo"
    assert dev.states["setpointHeat"] == pytest.approx(21.5), "the newer report lost"


def test_a_setpoint_report_heard_first_is_applied_first(zone):
    plug, dev = zone
    _hear(plug, "2309", "070866")                            # 21.5
    _hear(plug, "2349", "07083402FFFFFF")                    # then 21.0 permanent
    plug._main_loop_pass()
    assert dev.states["setpointHeat"] == pytest.approx(21.0)
    assert dev.states["zoneMode"] == "permanent override"


def test_a_setpoint_report_alone_still_confirms_the_temperature(zone):
    plug, dev = zone
    until = _until()
    plug._validate_and_publish_setpoint(dev, 21.0, "set", until=until)
    _hear(plug, "2309", "070834")
    plug._main_loop_pass()
    assert plug.pending_setpoints[7]["sp_ok"] is True
