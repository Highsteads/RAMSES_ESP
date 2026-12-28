#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_thermostat_actions.py
# Description: The ways a setting reaches the plugin. Increase and Decrease step from a
#              setting still on its way, not only from the last one Evohome reported;
#              Indigo's own Set Heat Setpoint, which has no way to hand a refusal back,
#              says one in the Event Log, naming the room; the timed action answers a
#              refusal, never an exception, when something inside it fails; and a
#              setting sent while the first broker connection is still being made waits
#              for it, through the path a real setting takes.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

OURS    = "01:123456"
GATEWAY = "18:123456"


class FakeZone:
    def __init__(self, setpoint=20.0):
        self.id, self.name, self.address, self.enabled = 1000007, "Bedroom 3 Radiator", "7", True
        self.deviceTypeId = "ramsesZoneThermostat"
        self.heatSetpoint = setpoint
        self.states = {"zoneControllerId": OURS, "setpointHeat": setpoint,
                       "zoneMode": "schedule", "zoneOverrideUntil": ""}

    def updateStatesOnServer(self, states, clearErrorState=True):
        for s in states:
            self.states[s["key"]] = s["value"]


@pytest.fixture
def zone(plug, monkeypatch):
    dev = FakeZone()
    plug.controller_id  = OURS
    plug.gateway_id     = GATEWAY
    plug.gateway_online = True
    plug.mqtt_connected = True
    plug.mqtt_client    = MagicMock()
    plug.mqtt_client.publish.return_value = SimpleNamespace(rc=0)
    monkeypatch.setattr(plug, "_find_zone_device", lambda z: dev)
    return plug, dev


def _thermostat(rp, kind, value):
    return SimpleNamespace(thermostatAction=getattr(rp.indigo.kThermostatAction, kind),
                           actionValue=value)


def _warnings(plug):
    return [c.args[0] for c in plug.logger.warning.call_args_list]


# ==========================================================================
# Finding 66: Increase and Decrease step from the setting on its way
# ==========================================================================

def test_three_presses_up_before_evohome_reports_make_three_steps(zone, rp):
    """setpointHeat moves only when the controller reports back, so every press made
    before that stepped from the same 20, and the zone ended at 21, not 23."""
    plug, dev = zone
    for _ in range(3):
        plug.actionControlThermostat(_thermostat(rp, "IncreaseHeatSetpoint", 1.0), dev)
    assert plug.pending_setpoints[7]["sp"] == 23.0


def test_a_press_down_steps_from_the_setting_on_its_way(zone, rp):
    plug, dev = zone
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 22.0), dev)
    plug.actionControlThermostat(_thermostat(rp, "DecreaseHeatSetpoint", 0.5), dev)
    assert plug.pending_setpoints[7]["sp"] == 21.5


def test_with_nothing_on_its_way_a_press_steps_from_the_reported_setting(zone, rp):
    plug, dev = zone
    plug.actionControlThermostat(_thermostat(rp, "IncreaseHeatSetpoint", 1.0), dev)
    assert plug.pending_setpoints[7]["sp"] == 21.0


# ==========================================================================
# Finding 70: Indigo's own Set Heat Setpoint says a refusal
# ==========================================================================

def test_a_refused_setting_from_indigo_is_a_warning_naming_the_room(zone, rp):
    plug, dev = zone
    plug.gateway_online = False
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), dev)
    said = _warnings(plug)
    assert any("Bedroom 3 Radiator" in w and "21 degrees" in w
               and "the gateway is offline" in w for w in said), said
    assert plug.logger.error.call_count == 0


def test_a_refused_setting_from_indigo_is_not_recorded_as_sent(zone, rp):
    plug, dev = zone
    plug.gateway_online = False
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), dev)
    assert plug.pending_setpoints == {}
    assert plug._sent_log == {} and plug._sent_history == {}
    assert plug.mqtt_client.publish.call_count == 0


def test_the_same_refusal_is_said_once_per_room_until_one_is_accepted(zone, rp):
    plug, dev = zone
    plug.mqtt_connected = False
    plug._first_connect_started = time.time() - 60      # long past the start-up wait
    for value in (21.0, 21.5, 22.0):
        plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", value), dev)
    assert len([w for w in _warnings(plug) if "Bedroom 3 Radiator" in w]) == 1
    plug.mqtt_connected = True
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 19.0), dev)
    plug.mqtt_connected = False
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 18.0), dev)
    assert len([w for w in _warnings(plug) if "Bedroom 3 Radiator" in w]) == 2


