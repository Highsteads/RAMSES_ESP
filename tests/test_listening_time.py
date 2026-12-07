#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_listening_time.py
# Description: Silence from a valve or the boiler relay is judged only over time the plugin
#              was really listening: a gateway, broker or radio outage does not count, a
#              valve it cannot judge yet is not called "answering", the age in the summary
#              moves on, and a failing pass is said once.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import pytest

import ramses_listening as RL
import ramses_trv as T

# ruff: noqa: F811 - the shared 'fake' fixture is imported by name, and the relay test takes
# it as a parameter of the same name, which is how pytest finds it.
from test_relay import RELAY_OFF, _feed, fake  # noqa: F401
from test_trv import FakeDev

HOUR = 3600.0
DAY  = 24 * HOUR
T0   = 1_800_000_000.0


def _logged(plug, level):
    return [c.args[0] for c in getattr(plug.logger, level).call_args_list]


# ==========================================================================
# The clock itself
# ==========================================================================

def test_a_new_clock_has_heard_nothing():
    clock = RL.ListeningClock()
    assert clock.listened(T0 - HOUR, T0) == 0.0
    assert clock.listening is False


def test_only_time_spent_listening_counts():
    clock = RL.ListeningClock()
    clock.note(T0, True)
    clock.note(T0 + HOUR, False)              # an hour listening, then an outage
    clock.note(T0 + 5 * HOUR, True)           # four hours away
    assert clock.listened(T0, T0 + 6 * HOUR) == pytest.approx(2 * HOUR)
    assert clock.listened(T0 + HOUR / 2, T0 + 6 * HOUR) == pytest.approx(1.5 * HOUR)
    assert clock.listened(T0 + 2 * HOUR, T0 + 4 * HOUR) == 0.0
    assert clock.listening is True


def test_saying_the_same_thing_twice_changes_nothing():
    clock = RL.ListeningClock()
    clock.note(T0, True)
    clock.note(T0 + 60, True)
    assert clock.listened(T0, T0 + 120) == pytest.approx(120)
    clock.note(T0 + 120, False)
    clock.note(T0 + 180, False)
    assert clock.listened(T0, T0 + 600) == pytest.approx(120)


def test_old_spells_are_dropped_without_changing_a_recent_answer():
    clock = RL.ListeningClock()
    t = T0
    for _ in range(3000):                     # a month of ten-minute spells
        clock.note(t, True)
        clock.note(t + 600, False)
        t += 900
    assert len(clock._spells) < 3000, "every spell kept for ever"
    assert clock.listened(t - 6 * HOUR, t) == pytest.approx(4 * HOUR, rel=0.01)


# ==========================================================================
# Finding 14: an outage is not silence
# ==========================================================================

