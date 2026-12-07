#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_outage_latches.py
# Description: The gateway outage flags: the offline alert latch cannot stick, a deaf spell
#              ends only on a radio message, the controller gets a fresh window when one
#              ends, and readings heard around a broker drop are kept.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from unittest.mock import MagicMock

import pytest

OURS    = "01:123456"
VALVE   = "04:123456"
GATEWAY = "18:123456"
TOPIC   = f"RAMSES/GATEWAY/{GATEWAY}"
PARTS   = ["RAMSES", "GATEWAY", GATEWAY]


def _frame(sender, dest, opcode, payload, verb="I"):
    length = f"{len(payload) // 2:03d}"
    return ["045", verb, "---", sender, "--:------", dest, opcode, length, payload]


@pytest.fixture
def gw(plug, rp, monkeypatch):
    """A plugin listening to GATEWAY, on a clock the test moves by hand."""
    clock = [1_800_000_000.0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    plug.gateway_id         = GATEWAY
    plug.controller_id      = OURS
    plug.mqtt_connected     = True
    plug.gateway_subscribed = True
    plug.gateway_online     = True
    plug.mqtt_client        = MagicMock()
    plug._rx_listen_since   = clock[0] - 3000
    plug._last_rx_time      = clock[0] - 1
    plug._last_ctl_rx_time  = clock[0] - 1
    return plug, clock


def _quiet_loop(plug, monkeypatch):
    """Stub everything in the main loop that would reach Indigo or start a thread."""
    for name in ("_publish_gateway_status", "_publish_trv_states", "_publish_relay_states"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, "_watchdog_tick", lambda *_a: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    monkeypatch.setattr(plug, "_check_gateway_deaf", lambda _n: None)
    plug._zone_names_requested = True


# ==========================================================================
# Finding 12: the offline alert latch
# ==========================================================================

def test_an_online_during_the_offline_send_queues_restored(gw, monkeypatch):
    plug, clock = gw
    _quiet_loop(plug, monkeypatch)
    sent = []

    def _send(status):
        sent.append(status)
        if status == "offline":
            # The gateway rejoins on paho's thread while the Pushover call is under way.
            plug._handle_info_message(TOPIC, "online", PARTS)
    monkeypatch.setattr(plug, "_send_gateway_alert", _send)

    plug._handle_info_message(TOPIC, "offline", PARTS)
    clock[0] += 301
    plug._main_loop_pass()
    assert sent == ["offline"]
    assert plug.gateway_alert_sent is False, "the latch stuck with no outage running"
    assert plug.pending_gateway_alert == "restored"


def test_a_stale_latch_cannot_disarm_the_next_outage(gw, monkeypatch):
    plug, clock = gw
    _quiet_loop(plug, monkeypatch)
    sent = []
    monkeypatch.setattr(plug, "_send_gateway_alert", sent.append)
    plug.gateway_alert_sent    = True        # left over, with no outage running
    plug.gateway_offline_since = None
    plug._handle_info_message(TOPIC, "offline", PARTS)
    assert plug.gateway_offline_since == clock[0], "the next outage was never timed"
    clock[0] += 301
    plug._main_loop_pass()
    assert sent == ["offline"]


def test_the_offline_alert_is_sent_once_per_outage(gw, monkeypatch):
    plug, clock = gw
    _quiet_loop(plug, monkeypatch)
    sent = []
    monkeypatch.setattr(plug, "_send_gateway_alert", sent.append)
    plug._handle_info_message(TOPIC, "offline", PARTS)
    for _ in range(80):
        clock[0] += 5
        plug._main_loop_pass()
    assert sent == ["offline"]


# ==========================================================================
# Finding 13: rejoining the broker does not end a deaf spell
# ==========================================================================

def _deaf(plug, clock):
    plug._last_rx_time = clock[0] - 1000
    plug._check_gateway_deaf(clock[0])
    assert plug.gateway_deaf is True


def test_presence_online_does_not_end_a_radio_deaf_spell(gw):
    plug, clock = gw
    _deaf(plug, clock)
    started = plug.gateway_offline_since
    plug.gateway_alert_sent = True
    clock[0] += 60
    plug._handle_info_message(TOPIC, "online", PARTS)
    assert plug.gateway_deaf is True
    assert plug.gateway_offline_since == started, "the watchdog's outage clock restarted"
    assert plug.pending_gateway_alert is None, "'restored' sent with no radio heard"
    assert plug._rx_listen_since == clock[0]


def test_a_radio_message_then_ends_the_spell_and_says_so(gw):
    plug, clock = gw
    _deaf(plug, clock)
    plug.gateway_alert_sent = True
    plug._handle_info_message(TOPIC, "online", PARTS)
    clock[0] += 30
    plug._note_rx(clock[0], False)
    assert plug.gateway_deaf is False
    assert plug.gateway_offline_since is None
    assert plug.pending_gateway_alert == "restored"
    assert any("arriving" in c.args[0] for c in plug.logger.info.call_args_list)


def test_a_last_will_outage_still_ends_on_presence(gw):
    plug, clock = gw
    plug._handle_info_message(TOPIC, "offline", PARTS)
    plug.gateway_alert_sent = True
    clock[0] += 400
    plug._handle_info_message(TOPIC, "online", PARTS)
    assert plug.gateway_offline_since is None
    assert plug.pending_gateway_alert == "restored"
    assert plug.gateway_alert_sent is False


# ==========================================================================
# Finding 82: the controller gets a fresh window when a deaf spell ends
# ==========================================================================

def test_a_valve_ending_a_long_deaf_spell_does_not_blame_the_controller(gw):
    plug, clock = gw
    _deaf(plug, clock)
    clock[0] += 1800                         # thirty minutes deaf, watchdog off
    plug._note_rx(clock[0], False)           # the first thing heard is a valve
    clock[0] += 5
    plug._check_gateway_deaf(clock[0])
    assert plug.gateway_deaf is False, "called the controller silent the moment it ended"
    assert plug._rx_listen_since >= clock[0] - 5


# ==========================================================================
# Finding 59: readings around a broker drop are kept
# ==========================================================================

def _zones(plug, rp, monkeypatch):
    plug.zone_devices = {3: 1003}
    applied = []
    monkeypatch.setattr(plug, "_apply_temp_update", lambda z, d: applied.append(("temp", z)))
    monkeypatch.setattr(plug, "_apply_mode_update", lambda z, d: applied.append(("mode", z)))
    monkeypatch.setattr(plug, "_apply_setpoint_update",
                        lambda z, d: applied.append(("setpoint", z)))
    monkeypatch.setattr(plug, "_apply_offline_update", lambda z: applied.append(("offline", z)))
    return applied


def test_a_reading_heard_after_a_quick_reconnect_is_applied(gw, rp, monkeypatch):
    plug, _clock = gw
    applied = _zones(plug, rp, monkeypatch)
    _quiet_loop(plug, monkeypatch)
    plug._on_disconnect(plug.mqtt_client, None, None, 1, None)
    plug.mqtt_connected = True                # paho was back within the second
    plug._parse_opcode_30c9(_frame(OURS, OURS, "30C9", "0307D0"), "0307D0", "2026-12-07T10:00")
    assert "offline" not in plug.pending_updates[3]
    plug._main_loop_pass()
    assert applied == [("temp", 3)]


def test_a_hand_change_heard_before_a_drop_is_still_applied(gw, rp, monkeypatch):
    plug, _clock = gw
    applied = _zones(plug, rp, monkeypatch)
    _quiet_loop(plug, monkeypatch)
    payload = "03076C02FFFFFF"
    plug._parse_opcode_2349(_frame(OURS, OURS, "2349", payload), payload, "2026-12-07T10:00")
    plug._on_disconnect(plug.mqtt_client, None, None, 1, None)
    plug._main_loop_pass()
    assert applied == [("mode", 3), ("offline", 3)], "the report was thrown away"


def test_a_frame_from_a_valve_does_not_clear_the_offline_flag(gw, rp, monkeypatch):
    plug, _clock = gw
    _zones(plug, rp, monkeypatch)
    plug._on_disconnect(plug.mqtt_client, None, None, 1, None)
    plug._parse_opcode_30c9(_frame(VALVE, OURS, "30C9", "0307D0"), "0307D0", "x")
    assert plug.pending_updates[3].get("offline") is True


def test_the_disconnect_reason_is_only_an_int_here(gw):
    # The handler normalises a bare int; the tests above lean on that.
    plug, _clock = gw
    plug._on_disconnect(plug.mqtt_client, None, None, 0, None)
    assert plug.mqtt_connected is False