def test_a_setting_from_indigo_is_still_permanent(zone, rp):
    plug, dev = zone
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), dev)
    sent = plug.mqtt_client.publish.call_args.args[1]
    assert "2349 007 07083402FFFFFF" in sent


# ==========================================================================
# Finding 69: an error inside the timed action is a refusal
# ==========================================================================

def _action(dev, **props):
    return SimpleNamespace(deviceId=dev.id, props=props)


def test_an_error_inside_the_timed_action_is_answered_as_a_refusal(zone, monkeypatch):
    plug, dev = zone

    def lookup_fails(_zone):
        raise RuntimeError("the device lookup failed")

    monkeypatch.setattr(plug, "_find_zone_device", lookup_fails)
    result = plug.action_set_temporary_setpoint(_action(dev, setpoint="21", minutes="120"), dev)
    # A fixed reason, so a caller that warns whenever the reason changes warns once; the
    # error itself, with its traceback, is in RAMSES ESP's own line (audit of batch B2, N7).
    assert result == {"accepted": False, "reason": "RAMSES ESP hit an error, see its log"}
    said = plug.logger.error.call_args.args[0]
    assert "Bedroom 3 Radiator" in said and "the device lookup failed" in said
    assert "Traceback" in said
    assert 7 not in plug.pending_setpoints, "a refused setting could still go out later"


def test_the_same_error_is_logged_once_per_zone_until_a_call_gets_through(zone, monkeypatch):
    plug, dev = zone
    real = plug._find_zone_device
    texts = ["the device lookup failed"]

    def lookup_fails(_zone):
        raise RuntimeError(texts[0])

    monkeypatch.setattr(plug, "_find_zone_device", lookup_fails)
    for _ in range(3):
        plug.action_set_temporary_setpoint(_action(dev, setpoint="21", minutes="120"), dev)
    assert plug.logger.error.call_count == 1
    texts[0] = "something else broke"
    plug.action_set_temporary_setpoint(_action(dev, setpoint="21", minutes="120"), dev)
    assert plug.logger.error.call_count == 2, "a new error for the zone is said"
    monkeypatch.setattr(plug, "_find_zone_device", real)
    assert plug.action_set_temporary_setpoint(
        _action(dev, setpoint="21", minutes="120"), dev)["accepted"] is True
    monkeypatch.setattr(plug, "_find_zone_device", lookup_fails)
    plug.action_set_temporary_setpoint(_action(dev, setpoint="22", minutes="120"), dev)
    assert plug.logger.error.call_count == 3, "after a call got through, it is said again"


def test_an_error_leaves_the_earlier_setting_waiting(zone, monkeypatch):
    plug, dev = zone
    plug.action_set_temporary_setpoint(_action(dev, setpoint="20", minutes="120"), dev)
    earlier = plug.pending_setpoints[7]

    def lookup_fails(_zone):
        raise RuntimeError("the device lookup failed")

    monkeypatch.setattr(plug, "_find_zone_device", lookup_fails)
    result = plug.action_set_temporary_setpoint(_action(dev, setpoint="21", minutes="120"), dev)
    assert result["accepted"] is False
    assert plug.pending_setpoints[7] is earlier


@pytest.mark.parametrize("address", ["not a zone", "", "12", "-1"])
def test_a_bad_zone_address_is_a_refusal_too(zone, address):
    plug, dev = zone
    dev.address = address
    result = plug.action_set_temporary_setpoint(_action(dev, setpoint="21", minutes="120"), dev)
    assert result == {"accepted": False, "reason": "the device has no zone number"}
    assert plug.mqtt_client.publish.call_count == 0
    assert plug.pending_setpoints == {}


# ==========================================================================
# Finding 107: the timed action checks the device as the thermostat path does
# ==========================================================================

def test_the_timed_action_refuses_a_disabled_zone(zone):
    plug, dev = zone
    dev.enabled = False
    for _ in range(2):
        result = plug.action_set_temporary_setpoint(_action(dev, setpoint="21", minutes="120"),
                                                    dev)
        assert result == {"accepted": False, "reason": "the zone is disabled"}
    assert plug.mqtt_client.publish.call_count == 0
    assert plug.pending_setpoints == {}
    said = [w for w in _warnings(plug) if "Bedroom 3 Radiator" in w]
    assert len(said) == 1, "EvoHomeControl calls every cycle, so it is said once"


