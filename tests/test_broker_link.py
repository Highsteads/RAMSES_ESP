#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_broker_link.py
# Description: The plugin's own link to the MQTT broker: paho reconnects by itself while
#              the main loop keeps running, one client at a time, one alert when the broker
#              stays away, refusals said once, and missing paho said plainly.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import types
from unittest.mock import MagicMock

import pytest

from conftest import RC_KEEPALIVE, RC_NOT_AUTHORIZED, RC_SUCCESS

GATEWAY = "18:123456"


class FakeClient:
    """Stands in for paho's Client and records what the plugin asked of it."""

    made = []

    def __init__(self, api, client_id=None, clean_session=True, userdata=None):
        self.api       = api
        self.client_id = client_id
        self.calls     = []
        self.on_connect = self.on_disconnect = self.on_message = None
        self.on_connect_fail = None
        self.client_seen_at_start = "never started"
        FakeClient.made.append(self)

    def username_pw_set(self, username=None, password=None):
        self.calls.append(("auth", username))

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        self.calls.append(("delay", min_delay, max_delay))

    def connect_async(self, host, port=1883, keepalive=60, **_kw):
        self.calls.append(("connect_async", host, port))

    def connect(self, host, port=1883, keepalive=60, **_kw):
        self.calls.append(("connect", host, port))

    def loop_start(self):
        self.calls.append(("loop_start",))

    def loop_stop(self):
        self.calls.append(("loop_stop",))

    def disconnect(self):
        self.calls.append(("disconnect",))

    def subscribe(self, topic, qos=0):
        self.calls.append(("subscribe", topic))
        return (0, 1)

    def unsubscribe(self, topic):
        self.calls.append(("unsubscribe", topic))
        return (0, 1)

    def publish(self, topic, payload, qos=0):
        self.calls.append(("publish", topic, payload))
        return types.SimpleNamespace(rc=0)

    def names(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def link(plug, rp, monkeypatch):
    """A plugin with a made-up broker and the recording client in place of paho's."""
    FakeClient.made = []
    monkeypatch.setattr(rp.mqtt, "Client", FakeClient)
    for name, value in (("MQTT_BROKER", ""), ("MQTT_PORT", ""),
                        ("MQTT_USERNAME", ""), ("MQTT_PASSWORD", "")):
        monkeypatch.setattr(rp, name, value)
    clock = [1_800_000_000.0]
    monkeypatch.setattr(rp.time, "time", lambda: clock[0])
    plug.broker_host     = "192.168.1.10"
    plug.broker_port     = 1883
    plug.broker_username = ""
    plug.broker_password = ""
    plug.mqtt_client     = None
    plug.mqtt_connected  = False
    pushed = []

    def _try(waiting, *_a, **_k):
        pushed.append(dict(waiting))
        return "sent", ""
    plug._pushover_try = _try
    return plug, clock, pushed


def _logged(plug, level):
    return [c.args[0] for c in getattr(plug.logger, level).call_args_list]


def _stub_connect(plug, clock, monkeypatch):
    """Replace _mqtt_connect with a recorder that notes the attempt time, as the real one
    does, and return the list of attempt times."""
    made = []

    def _connect():
        made.append(clock[0])
        plug._last_connect_time = clock[0]
    monkeypatch.setattr(plug, "_mqtt_connect", _connect)
    return made


# ==========================================================================
# Finding 10: paho reconnects by itself; the main loop never stalls for it
# ==========================================================================

def test_the_connection_is_started_without_blocking_and_retries_itself(link, rp):
    plug, _clock, _p = link
    plug._mqtt_connect()
    client = FakeClient.made[-1]
    assert "connect" not in client.names(), "a blocking connect stalls the caller"
    assert ("connect_async", "192.168.1.10", 1883) in client.calls
    assert ("delay", 1, rp.MQTT_RECONNECT_DELAY) in client.calls
    assert client.on_connect_fail is not None


def test_a_disconnected_client_is_left_to_reconnect_by_itself(link, rp, monkeypatch):
    plug, clock, _p = link
    plug.mqtt_client = FakeClient(None)
    plug._last_connect_time = clock[0] - 600        # an old connection that has just dropped
    rebuilt, slept = [], []
    monkeypatch.setattr(plug, "_mqtt_connect", lambda: rebuilt.append(1))
    plug.sleep = slept.append
    for name in ("_watchdog_tick",):
        monkeypatch.setattr(plug, name, lambda *_a: None)
    for name in ("_publish_gateway_status", "_publish_trv_states", "_publish_relay_states"):
        monkeypatch.setattr(plug, name, lambda: None)
    monkeypatch.setattr(plug, "_maybe_start_timetable_read", lambda _n: None)
    plug._zone_names_requested = True
    plug._main_loop_pass()
    assert rebuilt == [], "tore down paho's own reconnect"
    assert slept == [rp.MAIN_LOOP_SLEEP], "the loop paused for the reconnect"


def test_with_no_client_at_all_a_new_one_is_made_once_a_minute(link, rp, monkeypatch):
    plug, clock, _p = link
    made = _stub_connect(plug, clock, monkeypatch)
    plug._last_connect_time = clock[0] - rp.MQTT_RECONNECT_DELAY
    plug._mqtt_watch(clock[0])
    clock[0] += 5
    plug._mqtt_watch(clock[0])
    assert len(made) == 1


def test_a_client_that_never_gets_back_is_replaced_after_a_while(link, rp, monkeypatch):
    plug, clock, _p = link
    plug.mqtt_client = FakeClient(None)
    plug._last_connect_time = clock[0] - 10_000
    made = _stub_connect(plug, clock, monkeypatch)
    start = clock[0]
    while clock[0] < start + rp.MQTT_REBUILD_SECONDS + 30:
        plug._mqtt_watch(clock[0])
        clock[0] += 5
    assert len(made) == 1
    assert made[0] - start >= rp.MQTT_REBUILD_SECONDS


def test_a_broker_that_keeps_refusing_is_said_once_not_every_attempt(link):
    plug, _clock, _p = link
    client = MagicMock()
    for _ in range(3):
        plug._on_connect(client, None, {}, RC_NOT_AUTHORIZED, None)
        plug._on_disconnect(client, None, None, RC_KEEPALIVE, None)
        plug._on_connect_fail(client, None)
    assert len(_logged(plug, "error")) == 1
    assert "Not authorized" in _logged(plug, "error")[0]
    warnings = _logged(plug, "warning")
    assert len(warnings) == 2, warnings          # one for the drop, one for unreachable
    assert not any("in 60s" in w for w in warnings), "promised a reconnect time paho does not keep"
    plug._on_connect(client, None, {}, RC_SUCCESS, None)
    plug._on_disconnect(client, None, None, RC_KEEPALIVE, None)
    assert len(_logged(plug, "warning")) == 3, "a new outage is news again"


# ==========================================================================
# Findings 60 and 87: one alert when the broker stays away, one when it is back
# ==========================================================================

def _watch_for(plug, clock, seconds, step=5):
    end = clock[0] + seconds
    while clock[0] < end:
        plug._mqtt_watch(clock[0])
        clock[0] += step


def test_a_broker_away_for_five_minutes_sends_one_alert(link, rp, monkeypatch):
    plug, clock, pushed = link
    _stub_connect(plug, clock, monkeypatch)
    plug.mqtt_client = FakeClient(None)
    _watch_for(plug, clock, rp.BROKER_ALERT_SECONDS - 10)
    assert pushed == []
    _watch_for(plug, clock, 3600)
    assert len(pushed) == 1
    alert = pushed[0]
    assert alert["title"] == rp.TITLE_BROKER_LOST and alert["priority"] == "1"
    body = alert["body"]
    assert body.isascii() and body.endswith(".")
    assert "5 minutes" in body and "|" not in body and "=" not in body
    assert len(_logged(plug, "warning")) == 1


def test_the_broker_coming_back_says_so_once(link, rp, monkeypatch):
    plug, clock, pushed = link
    _stub_connect(plug, clock, monkeypatch)
    plug.mqtt_client = FakeClient(None)
    _watch_for(plug, clock, 600)
    plug.mqtt_connected = True
    _watch_for(plug, clock, 60)
    assert [p["title"] for p in pushed] == [rp.TITLE_BROKER_LOST, rp.TITLE_BROKER_BACK]
    assert "10 minutes" in pushed[1]["body"] and pushed[1]["body"].endswith(".")


def test_a_short_blip_sends_nothing(link, monkeypatch):
    plug, clock, pushed = link
    _stub_connect(plug, clock, monkeypatch)
    plug.mqtt_client = FakeClient(None)
    _watch_for(plug, clock, 60)
    plug.mqtt_connected = True
    _watch_for(plug, clock, 60)
    assert pushed == []


def test_a_broker_never_reached_since_start_up_is_reported_too(link, rp, monkeypatch):
    plug, clock, pushed = link
    _stub_connect(plug, clock, monkeypatch)
    _watch_for(plug, clock, rp.BROKER_ALERT_SECONDS + 10)
    assert [p["title"] for p in pushed] == [rp.TITLE_BROKER_LOST]


def test_no_broker_set_up_at_all_sends_no_alert(link, rp, monkeypatch):
    # The start-up error already says no broker is set up. A Pushover saying the plugin
    # has "lost" a broker it never had would mislead.
    plug, clock, pushed = link
    _stub_connect(plug, clock, monkeypatch)
    plug.broker_host = ""
    _watch_for(plug, clock, rp.BROKER_ALERT_SECONDS * 3)
    assert pushed == []
    assert _logged(plug, "warning") == []


# ==========================================================================
# Findings 61 and 62: one client at a time, and stray callbacks ignored
# ==========================================================================

def test_the_client_is_in_place_before_paho_can_call_back(link, rp, monkeypatch):
    plug, _clock, _p = link

    class Watching(FakeClient):
        def loop_start(self):
            self.client_seen_at_start = plug.mqtt_client
            super().loop_start()

    monkeypatch.setattr(rp.mqtt, "Client", Watching)
    plug._mqtt_connect()
    client = FakeClient.made[-1]
    assert client.client_seen_at_start is client


def test_two_clients_made_in_the_same_second_have_different_ids(link):
    plug, _clock, _p = link
    plug._mqtt_connect()
    plug._mqtt_connect()
    first, second = FakeClient.made[-2], FakeClient.made[-1]
    assert first.client_id != second.client_id
    assert first.client_id.startswith("indigo-ramses-esp-")


def test_a_late_callback_from_a_replaced_client_changes_nothing(link):
    plug, _clock, _p = link
    old, new = MagicMock(), MagicMock()
    plug.mqtt_client    = new
    plug.mqtt_connected = True
    plug.zone_devices   = {3: 77}
    plug._on_disconnect(old, None, None, RC_KEEPALIVE, None)
    assert plug.mqtt_connected is True
    assert plug.pending_updates == {}
    handled = []
    plug._handle_rx_message = handled.append
    plug.gateway_id = GATEWAY
    msg = types.SimpleNamespace(topic=f"RAMSES/GATEWAY/{GATEWAY}/rx", payload=b'{"msg": "x"}')
    plug._on_message(old, None, msg)
    assert handled == []
    plug._on_message(new, None, msg)
    assert handled == ['{"msg": "x"}']


def test_saving_configure_leaves_the_connecting_to_the_main_loop(link, rp, monkeypatch):
    plug, clock, _p = link
    plug.pluginPrefs = {"mqtt_broker_host": "192.168.1.10", "mqtt_broker_port": "1883"}
    plug._read_prefs()
    plug.mqtt_client = FakeClient(None)
    plug.mqtt_connected = True
    calls = []
    monkeypatch.setattr(plug, "_mqtt_connect", lambda: calls.append("connect"))
    plug.pluginPrefs = {"mqtt_broker_host": "192.168.1.20", "mqtt_broker_port": "1883"}
    plug.closedPrefsConfigUi(plug.pluginPrefs, False)
    assert calls == [], "connected on Indigo's dialog thread"
    plug._mqtt_watch(clock[0])
    assert calls == ["connect"]
    plug._mqtt_watch(clock[0] + 5)
    assert calls == ["connect"], "asked for once, done once"


# ==========================================================================
# Finding 135: new broker credentials take effect
# ==========================================================================

def test_a_new_password_reconnects_with_it(link):
    plug, _clock, _p = link
    plug.pluginPrefs = {"mqtt_broker_host": "192.168.1.10", "mqtt_broker_port": "1883",
                        "mqtt_username": "heating", "mqtt_password": "old-one"}
    plug._read_prefs()
    plug.pluginPrefs = dict(plug.pluginPrefs, mqtt_password="new-one")
    plug.closedPrefsConfigUi(plug.pluginPrefs, False)
    assert plug._reconnect_requested is True
    assert not any("new-one" in line for level in ("info", "warning", "error", "debug")
                   for line in _logged(plug, level)), "a password reached the log"


# ==========================================================================
# Finding 65: paho missing
# ==========================================================================

def test_missing_paho_gives_the_right_advice(plug, rp, monkeypatch):
    monkeypatch.setattr(rp, "PAHO_AVAILABLE", False)
    plug.startup()
    text = plug.logger.error.call_args.args[0]
    assert "paho/ directory" not in text
    assert "requirements.txt" in text and "3.13-pip-install-log-success.txt" in text


def test_missing_paho_waits_quietly_instead_of_warning_every_minute(plug, rp, monkeypatch):
    monkeypatch.setattr(rp, "PAHO_AVAILABLE", False)
    passes, sleeps = [], []

    def _pass():
        # Bounded, so a loop that never sleeps fails here instead of running for ever.
        passes.append(1)
        if len(passes) > 5:
            raise plug.StopThread()
    monkeypatch.setattr(plug, "_main_loop_pass", _pass)

    def _sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 5:
            raise plug.StopThread()
    plug.sleep = _sleep
    plug.runConcurrentThread()
    assert passes == []
    assert not plug.logger.warning.called and not plug.logger.error.called


# ==========================================================================
# Findings 109 and 121: a refusal is said once per spell, as a warning
# ==========================================================================

def _zone(name="Kitchen Radiator", dev_id=101, address="3"):
    return types.SimpleNamespace(id=dev_id, name=name, address=address, enabled=True,
                                 states={})


def test_refusals_while_the_broker_is_down_are_said_once(link):
    plug, _clock, _p = link
    plug._first_connect_started = None
    plug.gateway_online = True
    for dev in (_zone(), _zone("Hall Radiator", 102, "4"), _zone()):
        ok, why = plug._validate_and_publish_setpoint(dev, 20.0, "set")
        assert (ok, why) == (False, "MQTT is not connected")
    assert plug.logger.error.call_count == 0
    assert len(_logged(plug, "warning")) == 1
    plug._on_connect(MagicMock(), None, {}, RC_SUCCESS, None)
    plug._on_disconnect(MagicMock(), None, None, RC_KEEPALIVE, None)
    plug._validate_and_publish_setpoint(_zone(), 20.0, "set")
    refusals = [w for w in _logged(plug, "warning") if "Kitchen Radiator" in w]
    assert len(refusals) == 2, "the next outage's first refusal must be said again"


def test_refusals_before_the_gateway_is_found_are_said_once(link):
    plug, _clock, _p = link
    plug.mqtt_connected = True
    plug.gateway_id = ""
    for _ in range(3):
        ok, why = plug._validate_and_publish_setpoint(_zone(), 20.0, "set")
        assert (ok, why) == (False, "the gateway has not been found yet")
    assert plug.logger.error.call_count == 0
    assert len(_logged(plug, "warning")) == 1


# ==========================================================================
# Finding 64: a command dropped while the broker was away says so
# ==========================================================================

def test_a_command_never_sent_during_an_outage_blames_the_broker(link, rp, monkeypatch):
    plug, clock, _p = link
    dev = _zone()
    monkeypatch.setattr(plug, "_find_zone_device", lambda _z: dev)
    plug.pending_setpoints[3] = {"sp": 21.0, "until": None, "first": None, "last": None,
                                 "sends": 0, "sp_ok": False, "queued": clock[0],
                                 "budget_first": None}
    plug._send_next_setpoint(clock[0] + rp.SETPOINT_QUEUE_MAX_SECONDS + 1)
    text = _logged(plug, "warning")[-1]
    assert "Kitchen Radiator" in text and "never sent" in text
    assert "MQTT broker" in text
    assert plug.pending_setpoints == {}


def test_a_command_given_up_during_an_outage_does_not_blame_evohome(link, rp, monkeypatch):
    plug, clock, _p = link
    dev = _zone()
    monkeypatch.setattr(plug, "_find_zone_device", lambda _z: dev)
    first = clock[0]
    plug.pending_setpoints[3] = {"sp": 21.0, "until": None, "first": first, "last": first,
                                 "sends": 2, "sp_ok": False, "queued": first,
                                 "budget_first": first}
    plug._send_next_setpoint(first + rp.SETPOINT_GIVE_UP_SECONDS + 1)
    text = _logged(plug, "warning")[-1]
    assert "MQTT broker" in text and "Kitchen Radiator" in text
    assert "has not confirmed" not in text


def test_with_the_broker_up_the_old_give_up_wording_stays(link, rp, monkeypatch):
    plug, clock, _p = link
    plug.mqtt_connected = True
    plug.gateway_online = True
    dev = _zone()
    monkeypatch.setattr(plug, "_find_zone_device", lambda _z: dev)
    first = clock[0]
    plug.pending_setpoints[3] = {"sp": 21.0, "until": None, "first": first, "last": first,
                                 "sends": 5, "sp_ok": False, "queued": first,
                                 "budget_first": first}
    plug._send_next_setpoint(first + rp.SETPOINT_GIVE_UP_SECONDS + 1)
    assert "Evohome has not confirmed" in _logged(plug, "warning")[-1]

