#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_gateway_switch.py
# Description: Clearing or changing the gateway ID in Configure: the old gateway's radio
#              stream is dropped, what was known about it is forgotten, and the broker is
#              asked again for the gateway's presence so discovery happens at once.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import time
import types
from unittest.mock import MagicMock

import pytest

OLD = "18:123456"
NEW = "18:111111"


@pytest.fixture
def running(plug, rp, monkeypatch):
    """A plugin connected to a made-up broker, subscribed to OLD's radio, with OLD deaf."""
    for name, value in (("MQTT_BROKER", ""), ("MQTT_PORT", ""),
                        ("MQTT_USERNAME", ""), ("MQTT_PASSWORD", "")):
        monkeypatch.setattr(rp, name, value)
    plug.pluginPrefs = {"mqtt_broker_host": "192.168.1.10", "mqtt_broker_port": "1883",
                        "discovered_gateway_id": OLD}
    plug._read_prefs()
    client = MagicMock()
    plug.mqtt_client           = client
    plug.mqtt_connected        = True
    plug.gateway_subscribed    = True
    plug.gateway_online        = True
    plug.gateway_deaf          = True
    plug._deaf_reason          = rp.DEAF_RADIO
    plug.gateway_offline_since = time.time() - 600
    plug.gateway_alert_sent    = True
    return plug, client


def _save(plug, gateway_id):
    plug.pluginPrefs = dict(plug.pluginPrefs, discovered_gateway_id=gateway_id)
    plug.closedPrefsConfigUi(plug.pluginPrefs, False)


def _topics(client, method):
    return [c.args[0] for c in getattr(client, method).call_args_list]


def _forgotten(plug):
    assert plug.gateway_online is None
    assert plug.gateway_deaf is False and plug._deaf_reason == ""
    assert plug.gateway_offline_since is None
    assert plug.gateway_alert_sent is False and plug.pending_gateway_alert is None


def test_clearing_the_id_asks_the_broker_for_the_presence_again(running, rp):
    plug, client = running
    _save(plug, "")
    assert plug.gateway_id == ""
    assert f"{rp.RAMSES_ROOT}/{OLD}/rx" in _topics(client, "unsubscribe")
    assert rp.TOPIC_INFO_WILDCARD in _topics(client, "subscribe"), (
        "without a fresh subscription the retained presence is never sent again, and "
        "every setting is refused until a restart")
    assert plug.gateway_subscribed is False
    _forgotten(plug)


def test_after_clearing_the_retained_presence_finds_the_gateway(running, rp):
    plug, client = running
    _save(plug, "")
    msg = types.SimpleNamespace(topic=f"RAMSES/GATEWAY/{NEW}", payload=b"online")
    plug._on_message(client, None, msg)
    assert plug.gateway_id == NEW
    assert f"{rp.RAMSES_ROOT}/{NEW}/rx" in _topics(client, "subscribe")
    assert plug.gateway_subscribed is True
    assert plug.gateway_online is True


def test_changing_the_id_drops_the_old_radio_stream(running, rp):
    plug, client = running
    _save(plug, NEW)
    assert plug.gateway_id == NEW
    assert f"{rp.RAMSES_ROOT}/{OLD}/rx" in _topics(client, "unsubscribe")
    subscribed = _topics(client, "subscribe")
    assert f"{rp.RAMSES_ROOT}/{NEW}/rx" in subscribed
    assert rp.TOPIC_INFO_WILDCARD in subscribed
    _forgotten(plug)


def test_frames_from_the_old_gateway_are_ignored_after_a_change(running):
    plug, client = running
    _save(plug, NEW)
    handled = []
    plug._handle_rx_message = handled.append
    for gw in (OLD, NEW):
        plug._on_message(client, None, types.SimpleNamespace(
            topic=f"RAMSES/GATEWAY/{gw}/rx", payload=gw.encode()))
    assert handled == [NEW]


def test_typing_an_id_where_there_was_none_subscribes_to_it(running, rp):
    plug, client = running
    _save(plug, "")
    client.reset_mock()
    _save(plug, NEW)
    assert f"{rp.RAMSES_ROOT}/{NEW}/rx" in _topics(client, "subscribe")
    assert plug.gateway_subscribed is True


def test_a_change_with_a_new_broker_leaves_the_subscribing_to_the_new_client(running):
    plug, client = running
    plug.pluginPrefs = dict(plug.pluginPrefs, mqtt_broker_host="192.168.1.20")
    _save(plug, NEW)
    assert plug._reconnect_requested is True
    assert _topics(client, "subscribe") == [], "subscribed on a client about to be replaced"
    _forgotten(plug)


def test_an_unchanged_id_touches_nothing(running):
    plug, client = running
    _save(plug, OLD)
    assert client.unsubscribe.call_count == 0 and client.subscribe.call_count == 0
    assert plug.gateway_deaf is True, "a save that changed nothing reset the outage"