def test_the_timed_action_refuses_a_device_that_is_not_a_zone(zone):
    plug, dev = zone
    dev.deviceTypeId = "ramsesBoilerRelay"
    result = plug.action_set_temporary_setpoint(_action(dev, setpoint="21", minutes="120"), dev)
    assert result == {"accepted": False, "reason": "the device is not a RAMSES ESP zone"}
    assert plug.mqtt_client.publish.call_count == 0
    assert "Bedroom 3 Radiator" in plug.logger.error.call_args.args[0]


# ==========================================================================
# Finding 122: the start-up wait, through the path a setting takes
# ==========================================================================

@pytest.fixture
def starting(zone, rp, monkeypatch):
    """The plugin has just said it is ready; the broker connection is still being made.
    The wait's pause moves a fake clock, so no real time passes."""
    plug, dev = zone
    clock = [1_800_000_000.0]
    pauses = []

    def now():
        # Each reading moves on a little too, so a wait that ignored the fake pause and
        # slept for real would still end (and fail) rather than hang the suite.
        clock[0] += 0.25
        return clock[0]

    monkeypatch.setattr(rp.time, "time", now)

    def pause(seconds):
        pauses.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(rp.time, "sleep", pause)
    plug.mqtt_connected = False
    plug._first_connect_started = clock[0]
    return plug, dev, clock, pauses


def test_a_setting_sent_while_connecting_waits_and_goes(starting, rp, monkeypatch):
    plug, dev, _clock, pauses = starting

    def pause(seconds):
        pauses.append(seconds)
        if len(pauses) == 2:
            plug.mqtt_connected = True      # paho reports the connection

    monkeypatch.setattr(rp.time, "sleep", pause)
    assert plug._validate_and_publish_setpoint(dev, 20.0, "set") == (True, "")
    assert len(pauses) == 2
    assert plug.mqtt_client.publish.call_count == 1


def test_a_setting_sent_while_connecting_is_refused_only_after_the_wait(starting, rp):
    plug, dev, clock, pauses = starting
    started = clock[0]
    assert plug._validate_and_publish_setpoint(dev, 20.0, "set") == (False, "MQTT is not connected")
    assert pauses, "it did not wait at all"
    assert clock[0] >= started + rp.MQTT_START_GRACE_SECONDS


def test_one_zone_with_a_bad_address_among_good_ones_is_said_once(zone, monkeypatch):
    plug, good = zone
    bad = FakeZone()
    bad.id, bad.address, bad.name = 1000099, "not a zone", "Odd Radiator"
    monkeypatch.setattr(plug, "_find_zone_device", lambda z: good)
    for _ in range(3):
        assert plug.action_set_temporary_setpoint(
            _action(bad, setpoint="21", minutes="120"), bad)["accepted"] is False
        assert plug.action_set_temporary_setpoint(
            _action(good, setpoint="21", minutes="120"), good)["accepted"] is True
    said = [w for w in _warnings(plug) if "Odd Radiator" in w]
    assert len(said) == 1, said
    bad.address = "3"                                  # fixed, then broken again
    plug.action_set_temporary_setpoint(_action(bad, setpoint="21", minutes="120"), bad)
    bad.address = "nope"
    plug.action_set_temporary_setpoint(_action(bad, setpoint="21", minutes="120"), bad)
    assert len([w for w in _warnings(plug) if "Odd Radiator" in w]) == 2


# ==========================================================================
# One bad zone among good ones is said once, whichever path it arrives by
# ==========================================================================

def _bad_zone_among_good(plug, dev):
    bad = FakeZone()
    bad.id, bad.name, bad.address = 1000099, "Spare Radiator", "not a zone"
    return bad


def _says_bad_zone(plug):
    return [w for w in _warnings(plug) if "Spare Radiator" in w]


def test_indigos_set_heat_setpoint_says_a_bad_zone_once_among_good_ones(zone, rp):
    plug, dev = zone
    bad = _bad_zone_among_good(plug, dev)
    for value in (20.0, 21.0, 22.0):
        plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", value), bad)
        plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", value), dev)
    assert len(_says_bad_zone(plug)) == 1
    assert plug.pending_setpoints.get(7) is not None, "the good zone was still accepted"


