#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_relay_staleness.py
# Description: What the boiler relay device claims once the plugin can no longer vouch for
#              it. A relay whose state has not been reported for an hour is shown as not
#              known and its burner time stops counting; the controller's boiler demand
#              ages out the same way; a switch is dated only when the plugin heard both
#              sides of it; and the hourly line keeps the two 1am hours of the October
#              clock change apart.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

# ruff: noqa: F811 - the shared 'fake' fixture is imported by name, and each test takes it
# as a parameter of the same name, which is how pytest finds it.
from test_relay import CTRL_HEAT, FakeRelay, RELAY_OFF, RELAY_ON, _feed, fake  # noqa: F401

LONDON = ZoneInfo("Europe/London")
FMT    = "%Y-%m-%d %H:%M:%S"


@pytest.fixture
def clock(rp, monkeypatch):
    """The wall clock the plugin reads, moved by the test. 2am on a November night."""
    now = [datetime(2026, 11, 20, 2, 0, 0).timestamp()]
    monkeypatch.setattr(rp.time, "time", lambda: now[0])
    return now


def _boiler_lines(plug):
    return [c.args[0] for c in plug.logger.info.call_args_list
            if c.args[0].startswith("Boiler Relay:")]


# ==========================================================================
# Finding 91: a relay nobody can hear is not shown as on, and burns no time
# ==========================================================================

def test_a_relay_not_reported_for_an_hour_is_shown_as_not_known(fake, clock, rp):
    plug, _devices, created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_ON)
    plug._publish_relay_states()
    dev = created[0]
    assert dev.states["relayStatus"] == "on" and dev.states["onOffState"] is True
    window = rp.RELAY_SILENT_MINUTES * 60
    clock[0] += window - 5
    plug._publish_relay_states()
    assert dev.states["relayStatus"] == "on"
    writes = len(dev.writes)
    clock[0] += 10
    plug._publish_relay_states()
    assert dev.states["relayStatus"] == "unknown"
    assert dev.states["relaySummary"] == "The boiler relay has not been heard since 2:00am"
    later = [i for batch in dev.writes[writes:] for i in batch]
    assert not [i for i in later if i["key"] == "onOffState"], \
        "an unknown state was turned into a value nobody reported"


def test_burner_time_stops_counting_once_the_state_is_not_known(fake, clock):
    """The gateway drops at 2am just after the relay reported closed. Under 1.19.5 the
    Event Log then said the boiler was called for heat for every whole hour after."""
    plug, _devices, _created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_ON)
    for _ in range(3 * 3600 // 30):
        plug._publish_relay_states()
        clock[0] += 30
    assert _boiler_lines(plug) == [
        "Boiler Relay: the boiler was called for heat for the whole hour between 2am and "
        "3am, in one call."]


def test_a_state_heard_again_counts_again(fake, clock, rp):
    plug, _devices, created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    clock[0] += 2 * 3600
    plug._publish_relay_states()
    assert created[0].states["relayStatus"] == "unknown"
    _feed(plug, RELAY_ON)
    plug._publish_relay_states()
    assert created[0].states["relayStatus"] == "on"
    assert created[0].states["onOffState"] is True


# ==========================================================================
# Finding 93: a switch is dated only when both sides of it were heard
# ==========================================================================

def test_the_first_report_after_a_restart_does_not_date_a_switch_nobody_saw(fake, clock):
    plug, devices, _created = fake
    dev = FakeRelay(7, "Boiler Relay", "13:123456",
                    states={"relayStatus": "on", "relayLastChanged": "2026-11-20 01:10:00",
                            "relaySummary": "Calling the boiler for heat since 1:10am"})
    devices.by_id[7] = dev
    plug.deviceStartComm(dev)
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    assert dev.states["relayStatus"] == "off"
    assert dev.states["relayLastChanged"] == ""
    assert dev.states["relaySummary"] == "Not calling for heat"


def test_a_switch_heard_this_session_is_dated(fake, clock):
    plug, _devices, created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    clock[0] += 600
    _feed(plug, RELAY_ON)
    plug._publish_relay_states()
    dev = created[0]
    assert dev.states["relayLastChanged"] == datetime.fromtimestamp(clock[0]).strftime(FMT)
    assert dev.states["relaySummary"] == "Calling the boiler for heat since 2:10am"


def test_a_switch_across_a_gap_longer_than_the_window_is_not_dated(fake, clock):
    plug, _devices, created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    clock[0] += 2 * 3600
    _feed(plug, RELAY_ON)
    plug._publish_relay_states()
    assert created[0].states["relayLastChanged"] == ""
    assert created[0].states["relaySummary"] == "Calling the boiler for heat"


# ==========================================================================
# Finding 94: the controller's boiler demand ages out
# ==========================================================================

def _demand_ui(dev, key):
    return [i.get("uiValue") for batch in dev.writes for i in batch if i["key"] == key]


def test_boiler_demand_ages_out_when_the_controller_goes_quiet(fake, clock, rp):
    plug, _devices, created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_ON, CTRL_HEAT.format(lvl="64"))
    plug._publish_relay_states()
    dev = created[0]
    assert dev.states["heatDemand"] == 50
    clock[0] += rp.RELAY_SILENT_MINUTES * 60 + 1
    _feed(plug, RELAY_ON)           # the relay is still heard, the controller's demand is not
    plug._publish_relay_states()
    assert dev.states["heatDemand"] == rp.RELAY_DEMAND_UNKNOWN
    assert _demand_ui(dev, "heatDemand")[-1] == "unknown"


