#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_relay_ownership.py
# Description: Which relays the plugin makes devices for, and what it calls them. A 13:
#              relay is made a device only once this system's own controller has been
#              heard addressing it, never a neighbour's; a relay device already made is
#              kept; a relay is called the boiler's only while it is the only one; and a
#              device that cannot be made is tried again hourly and said once.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from datetime import datetime

import pytest

import ramses_relay as R

# ruff: noqa: F811 - the shared 'fake' fixture is imported by name, and each test takes it
# as a parameter of the same name, which is how pytest finds it.
from test_relay import CTRL_HEAT, NOW, RELAY_OFF, _feed, fake  # noqa: F401
from test_relay import FakeRelay

OTHER       = "13:555555"
OTHER_OFF   = f"060  I --- {OTHER} --:------ {OTHER} 3EF0 003 0000FF"
OTHER_ON    = f"060  I --- {OTHER} --:------ {OTHER} 3EF0 003 00C8FF"
OURS_ASKS   = f"045 RQ --- 01:123456 {OTHER} --:------ 3EF0 001 00"
THEIRS_ASKS = f"045 RQ --- 01:999999 {OTHER} --:------ 3EF0 001 00"
REPLY_TO_US = f"045 RP --- {OTHER} 01:123456 --:------ 3EF0 003 0000FF"


@pytest.fixture
def clock(rp, monkeypatch):
    now = [datetime(2026, 11, 20, 9, 0, 0).timestamp()]
    monkeypatch.setattr(rp.time, "time", lambda: now[0])
    return now


def _infos(plug):
    return [c.args[0] for c in plug.logger.info.call_args_list]


# ==========================================================================
# Finding 92: only a relay our own controller addresses is made a device
# ==========================================================================

@pytest.mark.parametrize("frame,addr", [
    ("045 RQ --- 01:123456 13:555555 --:------ 3EF0 001 00", ("01:123456", "13:555555")),
    ("045 RP --- 13:555555 01:123456 --:------ 3EF0 003 0000FF", ("01:123456", "13:555555")),
    ("045  W --- 01:123456 13:555555 --:------ 0008 002 FCC8", ("01:123456", "13:555555")),
    ("060  I --- 13:555555 --:------ 13:555555 3EF0 003 0000FF", None),   # a broadcast
    ("043  I --- 01:123456 --:------ 01:123456 3B00 002 FCC8", None),
    ("050  I --- 04:200001 --:------ 01:123456 3150 002 0300", None),     # a valve
])
def test_which_frames_pair_a_controller_with_a_relay(frame, addr):
    assert R.relay_controller_pair(frame.split()) == addr


def test_a_relay_our_controller_never_addresses_gets_no_device(fake, clock, rp):
    plug, _devices, created = fake
    plug._relay_listening_since = clock[0]
    _feed(plug, OTHER_OFF)
    plug._publish_relay_states()
    assert created == []
    assert not [s for s in _infos(plug) if OTHER in s], "said before it had been heard long"
    clock[0] += rp.RELAY_SILENT_MINUTES * 60 + 1
    _feed(plug, OTHER_OFF)
    plug._publish_relay_states()
    plug._publish_relay_states()
    assert created == []
    said = [s for s in _infos(plug) if OTHER in s]
    assert len(said) == 1 and "neighbour" in said[0], said


def test_a_relay_our_controller_asks_is_made_a_device(fake):
    plug, _devices, created = fake
    _feed(plug, OURS_ASKS, OTHER_OFF)
    plug._publish_relay_states()
    assert [(d.name, d.address) for d in created] == [("Boiler Relay", OTHER)]


def test_a_relay_another_controller_asks_is_not_ours(fake):
    plug, _devices, created = fake
    _feed(plug, THEIRS_ASKS, OTHER_OFF)
    plug._publish_relay_states()
    assert created == []


def test_a_reply_from_the_relay_to_our_controller_makes_it_ours(fake):
    plug, _devices, created = fake
    _feed(plug, REPLY_TO_US)
    plug._publish_relay_states()
    assert [d.address for d in created] == [OTHER]


