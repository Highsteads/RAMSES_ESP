#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_1_11_fixes.py
# Description: 1.11.0 regressions - frames taken only from our own controller, a
#              gateway that is connected but deaf, setpoints shown only once the
#              controller reports them, garbled frames, and the startup lines.
# Author:      CliveS & Claude Opus 5.5
# Date:        28-09-2026
# Version:     1.0

import ast
import os
import time
import types
from unittest.mock import MagicMock

import pytest

OURS    = "01:200001"
THEIRS  = "01:999999"
VALVE   = "04:200004"
GATEWAY = "18:200002"

_SP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                   "RAMSES_ESP.indigoPlugin", "Contents", "Server Plugin")


def _frame(sender, dest, opcode, payload, verb="I"):
    """A RAMSES line split into fields, the way _parse_ramses_message does it."""
    length = f"{len(payload) // 2:03d}"
    return ["045", verb, "---", sender, "--:------", dest, opcode, length, payload]


class FakeZone:
    def __init__(self, name="Hall Kitchen Radiator", address="3", states=None):
        self.id      = 1138438804
        self.name    = name
        self.address = address
        self.enabled = True
        self.states  = dict(states or {"zoneControllerId": OURS})
        self.writes  = []

    def updateStatesOnServer(self, states, clearErrorState=True):
        self.writes.append(list(states))
        for s in states:
            self.states[s["key"]] = s["value"]

    def updateStateOnServer(self, key, value, clearErrorState=True, **kw):
        self.writes.append([{"key": key, "value": value}])
        self.states[key] = value


# ==========================================================================
# Frames from our own controller only
# ==========================================================================

def test_a_valve_reporting_its_own_setpoint_is_not_taken_as_the_zones(plug):
    """Captured 28-09-2026: a valve sends 2309 TO the controller with what it holds,
    which just after a change is the old value."""
    plug.controller_id = OURS
    plug._parse_opcode_2309(_frame(VALVE, OURS, "2309", "040320"), "040320", "ts")
    assert plug.pending_updates == {}


def test_a_valve_temperature_addressed_to_the_controller_is_not_taken(plug):
    plug.controller_id = OURS
    plug._parse_opcode_30c9(_frame(VALVE, OURS, "30C9", "0407D0"), "0407D0", "ts")
    assert plug.pending_updates == {}


def test_the_controllers_own_broadcast_is_taken(plug):
    plug.controller_id = OURS
    plug._parse_opcode_2309(_frame(OURS, OURS, "2309", "040320"), "040320", "ts")
    assert plug.pending_updates[4]["setpoint"] == pytest.approx(8.0)


def test_a_neighbours_controller_is_ignored_and_mentioned_once(plug):
    plug.controller_id = OURS
    for _ in range(3):
        plug._parse_opcode_2309(_frame(THEIRS, THEIRS, "2309", "040834"), "040834", "ts")
        plug._parse_opcode_2349(_frame(THEIRS, THEIRS, "2349", "04083402FFFFFF"),
                                "04083402FFFFFF", "ts")
    assert plug.pending_updates == {}
    mentions = [c for c in plug.logger.info.call_args_list if THEIRS in c.args[0]]
    assert len(mentions) == 1


def test_the_first_controller_heard_is_learned_and_queued_for_saving(plug):
    assert plug.controller_id == ""
    plug._parse_opcode_2309(_frame(OURS, OURS, "2309", "040320"), "040320", "ts")
    assert plug.controller_id == OURS
    assert plug.pending_controller_id == OURS


def test_an_existing_install_takes_its_controller_from_the_zone_devices(plug, rp, monkeypatch):
    devs = {1: FakeZone(states={"zoneControllerId": OURS}),
            2: FakeZone(states={"zoneControllerId": OURS})}
    monkeypatch.setattr(rp.indigo, "devices", devs, raising=False)
    plug.zone_devices = {0: 1, 1: 2}
    assert plug._controller_from_zone_devices() == OURS


def test_zone_devices_that_disagree_decide_nothing(plug, rp, monkeypatch):
    devs = {1: FakeZone(states={"zoneControllerId": OURS}),
            2: FakeZone(states={"zoneControllerId": THEIRS})}
    monkeypatch.setattr(rp.indigo, "devices", devs, raising=False)
    plug.zone_devices = {0: 1, 1: 2}
    assert plug._controller_from_zone_devices() == ""


