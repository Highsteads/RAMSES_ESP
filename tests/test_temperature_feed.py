#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_temperature_feed.py
# Description: The 17-Oct gap: the Evohome controller still heard while its room
#              temperatures have stopped. Said once in the log and once by Pushover, said
#              again when they come back, and never treated as a gateway outage.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from unittest.mock import MagicMock

import pytest

OURS      = "01:123456"
NEIGHBOUR = "01:222222"
VALVE     = "04:123456"


def _frame(sender, dest, opcode, payload, verb="I"):
    return ["045", verb, "---", sender, "--:------", dest, opcode,
            f"{len(payload) // 2:03d}", payload]


@pytest.fixture
def feed(plug, rp, monkeypatch):
    """A plugin hearing our controller, on a clock the test moves by hand."""
    clock = [1_800_000_000.0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    sent = []
    monkeypatch.setattr(plug, "_send_pushover",
                        lambda sender, tag, title, message, priority="0", kind="":
                        sent.append({"sender": sender, "title": title, "body": message,
                                     "priority": priority, "kind": kind}))
    plug.gateway_id         = "18:123456"
    plug.controller_id      = OURS
    plug.mqtt_client        = MagicMock()
    plug.mqtt_connected     = True
    plug.gateway_subscribed = True
    plug.gateway_online     = True
    plug._rx_listen_since   = clock[0] - 3600
    plug._listening.note(clock[0] - 3600, True)          # listening for the last hour
    return plug, clock, sent


def _temps(plug, sender=OURS, payload="0307D00407E4"):
    plug._parse_opcode_30c9(_frame(sender, sender, "30C9", payload), payload, "x")


def _controller_heard(plug, clock):
    """The controller is still talking (a 2349, say), so it is not 'silent'."""
    plug._note_rx(clock[0], True)
    plug._last_rx_time = clock[0]


def _run(plug, clock, seconds, step=30, talk=True):
    """Main-loop passes: the deaf and feed checks, then the listening clock, as in the loop."""
    end = clock[0] + seconds
    while clock[0] < end:
        if talk:
            _controller_heard(plug, clock)
        plug._check_gateway_deaf(clock[0])
        plug._note_listening(clock[0])
        clock[0] += step


def _warned(plug):
    return [c.args[0] for c in plug.logger.warning.call_args_list]


def test_temperatures_stopping_while_the_controller_talks_is_said_once(feed, rp):
    plug, clock, sent = feed
    _temps(plug)
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS - 60)
    assert sent == [] and _warned(plug) == []
    _run(plug, clock, 3600)
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]
    assert sent[0]["sender"] == "tempfeed" and sent[0]["kind"] == "offline"
    # From 1.21.0 an unanswered ask adds a warning of its own; the stop is said once.
    assert sum("sent no room temperatures" in w for w in _warned(plug)) == 1
    body = sent[0]["body"]
    assert "20 minutes" in body and body.endswith(".") and body.isascii()


def test_it_is_not_a_gateway_outage(feed, rp):
    plug, clock, _sent = feed
    _temps(plug)
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 600)
    assert plug.gateway_deaf is False
    assert plug.gateway_offline_since is None, "armed the watchdog's power cycle"
    ok, why = plug._validate_and_publish_setpoint(
        MagicMock(id=7, address="3", enabled=True), 20.0, "set")
    assert why != "the gateway is passing on no radio messages"


def test_temperatures_arriving_again_are_said_once(feed, rp):
    plug, clock, sent = feed
    _temps(plug)
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 120)
    _temps(plug)
    _run(plug, clock, 300)
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST, rp.TITLE_TEMPS_BACK]
    assert sent[1]["kind"] == "restored"
    info = [c.args[0] for c in plug.logger.info.call_args_list]
    assert sum("arriving" in line for line in info) == 1


def test_a_quiet_spell_with_no_alert_says_nothing_on_recovery(feed, rp):
    plug, clock, sent = feed
    _temps(plug)
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS - 120)
    _temps(plug)
    _run(plug, clock, 300)
    assert sent == []
    assert not any("arriving" in c.args[0] for c in plug.logger.info.call_args_list)


@pytest.mark.parametrize("sender, payload", [
    (OURS, "037FFF047FFF"),       # every zone unknown is no reading
    (VALVE, "0307D0"),            # a valve's own reading is never the zone temperature
    (NEIGHBOUR, "0307D0"),        # a neighbour's controller is not ours
    (OURS, "FC07D0"),             # a domain code is not a zone
])
def test_only_a_real_reading_from_our_controller_counts(feed, rp, sender, payload):
    plug, clock, sent = feed
    _temps(plug)
    clock[0] += rp.TEMP_FEED_SILENT_SECONDS - 60
    _temps(plug, sender, payload)
    _run(plug, clock, 120)
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]


