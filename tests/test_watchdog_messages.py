#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_watchdog_messages.py
# Description: The gateway and watchdog Pushovers: plain English sentences, a restart
#              promised only when one is really due, and a plug left without power is
#              never reported as a restart or lost behind a later message.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import re
import time
import types
from unittest.mock import MagicMock

import pytest

import ramses_alerts as ra

PLUG_ID = 123


class Plug:
    """A relay device powering the gateway, with only what the watchdog reads."""

    def __init__(self, on=True, online=None, reports_state=True):
        self.enabled    = True
        self.errorState = ""
        self.reports    = reports_state
        self.onState    = on if reports_state else None
        self.states     = {"onOffState": on} if reports_state else {}
        if online is not None:
            self.states["deviceOnline"] = online

    def set(self, on):
        if not self.reports:                       # a plug that never says whether it is on
            return
        self.onState = on
        if "onOffState" in self.states:
            self.states["onOffState"] = on


def _wire(rp, monkeypatch, dev, moves=True, comes_back=True):
    """Put `dev` behind indigo.devices, with relay commands that move it as asked."""
    def turn_off(_dev_id):
        if moves:
            dev.set(False)

    def turn_on(_dev_id):
        if moves and comes_back:
            dev.set(True)
    monkeypatch.setattr(rp.indigo, "devices", {PLUG_ID: dev}, raising=False)
    monkeypatch.setattr(rp.indigo, "device",
                        types.SimpleNamespace(turnOff=turn_off, turnOn=turn_on), raising=False)


def _today():
    return time.strftime("%Y-%m-%d", time.localtime(time.time()))


@pytest.fixture
def alerts(plug, rp, monkeypatch):
    """A plugin with the watchdog armed and every Pushover captured instead of sent."""
    sent = []

    def _capture(sender, tag, title, message, priority="0", kind=""):
        sent.append({"sender": sender, "title": title, "body": message,
                     "priority": priority, "kind": kind})
    monkeypatch.setattr(plug, "_send_pushover", _capture)
    monkeypatch.setattr(rp, "WD_VERIFY_SECONDS", 0.05)
    monkeypatch.setattr(rp, "WD_VERIFY_POLL", 0.01)
    plug.gateway_id          = "18:123456"
    plug.controller_id       = "01:123456"
    plug.wd_enabled          = True
    plug.wd_plug_id          = PLUG_ID
    plug.wd_offline_minutes  = 15
    plug.wd_off_seconds      = 10
    plug.wd_max_cycles       = 3
    plug.wd_last_cycle_ts    = 0.0
    plug.wd_cycle_day        = ""
    plug.wd_cycles_today     = 0
    plug.wd_gave_up_alerted  = False
    plug.wd_no_cycle_streak  = 0
    plug.wd_no_cycle_alerted = False
    plug.sleep = lambda _s: None
    plug._persist_watchdog_state = lambda: None
    return plug, sent


# ==========================================================================
# Finding 15: a plug that does not come back on
# ==========================================================================

def test_a_cycle_that_left_the_power_off_is_not_announced_as_a_restart(alerts, rp, monkeypatch):
    plug, sent = alerts
    _wire(rp, monkeypatch, Plug(on=True), comes_back=False)
    plug._watchdog_tick(time.time() - 20 * 60)
    assert [s["title"] for s in sent] == [rp.TITLE_NEEDS_HELP]
    assert sent[0]["priority"] == "1"
    assert plug.wd_cycles_today == 1, "the power was cut, so a restart was spent"


def test_a_waiting_needs_help_is_not_replaced_by_a_later_watchdog_message(plug, rp, monkeypatch):
    monkeypatch.setattr(rp, "WD_VERIFY_SECONDS", 0.05)
    monkeypatch.setattr(rp, "WD_VERIFY_POLL", 0.01)
    monkeypatch.setattr(plug, "_pushover_try", lambda *_a, **_k: ("failed", "no internet"))
    plug.wd_enabled, plug.wd_plug_id, plug.wd_max_cycles = True, PLUG_ID, 1
    plug.wd_offline_minutes, plug.wd_off_seconds = 15, 10
    plug.sleep = lambda _s: None
    plug._persist_watchdog_state = lambda: None
    _wire(rp, monkeypatch, Plug(on=True), comes_back=False)
    plug._watchdog_tick(time.time() - 20 * 60)
    assert set(plug.alert_outbox.pending) == {"watchdog-help"}
    plug.wd_last_cycle_ts = 0.0
    plug._watchdog_tick(time.time() - 60 * 60)          # the day's one restart is spent
    pending = plug.alert_outbox.pending
    assert pending["watchdog-help"]["title"] == rp.TITLE_NEEDS_HELP, "the emergency was dropped"
    assert pending["watchdog"]["title"] == rp.TITLE_GIVING_UP
    assert rp.Plugin._ALERT_TAGS["watchdog-help"] == "Watchdog"