@pytest.fixture
def heard(plug, rp, monkeypatch):
    """A plugin listening to a made-up gateway, with one zone device and a moveable clock."""
    clock = [T0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    dev = FakeDev(dev_id=77, name="Hall Radiator")
    monkeypatch.setattr(rp.indigo, "devices", {dev.id: dev}, raising=False)
    plug.mqtt_connected       = True
    plug.gateway_subscribed   = True
    plug.gateway_online       = True
    plug.gateway_id           = "18:123456"
    plug.trv_stale_hours      = 6
    plug.trv_report_faults    = True
    plug.zone_devices         = {8: dev.id}
    plug._trv_listening_since = clock[0]
    plug._batch_keeps_error   = True
    return plug, clock, dev


def _tick(plug, clock, seconds, step=60):
    """Run the main loop's listening note for a while, as each pass does."""
    end = clock[0] + seconds
    while clock[0] < end:
        plug._note_listening(clock[0])
        clock[0] += step
    plug._note_listening(clock[0])


def test_a_long_gateway_outage_does_not_make_a_valve_silent(heard):
    plug, clock, dev = heard
    plug.trv.record("04:123456", clock[0], zone=8)
    _tick(plug, clock, 10 * 60)
    plug.gateway_online = False                # the gateway's last will
    _tick(plug, clock, 8 * HOUR)
    plug.gateway_online = True
    _tick(plug, clock, 10 * 60)
    plug._publish_trv_states()
    assert dev.errors == [], "the outage was counted as the valve's silence"
    assert dev.states["trvStatus"] == "unknown"
    assert not _logged(plug, "warning")


def test_a_dead_valve_is_still_found_once_the_gateway_has_listened_long_enough(heard):
    plug, clock, dev = heard
    plug.trv.record("04:123456", clock[0], zone=8)
    _tick(plug, clock, 10 * 60)
    plug.gateway_online = False
    _tick(plug, clock, 8 * HOUR)
    plug.gateway_online = True
    _tick(plug, clock, 6 * HOUR)
    plug._publish_trv_states()
    assert dev.errors == ["valve silent"]
    assert dev.states["trvStatus"] == "silent"


@pytest.mark.parametrize("outage", ["broker", "deaf", "unsubscribed"])
def test_other_outages_are_not_counted_either(heard, outage):
    plug, clock, dev = heard
    plug.trv.record("04:123456", clock[0], zone=8)
    _tick(plug, clock, 10 * 60)
    if outage == "broker":
        plug.mqtt_connected = False
    elif outage == "deaf":
        plug.gateway_deaf = True
    else:
        plug.gateway_subscribed = False
    _tick(plug, clock, 8 * HOUR)
    plug.mqtt_connected, plug.gateway_deaf, plug.gateway_subscribed = True, False, True
    _tick(plug, clock, 10 * 60)
    plug._publish_trv_states()
    assert dev.errors == []


def test_a_zone_never_heard_is_judged_on_listening_time_too(heard):
    plug, clock, dev = heard
    _tick(plug, clock, 10 * 60)
    plug.mqtt_connected = False
    _tick(plug, clock, 7 * HOUR)
    plug.mqtt_connected = True
    _tick(plug, clock, 10 * 60)
    plug._publish_trv_states()
    assert dev.errors == []
    assert dev.states["trvStatus"] == "unknown"


def test_a_long_outage_does_not_make_the_boiler_relay_silent(fake, rp, monkeypatch):
    plug, _devices, created = fake
    clock = [T0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    plug._relay_listening_since = clock[0]
    plug.mqtt_connected = plug.gateway_subscribed = True
    plug.gateway_online = True
    _tick(plug, clock, 60)
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    dev = created[0]
    plug.gateway_online = False
    _tick(plug, clock, 3 * HOUR)
    plug.gateway_online = True
    _tick(plug, clock, 10 * 60)
    plug._publish_relay_states()
    assert dev.errors == [] and dev.states["relayAnswering"] != "silent"
    _tick(plug, clock, 2 * HOUR)
    plug._publish_relay_states()
    assert dev.errors == ["relay silent"]


# ==========================================================================
# Finding 83: a valve that cannot be judged yet is not "answering"
# ==========================================================================

def test_the_summary_names_a_valve_it_cannot_judge_yet():
    reg = T.TrvRegistry()
    reg.record("04:aaa", T0 - 9 * HOUR, zone=2)
    summary = reg.zone_summary(2, T0, 6 * HOUR, T0 - 60)
    assert summary["online"] is None
    assert summary["unjudged"] == "04:aaa"
    said = T.describe(summary, T0)
    assert "answering" not in said
    assert "04:aaa" in said and "9 hours" in said and said.endswith(".")


def test_a_never_heard_zone_carries_the_same_keys():
    reg = T.TrvRegistry()
    reg.record("04:aaa", T0, zone=2)
    assert set(T.unheard_summary(True)) == set(reg.zone_summary(2, T0, HOUR, 0.0))


def test_after_a_restart_a_valve_silent_for_days_is_not_called_answering(heard):
    plug, clock, dev = heard
    plug.trv.record("04:123456", clock[0] - 3 * DAY, zone=8)
    _tick(plug, clock, HOUR)
    plug._publish_trv_states()
    said = dev.states["trvSummary"]
    assert "answering" not in said, said
    assert "04:123456" in said and "3 days" in said
    assert dev.states["trvStatus"] == "unknown" and dev.errors == []


def test_a_healthy_valve_beside_one_it_cannot_judge_is_still_named(heard):
    plug, clock, dev = heard
    plug.trv.record("04:123456", clock[0] - 2 * DAY, zone=8)
    plug.trv.record("04:123457", clock[0], zone=8)
    _tick(plug, clock, HOUR)
    plug._publish_trv_states()
    said = dev.states["trvSummary"]
    assert "04:123456" in said and "Both valves" not in said


# ==========================================================================
# Finding 84: the age in the summary moves on
# ==========================================================================

def test_the_age_in_the_summary_moves_on(heard):
    plug, clock, dev = heard
    plug.trv.record("04:123456", clock[0], zone=8)
    _tick(plug, clock, 7 * HOUR)
    plug._publish_trv_states()
    assert "7 hours" in dev.states["trvSummary"]
    _tick(plug, clock, 3 * HOUR)
    plug._publish_trv_states()
    assert "10 hours" in dev.states["trvSummary"], "the summary kept its first age"


def test_an_unchanged_verdict_is_not_rewritten_every_pass(heard):
    plug, clock, dev = heard
    plug.trv.record("04:123456", clock[0], zone=8)
    _tick(plug, clock, 7 * HOUR)
    plug._publish_trv_states()
    before = len(dev.written)
    for _ in range(10):
        _tick(plug, clock, 60)
        plug._publish_trv_states()
    assert len(dev.written) == before


# ==========================================================================
# Finding 88: forgetting a zone's only valve takes its error away
# ==========================================================================

def test_forgetting_the_only_valve_clears_its_silent_error(heard, monkeypatch):
    plug, clock, dev = heard
    plug.trv_expect_every_zone = False
    plug.trv.record("04:123456", clock[0] - 8 * DAY, zone=8)
    _tick(plug, clock, 7 * HOUR)
    plug._publish_trv_states()
    assert dev.errors == ["valve silent"]
    monkeypatch.setattr(plug, "_save_trv_state", lambda: None)
    plug.menuForgetSilentTrvs()
    plug._publish_trv_states()
    assert dev.errorState == "", "the forgotten valve's error stayed on the device"
    assert dev.states["trvStatus"] == "unknown"
    plug._publish_trv_states()
    assert dev.errors.count("") == 1, "cleared again on every pass"


# ==========================================================================
# Finding 90: a failing pass is said once at WARNING, not hidden at DEBUG
# ==========================================================================

def _loop_ready(plug, monkeypatch):
    monkeypatch.setattr(plug, "_watchdog_tick", lambda *_a: None)
    monkeypatch.setattr(plug, "_publish_relay_states", lambda: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    plug.mqtt_connected = True
    plug._zone_names_requested = True


def _boom(text):
    def _raise(*_a, **_k):
        raise RuntimeError(text)
    return _raise


@pytest.mark.parametrize("stage", ["_publish_trv_states", "_publish_gateway_status"])
def test_a_failing_pass_is_said_once(plug, monkeypatch, stage):
    _loop_ready(plug, monkeypatch)
    for name in ("_publish_trv_states", "_publish_gateway_status"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, stage, _boom("summary broke"))
    for _ in range(3):
        plug._main_loop_pass()
    assert len([w for w in _logged(plug, "warning") if "summary broke" in w]) == 1


def test_a_pass_that_recovers_and_fails_again_is_said_again(plug, monkeypatch):
    _loop_ready(plug, monkeypatch)
    monkeypatch.setattr(plug, "_publish_gateway_status", lambda: None)
    monkeypatch.setattr(plug, "_publish_trv_states", _boom("summary broke"))
    plug._main_loop_pass()
    monkeypatch.setattr(plug, "_publish_trv_states", lambda: None)
    plug._main_loop_pass()
    monkeypatch.setattr(plug, "_publish_trv_states", _boom("summary broke"))
    plug._main_loop_pass()
    assert len([w for w in _logged(plug, "warning") if "summary broke" in w]) == 2


def test_a_zone_write_that_keeps_failing_is_said_once(heard, monkeypatch):
    plug, clock, _dev = heard
    plug.trv.record("04:123456", clock[0], zone=8)
    _tick(plug, clock, 60)
    monkeypatch.setattr(plug, "_write_trv_states", _boom("no such state"))
    for _ in range(3):
        plug._publish_trv_states()
    assert len([w for w in _logged(plug, "warning") if "no such state" in w]) == 1
