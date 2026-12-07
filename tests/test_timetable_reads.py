#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_timetable_reads.py
# Description: When the daily read of the Evohome timetables is tried again, and what a
#              request for one says. An unexpected error counts as a failed read and backs
#              off like one; a zone not read today is read again after a restart the same
#              day; Read Evohome Timetables Now says when it cannot read yet, reads once the
#              gateway is back, and a request made while a read runs starts no second one.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import sys
import threading
from datetime import datetime

import pytest

from test_1_13_timetables import SAMPLE


class FakeZone:
    def __init__(self, dev_id, name, stamp=None):
        self.id, self.name, self.address = dev_id, name, "1"
        self.states = {} if stamp is None else {"timetableRead": stamp}

    def updateStatesOnServer(self, states, clearErrorState=True):
        for s in states:
            self.states[s["key"]] = s["value"]


@pytest.fixture
def reading(plug, monkeypatch):
    """A plug whose 'radio' answers zone 1 from the published sample; other zones are
    silent unless a test says otherwise."""
    plug.gateway_id = "18:000001"
    plug.controller_id = "01:145038"
    plug.mqtt_connected = True
    trouble = {}

    def publish(msg):
        payload = msg.split()[-1]
        zone, frag = int(payload[0:2], 16), int(payload[10:12], 16)
        if zone in trouble:
            raise trouble[zone]
        if zone == 1:
            fields = ["042", "RP", "---", "01:145038", "18:000001", "--:------", "0404", "048",
                      SAMPLE[frag - 1]]
            plug._note_timetable_reply(fields, SAMPLE[frag - 1])
        return True

    monkeypatch.setattr(plug, "_publish_raw", publish)
    monkeypatch.setattr(sys.modules["plugin"], "TIMETABLE_ASK_TIMEOUT", 0.05, raising=False)
    monkeypatch.setattr(sys.modules["plugin"], "TIMETABLE_ASK_GAP", 0.0, raising=False)
    return plug, trouble


def _texts(mock):
    return [c.args[0] for c in mock.call_args_list]


# ==========================================================================
# Finding 95: an unexpected error is a failed read, and backs off like one
# ==========================================================================

def test_an_unexpected_error_in_one_zone_counts_as_that_zone_failing(reading):
    plug, trouble = reading
    trouble[5] = RuntimeError("the broker went away")
    assert plug._timetable_lock.acquire(blocking=False)
    plug._read_timetables_worker([1, 5])
    results, failed = plug._timetable_results
    assert list(results) == [1] and failed == [5]
    said = [s for s in _texts(plug.logger.warning) if "the broker went away" in s]
    assert len(said) == 1, _texts(plug.logger.warning)
    assert not plug._timetable_lock.locked()


def test_a_publish_error_is_not_called_a_decode_error(reading):
    plug, trouble = reading
    trouble[5] = ValueError("Invalid topic")
    plug._timetable_lock.acquire()
    plug._read_timetables_worker([5])
    assert not [s for s in _texts(plug.logger.debug) if "could not be decoded" in s]
    assert any("Invalid topic" in s for s in _texts(plug.logger.warning))


def test_an_error_outside_the_zones_still_backs_off(reading, monkeypatch):
    plug, _trouble = reading

    class Broken:
        def empty(self):
            raise RuntimeError("the reply queue broke")

    monkeypatch.setattr(plug, "_timetable_replies", Broken())
    plug._timetable_lock.acquire()
    plug._read_timetables_worker([1, 5])
    assert plug._timetable_results == ({}, [1, 5]), "nothing posted, so it read again every pass"
    monkeypatch.setattr(plug, "_find_zone_device", lambda _z: None)
    plug._apply_timetable_results(datetime(2026, 10, 5, 3, 16))
    assert plug._timetable_retry_at > 0, "the failure did not back off"


# ==========================================================================
# Finding 96: after a restart, a zone not read today is read again the same day
# ==========================================================================

def _zones(plug, rp, monkeypatch, stamps):
    devs = {100 + i: FakeZone(100 + i, f"Room {i}", stamp) for i, stamp in enumerate(stamps)}
    monkeypatch.setattr(rp.indigo, "devices", devs, raising=False)
    plug.zone_devices = {i: 100 + i for i in range(len(stamps))}


def test_the_oldest_read_decides_after_a_restart(plug, rp, monkeypatch):
    _zones(plug, rp, monkeypatch, ["2026-10-05 03:16"] * 11 + ["2026-10-04 03:16"])
    last = plug._timetable_last_read_date()
    assert last == "2026-10-04"
    assert plug._timetable_due(datetime(2026, 10, 5, 10, 0), last, False, 999) is True