def test_a_neighbours_valve_is_not_filed_into_our_zones(plug):
    plug.controller_id = OURS
    plug.trv = MagicMock()
    fields = _frame(VALVE, THEIRS, "3150", "0400")
    plug._note_trv_packet(fields, "0400", "3150")
    plug.trv.record.assert_not_called()
    plug._note_trv_packet(_frame(VALVE, OURS, "3150", "0400"), "0400", "3150")
    plug.trv.record.assert_called_once()


def test_a_neighbours_boiler_demand_is_ignored(plug):
    plug.controller_id = OURS
    plug._note_relay_packet(_frame(THEIRS, THEIRS, "3150", "FCC8"), "FCC8", "3150")
    assert plug.boiler_demand["heat"] is None
    plug._note_relay_packet(_frame(OURS, OURS, "3150", "FCC8"), "FCC8", "3150")
    assert plug.boiler_demand["heat"] == 100


# ==========================================================================
# A gateway that is connected but deaf
# ==========================================================================

def test_deaf_needs_a_gateway_that_claims_to_be_online(rp):
    deaf = rp.Plugin._gateway_is_deaf
    now = 10_000.0
    assert deaf(now, True, True, True, now - 1000, now - 2000) is True
    assert deaf(now, True, True, True, now - 60, now - 2000) is False
    assert deaf(now, True, False, True, now - 1000, now - 2000) is False   # last will covers it
    assert deaf(now, True, None, True, now - 1000, now - 2000) is False
    assert deaf(now, False, True, True, now - 1000, now - 2000) is False   # our link is down
    assert deaf(now, True, True, False, now - 1000, now - 2000) is False   # not listening yet
    # A fresh subscription gets the whole window before it can be called deaf.
    assert deaf(now, True, True, True, 0.0, now - 60) is False


def _deaf_ready(plug):
    now = time.time()
    plug.mqtt_connected     = True
    plug.gateway_online     = True
    plug.gateway_subscribed = True
    plug.gateway_id         = GATEWAY
    plug.mqtt_client        = MagicMock()
    plug._last_rx_time      = now - 1000
    plug._rx_listen_since   = now - 2000
    return now


def test_a_deaf_gateway_arms_the_alert_and_the_watchdog(plug):
    now = _deaf_ready(plug)
    plug._check_gateway_deaf(now)
    assert plug.gateway_deaf is True
    assert plug.gateway_offline_since == now
    plug._check_gateway_deaf(now + 5)
    assert plug.logger.warning.call_count == 1, "said once, not every pass"


def test_a_deaf_gateway_shows_as_offline(rp):
    assert rp.Plugin._gateway_status(True, True, True) == "offline"
    assert rp.Plugin._gateway_status(True, True, False) == "online"


def test_a_message_arriving_ends_the_deaf_spell(plug):
    now = _deaf_ready(plug)
    plug._check_gateway_deaf(now)
    plug.gateway_alert_sent = True
    plug._note_rx(now + 10)
    assert plug.gateway_deaf is False
    assert plug.gateway_offline_since is None
    assert plug.pending_gateway_alert == "restored"


def test_the_gateway_rejoining_gives_it_a_fresh_window(plug):
    # A rejoin restarts the listening window, but only a radio message ends the deaf
    # spell (07-12-2026, finding 13): rejoining the broker proves nothing about the radio.
    now = _deaf_ready(plug)
    plug._check_gateway_deaf(now)
    plug._handle_info_message(f"RAMSES/GATEWAY/{GATEWAY}", "online",
                              ["RAMSES", "GATEWAY", GATEWAY])
    assert plug.gateway_deaf is True
    assert plug._rx_listen_since >= now


def test_the_watchdog_is_rearmed_if_something_clears_the_timer(plug):
    now = _deaf_ready(plug)
    plug._check_gateway_deaf(now)
    plug.gateway_offline_since = None
    plug._check_gateway_deaf(now + 5)
    assert plug.gateway_offline_since == now + 5


# ==========================================================================
# Setpoints
# ==========================================================================

@pytest.fixture
def sending(plug, monkeypatch):
    zone = FakeZone()
    plug.mqtt_connected = True
    plug.gateway_online = True
    plug.gateway_id     = GATEWAY
    plug.controller_id  = OURS
    plug.mqtt_client    = MagicMock()
    plug.mqtt_client.publish.return_value = types.SimpleNamespace(rc=0)
    monkeypatch.setattr(plug, "_find_zone_device", lambda z: zone)
    return plug, zone


def test_a_sent_setpoint_is_not_shown_until_the_controller_reports_it(sending):
    plug, zone = sending
    plug._validate_and_publish_setpoint(zone, 20.5, "set")
    assert plug.mqtt_client.publish.call_count == 1
    assert "setpointHeat" not in zone.states
    assert plug.pending_setpoints[3]["sp"] == pytest.approx(20.5)