@pytest.mark.parametrize("state", ["offline", "deaf", "broker", "unsubscribed", "nocontroller"])
def test_nothing_is_said_when_something_else_explains_it(feed, rp, state):
    plug, clock, sent = feed
    _temps(plug)
    if state == "offline":
        plug.gateway_online = False
    elif state == "deaf":
        plug.gateway_deaf, plug._deaf_reason = True, rp.DEAF_RADIO
    elif state == "broker":
        plug.mqtt_connected = False
    elif state == "unsubscribed":
        plug.gateway_subscribed = False
    else:
        plug.controller_id = ""
    # A deaf spell ends on the first radio message, so it is kept deaf by keeping quiet.
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 600, talk=(state != "deaf"))
    assert [s for s in sent if s["sender"] == "tempfeed"] == []


def test_a_fresh_start_gets_a_full_window(feed, rp):
    plug, clock, sent = feed
    plug._last_ctl_temp_time = 0.0
    plug._rx_listen_since = clock[0]
    plug._listening = rp.ListeningClock()                # nothing heard since the start
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS - 60)
    assert sent == []
    _run(plug, clock, 120)
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]


# ==========================================================================
# Audit of batch B1, N2: the window runs from the feed's own last reading
# ==========================================================================

def test_a_rejoin_does_not_restart_the_window(feed, rp):
    """A presence 'online' or a resubscribe resets the radio's listening start; the feed's
    window used to start again from it, so a link that rejoined often never alerted."""
    plug, clock, sent = feed
    _temps(plug)
    _run(plug, clock, 15 * 60)
    plug._rx_listen_since = clock[0]                     # the gateway said "online" again
    _run(plug, clock, 7 * 60)
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]


def test_time_the_radio_could_not_be_heard_does_not_count(feed, rp):
    plug, clock, sent = feed
    _temps(plug)
    _run(plug, clock, 10 * 60)
    plug.gateway_online = False
    _run(plug, clock, 30 * 60)
    plug.gateway_online = True
    plug._rx_listen_since = clock[0]
    _run(plug, clock, 5 * 60)
    assert sent == [], "the half hour the gateway was away counted as quiet"
    _run(plug, clock, 6 * 60)
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]
    # The words give the whole time with no reading, gateway outage included.
    assert "50 minutes" in sent[0]["body"], sent[0]["body"]


def test_one_zone_dropping_out_of_the_broadcast_says_nothing(feed, rp):
    """One zone in this house leaves the controller's broadcast for hours at a time while its
    valve is still heard (measured 07-12-2026). The feed is the broadcast as a whole."""
    plug, clock, sent = feed
    for _ in range(40):                                  # two hours, zone 3 only
        _temps(plug, payload="0307D0")
        _run(plug, clock, 180)
    assert sent == []


# ==========================================================================
# Audit of batch B1, N1: an alert outstanding at a restart is still closed
# ==========================================================================

def _restarted(rp, clock, monkeypatch):
    again = rp.Plugin("uk.co.clives.ramses.esp", "RAMSES ESP", "1.4.0", {})
    again.logger = MagicMock()
    again.startup()
    sent = []
    monkeypatch.setattr(again, "_send_pushover",
                        lambda sender, tag, title, message, priority="0", kind="":
                        sent.append({"sender": sender, "title": title, "body": message,
                                     "kind": kind}))
    again.gateway_id, again.controller_id = "18:123456", OURS
    again.mqtt_client, again.mqtt_connected = MagicMock(), True
    again.gateway_subscribed, again.gateway_online = True, True
    return again, sent


def test_temperatures_back_after_a_restart_still_close_the_alert(feed, rp, monkeypatch):
    plug, clock, sent = feed
    _temps(plug)
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 120)
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]
    clock[0] += 600
    again, sent2 = _restarted(rp, clock, monkeypatch)
    import os
    assert os.path.exists(again._temp_feed_path()), "a good record was moved after loading"
    _run(again, clock, 600)
    assert sent2 == [], "a second 'stopped' alert for the same spell"
    _temps(again)
    _run(again, clock, 60)
    assert [s["title"] for s in sent2] == [rp.TITLE_TEMPS_BACK]
    assert sent2[0]["kind"] == "restored"
    body = sent2[0]["body"]
    assert "restarted" in body and body.isascii() and body.endswith("."), body
    third, sent3 = _restarted(rp, clock, monkeypatch)
    _temps(third)
    _run(third, clock, 60)
    assert sent3 == [], "the closed alert was closed again after the next restart"


def test_a_restart_with_no_alert_outstanding_says_nothing(feed, rp, monkeypatch):
    plug, clock, _sent = feed
    _temps(plug)
    again, sent2 = _restarted(rp, clock, monkeypatch)
    _temps(again)
    _run(again, clock, 300)
    assert sent2 == []