def test_a_not_known_demand_reading_is_shown_as_not_known(fake, clock, rp):
    plug, _devices, created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_ON, CTRL_HEAT.format(lvl="64"))
    plug._publish_relay_states()
    _feed(plug, CTRL_HEAT.format(lvl="FF"))
    plug._publish_relay_states()
    assert created[0].states["heatDemand"] == rp.RELAY_DEMAND_UNKNOWN


def test_demand_shown_before_a_restart_ages_out_too(fake, clock, rp):
    plug, devices, _created = fake
    dev = FakeRelay(7, "Boiler Relay", "13:123456",
                    states={"relayStatus": "off", "heatDemand": 40, "relayDemand": 40})
    devices.by_id[7] = dev
    plug.deviceStartComm(dev)
    plug._relay_listening_since = clock[0]
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    assert dev.states["heatDemand"] == 40, "what was shown stands while it may still be true"
    clock[0] += rp.RELAY_SILENT_MINUTES * 60 + 1
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    assert dev.states["heatDemand"] == rp.RELAY_DEMAND_UNKNOWN
    assert dev.states["relayDemand"] == rp.RELAY_DEMAND_UNKNOWN


# ==========================================================================
# Finding 100: the hourly line on the nights the clocks change
# ==========================================================================

def _burn(plug, dev, start, end):
    ts = start
    while ts <= end:
        plug._account_relay_hour(dev, {"onOffState": True}, ts)
        ts += 30


def test_the_two_1am_hours_of_the_october_change_are_counted_apart(plug, london):
    dev = FakeRelay(7, "Boiler Relay", "13:123456")
    _burn(plug, dev, datetime(2026, 10, 25, 0, 30, tzinfo=LONDON).timestamp(),
          datetime(2026, 10, 25, 2, 30, tzinfo=LONDON).timestamp())
    assert _boiler_lines(plug) == [
        "Boiler Relay: the boiler was called for heat for 30 minutes between midnight and "
        "1am, in one call.",
        "Boiler Relay: the boiler was called for heat for the whole hour between 1am and "
        "2am, before the clocks went back, carrying on from the hour before.",
        "Boiler Relay: the boiler was called for heat for the whole hour between 1am and "
        "2am, after the clocks went back, carrying on from the hour before.",
    ]


def test_the_hour_the_clocks_go_forward_is_named_by_its_real_end(plug, london):
    dev = FakeRelay(7, "Boiler Relay", "13:123456")
    _burn(plug, dev, datetime(2026, 3, 28, 23, 30, tzinfo=LONDON).timestamp(),
          datetime(2026, 3, 29, 2, 30, tzinfo=LONDON).timestamp())
    assert _boiler_lines(plug) == [
        "Boiler Relay: the boiler was called for heat for 30 minutes between 11pm and "
        "midnight, in one call.",
        "Boiler Relay: the boiler was called for heat for the whole hour between midnight "
        "and 2am, carrying on from the hour before.",
    ]


# ==========================================================================
# The state stored before a restart stands for the first hour only
# ==========================================================================

def test_the_stored_relay_state_is_used_for_the_first_hour_after_a_start_only(fake, clock, rp):
    plug, devices, _created = fake
    dev = FakeRelay(7, "Boiler Relay", "13:123456",
                    states={"relayStatus": "on", "relayLastChanged": "2026-11-20 01:10:00",
                            "relaySummary": "Calling the boiler for heat since 1:10am"})
    devices.by_id[7] = dev
    plug.deviceStartComm(dev)
    plug._relay_listening_since = clock[0]
    window = rp.RELAY_SILENT_MINUTES * 60
    clock[0] += window - 5
    plug._publish_relay_states()
    assert dev.states["relayStatus"] == "on", "the stored state was dropped too soon"
    clock[0] += 10
    plug._publish_relay_states()
    assert dev.states["relayStatus"] == "unknown"
    assert not [k for batch in dev.writes[-1:] for k in batch if k["key"] == "onOffState"
                and k["value"] is True]
    lines = len(_boiler_lines(plug))
    for _ in range(3 * 3600 // 30):
        clock[0] += 30
        plug._publish_relay_states()
    assert dev.states["relayStatus"] == "unknown"
    assert len(_boiler_lines(plug)) == lines, "burner time was reported from a state nobody heard"