def test_a_zone_never_read_counts_as_not_read(plug, rp, monkeypatch):
    _zones(plug, rp, monkeypatch, ["2026-10-05 03:16"] * 11 + [None])
    assert plug._timetable_last_read_date() == ""


def test_every_zone_read_today_is_not_read_again(plug, rp, monkeypatch):
    _zones(plug, rp, monkeypatch, ["2026-10-05 03:16"] * 12)
    last = plug._timetable_last_read_date()
    assert plug._timetable_due(datetime(2026, 10, 5, 10, 0), last, False, 999) is False


# ==========================================================================
# Finding 139: what Read Evohome Timetables Now says, and does
# ==========================================================================

@pytest.fixture
def ready(plug, monkeypatch):
    plug.gateway_id = "18:000001"
    plug.controller_id = "01:145038"
    plug.mqtt_connected = True
    plug.gateway_subscribed = True
    plug.gateway_online = True
    plug._timetable_last_date = "2026-10-05"
    started = []
    done = threading.Event()

    def worker(zones):
        started.append(list(zones))
        plug._timetable_lock.release()
        done.set()

    monkeypatch.setattr(plug, "_read_timetables_worker", worker)
    return plug, started, done


def test_a_request_while_the_gateway_is_away_says_so_and_reads_when_it_is_back(ready):
    plug, started, done = ready
    plug.gateway_online = False
    plug.action_read_timetables()
    said = _texts(plug.logger.info)[-1]
    assert "the gateway is offline" in said and "within about a minute" not in said, said
    plug._maybe_start_timetable_read(datetime(2026, 10, 5, 10, 0))
    assert started == []
    plug.gateway_online = True
    plug._maybe_start_timetable_read(datetime(2026, 10, 5, 10, 5))
    assert done.wait(2)
    assert len(started) == 1
    assert "being read now" in _texts(plug.logger.info)[-1]


def test_a_request_when_ready_promises_about_a_minute(ready):
    plug, _started, _done = ready
    plug.action_read_timetables()
    assert "within about a minute" in _texts(plug.logger.info)[-1]
    assert plug._timetable_requested is True


def test_a_request_during_a_read_starts_no_second_one(ready):
    plug, started, _done = ready
    assert plug._timetable_lock.acquire(blocking=False)       # a read is running
    try:
        plug.action_read_timetables()
        assert "already" in _texts(plug.logger.info)[-1]
        assert plug._timetable_requested is False
    finally:
        plug._timetable_lock.release()
    plug._maybe_start_timetable_read(datetime(2026, 10, 5, 10, 0))
    assert started == [], "a second full read went out"


def test_a_request_that_finds_the_gateway_gone_before_it_starts_says_so_once(ready):
    plug, started, done = ready
    plug.action_read_timetables()                              # ready: "within about a minute"
    plug.gateway_online = False
    plug._maybe_start_timetable_read(datetime(2026, 10, 5, 10, 0))
    plug._maybe_start_timetable_read(datetime(2026, 10, 5, 10, 1))
    waits = [s for s in _texts(plug.logger.info) if "cannot be read yet" in s]
    assert len(waits) == 1 and "the gateway is offline" in waits[0], _texts(plug.logger.info)
    plug.gateway_online = True
    plug._maybe_start_timetable_read(datetime(2026, 10, 5, 10, 5))
    assert done.wait(2) and len(started) == 1
    assert "being read now" in _texts(plug.logger.info)[-1]


def test_a_blank_oldest_date_is_looked_up_once_not_every_pass(plug, rp, monkeypatch):
    _zones(plug, rp, monkeypatch, ["2026-10-05 03:16"] * 11 + [None])
    reads = []

    class Counting(dict):
        def __getitem__(self, key):
            reads.append(key)
            return dict.__getitem__(self, key)

    monkeypatch.setattr(rp.indigo, "devices", Counting(rp.indigo.devices), raising=False)
    plug.gateway_id, plug.controller_id = "18:000001", "01:145038"
    plug.mqtt_connected, plug.gateway_subscribed, plug.gateway_online = True, True, True
    monkeypatch.setattr(plug, "_read_timetables_worker", lambda zones: None)
    now = datetime(2026, 10, 5, 10, 0)
    for _ in range(5):
        plug._maybe_start_timetable_read(now)
    assert len(reads) == 12, f"the devices were read {len(reads)} times over five passes"
    # A read result changes what is known, so the next pass looks again.
    plug._timetable_results = ({}, [11])
    plug._apply_timetable_results(now)
    before = len(reads)
    plug._maybe_start_timetable_read(now)
    assert len(reads) == before + 12
