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
    return plug, clock, sent


def _temps(plug, sender=OURS, payload="0307D00407E4"):
    plug._parse_opcode_30c9(_frame(sender, sender, "30C9", payload), payload, "x")


def _controller_heard(plug, clock):
    """The controller is still talking (a 2349, say), so it is not 'silent'."""
    plug._note_rx(clock[0], True)
    plug._last_rx_time = clock[0]


def _run(plug, clock, seconds, step=30, talk=True):
    end = clock[0] + seconds
    while clock[0] < end:
        if talk:
            _controller_heard(plug, clock)
        plug._check_gateway_deaf(clock[0])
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
    assert len(_warned(plug)) == 1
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


def test_a_fresh_subscription_gets_a_fresh_window(feed, rp):
    plug, clock, sent = feed
    plug._last_ctl_temp_time = 0.0
    plug._rx_listen_since = clock[0]
    _run(plug, clock, rp.TEMP_FEED_SILENT_SECONDS - 60)
    assert sent == []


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
