#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_zone_name_asks.py
# Description: How the plugin asks the Evohome controller for zone names and for fresh zone
#              temperatures. The name asks go out one at a time through the same paced queue
#              as settings, wait while the broker or gateway is away rather than being lost,
#              and "Zone update requested" is said only when the request really went out.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def sender(plug, rp, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    monkeypatch.setattr(rp.time, "monotonic", lambda: clock[0])
    plug.mqtt_connected = True
    plug.gateway_online = True
    plug.gateway_id = "18:123456"
    plug.controller_id = "01:123456"
    plug.mqtt_client = MagicMock()
    plug.mqtt_client.publish.return_value = SimpleNamespace(rc=0)
    monkeypatch.setattr(plug, "_find_zone_device", lambda z: SimpleNamespace(
        id=z, address=str(z), name=f"Zone {z}", states={}, enabled=True))
    return plug, clock


def _sent(plug, opcode):
    out = []
    for call in plug.mqtt_client.publish.call_args_list:
        msg = json.loads(call.args[1])["msg"].split()
        if msg[5] == opcode:                     # RQ --- src dst --:------ opcode len payload
            out.append(msg)
    return out


def _passes(plug, clock, n, step=5.0):
    for _ in range(n):
        clock[0] += step
        plug._retry_setpoints(clock[0])


# ==========================================================================
# Finding 97: the name asks are paced, and none is lost
# ==========================================================================

def test_names_are_asked_one_at_a_time_for_every_zone(sender, rp):
    plug, clock = sender
    plug._request_zone_names()
    assert _sent(plug, "0004") == [], "the asks went out in a burst, before any paced send"
    _passes(plug, clock, 1)
    assert len(_sent(plug, "0004")) == 1
    _passes(plug, clock, rp.MAX_ZONES + 3)
    asks = _sent(plug, "0004")
    assert [int(m[7][:2], 16) for m in asks] == list(range(rp.MAX_ZONES))
    assert all(m[0] == "RQ" and m[3] == "01:123456" for m in asks)
    # Two payload bytes, the zone then 00, as a Honeywell HR92 asks (heating review B9).
    assert all(m[6] == "002" and len(m[7]) == 4 and m[7].endswith("00") for m in asks)


def test_name_asks_wait_while_the_broker_is_away(sender, rp):
    plug, clock = sender
    plug._request_zone_names()
    _passes(plug, clock, 2)
    plug.mqtt_connected = False
    _passes(plug, clock, 5)
    assert len(_sent(plug, "0004")) == 2
    plug.mqtt_connected = True
    _passes(plug, clock, rp.MAX_ZONES + 2)
    assert len(_sent(plug, "0004")) == rp.MAX_ZONES, "asks were lost while the broker was away"


def test_name_asks_wait_for_the_controller_to_be_known(sender, rp):
    plug, clock = sender
    plug.controller_id = ""
    plug._request_zone_names()
    _passes(plug, clock, 3)
    assert _sent(plug, "0004") == []
    plug.controller_id = "01:123456"
    _passes(plug, clock, rp.MAX_ZONES + 2)
    assert len(_sent(plug, "0004")) == rp.MAX_ZONES


def test_a_waiting_setting_goes_before_a_name_ask(sender):
    plug, clock = sender
    plug._request_zone_names()
    plug._queue_setpoint(3, 21)                  # sends at once: the queue was idle
    _passes(plug, clock, 1)
    first_name = plug.mqtt_client.publish.call_count
    assert first_name == 2 and len(_sent(plug, "0004")) == 1


def test_a_name_that_arrives_cancels_its_waiting_ask(sender, rp, monkeypatch):
    plug, clock = sender
    plug._request_zone_names()
    monkeypatch.setattr(plug, "_write_states", lambda dev, states: None)
    plug._apply_zone_name_update(7, "Kitchen")
    _passes(plug, clock, rp.MAX_ZONES + 2)
    zones = [int(m[7][:2], 16) for m in _sent(plug, "0004")]
    assert 7 not in zones and len(zones) == rp.MAX_ZONES - 1


# ==========================================================================
# Finding 98: "Zone update requested" only when the request went out
# ==========================================================================

@pytest.fixture
def zone_knows(sender, rp, monkeypatch):
    """A zone device that holds a controller address of its own, as the old code read it."""
    plug, clock = sender

    def give(cid):
        monkeypatch.setattr(rp.indigo, "devices",
                            {103: SimpleNamespace(states={"zoneControllerId": cid})},
                            raising=False)
        plug.zone_devices = {3: 103}
    return plug, give


def test_a_zone_update_goes_to_the_plugins_own_controller_and_is_said(zone_knows):
    plug, give = zone_knows
    give("01:999999")                            # a stale record on a zone device
    plug.action_request_zone_update(None)
    msgs = _sent(plug, "30C9")
    assert len(msgs) == 1 and msgs[0][3] == "01:123456"
    assert any("Zone update requested" in c.args[0] for c in plug.logger.info.call_args_list)


def test_a_zone_update_the_broker_refused_is_not_said_to_be_requested(zone_knows):
    plug, give = zone_knows
    give("01:123456")
    plug.mqtt_client.publish.return_value = SimpleNamespace(rc=4)
    plug.action_request_zone_update(None)
    assert not any("Zone update requested" in c.args[0]
                   for c in plug.logger.info.call_args_list)
    assert plug.logger.warning.called


def test_a_zone_update_with_the_broker_gone_under_it_is_not_said(zone_knows):
    plug, give = zone_knows
    give("01:123456")
    plug.mqtt_client = None                      # dropped between the check and the send
    plug.action_request_zone_update(None)
    assert not any("Zone update requested" in c.args[0]
                   for c in plug.logger.info.call_args_list)
    assert plug.logger.warning.called


def test_a_zone_update_falls_back_to_a_zone_devices_record(zone_knows):
    plug, give = zone_knows
    give("01:123456")
    plug.controller_id = ""
    plug.action_request_zone_update(None)
    assert len(_sent(plug, "30C9")) == 1


def test_a_zone_update_while_the_gateway_is_offline_says_why(zone_knows):
    plug, give = zone_knows
    give("01:123456")
    plug.gateway_online = False
    plug.action_request_zone_update(None)
    assert _sent(plug, "30C9") == []
    assert "the gateway is offline" in plug.logger.warning.call_args.args[0]