def test_the_main_loop_runs_the_check(feed, rp, monkeypatch):
    plug, clock, sent = feed
    for name in ("_publish_gateway_status", "_publish_trv_states", "_publish_relay_states"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, "_watchdog_tick", lambda *_a: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    plug._zone_names_requested = True
    plug._last_ctl_temp_time = clock[0] - rp.TEMP_FEED_SILENT_SECONDS - 60
    _controller_heard(plug, clock)
    plug._main_loop_pass()
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]


def test_a_damaged_record_is_warned_of_once_and_set_aside(feed, rp, monkeypatch):
    plug, clock, _sent = feed
    path = plug._temp_feed_path()
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    again, _sent2 = _restarted(rp, clock, monkeypatch)
    record = [c.args[0] for c in again.logger.warning.call_args_list
              if "room-temperature alert" in c.args[0] or "could not be read" in c.args[0]]
    assert len(record) == 1
    assert "set aside as temp_feed.json.bad" in record[0]
    assert "Expecting property name" in record[0]
    assert not os.path.exists(path) and os.path.exists(path + ".bad")
    third, _sent3 = _restarted(rp, clock, monkeypatch)
    assert not [c for c in third.logger.warning.call_args_list
                if "room-temperature" in c.args[0]], "the next start was not quiet"


def test_a_path_that_fails_while_setting_the_record_aside_does_not_stop_startup(
        feed, rp, monkeypatch):
    plug, clock, _sent = feed
    path = plug._temp_feed_path()
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    real, calls = rp.Plugin._temp_feed_path, [0]

    def second_call_raises(self):
        calls[0] += 1
        if calls[0] == 2:
            raise RuntimeError("no preferences folder")
        return real(self)

    monkeypatch.setattr(rp.Plugin, "_temp_feed_path", second_call_raises)
    again, _sent2 = _restarted(rp, clock, monkeypatch)       # must not raise
    assert calls[0] >= 2
    said = [c.args[0] for c in again.logger.warning.call_args_list
            if "could not be read" in c.args[0]]
    assert len(said) == 1
    assert "set aside" not in said[0] and "could not be moved" in said[0]
    assert "(Expecting property name" in said[0], said[0]
    assert said[0].endswith("moved aside: no preferences folder"), said[0]


def test_a_rename_that_fails_does_not_claim_the_record_was_set_aside(feed, rp, monkeypatch):
    plug, clock, _sent = feed
    path = plug._temp_feed_path()
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{not json")

    def refuse(*_a, **_k):
        raise OSError("read-only folder")

    monkeypatch.setattr(rp._os, "replace", refuse)
    again, _sent2 = _restarted(rp, clock, monkeypatch)
    said = [c.args[0] for c in again.logger.warning.call_args_list
            if "could not be read" in c.args[0]]
    assert len(said) == 1
    assert "set aside" not in said[0] and "could not be moved" in said[0]
    assert "(Expecting property name" in said[0], said[0]
    assert said[0].endswith("moved aside: read-only folder"), said[0]
    assert os.path.exists(path), "a failed move left the file where it was"


# ==========================================================================
# 1.20.2: a reply to a request is not the broadcast
# ==========================================================================

def _hear(plug, verb, payload="0007D0"):
    plug._parse_ramses_message(
        f"045 {verb:>2} --- {OURS} --:------ {OURS} 30C9 {len(payload) // 2:03d} {payload}",
        "x")


def test_a_reply_does_not_move_the_feed_clock_or_close_the_alert(feed, rp):
    plug, clock, sent = feed
    _hear(plug, "I")
    stamped = plug._last_ctl_temp_time
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 120)
    _hear(plug, "RP")                                    # the answer to Request Zone Update
    _run(plug, clock, 300)
    assert plug._last_ctl_temp_time == stamped
    assert plug._temp_feed_alerted is not None
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST]


def test_a_reply_still_updates_the_zone(feed):
    plug, clock, _sent = feed
    _hear(plug, "RP", "000834")
    update = plug.pending_updates[0]
    assert update["temp"] == 21.0 and update["temp_rx"] == clock[0]
    assert plug._last_ctl_temp_time == 0.0


def test_the_broadcast_updates_the_zone_and_closes_the_alert(feed, rp):
    plug, clock, sent = feed
    _hear(plug, "I")
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS + 120)
    _hear(plug, "I", "000834")
    assert plug.pending_updates[0]["temp"] == 21.0
    assert plug._last_ctl_temp_time == clock[0]
    _run(plug, clock, 60)
    assert plug._temp_feed_alerted is None
    assert [s["title"] for s in sent] == [rp.TITLE_TEMPS_LOST, rp.TITLE_TEMPS_BACK]
