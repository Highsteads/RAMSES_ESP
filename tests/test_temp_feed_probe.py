#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_temp_feed_probe.py
# Description: 1.21.0. While the "room temperatures have stopped" alert is open the plugin
#              asks the controller for a temperature (RQ 30C9 001 00) at most every 30
#              minutes and four a spell, and logs whether it answers. The answer never moves
#              the feed clock. The temperatureFeed zone state says arriving, stopped or
#              unknown. The gateway is never power-cycled for any of it.
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.1  (10-12-2026: the audit's lows - start hold-off, in-memory spacing, a
#              dropped link, the send lock, gateway_online None and a clock set back)

import os
import time
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock

import pytest

OURS = "01:123456"
GW   = "18:123456"
ASK  = f"RQ --- {GW} {OURS} --:------ 30C9 001 00"


@pytest.fixture
def feed(plug, rp, monkeypatch):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    # The setting queue's spacing runs on time.monotonic(); move it with the test clock.
    monkeypatch.setattr(rp.time, "monotonic", lambda: clock[0] + 0.5)
    sent = []
    monkeypatch.setattr(plug, "_send_pushover",
                        lambda sender, tag, title, message, priority="0", kind="":
                        sent.append(title))
    cycles = []
    monkeypatch.setattr(plug, "_power_cycle_plug", lambda *a, **k: cycles.append(a),
                        raising=False)
    plug.gateway_id         = GW
    plug.controller_id      = OURS
    plug.mqtt_client        = MagicMock()
    plug.mqtt_connected     = True
    plug.gateway_subscribed = True
    plug.gateway_online     = True
    plug._rx_listen_since   = clock[0] - 3600
    plug._listening.note(clock[0] - 3600, True)
    plug.cycles = cycles
    return plug, clock, sent


def _hear(plug, verb, payload="0007D0", src=OURS, dst=OURS):
    plug._parse_ramses_message(
        f"045 {verb:>2} --- {src} --:------ {dst} 30C9 {len(payload) // 2:03d} {payload}", "x")


def _run(plug, clock, seconds, step=30, answer=False):
    """Main-loop passes with the controller still heard. With answer=True the controller
    replies to each ask a second after it goes out."""
    end = clock[0] + seconds
    while clock[0] < end:
        plug._note_rx(clock[0], True)
        plug._last_rx_time = clock[0]
        before = len(_asks(plug))
        plug._check_gateway_deaf(clock[0])
        plug._note_listening(clock[0])
        if answer and len(_asks(plug)) > before:
            clock[0] += 1
            _hear(plug, "RP", dst=GW)
            clock[0] -= 1
        clock[0] += step


def _asks(plug):
    out = []
    for call in plug.mqtt_client.publish.call_args_list:
        body = call.args[1] if len(call.args) > 1 else call.kwargs.get("payload", "")
        if "30C9" in body:
            out.append(body)
    return out


def _info(plug):
    return [c.args[0] for c in plug.logger.info.call_args_list]


def _warned(plug):
    return [c.args[0] for c in plug.logger.warning.call_args_list]


def _stop(plug, clock, rp):
    _hear(plug, "I")
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 30)
    assert plug._temp_feed_alerted is not None


# --------------------------------------------------------------------------
# The asks
# --------------------------------------------------------------------------

def test_no_ask_while_the_temperatures_arrive(feed, rp):
    plug, clock, _sent = feed
    for _ in range(40):
        _hear(plug, "I")
        _run(plug, clock, 180)
    assert _asks(plug) == []


def test_the_alert_sends_one_ask_at_once(feed, rp):
    plug, clock, sent = feed
    _stop(plug, clock, rp)
    assert sent == [rp.TITLE_TEMPS_LOST]
    asks = _asks(plug)
    assert len(asks) == 1 and ASK in asks[0]
    topic = plug.mqtt_client.publish.call_args_list[0].args[0]
    assert topic == plug._gateway_tx_topic()