def test_the_controllers_report_confirms_it(sending):
    """The 2309 shows the temperature at once; the command clears only when the 2349
    reports the same mode back (1.17.0)."""
    plug, zone = sending
    plug._validate_and_publish_setpoint(zone, 20.5, "set")
    plug._apply_setpoint_update(3, {"setpoint": 20.5, "ts": "", "controller_id": OURS})
    assert zone.states["setpointHeat"] == pytest.approx(20.5)
    assert 3 in plug.pending_setpoints
    plug._apply_mode_update(3, {"setpoint": 20.5, "mode": "permanent override", "until": "",
                                "ts": "", "controller_id": OURS})
    assert plug.pending_setpoints == {}


def test_the_old_value_one_step_away_does_not_confirm_it(sending):
    plug, zone = sending
    plug._validate_and_publish_setpoint(zone, 20.5, "set")
    plug._confirm_setpoint(3, 20.0)
    assert 3 in plug.pending_setpoints


def test_an_unconfirmed_setpoint_is_resent_then_given_up(sending):
    plug, zone = sending
    plug._validate_and_publish_setpoint(zone, 20.5, "set")
    t0 = plug.pending_setpoints[3]["first"]
    plug._retry_setpoints(t0 + 10)
    assert plug.mqtt_client.publish.call_count == 1, "not yet"
    for offset in (16, 32, 48, 64):
        plug._retry_setpoints(t0 + offset)
    assert plug.mqtt_client.publish.call_count == 5
    plug._retry_setpoints(t0 + 200)
    assert plug.mqtt_client.publish.call_count == 5, "five sends in all"
    assert plug.logger.warning.call_count == 0
    plug._retry_setpoints(t0 + 301)
    assert 3 not in plug.pending_setpoints
    assert "not confirmed" in plug.logger.warning.call_args.args[0]


def test_a_refused_publish_is_not_recorded(sending):
    plug, zone = sending
    plug.mqtt_client.publish.return_value = types.SimpleNamespace(rc=4)
    plug._validate_and_publish_setpoint(zone, 20.5, "set")
    assert plug.pending_setpoints == {}
    assert plug.logger.error.called


@pytest.mark.parametrize("offline,deaf", [(True, False), (False, True)])
def test_nothing_is_sent_through_a_gateway_that_cannot_pass_it_on(sending, offline, deaf):
    plug, zone = sending
    plug.gateway_online = False if offline else True
    plug.gateway_deaf   = deaf
    plug._validate_and_publish_setpoint(zone, 20.5, "set")
    plug._validate_and_publish_setpoint(zone, 21.0, "set")
    plug.mqtt_client.publish.assert_not_called()
    assert plug.logger.error.call_count == 1, "said once per outage"


def test_no_resends_while_the_gateway_is_down(sending):
    plug, zone = sending
    plug._validate_and_publish_setpoint(zone, 20.5, "set")
    t0 = plug.pending_setpoints[3]["first"]
    plug.gateway_deaf = True
    plug._retry_setpoints(t0 + 61)
    assert plug.mqtt_client.publish.call_count == 1
    plug._retry_setpoints(t0 + 1801)
    assert plug.pending_setpoints == {}, "a command left from a long outage is forgotten"


# ==========================================================================
# Garbled frames, and the startup lines
# ==========================================================================

def test_a_garbled_frame_is_not_logged_as_an_error(plug):
    plug.controller_id = OURS
    plug._parse_ramses_message(f"045 I --- {OURS} --:------ {OURS} 30C9 003 04ZZZZ", "ts")
    plug.logger.error.assert_not_called()


def test_startup_says_one_line_at_info():
    with open(os.path.join(_SP, "plugin.py"), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    startup = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == "startup")
    infos = [n for n in ast.walk(startup)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "info"]
    assert len(infos) == 1


# ==========================================================================
# 1.19.0 - a gateway that hears the valves but not our controller
# ==========================================================================

def _ctl_silent_ready(plug):
    """Radio messages are arriving, but the last one from our controller is old."""
    now = _deaf_ready(plug)
    plug.controller_id     = OURS
    plug._last_rx_time     = now - 5          # a valve, five seconds ago
    plug._last_ctl_rx_time = now - 1000
    return now


