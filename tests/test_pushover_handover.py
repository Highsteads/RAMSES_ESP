#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_pushover_handover.py
# Description: Handing an alert to the Pushover plugin cannot hold up the main loop for
#              long, a hand-over that finishes late still counts, one that never finishes
#              is tried again, a refusal the Pushover plugin reports is not counted as
#              delivered, and the log says "handed to the Pushover plugin", not "sent".
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import threading
import time
from datetime import datetime
from unittest.mock import MagicMock

import pytest

T0 = datetime(2026, 12, 7, 19, 33, 0).timestamp()


@pytest.fixture
def handover(plug, rp, monkeypatch):
    monkeypatch.setattr(rp, "PUSHOVER_WAIT_SECONDS", 0.2)
    clock = [T0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    pushover = MagicMock()
    pushover.isEnabled.return_value = True
    pushover.isRunning.return_value = True
    release = threading.Event()
    # Assigned and put back by hand: pytest 9.2's monkeypatch undo deletes a MagicMock child.
    rp.indigo.server.getPlugin = MagicMock(return_value=pushover)
    plug.gateway_id = "18:123456"
    yield plug, clock, pushover, release
    release.set()
    _settle(plug)
    rp.indigo.server.getPlugin = MagicMock()


def _hang_until(release):
    def _send(*_a, **_k):
        release.wait(5)
    return _send


def _settle(plug):
    """Wait for any hand-over thread the plugin started to finish."""
    job = getattr(plug, "_pushover_job", None)
    threads = [job["thread"]] if job else []
    threads += list(getattr(plug, "_pushover_stuck", []))
    for thread in threads:
        thread.join(2)


def _logged(plug, level):
    return [c.args[0] for c in getattr(plug.logger, level).call_args_list]


def test_a_pushover_plugin_that_hangs_does_not_hold_up_the_main_loop(handover):
    plug, _clock, pushover, release = handover
    pushover.executeAction.side_effect = _hang_until(release)
    started = time.perf_counter()
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    assert time.perf_counter() - started < 2, "the main loop waited for the Pushover plugin"
    assert "watchdog" in plug.alert_outbox.pending, "counted as delivered before it was"
    assert not any("handed" in line for line in _logged(plug, "info"))


def test_a_slow_hand_over_that_finishes_is_counted_after_all(handover):
    plug, clock, pushover, release = handover
    pushover.executeAction.side_effect = _hang_until(release)
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    release.set()
    _settle(plug)
    clock[0] += 5
    plug._retry_alerts(clock[0])
    assert plug.alert_outbox.pending == {}
    assert pushover.executeAction.call_count == 1, "sent twice"
    assert any("handed to the Pushover plugin" in line for line in _logged(plug, "info"))


def test_a_hand_over_stuck_for_five_minutes_is_tried_again(handover, rp):
    plug, clock, pushover, release = handover
    pushover.executeAction.side_effect = _hang_until(release)
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    clock[0] += rp.PUSHOVER_ABANDON_SECONDS - 10
    plug._retry_alerts(clock[0])
    assert pushover.executeAction.call_count == 1
    clock[0] += 20
    plug._retry_alerts(clock[0])
    warnings = _logged(plug, "warning")
    assert len(warnings) == 1 and "not sent yet" in warnings[0]
    clock[0] += 60
    plug._retry_alerts(clock[0])
    assert pushover.executeAction.call_count == 2, "never tried again"


def test_only_one_alert_is_handed_over_at_a_time(handover):
    plug, clock, pushover, release = handover
    pushover.executeAction.side_effect = _hang_until(release)
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    plug._send_gateway_alert("offline")
    assert pushover.executeAction.call_count == 1
    assert set(plug.alert_outbox.pending) == {"watchdog", "gateway"}
    release.set()
    _settle(plug)
    pushover.executeAction.side_effect = None
    clock[0] += 61
    plug._retry_alerts(clock[0])
    assert plug.alert_outbox.pending == {}
    assert pushover.executeAction.call_count == 2


def test_a_refusal_the_pushover_plugin_reports_is_not_counted_as_delivered(handover):
    plug, _clock, pushover, _release = handover
    pushover.executeAction.return_value = False
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    assert "watchdog" in plug.alert_outbox.pending
    assert "refused" in _logged(plug, "warning")[0]


def test_the_log_says_handed_over_rather_than_sent(handover):
    plug, _clock, pushover, _release = handover
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    lines = _logged(plug, "info")
    assert lines == ["[Watchdog] Alert handed to the Pushover plugin: "
                     "The heating gateway was restarted"]
    assert plug.alert_outbox.pending == {}