# ==========================================================================
# Finding 85: a restart is promised only when one is really due
# ==========================================================================

@pytest.fixture
def promise(alerts, rp, monkeypatch):
    plug, sent = alerts
    _wire(rp, monkeypatch, Plug(on=True, online=True))
    return plug, sent


def _offline(plug, rp, minutes_ago, reason=""):
    plug.gateway_offline_since = time.time() - minutes_ago * 60
    plug.gateway_deaf = bool(reason)
    plug._deaf_reason = reason
    plug._send_gateway_alert("offline")


@pytest.mark.parametrize("reason", ["", "radio", "controller"])
def test_the_promise_counts_from_when_the_outage_began(promise, rp, reason):
    plug, sent = promise
    _offline(plug, rp, 5, reason)
    assert "restarted in about 10 minutes" in sent[-1]["body"], sent[-1]["body"]


def test_the_promise_waits_for_the_spacing_between_restarts(promise, rp):
    plug, sent = promise
    plug.wd_cycle_day     = _today()
    plug.wd_cycles_today  = 1
    plug.wd_last_cycle_ts = time.time() - 5 * 60
    _offline(plug, rp, 30)
    assert "restarted in about 10 minutes" in sent[-1]["body"]


def test_no_promise_once_the_days_restarts_are_spent(promise, rp):
    plug, sent = promise
    plug.wd_cycle_day    = _today()
    plug.wd_cycles_today = 3
    _offline(plug, rp, 5)
    body = sent[-1]["body"]
    assert "restarted in about" not in body
    assert "three times today" in body and "will not be restarted" in body


def test_yesterdays_restarts_do_not_count_against_today(promise, rp):
    plug, sent = promise
    plug.wd_cycle_day    = "2000-01-01"
    plug.wd_cycles_today = 3
    _offline(plug, rp, 5)
    assert "restarted in about 10 minutes" in sent[-1]["body"]


def test_no_promise_for_a_plug_that_cannot_be_reached(alerts, rp, monkeypatch):
    plug, sent = alerts
    _wire(rp, monkeypatch, Plug(on=True, online=False))
    _offline(plug, rp, 5)
    body = sent[-1]["body"]
    assert "restarted in about" not in body and "plug" in body


def test_no_promise_with_the_watchdog_switched_off(promise, rp):
    plug, sent = promise
    plug.wd_enabled = False
    _offline(plug, rp, 5)
    assert "restart" not in sent[-1]["body"].lower()


# ==========================================================================
# Finding 89: every gateway and watchdog alert reads as plain English
# ==========================================================================

def _drive_gateway(plug, rp):
    for reason in ("", rp.DEAF_RADIO, rp.DEAF_CONTROLLER):
        _offline(plug, rp, 25, reason)
        plug.gateway_offline_since = None
        plug.gateway_deaf, plug._deaf_reason = False, ""
        plug._send_gateway_alert("restored")


def _drive_watchdog(plug, rp, monkeypatch):
    _wire(rp, monkeypatch, Plug(on=True, online=True))
    plug._watchdog_tick(time.time() - 20 * 60)                  # a real restart
    plug.wd_last_cycle_ts = 0.0
    _wire(rp, monkeypatch, Plug(reports_state=False))
    plug._watchdog_tick(time.time() - 40 * 60)                  # one that cannot be checked
    plug.wd_last_cycle_ts = 0.0
    _wire(rp, monkeypatch, Plug(on=True), comes_back=False)
    plug._watchdog_tick(time.time() - 60 * 60)                  # no power afterwards
    plug.wd_last_cycle_ts = 0.0
    plug._watchdog_tick(time.time() - 80 * 60)                  # the day's restarts spent
    plug.wd_cycles_today, plug.wd_gave_up_alerted = 0, False
    _wire(rp, monkeypatch, Plug(on=True, online=False))
    for _ in range(plug.wd_max_cycles):                         # a plug it cannot reach
        plug.wd_last_cycle_ts = 0.0
        plug._watchdog_tick(time.time() - 100 * 60)


def _drive_broker(plug, monkeypatch):
    monkeypatch.setattr(plug, "_mqtt_connect", lambda: None)
    # A broker of its own: with none configured there is no link to lose, and no alert.
    plug.broker_host = "192.168.1.10"
    plug.mqtt_client, plug.mqtt_connected = MagicMock(), False
    start = time.time()
    for step in range(0, 400, 5):
        plug._mqtt_watch(start + step)
    plug.mqtt_connected = True
    plug._mqtt_watch(start + 405)


