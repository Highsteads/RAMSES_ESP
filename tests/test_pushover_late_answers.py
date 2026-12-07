#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_pushover_late_answers.py
# Description: What happens when the Pushover plugin answers late. A hand-over that finished
#              is collected before the next alert is handed over, so that alert is not held
#              back behind it. One given up on after five minutes that later goes through
#              stops the retries, or is said to have perhaps arrived twice. An "offline" alert
#              that fails after a newer alert replaced it is still noted as lost.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import threading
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


def _first_call_waits(release, fail=False):
    """The first send waits for `release`, then goes through (or fails); later ones are quick."""
    calls = [0]

    def _send(*_a, **_k):
        calls[0] += 1
        if calls[0] == 1:
            release.wait(5)
            if fail:
                raise RuntimeError("unable to convert python exception")
        return None
    return _send


def _settle(plug):
    threads = []
    if getattr(plug, "_pushover_job", None):
        threads.append(plug._pushover_job["thread"])
    threads += list(getattr(plug, "_pushover_stuck", []))
    threads += [j["thread"] for j in getattr(plug, "_pushover_abandoned", [])]
    for thread in threads:
        thread.join(2)


def _logged(plug, level):
    return [c.args[0] for c in getattr(plug.logger, level).call_args_list]


def _bodies(pushover):
    return [c.kwargs["props"]["msgBody"] for c in pushover.executeAction.call_args_list]


# ==========================================================================
# Audit of batch B1, N3: a finished slow hand-over does not hold up the next alert
# ==========================================================================

def test_an_alert_raised_as_a_slow_send_finishes_goes_out_at_once(handover):
    plug, _clock, pushover, release = handover
    pushover.executeAction.side_effect = _first_call_waits(release)
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    release.set()
    _settle(plug)
    plug._send_gateway_alert("offline")                 # same pass, before _retry_alerts
    assert pushover.executeAction.call_count == 2, "held back behind a finished send"
    assert not any("not sent yet" in line for line in _logged(plug, "warning"))
    assert plug.alert_outbox.pending == {}


# ==========================================================================
# Audit of batch B1, N4: a send given up on that goes through later
# ==========================================================================

def test_a_send_given_up_on_that_goes_through_before_the_retry_stops_the_retry(handover, rp):
    plug, clock, pushover, release = handover
    pushover.executeAction.side_effect = _first_call_waits(release)
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    clock[0] += rp.PUSHOVER_ABANDON_SECONDS + 5
    plug._retry_alerts(clock[0])                        # given up on: counted as failed
    release.set()
    _settle(plug)
    clock[0] += 5
    plug._retry_alerts(clock[0])
    clock[0] += 120
    plug._retry_alerts(clock[0])
    assert pushover.executeAction.call_count == 1, "sent again after it had gone through"
    assert plug.alert_outbox.pending == {}
    assert any("handed to the Pushover plugin" in line for line in _logged(plug, "info"))


def test_a_send_given_up_on_that_goes_through_after_the_retry_is_said(handover, rp):
    plug, clock, pushover, release = handover
    pushover.executeAction.side_effect = _first_call_waits(release)
    plug._send_watchdog_pushover("The heating gateway was restarted", "It was restarted.")
    clock[0] += rp.PUSHOVER_ABANDON_SECONDS + 5
    plug._retry_alerts(clock[0])
    clock[0] += 61
    plug._retry_alerts(clock[0])                        # the retry goes through
    assert pushover.executeAction.call_count == 2 and plug.alert_outbox.pending == {}
    release.set()
    _settle(plug)
    clock[0] += 5
    plug._retry_alerts(clock[0])
    twice = [line for line in _logged(plug, "info") if "twice" in line]
    assert len(twice) == 1 and "The heating gateway was restarted" in twice[0], twice
    assert twice[0].isascii()


# ==========================================================================
# Audit of batch B1, N4: a slow "offline" alert that fails after being replaced
# ==========================================================================

def test_a_slow_offline_alert_that_fails_is_named_in_the_back_message(handover):
    plug, clock, pushover, release = handover
    pushover.executeAction.side_effect = _first_call_waits(release, fail=True)
    plug._send_gateway_alert("offline")                 # slow
    plug._send_gateway_alert("restored")                # waits: one hand-over at a time
    release.set()
    _settle(plug)
    clock[0] += 61
    plug._retry_alerts(clock[0])
    assert pushover.executeAction.call_count == 2
    assert "could not be sent" in _bodies(pushover)[-1], _bodies(pushover)[-1]
    assert any("could not be handed" in line for line in _logged(plug, "warning"))


def test_a_slow_offline_alert_that_goes_through_is_not_called_lost(handover):
    plug, clock, pushover, release = handover
    pushover.executeAction.side_effect = _first_call_waits(release)
    plug._send_gateway_alert("offline")
    plug._send_gateway_alert("restored")
    release.set()
    _settle(plug)
    clock[0] += 61
    plug._retry_alerts(clock[0])
    assert "could not be sent" not in _bodies(pushover)[-1]