def test_at_most_four_asks_a_spell_thirty_minutes_apart(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    times = [clock[0] - 30]
    seen = 1
    while clock[0] < times[0] + 6 * 3600:
        _run(plug, clock, 30)
        if len(_asks(plug)) > seen:
            seen = len(_asks(plug))
            times.append(clock[0] - 30)
    assert len(times) == rp.TEMP_FEED_PROBES_PER_SPELL == 4
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert all(rp.TEMP_FEED_PROBE_INTERVAL_SECONDS <= g < rp.TEMP_FEED_PROBE_INTERVAL_SECONDS + 60
               for g in gaps), gaps
    assert sum("the last for this spell" in line for line in _info(plug)) == 1


def test_an_answer_is_logged_and_does_not_close_the_alert(feed, rp):
    plug, clock, sent = feed
    _hear(plug, "I")
    stamped = plug._last_ctl_temp_time
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 30, answer=True)
    _run(plug, clock, 120, answer=True)
    assert sum("answered the request" in line for line in _info(plug)) == 1
    assert not any("did not answer" in w for w in _warned(plug))
    assert plug._last_ctl_temp_time == stamped
    assert plug._temp_feed_alerted is not None
    assert sent == [rp.TITLE_TEMPS_LOST]
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_STOPPED


def test_no_answer_is_warned_once_per_ask(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    _run(plug, clock, rp.TEMP_FEED_PROBE_ANSWER_SECONDS - 31)
    assert not any("did not answer" in w for w in _warned(plug))
    _run(plug, clock, 120)
    assert sum("did not answer" in w for w in _warned(plug)) == 1
    assert not any("answered the request" in line for line in _info(plug))


def test_an_answer_from_before_the_ask_does_not_count(feed, rp):
    plug, clock, _sent = feed
    _hear(plug, "I")
    _run(plug, clock, 600)
    _hear(plug, "RP", dst=GW)                          # someone's Request Zone Update
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 120)
    assert not any("answered the request" in line for line in _info(plug))
    assert sum("did not answer" in w for w in _warned(plug)) == 1


def test_a_reply_whose_reading_is_unknown_still_counts_as_an_answer(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    _hear(plug, "RP", payload="007FFF", dst=GW)
    _run(plug, clock, 30)
    assert sum("answered the request" in line for line in _info(plug)) == 1


def test_a_new_spell_gets_four_more(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    _run(plug, clock, 3 * 3600)
    assert len(_asks(plug)) == 4
    _hear(plug, "I")
    _run(plug, clock, 60)
    assert plug._temp_feed_alerted is None
    assert plug._temp_feed_probes == 0
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 30)
    assert len(_asks(plug)) == 5


@pytest.mark.parametrize("state", ["mqtt", "subscribed", "offline", "online-unknown",
                                   "unusable"])
def test_no_ask_while_the_gateway_cannot_carry_it(feed, rp, state, monkeypatch):
    plug, clock, _sent = feed
    _hear(plug, "I")
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS - 60)
    plug.mqtt_client.publish.reset_mock()
    plug._temp_feed_alerted = clock[0]                  # the alert is open
    if state == "mqtt":
        plug.mqtt_connected = False
    elif state == "subscribed":
        plug.gateway_subscribed = False
    elif state == "offline":
        plug.gateway_online = False
    elif state == "online-unknown":
        plug.gateway_online = None                      # no status heard yet
    else:
        monkeypatch.setattr(plug, "_gateway_unusable", lambda: "it is busy")
    plug._probe_temp_feed(clock[0])
    assert _asks(plug) == []
    assert plug._temp_feed_probes == 0, "an ask that never went out was counted"


def test_the_ask_keeps_the_setting_queues_spacing(feed, rp):
    plug, clock, _sent = feed
    plug._temp_feed_alerted = clock[0]
    plug._last_setpoint_send = time.monotonic()        # a radiator setting just went out
    plug._probe_temp_feed(clock[0])
    assert _asks(plug) == []
    clock[0] += rp.SETPOINT_SEND_GAP_SECONDS
    plug._probe_temp_feed(clock[0])
    assert len(_asks(plug)) == 1
    assert plug._last_setpoint_send == time.monotonic(), \
        "the next setting does not wait for the ask"


def test_no_ask_while_the_timetable_read_has_the_radio(feed, rp):
    plug, clock, _sent = feed
    plug._temp_feed_alerted = clock[0]
    with plug._timetable_lock:
        plug._probe_temp_feed(clock[0])
    assert _asks(plug) == []
    plug._probe_temp_feed(clock[0])
    assert len(_asks(plug)) == 1