def test_indigos_path_says_a_zone_again_when_it_is_mended_and_broken_again(zone, rp):
    plug, dev = zone
    bad = _bad_zone_among_good(plug, dev)
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), bad)
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), bad)
    assert len(_says_bad_zone(plug)) == 1
    bad.address = "3"                                  # mended and accepted
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), bad)
    assert plug.pending_setpoints.get(3) is not None
    bad.address = "not a zone"                         # broken again
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), bad)
    assert len(_says_bad_zone(plug)) == 2


def test_the_indigo_path_and_the_timed_action_share_one_warning(zone, rp):
    plug, dev = zone
    bad = _bad_zone_among_good(plug, dev)
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), bad)
    plug.action_set_temporary_setpoint(_action(bad, setpoint="21", minutes="120"), bad)
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), dev)
    plug.action_set_temporary_setpoint(_action(bad, setpoint="21", minutes="120"), bad)
    assert len(_says_bad_zone(plug)) == 1


def test_a_refusal_the_caller_says_is_not_marked_as_said_by_the_function(zone):
    plug, dev = zone
    bad = _bad_zone_among_good(plug, dev)
    ok, reason = plug._validate_and_publish_setpoint(bad, 21.0, "set", say_refusal=False)
    assert (ok, reason) == (False, "the device has no zone number")
    assert bad.id not in plug._zone_number_said
    assert _says_bad_zone(plug) == []


# ==========================================================================
# A temperature that is not a finite number is refused, never bounded
# ==========================================================================
# min() and max() turned "nan" and "inf" into a real setting of 8 or 35 degrees.

NOT_FINITE = ["nan", "NaN", "-nan", "inf", "-inf", "Infinity", "1e999"]


def _nothing_sent(plug):
    return (plug.mqtt_client.publish.call_count == 0 and plug.pending_setpoints == {}
            and plug._sent_log == {} and plug._sent_history == {})


@pytest.mark.parametrize("text", NOT_FINITE)
def test_a_timed_setting_that_is_not_finite_is_refused_with_one_line(zone, text):
    plug, dev = zone
    got = plug.action_set_temporary_setpoint(_action(dev, setpoint=text, minutes="60"), dev)
    assert got == {"accepted": False, "reason": "the setpoint is not a number"}
    assert _nothing_sent(plug)
    said = [c.args[0] for c in plug.logger.error.call_args_list]
    assert len(said) == 1 and dev.name in said[0] and f"'{text}'" in said[0], said
    assert _warnings(plug) == []


@pytest.mark.parametrize("kind", ["SetHeatSetpoint", "IncreaseHeatSetpoint",
                                  "DecreaseHeatSetpoint"])
@pytest.mark.parametrize("text", NOT_FINITE)
def test_an_indigo_setting_that_is_not_finite_is_refused_with_one_line(zone, rp, kind, text):
    plug, dev = zone
    plug.actionControlThermostat(_thermostat(rp, kind, text), dev)
    assert _nothing_sent(plug)
    said = _warnings(plug)
    assert len(said) == 1 and dev.name in said[0] and "not a number" in said[0], said
    assert plug.logger.error.call_count == 0


def test_a_step_from_a_reported_setting_that_is_not_finite_is_refused(zone, rp):
    plug, dev = zone
    dev.heatSetpoint = float("nan")
    plug.actionControlThermostat(_thermostat(rp, "IncreaseHeatSetpoint", 1.0), dev)
    assert _nothing_sent(plug)


def test_a_setting_on_its_way_is_kept_when_one_that_is_not_finite_follows(zone, rp):
    plug, dev = zone
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", 21.0), dev)
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", float("nan")), dev)
    assert plug.pending_setpoints[7]["sp"] == 21.0
    assert plug.mqtt_client.publish.call_count == 1


@pytest.mark.parametrize("value, sent", [(3.0, 8.0), (50.0, 35.0)])
def test_a_real_number_out_of_range_is_still_bounded(zone, rp, value, sent):
    plug, dev = zone
    plug.actionControlThermostat(_thermostat(rp, "SetHeatSetpoint", value), dev)
    assert plug.pending_setpoints[7]["sp"] == sent