def test_a_silent_controller_counts_as_deaf_though_valves_are_heard(plug):
    now = _ctl_silent_ready(plug)
    plug._check_gateway_deaf(now)
    assert plug.gateway_deaf is True
    assert plug._deaf_reason == "controller"
    assert plug.gateway_offline_since == now, "arms the alert and the watchdog"
    plug._check_gateway_deaf(now + 5)
    assert plug.logger.warning.call_count == 1, "said once, not every pass"


def test_a_controller_heard_lately_is_not_silent(plug):
    now = _ctl_silent_ready(plug)
    plug._last_ctl_rx_time = now - 600
    plug._check_gateway_deaf(now)
    assert plug.gateway_deaf is False


def test_no_controller_learned_means_nothing_to_miss(plug):
    now = _ctl_silent_ready(plug)
    plug.controller_id = ""
    plug._check_gateway_deaf(now)
    assert plug.gateway_deaf is False


def test_a_fresh_subscription_gives_the_controller_the_whole_window(plug):
    now = _ctl_silent_ready(plug)
    plug._last_ctl_rx_time = 0.0
    plug._rx_listen_since  = now - 60
    plug._check_gateway_deaf(now)
    assert plug.gateway_deaf is False


def test_a_valve_does_not_end_a_controller_silence_but_the_controller_does(plug):
    now = _ctl_silent_ready(plug)
    plug._check_gateway_deaf(now)
    plug.gateway_alert_sent = True
    plug._handle_rx_message('{"msg": "070 I --- 04:200004 --:------ %s 3150 002 0400"}' % OURS)
    assert plug.gateway_deaf is True
    assert plug.pending_gateway_alert is None
    plug._handle_rx_message('{"msg": "062 I --- %s --:------ %s 1F09 003 FF0730"}' % (OURS, OURS))
    assert plug.gateway_deaf is False
    assert plug._deaf_reason == ""
    assert plug.gateway_offline_since is None
    assert plug.pending_gateway_alert == "restored"


def test_another_controller_does_not_end_the_silence(plug):
    now = _ctl_silent_ready(plug)
    plug._check_gateway_deaf(now)
    plug._handle_rx_message('{"msg": "062 I --- 01:999999 --:------ 01:999999 1F09 003 FF0730"}')
    assert plug.gateway_deaf is True


def test_the_gateway_rejoining_does_not_end_a_controller_silence(plug):
    now = _ctl_silent_ready(plug)
    plug._check_gateway_deaf(now)
    plug.gateway_alert_sent = True
    plug._handle_info_message(f"RAMSES/GATEWAY/{GATEWAY}", "online",
                              ["RAMSES", "GATEWAY", GATEWAY])
    assert plug.gateway_deaf is True, "only hearing the controller ends it"
    assert plug.gateway_offline_since == now, "so the watchdog keeps its count"
    assert plug.pending_gateway_alert is None
    assert plug._rx_listen_since >= now


def test_a_radio_deaf_spell_still_ends_on_any_message(plug):
    now = _deaf_ready(plug)
    plug.controller_id = OURS
    plug._check_gateway_deaf(now)
    assert plug._deaf_reason == "radio"
    plug._handle_rx_message('{"msg": "070 I --- 04:200004 --:------ %s 3150 002 0400"}' % OURS)
    assert plug.gateway_deaf is False


def test_a_setting_is_refused_while_the_controller_is_unheard(sending):
    plug, zone = sending
    plug.gateway_deaf = True
    plug._deaf_reason = "controller"
    ok, why = plug._validate_and_publish_setpoint(zone, 20.5, "set")
    assert ok is False
    assert why == "the gateway is not hearing the Evohome controller"
    plug.mqtt_client.publish.assert_not_called()


def test_the_alert_names_the_controller_and_reads_as_prose(plug, rp, monkeypatch):
    sent = []
    monkeypatch.setattr(plug, "_send_pushover",
                        lambda sender, tag, title, message, priority="0", kind="":
                        sent.append((title, message, priority, kind)))
    # A plug that can be reached, so the alert can promise a restart (07-12-2026).
    plug_dev = types.SimpleNamespace(enabled=True, errorState="", states={"deviceOnline": True})
    monkeypatch.setattr(rp.indigo, "devices", {123: plug_dev}, raising=False)
    plug.gateway_deaf = True
    plug._deaf_reason = "controller"
    plug.gateway_offline_since = time.time() - 300
    plug.wd_enabled, plug.wd_plug_id, plug.wd_offline_minutes = True, 123, 15
    plug._send_gateway_alert("offline")
    plug.gateway_deaf, plug._deaf_reason = False, ""
    plug._send_gateway_alert("restored")
    (t1, m1, p1, k1), (t2, m2, p2, k2) = sent
    assert t1 == rp.TITLE_CONTROLLER_LOST and p1 == "1" and k1 == "offline"
    assert "restarted in about 10 minutes" in m1, "the restart is timed from the outage"
    assert t2 == rp.TITLE_CONTROLLER_BACK and k2 == "restored"
    for text in (m1, m2):
        assert text.endswith(".") and text.isascii()
        assert "|" not in text and "=" not in text
    plug.gateway_deaf = False
    plug._send_gateway_alert("offline")
    assert sent[-1][0] == rp.TITLE_GATEWAY_LOST, "a plain outage keeps its own words"