def _drive_temperatures(plug):
    now = time.time()
    plug.mqtt_connected = plug.gateway_subscribed = True
    plug.gateway_online, plug.gateway_deaf = True, False
    plug._rx_listen_since = now - 3600
    plug._listening.note(now - 3600, True)       # the feed is timed over time spent listening
    plug._last_ctl_temp_time = now - 25 * 60
    plug._check_temp_feed(now)
    plug._last_ctl_temp_time = now + 60
    plug._check_temp_feed(now + 65)


def test_every_alert_reads_as_plain_english(alerts, rp, monkeypatch):
    plug, sent = alerts
    _drive_gateway(plug, rp)
    _drive_watchdog(plug, rp, monkeypatch)
    _drive_broker(plug, monkeypatch)
    _drive_temperatures(plug)
    titles = {s["title"] for s in sent}
    wanted = {rp.TITLE_GATEWAY_LOST, rp.TITLE_GATEWAY_DEAF, rp.TITLE_GATEWAY_BACK,
              rp.TITLE_CONTROLLER_LOST, rp.TITLE_CONTROLLER_BACK, rp.TITLE_RESTARTED,
              rp.TITLE_NEEDS_HELP, rp.TITLE_GIVING_UP, rp.TITLE_CANNOT_RESTART,
              rp.TITLE_BROKER_LOST, rp.TITLE_BROKER_BACK, rp.TITLE_TEMPS_LOST,
              rp.TITLE_TEMPS_BACK}
    assert wanted <= titles, f"never sent: {wanted - titles}"
    for s in sent:
        title, body = s["title"], s["body"]
        for text in (title, body):
            assert text.isascii(), text
            for bad in ("|", "=", "(s)", "#", "  ", ": ", " - ", "--"):
                assert bad not in text, f"{bad!r} in {text!r}"
        assert not title.startswith("RAMSES"), "a title carries the answer, not a category"
        assert body.endswith("."), body
        assert body[0].isupper(), body
        assert len(body) <= 1024
        assert not re.search(r"\b1 (minutes|hours|days|restarts|times)\b", body), body
        assert not re.search(r"\b\d+m\b", body), f"a readout, not a sentence: {body}"


def test_a_restart_says_which_of_the_days_restarts_it_was(alerts, rp, monkeypatch):
    plug, sent = alerts
    _wire(rp, monkeypatch, Plug(on=True, online=True))
    plug._watchdog_tick(time.time() - 20 * 60)
    body = sent[-1]["body"]
    assert sent[-1]["title"] == rp.TITLE_RESTARTED
    assert "20 minutes" in body and "first of three restarts allowed today" in body


def test_a_single_restart_a_day_is_called_the_only_one(alerts, rp, monkeypatch):
    plug, sent = alerts
    plug.wd_max_cycles = 1
    _wire(rp, monkeypatch, Plug(on=True, online=True))
    plug._watchdog_tick(time.time() - 20 * 60)
    assert "the only restart allowed today" in sent[-1]["body"]


def test_a_restart_that_cannot_be_checked_says_so(alerts, rp, monkeypatch):
    plug, sent = alerts
    _wire(rp, monkeypatch, Plug(reports_state=False))
    plug._watchdog_tick(time.time() - 20 * 60)
    assert sent[-1]["title"] == rp.TITLE_RESTARTED
    assert "could not be checked" in sent[-1]["body"]


def test_the_restored_alert_owns_up_to_a_lost_offline_alert_in_a_full_sentence():
    box = ra.AlertOutbox()
    t0 = 1_800_000_000.0
    box.queue("gateway", "offline", "It went.", "1", t0, kind=ra.KIND_OFFLINE)
    box.record("gateway", False, t0, "no internet")
    msg = box.queue("gateway", "back", "It is back.", "0", t0 + 600, kind=ra.KIND_RESTORED)
    assert msg["body"].endswith("could not be sent.")
    assert ".." not in msg["body"]


@pytest.mark.parametrize("seconds, words", [
    (60, "a minute"), (90, "2 minutes"), (600, "10 minutes"), (3600, "an hour"),
    (3900, "an hour and 5 minutes"), (2 * 3600 + 60, "2 hours and a minute"),
    (7 * 3600, "7 hours"), (3 * 86400, "3 days"), (86400 * 2.2, "2 days"),
])
def test_duration_words(seconds, words):
    assert ra.duration_words(seconds) == words


def test_count_and_ordinal_words():
    assert [ra.count_words(n) for n in (0, 1, 3, 12, 20, 21)] == [
        "no", "one", "three", "twelve", "twenty", "21"]
    assert [ra.ordinal_words(n) for n in (1, 2, 3, 11, 21)] == [
        "first", "second", "third", "eleventh", "21st"]