def test_no_relay_is_made_a_device_while_our_controller_is_not_known(fake):
    plug, _devices, created = fake
    plug.controller_id = ""
    _feed(plug, OURS_ASKS, OTHER_OFF)
    plug._publish_relay_states()
    assert created == []


def test_a_relay_device_already_made_is_kept(fake):
    """A device made before this rule, or by hand, stays and is kept up to date."""
    plug, devices, created = fake
    dev = FakeRelay(7, "Boiler Relay", OTHER, states={"relayStatus": "off"})
    devices.by_id[7] = dev
    plug.deviceStartComm(dev)
    _feed(plug, OTHER_ON)
    plug._publish_relay_states()
    assert created == []
    assert dev.states["relayStatus"] == "on"


def test_boiler_demand_is_taken_only_from_our_own_controller(plug):
    plug.controller_id = ""
    _feed(plug, CTRL_HEAT.format(lvl="64"))
    assert plug.boiler_demand["heat"] is None, "taken before we knew whose it was"
    plug.controller_id = "01:123456"
    _feed(plug, CTRL_HEAT.format(lvl="64"))
    assert plug.boiler_demand["heat"] == 50


# ==========================================================================
# Finding 140: a relay is called the boiler's only while it is the only one
# ==========================================================================

def test_with_two_relays_neither_is_said_to_call_the_boiler(fake):
    plug, _devices, created = fake
    _feed(plug, RELAY_OFF)
    plug._publish_relay_states()
    assert created[0].states["relaySummary"] == "Not calling for heat"
    _feed(plug, OURS_ASKS, OTHER_ON)
    plug._publish_relay_states()
    assert [d.name for d in created] == ["Boiler Relay", f"Relay {OTHER}"]
    assert created[0].states["relaySummary"] == "Relay open"
    assert created[1].states["relaySummary"] == "Relay closed"
    assert any("not shown on either" in s for s in _infos(plug)), _infos(plug)


def test_the_hourly_line_for_a_relay_that_may_not_be_the_boilers(plug):
    line = plug._relay_hour_sentence(f"Relay {OTHER}", datetime(2026, 10, 20, 7, 0), 1200, 2,
                                     boiler=False)
    assert line == (f"Relay {OTHER}: the relay was closed for 20 minutes between 7am and "
                    f"8am, in 2 separate spells.")


@pytest.mark.parametrize("args,text", [
    ((True, None, NOW, False, NOW), "Relay closed"),
    ((False, None, NOW, False, NOW), "Relay open"),
    ((None, None, None, False, NOW), "Not heard from the relay yet"),
    ((None, None, NOW, False, NOW), "Heard from the relay, state not reported yet"),
])
def test_neutral_words_for_a_relay_that_may_not_be_the_boilers(args, text):
    assert R.describe(*args, boiler=False) == text


# ==========================================================================
# Finding 99: a device that cannot be made is tried hourly and said once
# ==========================================================================

def test_a_failed_create_is_tried_again_hourly_and_said_once(fake, clock, rp, monkeypatch):
    plug, _devices, created = fake
    made = rp.indigo.device.create
    tries = []

    def refuses(**kwargs):
        tries.append(kwargs["address"])
        raise RuntimeError("the name is in use")

    monkeypatch.setattr(rp.indigo.device, "create", refuses)
    _feed(plug, RELAY_OFF)
    for _ in range(3):
        plug._publish_relay_states()
        clock[0] += 5
    assert tries == ["13:123456"]
    assert plug.logger.error.call_count == 1
    clock[0] += 3600
    plug._publish_relay_states()
    assert tries == ["13:123456", "13:123456"]
    assert plug.logger.error.call_count == 1, "the same failure is said once"
    monkeypatch.setattr(rp.indigo.device, "create", made)
    clock[0] += 3600
    plug._publish_relay_states()
    assert [d.address for d in created] == ["13:123456"]
    assert any("created after all" in s for s in _infos(plug)), _infos(plug)