def test_the_watchdog_names_the_outage_it_is_acting_on(plug):
    assert plug._outage_phrase("20 minutes") == (
        "The heating gateway has been offline for 20 minutes")
    plug.gateway_deaf = True
    plug._deaf_reason = "controller"
    assert plug._outage_phrase("20 minutes") == (
        "The heating gateway has not heard the Evohome controller for 20 minutes")


# --- 1.19.1: a setting sent while the first broker connection is being made ----------------

def _grace(plug, connected=False, started=1000.0):
    plug.mqtt_connected = connected
    plug._first_connect_started = started
    return plug


def test_setting_waits_for_the_first_connection(plug):
    _grace(plug)
    ticks = {"t": 1000.02, "pauses": 0}

    def pause(_secs):
        ticks["pauses"] += 1
        ticks["t"] += 0.05
        if ticks["pauses"] == 2:
            plug.mqtt_connected = True          # paho reports the connection

    assert plug._wait_for_first_connect(now=lambda: ticks["t"], pause=pause) is True
    assert ticks["pauses"] == 2


def test_wait_gives_up_at_the_grace_and_does_not_wait_again(plug):
    _grace(plug)
    ticks = {"t": 1000.0, "pauses": 0}

    def pause(secs):
        ticks["pauses"] += 1
        ticks["t"] += secs

    assert plug._wait_for_first_connect(now=lambda: ticks["t"], pause=pause) is False
    assert 1005.9 <= ticks["t"] <= 1006.06
    before = ticks["pauses"]
    assert plug._wait_for_first_connect(now=lambda: ticks["t"], pause=pause) is False
    assert ticks["pauses"] == before            # a later caller is refused at once


def test_no_wait_before_any_connection_was_started_or_when_connected(plug):
    def boom(_secs):
        raise AssertionError("must not wait")
    assert _grace(plug, started=None)._wait_for_first_connect(pause=boom) is False
    assert _grace(plug, connected=True)._wait_for_first_connect(pause=boom) is True


def test_a_setting_with_no_broker_is_still_refused(plug):
    _deaf_ready(plug)
    plug._last_rx_time = time.time()
    plug.gateway_deaf = False
    plug.mqtt_connected = False
    plug._first_connect_started = time.time() - 60
    ok, why = plug._validate_and_publish_setpoint(FakeZone(), 20.0, "set")
    assert ok is False and why == "MQTT is not connected"


# --- 1.19.3: the wait must already be running when startup() says "ready" ------------------

def test_startup_starts_the_first_connect_clock(plug):
    """EvoHomeControl sends within 0.1 s of "RAMSES ESP ready", before runConcurrentThread
    has slept its 2 s and called _mqtt_connect(). 1.19.1 started the clock only in
    _mqtt_connect(), so those settings were refused at once (seen 24-Nov and 02-Dec)."""
    import time as _t
    plug._first_connect_started = None
    plug.mqtt_connected = False
    before = _t.time()
    plug.startup()
    assert plug._first_connect_started is not None
    assert plug._first_connect_started >= before


def test_a_setting_before_the_connection_starts_waits_for_it(plug):
    plug.mqtt_connected = False
    plug._first_connect_started = 1000.0          # as startup() leaves it
    ticks = {"t": 1000.05, "pauses": 0}

    def pause(secs):
        ticks["pauses"] += 1
        ticks["t"] += secs
        if ticks["t"] >= 1002.6:                   # 2 s sleep, then the connection lands
            plug.mqtt_connected = True

    assert plug._wait_for_first_connect(now=lambda: ticks["t"], pause=pause) is True
    assert 1002.6 <= ticks["t"] < 1003.0


def test_the_grace_covers_the_start_up_sleep(plug):
    import sys as _sys
    mod = _sys.modules[type(plug).__module__]
    assert mod.MQTT_START_GRACE_SECONDS >= 5.0