def test_the_gateway_is_never_restarted_for_it(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    _run(plug, clock, 4 * 3600)
    assert plug.gateway_offline_since is None
    assert plug.gateway_deaf is False
    assert plug.cycles == []


# --------------------------------------------------------------------------
# Restarts
# --------------------------------------------------------------------------

def _restarted(rp):
    again = rp.Plugin("uk.co.clives.ramses.esp", "RAMSES ESP", "1.4.0", {})
    again.logger = MagicMock()
    again.startup()
    again._send_pushover = lambda *a, **k: None
    again.gateway_id, again.controller_id = GW, OURS
    again.mqtt_client, again.mqtt_connected = MagicMock(), True
    again.gateway_subscribed, again.gateway_online = True, True
    return again


def test_the_count_survives_a_restart(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    _run(plug, clock, 3 * 3600)
    assert len(_asks(plug)) == 4
    again = _restarted(rp)
    assert again._temp_feed_probes == 4
    again._probe_temp_feed(clock[0] + 7200)
    assert _asks(again) == []


def test_the_interval_survives_a_restart(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    asked_at = plug._temp_feed_probe_at
    again = _restarted(rp)
    again._listening.note(asked_at, True)
    again._probe_temp_feed(asked_at + 600)
    assert _asks(again) == []
    again._probe_temp_feed(asked_at + rp.TEMP_FEED_PROBE_INTERVAL_SECONDS)
    assert len(_asks(again)) == 1
    assert again._temp_feed_probes == 2


def test_a_record_from_before_1_21_still_loads(feed, rp):
    plug, clock, _sent = feed
    path = plug._temp_feed_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"alerted": 1799999000.0, "quiet_since": 1799998000.0}')
    again = _restarted(rp)
    assert again._temp_feed_alerted == 1799999000.0
    assert again._temp_feed_probes == 0 and again._temp_feed_probe_at == 0.0
    assert not again.logger.warning.called


def test_an_impossible_count_is_set_aside(feed, rp):
    plug, clock, _sent = feed
    path = plug._temp_feed_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"alerted": 1.0, "quiet_since": 1.0, "probes": 99, "probe_at": 0}')
    again = _restarted(rp)
    assert again._temp_feed_alerted is None
    assert os.path.exists(path + ".bad")


def test_the_closed_alert_removes_the_count(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    assert os.path.exists(plug._temp_feed_path())
    _hear(plug, "I")
    _run(plug, clock, 60)
    assert not os.path.exists(plug._temp_feed_path())


# --------------------------------------------------------------------------
# The temperatureFeed state
# --------------------------------------------------------------------------

def test_the_word_follows_the_broadcast(feed, rp):
    plug, clock, _sent = feed
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_UNKNOWN     # nothing heard yet
    _hear(plug, "RP", dst=GW)
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_UNKNOWN     # a reply is not it
    _hear(plug, "I")
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_ARRIVING
    plug.mqtt_connected = False
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_UNKNOWN
    plug.mqtt_connected = True
    plug.gateway_deaf = True
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_UNKNOWN
    plug.gateway_deaf = False
    assert plug._temp_feed_word(clock[0] + rp.TEMP_FEED_SILENT_SECONDS) == rp.TEMP_FEED_UNKNOWN
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 30)
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_STOPPED
    plug.mqtt_connected = False
    assert plug._temp_feed_word(clock[0]) == rp.TEMP_FEED_STOPPED     # the alert is the record


class FakeZone:
    def __init__(self, dev_id):
        self.id, self.name, self.states, self.calls = dev_id, f"Zone {dev_id}", {}, []

    def updateStateOnServer(self, key, value, clearErrorState=True, **_kw):
        self.calls.append((key, value, clearErrorState))
        self.states[key] = value


def test_the_state_is_written_on_change_only_and_keeps_errors(feed, rp, monkeypatch):
    plug, clock, _sent = feed
    devs = {101: FakeZone(101), 102: FakeZone(102)}
    monkeypatch.setattr(rp.indigo, "devices", devs, raising=False)
    plug.zone_devices = {0: 101, 1: 102}
    plug._publish_temp_feed_state(clock[0])
    plug._publish_temp_feed_state(clock[0])
    assert [c[1] for c in devs[101].calls] == ["unknown"]
    _hear(plug, "I")
    plug._publish_temp_feed_state(clock[0])
    assert devs[102].states["temperatureFeed"] == "arriving"
    assert all(c[2] is False for d in devs.values() for c in d.calls)
    assert all(c[0] == "temperatureFeed" for d in devs.values() for c in d.calls)


def test_the_main_loop_writes_the_state(feed, rp, monkeypatch):
    plug, clock, _sent = feed
    for name in ("_publish_gateway_status", "_publish_trv_states", "_publish_relay_states",
                 "_publish_zone_heat_states"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, "_watchdog_tick", lambda *_a: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    seen = []
    monkeypatch.setattr(plug, "_publish_temp_feed_state", lambda now: seen.append(now))
    plug._zone_names_requested = True
    plug._main_loop_pass()
    assert seen == [clock[0]]


def test_devices_xml_declares_the_state(rp):
    path = os.path.join(os.path.dirname(rp.__file__), "Devices.xml")
    root = ET.parse(path).getroot()
    zone = [d for d in root.iter("Device") if d.get("id") == rp.DEVICE_TYPE_ID][0]
    state = [s for s in zone.iter("State") if s.get("id") == "temperatureFeed"]
    assert len(state) == 1
    options = [o.get("value") for o in state[0].iter("Option")]
    assert options == [rp.TEMP_FEED_UNKNOWN, rp.TEMP_FEED_ARRIVING, rp.TEMP_FEED_STOPPED]


def test_existing_devices_are_told_the_state_list_changed(rp, plug, monkeypatch):
    """A new List state reaches a device made before 1.21.0 only after
    stateListOrDisplayStateIdChanged(), which deviceStartComm calls before any write."""
    order = []
    dev = MagicMock(deviceTypeId=rp.DEVICE_TYPE_ID, id=5, address="0")
    dev.stateListOrDisplayStateIdChanged.side_effect = lambda: order.append("refresh")
    dev.pluginProps = {}
    dev.updateStateOnServer.side_effect = lambda *a, **k: order.append("write")
    dev.updateStatesOnServer.side_effect = lambda *a, **k: order.append("write")
    devices = MagicMock()
    devices.__getitem__.return_value = dev
    monkeypatch.setattr(rp.indigo, "devices", devices, raising=False)
    try:
        plug.deviceStartComm(dev)
    except Exception:
        pass
    assert order and order[0] == "refresh"


def test_an_ask_the_broker_refused_is_not_counted(feed, rp):
    plug, clock, _sent = feed
    plug._temp_feed_alerted = clock[0]
    plug.mqtt_client.publish.return_value = MagicMock(rc=4)       # paho: no connection
    plug._probe_temp_feed(clock[0])
    assert plug._temp_feed_probes == 0 and plug._temp_feed_probe_wait is None
    assert not any("Asked the Evohome controller" in line for line in _info(plug))
    plug.mqtt_client.publish.return_value = MagicMock(rc=0)
    clock[0] += rp.SETPOINT_SEND_GAP_SECONDS
    plug._probe_temp_feed(clock[0])
    assert plug._temp_feed_probes == 1


# --------------------------------------------------------------------------
# Audit of 1.21.0: the lows
# --------------------------------------------------------------------------

def test_after_a_start_nothing_is_asked_until_a_broadcast_period_is_listened(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    again = _restarted(rp)
    start = clock[0] + rp.TEMP_FEED_PROBE_INTERVAL_SECONDS
    again._listening.note(start, True)
    again._probe_temp_feed(start + rp.TEMP_FEED_START_LISTEN_SECONDS - 1)
    assert _asks(again) == []
    assert again._temp_feed_word(start + rp.TEMP_FEED_START_LISTEN_SECONDS - 1) \
        == rp.TEMP_FEED_UNKNOWN, "an alert kept from before the restart showed at once"
    again._probe_temp_feed(start + rp.TEMP_FEED_START_LISTEN_SECONDS)
    assert len(_asks(again)) == 1
    assert again._temp_feed_word(start + rp.TEMP_FEED_START_LISTEN_SECONDS) \
        == rp.TEMP_FEED_STOPPED


def test_time_not_listening_does_not_count_towards_the_hold_off(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    again = _restarted(rp)
    start = clock[0] + rp.TEMP_FEED_PROBE_INTERVAL_SECONDS
    again._listening.note(start, True)
    again._listening.note(start + 100, False)          # broker down for an hour
    again._listening.note(start + 3700, True)
    again._probe_temp_feed(start + 3800)
    assert _asks(again) == []
    again._probe_temp_feed(start + 3700 + rp.TEMP_FEED_START_LISTEN_SECONDS - 100)
    assert len(_asks(again)) == 1


def test_a_restart_loop_with_an_unwritable_record_asks_nothing(feed, rp, monkeypatch):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)                              # the record is written once
    def refuse(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(rp, "_write_json_atomic", refuse)
    total = 0
    for n in range(30):                                 # a restart every 3 minutes
        again = _restarted(rp)
        t = clock[0] + rp.TEMP_FEED_PROBE_INTERVAL_SECONDS + n * 180
        again._listening.note(t, True)
        for step in range(0, 180, 5):
            again._probe_temp_feed(t + step)
        total += len(_asks(again))
    assert total == 0


def test_asks_stay_thirty_minutes_apart_when_the_alert_flaps_and_the_file_fails(
        feed, rp, monkeypatch):
    plug, clock, _sent = feed
    monkeypatch.setattr(rp, "_write_json_atomic",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    plug._temp_feed_alerted = clock[0]
    plug._probe_temp_feed(clock[0])
    assert len(_asks(plug)) == 1
    for _ in range(5):                                  # it closes and opens again
        clock[0] += 120
        plug._say_temp_feed_back(clock[0])
        plug._temp_feed_alerted = clock[0]
        plug._probe_temp_feed(clock[0])
    assert len(_asks(plug)) == 1, "a closed alert let the next ask go early"
    clock[0] = plug._temp_feed_last_ask - 0.5 + rp.TEMP_FEED_PROBE_INTERVAL_SECONDS
    plug._probe_temp_feed(clock[0])
    assert len(_asks(plug)) == 2


def test_a_clock_set_back_between_runs_does_not_hold_the_ask(feed, rp):
    plug, clock, _sent = feed
    _stop(plug, clock, rp)
    asked_at = plug._temp_feed_probe_at
    again = _restarted(rp)
    back = asked_at - 3600                              # the Mac's clock went back an hour
    again._listening.note(back, True)
    again._probe_temp_feed(back + rp.TEMP_FEED_START_LISTEN_SECONDS)
    assert len(_asks(again)) == 1


def test_a_clock_set_back_within_a_run_still_waits_thirty_minutes(feed, rp, monkeypatch):
    plug, clock, _sent = feed
    mono = [5000.0]
    monkeypatch.setattr(rp.time, "monotonic", lambda: mono[0])
    plug._temp_feed_alerted = clock[0]
    plug._probe_temp_feed(clock[0])
    assert len(_asks(plug)) == 1
    mono[0] += 60
    plug._probe_temp_feed(clock[0] - 3600)              # wall clock back an hour
    assert len(_asks(plug)) == 1
    mono[0] += rp.TEMP_FEED_PROBE_INTERVAL_SECONDS
    plug._probe_temp_feed(clock[0] - 3600 + rp.TEMP_FEED_PROBE_INTERVAL_SECONDS)
    assert len(_asks(plug)) == 2


@pytest.mark.parametrize("how", ["reconnected", "still-down", "unsubscribed"])
def test_a_link_dropped_while_waiting_is_not_called_unanswered(feed, rp, how):
    plug, clock, _sent = feed
    plug._temp_feed_alerted = clock[0]
    plug._probe_temp_feed(clock[0])
    asked = clock[0]
    if how == "reconnected":
        plug._mqtt_up_at = asked + 10
    elif how == "still-down":
        plug.mqtt_connected = False
    else:
        plug.gateway_subscribed = False
    plug._probe_temp_feed(asked + rp.TEMP_FEED_PROBE_ANSWER_SECONDS)
    assert not any("did not answer" in w for w in _warned(plug))
    assert sum("could not be heard" in line for line in _info(plug)) == 1
    assert plug._temp_feed_probe_wait is None


def test_the_reconnect_stamps_the_link_time(feed, rp):
    import conftest
    plug, clock, _sent = feed
    plug.gateway_subscribed = True
    plug._on_connect(plug.mqtt_client, None, None, conftest.RC_SUCCESS)
    assert plug._mqtt_up_at == clock[0]


def test_the_ask_is_sent_under_the_setting_lock(feed, rp):
    plug, clock, _sent = feed
    held = []
    plug.mqtt_client.publish.side_effect = \
        lambda *a, **k: held.append(plug._setpoint_tx_lock._is_owned()) or MagicMock(rc=0)
    plug._temp_feed_alerted = clock[0]
    plug._probe_temp_feed(clock[0])
    assert held == [True]
