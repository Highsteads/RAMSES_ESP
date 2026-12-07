#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_zone_heat.py
# Description: A zone's window state (12B0) and heat demand (3150, 0008 fallback): the
#              decode, which senders count, the zone answer, the restart file, and the
#              plugin wiring that must never let a bad payload stop packet handling.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0
#
# Where the fixtures come from:
#  - "RECORDED HERE": lines heard on this house's gateway on 07-12-2026 by a passive listen
#    of the rx topic. Payloads exactly as heard; radio addresses replaced with examples.
#  - "RAMSES_RF": ramses_rf (MIT), commit dcb0a0b, tests/tests_rf/data_driven/parsers/
#    code_3150.log and code_0008.log, systems/_issue_1395_zone_0008/packet.log, and the
#    payload notes in src/ramses_rf/payloads/hvac.py (12B0) and heating.py (3150, 0008).
#    These cover senders this house does not have (an underfloor controller, a controller
#    sending 0008 to a zone relay), so they are built from the documents, not proven here.

import json
import os
import sys
import time

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SP = os.path.abspath(os.path.join(_HERE, "..", "RAMSES_ESP.indigoPlugin",
                                   "Contents", "Server Plugin"))
if _SP not in sys.path:
    sys.path.insert(0, _SP)

import ramses_zone_heat as Z   # noqa: E402

CTL = "01:123456"              # stands in for this house's controller
NEIGHBOUR = "01:654321"
VALVE_A = "04:111111"
VALVE_B = "04:222222"
NOW = 1_000_000.0
MAX = 12


def split(line):
    """A RAMSES line split the way the plugin splits it (9 fields from the RSSI on)."""
    return line.split()


def payload(line):
    return split(line)[8]


def opcode(line):
    return split(line)[6]


def report(line, ctl=CTL):
    return Z.zone_report(split(line), payload(line), opcode(line), ctl, MAX)


# RECORDED HERE, 07-12-2026 (addresses replaced)
REC_3150_ZONE3 = f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0300"
REC_3150_ZONE10 = f"071  I --- {VALVE_B} --:------ {CTL} 3150 002 0A00"
REC_12B0_ZONE4 = f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 040000"
REC_3150_SYSTEM = f"061  I --- {CTL} --:------ {CTL} 3150 002 FC00"
REC_0008_SYSTEM = f"061  I --- {CTL} --:------ {CTL} 0008 002 FC00"
REC_30C9_SELF = f"060  I --- {VALVE_A} --:------ {VALVE_A} 30C9 003 0007A5"


# ---------------------------------------------------------------------------
class TestParseWindow:
    def test_recorded_closed(self):
        assert Z.parse_window("040000") == (4, Z.WINDOW_CLOSED)

    def test_open_is_c8(self):
        # RAMSES_RF: hex_to_bool maps C8 to True; WindowState3BPayload "00 C8 00"
        assert Z.parse_window("04C800") == (4, Z.WINDOW_OPEN)

    def test_ffff_is_not_known(self):
        assert Z.parse_window("04FFFF") == (4, Z.WINDOW_UNKNOWN)

    def test_two_byte_form(self):
        # RAMSES_RF: WindowState2BPayload
        assert Z.parse_window("0000") == (0, Z.WINDOW_CLOSED)
        assert Z.parse_window("00C8") == (0, Z.WINDOW_OPEN)

    def test_unknown_flags_are_refused_not_guessed(self):
        # The 0.50.0 parser accepted only 0000, C800 and FFFF after the zone byte.
        for bad in ("040500", "04FF00", "0401", "04AA"):
            assert Z.parse_window(bad) is None, bad

    def test_short_long_and_junk_are_refused(self):
        for bad in ("", "04", "04000", "04000000", "ZZ0000", "04ZZ00", None, 12):
            assert Z.parse_window(bad) is None, bad

    def test_case_and_spaces(self):
        assert Z.parse_window(" 04c800 ") == (4, Z.WINDOW_OPEN)


class TestParseDemand:
    def test_recorded_zero(self):
        assert Z.parse_demand("0300") == (3, 0)
        assert Z.parse_demand("0A00") == (10, 0)

    def test_halves_to_percent(self):
        # RAMSES_RF code_3150.log: 06C4 -> 0.98, 002C -> 0.22, 00AC -> 0.86
        assert Z.parse_demand("06C4") == (6, 98)
        assert Z.parse_demand("002C") == (0, 22)
        assert Z.parse_demand("00AC") == (0, 86)
        assert Z.parse_demand("00C8") == (0, 100)

    def test_a_little_over_200_is_full(self):
        # RAMSES_RF code_3150.log, issue #71: 00CA at full demand
        assert Z.parse_demand("00CA") == (0, 100)

    def test_faults_and_not_known_are_none(self):
        # RAMSES_RF: F2 = 'unavailable'; F0-FF is a fault; EF not implemented
        for raw in ("00F2", "00FF", "00F0", "00EF"):
            assert Z.parse_demand(raw) == (0, None), raw

    def test_only_two_bytes(self):
        # RAMSES_RF code_3150.log: underfloor arrays such as 000001AE02000300040A
        for bad in ("", "03", "030", "000001AE", "000001AE02000300040A", "ZZ00", None):
            assert Z.parse_demand(bad) is None, bad


# ---------------------------------------------------------------------------
class TestZoneReport:
    def test_recorded_valve_demand(self):
        assert report(REC_3150_ZONE3) == {"kind": "demand", "src": VALVE_A, "zone": 3,
                                          "value": 0, "source": Z.SOURCE_VALVE}
        assert report(REC_3150_ZONE10)["zone"] == 10

    def test_recorded_valve_window(self):
        assert report(REC_12B0_ZONE4) == {"kind": "window", "src": VALVE_A, "zone": 4,
                                          "value": Z.WINDOW_CLOSED, "source": Z.SOURCE_VALVE}

    def test_system_demand_is_left_to_the_relay_device(self):
        assert report(REC_3150_SYSTEM) is None
        assert report(REC_0008_SYSTEM) is None

    def test_other_codes_and_self_addressed_packets_are_not_read(self):
        assert report(REC_30C9_SELF) is None
        self_3150 = f"061  I --- {VALVE_A} --:------ {VALVE_A} 3150 002 0300"
        assert report(self_3150) is None, "a valve's own packet carries 00, not its zone"

    def test_a_neighbours_valve_is_never_read(self):
        assert report(REC_12B0_ZONE4.replace(CTL, NEIGHBOUR)) is None
        assert report(REC_3150_ZONE3.replace(CTL, NEIGHBOUR)) is None

    def test_nothing_is_read_before_our_controller_is_known(self):
        assert report(REC_12B0_ZONE4, ctl="") is None
        assert report(REC_3150_ZONE3, ctl=None) is None

    def test_a_zone_beyond_twelve_is_not_read(self):
        assert report(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0C10") is None
        assert report(f"061  I --- {VALVE_A} --:------ {CTL} 12B0 003 0CC800") is None

    def test_underfloor_controller_to_ours(self):
        # RAMSES_RF code_3150.log: "I --- 02:000921 --:------ 01:191718 3150 002 06C4"
        got = report(f"075  I --- 02:000921 --:------ {CTL} 3150 002 06C4")
        assert got["zone"] == 6 and got["value"] == 98 and got["source"] == Z.SOURCE_VALVE

    def test_controller_zone_relay_demand(self):
        # RAMSES_RF systems/_issue_1395_zone_0008: "I --- 01:115583 ... 0008 002 003E"
        got = report(f"-54  I --- {CTL} --:------ {CTL} 0008 002 003E")
        assert got == {"kind": "demand", "src": CTL, "zone": 0, "value": 31,
                       "source": Z.SOURCE_ZONE_RELAY}

    def test_a_relay_answering_0008_is_not_a_zone(self):
        # RAMSES_RF heating.py notes: "RP --- 13:109598 18:199952 --:------ 0008 002 00C8"
        assert report("045 RP --- 13:109598 18:199952 --:------ 0008 002 00C8") is None

    def test_controller_window_report(self):
        # RAMSES_RF protocol schema: the controller sends 12B0 as I and RP
        got = report(f"045  I --- {CTL} --:------ {CTL} 12B0 003 02C800")
        assert got["zone"] == 2 and got["value"] == Z.WINDOW_OPEN
        assert got["source"] == Z.SOURCE_CONTROLLER

    def test_never_raises(self):
        for fields in ([], [None] * 9, ["x"] * 3, [1, 2, 3, 4, 5, 6, 7, 8, 9]):
            assert Z.zone_report(fields, "0300", "3150", CTL, MAX) is None
        assert Z.zone_report(split(REC_3150_ZONE3), None, "3150", CTL, MAX) is None
        assert Z.zone_report(split(REC_3150_ZONE3), 3150, "3150", CTL, MAX) is None


class TestZoneReportProblem:
    """What gets said when one of OUR senders sends a layout this module cannot read."""

    def test_an_unknown_window_flag_from_our_valve_is_a_problem(self):
        line = f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 04AA00"
        assert Z.zone_report_problem(split(line), payload(line), "12B0", CTL)

    def test_a_short_payload_is_a_problem(self):
        line = f"076  I --- {VALVE_A} --:------ {CTL} 3150 001 03"
        assert "1-byte" in Z.zone_report_problem(split(line), payload(line), "3150", CTL)

    def test_a_readable_packet_is_no_problem(self):
        for line in (REC_3150_ZONE3, REC_12B0_ZONE4, REC_3150_SYSTEM, REC_0008_SYSTEM):
            assert Z.zone_report_problem(split(line), payload(line), opcode(line), CTL) is None

    def test_a_neighbour_or_another_code_is_not_ours_to_report(self):
        line = f"076  I --- {VALVE_A} --:------ {NEIGHBOUR} 12B0 003 04AA00"
        assert Z.zone_report_problem(split(line), payload(line), "12B0", CTL) is None
        assert Z.zone_report_problem(split(REC_30C9_SELF), "0007A5", "30C9", CTL) is None

    def test_an_underfloor_array_is_known_and_not_a_problem(self):
        line = f"059  I --- 02:044446 --:------ {CTL} 3150 010 000001AE02000300040A"
        assert Z.zone_report_problem(split(line), payload(line), "3150", CTL) is None

    def test_never_raises(self):
        for fields in ([], [None] * 9, [1] * 9):
            Z.zone_report_problem(fields, None, "3150", CTL)
            Z.zone_report_problem(fields, 3150, "12B0", CTL)


# ---------------------------------------------------------------------------
def rec(reg, line, ts):
    got = report(line)
    assert got is not None, line
    reg.record(got, ts)


class TestRegistry:
    def test_nothing_heard_is_none(self):
        assert Z.ZoneHeatRegistry().zone_view(3, NOW) is None

    def test_one_valve(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, REC_3150_ZONE3, NOW)
        assert reg.zone_view(3, NOW) == {"window": Z.WINDOW_UNKNOWN, "demand": 0}

    def test_the_hungriest_valve_sets_the_zone(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0332", NOW)   # 25%
        rec(reg, f"061  I --- {VALVE_B} --:------ {CTL} 3150 002 0390", NOW)   # 72%
        assert reg.zone_view(3, NOW)["demand"] == 72

    def test_any_valve_seeing_an_open_window_opens_the_zone(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 040000", NOW)
        rec(reg, f"076  I --- {VALVE_B} --:------ {CTL} 12B0 003 04C800", NOW)
        assert reg.zone_view(4, NOW)["window"] == Z.WINDOW_OPEN
        rec(reg, f"076  I --- {VALVE_B} --:------ {CTL} 12B0 003 040000", NOW + 60)
        assert reg.zone_view(4, NOW + 60)["window"] == Z.WINDOW_CLOSED

    def test_an_open_reading_first_and_a_closed_one_later_still_reads_open(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, f"076  I --- {VALVE_B} --:------ {CTL} 12B0 003 04C800", NOW)
        rec(reg, f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 040000", NOW + 60)
        assert reg.zone_view(4, NOW + 60)["window"] == Z.WINDOW_OPEN

    def test_only_a_valve_can_set_a_window_for_the_controller(self):
        # ramses_rf has the controller itself and the valves speaking 12B0; an underfloor
        # controller (02:) or any other device (34: a room thermostat) is not read.
        for other in ("02:000921", "34:111222", "13:109598", "18:199952"):
            line = f"076  I --- {other} --:------ {CTL} 12B0 003 04C800"
            assert report(line) is None, other
            reg = Z.ZoneHeatRegistry()
            reg.record(report(line), NOW)
            assert reg.zone_view(4, NOW) is None, other

    def test_an_old_window_reading_turns_to_not_known(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 04C800", NOW)
        assert reg.zone_view(4, NOW + Z.WINDOW_FRESH_SECONDS)["window"] == Z.WINDOW_OPEN
        assert reg.zone_view(4, NOW + Z.WINDOW_FRESH_SECONDS + 1)["window"] == Z.WINDOW_UNKNOWN

    def test_an_old_demand_figure_turns_to_not_known(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, REC_3150_ZONE3, NOW)
        assert reg.zone_view(3, NOW + Z.DEMAND_FRESH_SECONDS)["demand"] == 0
        assert reg.zone_view(3, NOW + Z.DEMAND_FRESH_SECONDS + 1)["demand"] == Z.DEMAND_UNKNOWN

    def test_a_not_known_reading_replaces_the_figure(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0364", NOW)
        rec(reg, f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 03F2", NOW + 1)
        assert reg.zone_view(3, NOW + 1)["demand"] == Z.DEMAND_UNKNOWN

    def test_zone_relay_demand_is_only_a_fallback(self):
        # RAMSES_RF issue 1395: 0008|zz stands in when no 3150|zz has come
        reg = Z.ZoneHeatRegistry()
        rec(reg, f"-55  I --- {CTL} --:------ {CTL} 0008 002 0052", NOW)        # 41%
        assert reg.zone_view(0, NOW)["demand"] == 41
        rec(reg, f"-55  I --- {VALVE_A} --:------ {CTL} 3150 002 0096", NOW)    # 75%
        assert reg.zone_view(0, NOW)["demand"] == 75
        rec(reg, f"-55  I --- {VALVE_A} --:------ {CTL} 3150 002 0000", NOW + 1)
        assert reg.zone_view(0, NOW + 1)["demand"] == 0, "a valve's 0 is not overruled"
        later = NOW + Z.DEMAND_FRESH_SECONDS + 2
        rec(reg, f"-55  I --- {CTL} --:------ {CTL} 0008 002 0064", later)      # 50%
        assert reg.zone_view(0, later)["demand"] == 50, "the valve figure has aged out"

    def test_controller_window_and_relay_demand_do_not_overwrite_each_other(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, f"-55  I --- {CTL} --:------ {CTL} 0008 002 0252", NOW)
        rec(reg, f"045  I --- {CTL} --:------ {CTL} 12B0 003 02C800", NOW)
        assert reg.zone_view(2, NOW) == {"window": Z.WINDOW_OPEN, "demand": 41}

    def test_zones_are_kept_apart(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, REC_3150_ZONE3, NOW)
        rec(reg, REC_12B0_ZONE4, NOW)
        assert reg.zones() == [3, 4]
        assert reg.zone_view(3, NOW)["window"] == Z.WINDOW_UNKNOWN
        assert reg.zone_view(4, NOW)["demand"] == Z.DEMAND_UNKNOWN

    def test_round_trip(self):
        reg = Z.ZoneHeatRegistry()
        rec(reg, REC_3150_ZONE3, NOW)
        rec(reg, f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 03C800", NOW)
        rec(reg, f"-55  I --- {CTL} --:------ {CTL} 0008 002 0352", NOW)
        back = Z.ZoneHeatRegistry()
        assert back.load_dict(json.loads(json.dumps(reg.to_dict()))) == 2
        assert back.zone_view(3, NOW + 10) == reg.zone_view(3, NOW + 10)

    def test_a_damaged_file_loses_only_the_bad_entries(self):
        good = {"src": VALVE_A, "zone": 3, "window": "open", "window_ts": NOW,
                "demand": 40, "demand_ts": NOW}
        data = {"zones": [good, {"src": VALVE_B}, {"src": VALVE_B, "zone": 40},
                          {"src": VALVE_B, "zone": 2, "demand": 400},
                          {"src": VALVE_B, "zone": 2, "window": "ajar"}, "junk"]}
        reg = Z.ZoneHeatRegistry()
        assert reg.load_dict(data) == 1
        assert reg.zone_view(3, NOW) == {"window": "open", "demand": 40}
        assert Z.ZoneHeatRegistry().load_dict("junk") == 0
        assert Z.ZoneHeatRegistry().load_dict(None) == 0


class TestSavedTimes:
    """A saved time that is not believable would keep a reading fresh for ever."""

    @staticmethod
    def entry(**times):
        item = {"src": VALVE_A, "zone": 3, "window": "open", "demand": 40}
        item.update(times)
        return {"zones": [item]}

    def test_a_sane_time_loads(self):
        assert Z.ZoneHeatRegistry().load_dict(
            self.entry(window_ts=NOW, demand_ts=NOW - 5), now=NOW) == 1

    def test_a_little_clock_skew_is_allowed(self):
        assert Z.ZoneHeatRegistry().load_dict(
            self.entry(window_ts=NOW + Z.CLOCK_SKEW_SECONDS), now=NOW) == 1

    def test_a_time_in_the_future_is_refused(self):
        for key in ("window_ts", "demand_ts", "relay_demand_ts"):
            reg = Z.ZoneHeatRegistry()
            assert reg.load_dict(self.entry(**{key: NOW + Z.CLOCK_SKEW_SECONDS + 1}),
                                 now=NOW) == 0, key
            assert reg.zones() == []

    def test_a_time_that_is_not_finite_is_refused(self):
        for bad in (float("inf"), float("-inf"), float("nan"), "nan", "inf"):
            reg = Z.ZoneHeatRegistry()
            assert reg.load_dict(self.entry(window_ts=bad), now=NOW) == 0, bad
            assert reg.zones() == []

    def test_a_far_future_reading_cannot_stay_fresh(self):
        reg = Z.ZoneHeatRegistry()
        reg.load_dict(self.entry(window_ts=NOW * 1000), now=NOW)
        assert reg.zone_view(3, NOW + 10 * 3600) is None

    def test_a_time_in_json_round_trips(self):
        data = json.loads(json.dumps(self.entry(window_ts=NOW)))
        assert Z.ZoneHeatRegistry().load_dict(data, now=NOW) == 1


def test_demand_words():
    assert Z.demand_words(-1) == "unknown"
    assert Z.demand_words(None) == "unknown"
    assert Z.demand_words(45) == "45%"


def test_nothing_is_called_proven_here_yet():
    # The valves' demand reports were heard in a listen, but no open window has been heard
    # and the states have not been seen in a running plugin: everything is "built from the
    # documents, not yet proven" until that changes.
    assert not Z.proven_here("3150", VALVE_A)
    assert not Z.proven_here("12B0", VALVE_A)
    assert not Z.proven_here("3150", "02:000921")
    assert not Z.proven_here("0008", CTL)
    assert not Z.proven_here("12B0", CTL)


# ---------------------------------------------------------------------------
# The plugin wiring
# ---------------------------------------------------------------------------
class FakeZone:
    def __init__(self, dev_id, address, name, states=None):
        self.id = dev_id
        self.address = str(address)
        self.name = name
        self.deviceTypeId = "ramsesZoneThermostat"
        self.states = dict(states or {})
        self.written = []

    def updateStatesOnServer(self, states, clearErrorState=True):
        self.written.append({s["key"]: s["value"] for s in states})
        for s in states:
            self.states[s["key"]] = s["value"]


@pytest.fixture
def wired(rp, plug, monkeypatch):
    devs = {101: FakeZone(101, 3, "Kitchen Radiator"), 102: FakeZone(102, 4, "Hall Radiator")}
    monkeypatch.setattr(rp.indigo, "devices", devs, raising=False)
    plug.zone_devices = {3: 101, 4: 102}
    plug.controller_id = CTL
    return plug, devs


def infos(plug):
    return [c.args[0] for c in plug.logger.info.call_args_list]


class TestPluginWiring:
    def test_recorded_lines_reach_the_registry(self, wired):
        plug, _ = wired
        for line in (REC_3150_ZONE3, REC_12B0_ZONE4, REC_3150_SYSTEM, REC_30C9_SELF):
            plug._parse_ramses_message(line, "2026-12-07 23:04:37")
        assert plug.zone_heat.zone_view(3, time.time())["demand"] == 0
        assert plug.zone_heat.zone_view(4, time.time())["window"] == Z.WINDOW_CLOSED
        assert plug._zone_heat_dirty is True
        plug.logger.error.assert_not_called()
        plug.logger.warning.assert_not_called()

    def test_a_short_or_odd_payload_is_said_once_and_skipped(self, wired):
        plug, _ = wired
        bad = f"076  I --- {VALVE_A} --:------ {CTL} 12B0 001 04"
        for _ in range(3):
            plug._parse_ramses_message(bad, "ts")
        said = [m for m in infos(plug) if "cannot read" in m]
        assert len(said) == 1 and "12B0" in said[0] and "skipped" in said[0]
        assert plug.zone_heat.zones() == []
        plug.logger.error.assert_not_called()
        plug.logger.warning.assert_not_called()

    def test_a_bad_zone_heat_packet_cannot_stop_the_rest(self, rp, wired, monkeypatch):
        plug, _ = wired

        def boom(*_a, **_k):
            raise RuntimeError("decoder fault")
        monkeypatch.setattr(rp, "zone_report", boom)
        seen = []
        monkeypatch.setattr(plug, "_parse_opcode_30c9", lambda *a: seen.append(a))
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")
        plug._parse_ramses_message(f"061  I --- {CTL} --:------ {CTL} 30C9 003 0007A5", "ts")
        assert seen, "the 30C9 decode still ran"
        plug.logger.error.assert_not_called()

    def test_a_record_that_raises_is_swallowed(self, wired, monkeypatch):
        plug, _ = wired

        def boom(*_a, **_k):
            raise ValueError("bad record")
        monkeypatch.setattr(plug.zone_heat, "record", boom)
        plug._parse_ramses_message(REC_12B0_ZONE4, "ts")
        plug.logger.error.assert_not_called()

    def test_an_unproven_sender_is_said_once(self, wired):
        plug, _ = wired
        line = f"075  I --- 02:000921 --:------ {CTL} 3150 002 03C4"
        plug._parse_ramses_message(line, "ts")
        plug._parse_ramses_message(line, "ts")
        said = [m for m in infos(plug) if "not yet been proven" in m]
        assert len(said) == 1
        # A valve's report is no longer called proven, so it is said too, once for its kind.
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")
        plug._parse_ramses_message(REC_3150_ZONE10, "ts")
        assert len([m for m in infos(plug) if "not yet been proven" in m]) == 2
        assert len([m for m in infos(plug) if "reading 3150 reports from 04:" in m]) == 1

    def test_first_pass_writes_both_states_then_only_changes(self, wired):
        plug, devs = wired
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")
        plug._publish_zone_heat_states()
        kitchen, hall = devs[101], devs[102]
        assert kitchen.written[-1] == {"windowState": "unknown", "heatDemand": 0}
        assert hall.written[-1] == {"windowState": "unknown", "heatDemand": -1}
        n = len(kitchen.written)
        plug._publish_zone_heat_states()
        assert len(kitchen.written) == n, "nothing moved, nothing written"
        plug._parse_ramses_message(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0364", "ts")
        plug._publish_zone_heat_states()
        assert kitchen.written[-1] == {"heatDemand": 50}

    def test_a_window_opening_and_closing_is_written_and_said(self, wired):
        plug, devs = wired
        plug._publish_zone_heat_states()
        plug._parse_ramses_message(f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 04C800", "ts")
        plug._publish_zone_heat_states()
        assert devs[102].states["windowState"] == "open"
        assert any("Hall Radiator: the radiator valve senses an open window" == m
                   for m in infos(plug))
        plug._parse_ramses_message(f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 040000", "ts")
        plug._publish_zone_heat_states()
        assert devs[102].states["windowState"] == "closed"
        assert any("no longer senses an open window" in m for m in infos(plug))

    def test_a_restart_puts_back_the_same_values(self, rp, wired):
        plug, devs = wired
        plug._parse_ramses_message(f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 04C800", "ts")
        plug._parse_ramses_message(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0464", "ts")
        plug._publish_zone_heat_states()
        plug._save_zone_heat_state()
        assert os.path.exists(plug._zone_heat_state_path())

        again = rp.Plugin("uk.co.clives.ramses.esp", "RAMSES ESP", "1.20.0", {})
        again.zone_devices = {3: 101, 4: 102}
        again.controller_id = CTL
        again._load_zone_heat_state()
        before = list(devs[102].written)
        again._publish_zone_heat_states()
        after = devs[102].written[len(before):]
        assert after == [{"windowState": "open", "heatDemand": 50}], \
            "the same values, rewritten once so the states show; no flip to not known"
        assert devs[102].states["windowState"] == "open"

    def test_shutdown_saves_the_readings(self, wired):
        plug, _ = wired
        plug._parse_ramses_message(f"076  I --- {VALVE_A} --:------ {CTL} 12B0 003 04C800", "ts")
        plug.shutdown()
        with open(plug._zone_heat_state_path(), encoding="utf-8") as fh:
            saved = json.load(fh)
        assert [z["window"] for z in saved["zones"]] == ["open"]

    def test_a_damaged_file_is_ignored(self, wired):
        plug, _ = wired
        path = plug._zone_heat_state_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        plug._load_zone_heat_state()
        assert plug.zone_heat.zones() == []
        plug.logger.warning.assert_not_called()

    def test_a_write_fault_warns_once(self, wired):
        plug, devs = wired

        def refuse(states, clearErrorState=True):
            raise RuntimeError("state key windowState not defined")
        devs[101].updateStatesOnServer = refuse
        devs[101].updateStateOnServer = lambda *a, **k: refuse(None)
        plug._batch_keeps_error = True
        plug._publish_zone_heat_states()
        plug._publish_zone_heat_states()
        warned = [c.args[0] for c in plug.logger.warning.call_args_list]
        assert len([w for w in warned if "Zone 3" in w]) == 1

    def test_a_failing_publish_does_not_stop_the_rest_of_the_pass(self, wired, monkeypatch):
        """The publish has its own try in the main pass: a fault there is warned, and the
        later stages (zone names, the sleep) still run."""
        plug, _ = wired

        def boom():
            raise RuntimeError("state write refused")
        monkeypatch.setattr(plug, "_publish_zone_heat_states", boom)
        monkeypatch.setattr(plug, "_watchdog_tick", lambda _x: None)
        monkeypatch.setattr(plug, "_publish_gateway_status", lambda: None)
        monkeypatch.setattr(plug, "_publish_trv_states", lambda: None)
        monkeypatch.setattr(plug, "_publish_relay_states", lambda: None)
        named, slept = [], []
        monkeypatch.setattr(plug, "_apply_zone_name_update", lambda z, n: named.append((z, n)))
        monkeypatch.setattr(plug, "sleep", lambda s: slept.append(s))
        plug.mqtt_connected = True
        plug._zone_names_requested = True
        plug.pending_zone_names[3] = "Kitchen"
        plug._main_loop_pass()
        assert named == [(3, "Kitchen")], "a stage after the zone heat publish still ran"
        assert slept, "the pass reached its end"
        warned = [c.args[0] for c in plug.logger.warning.call_args_list]
        assert any("Window and heat demand update failed" in w for w in warned)
        plug._main_loop_pass()
        assert len([c for c in plug.logger.warning.call_args_list
                    if "Window and heat demand" in c.args[0]]) == 1, "warned once"

    def test_an_unchanged_zone_is_not_fetched_or_written_again(self, wired, monkeypatch):
        plug, devs = wired
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")
        plug._publish_zone_heat_states()
        fetched, writes = [], []
        real_find = plug._find_zone_device
        monkeypatch.setattr(plug, "_find_zone_device",
                            lambda z: (fetched.append(z), real_find(z))[1])
        monkeypatch.setattr(plug, "_write_states", lambda d, s: writes.append((d, s)))
        plug._publish_zone_heat_states()
        assert fetched == [] and writes == [], "nothing moved: no fetch, no write"
        # and a zone that does move is fetched again, so the skip is not blanket
        plug._parse_ramses_message(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0364", "ts")
        plug._publish_zone_heat_states()
        assert fetched == [3] and len(writes) == 1

    def test_a_restarted_device_is_written_again(self, wired):
        plug, devs = wired
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")
        plug._publish_zone_heat_states()
        assert 3 in plug._zone_heat_published
        n = len(devs[101].written)
        plug._publish_zone_heat_states()
        assert len(devs[101].written) == n
        plug.deviceStartComm(devs[101])
        assert 3 not in plug._zone_heat_published, "deviceStartComm forgets what it wrote"
        plug._publish_zone_heat_states()
        assert devs[101].written[-1] == {"windowState": "unknown", "heatDemand": 0}

    def test_states_are_declared(self):
        with open(os.path.join(_SP, "Devices.xml"), encoding="utf-8") as fh:
            xml = fh.read()
        assert '<State id="windowState">' in xml
        assert '<State id="heatDemand">' in xml
        assert "<TriggerLabel>Window opened or closed</TriggerLabel>" in xml
        for opt in ('value="unknown"', 'value="closed"', 'value="open"'):
            assert opt in xml


# ---------------------------------------------------------------------------
# The Heating indicator (hvacHeaterIsOn) follows the valves' demand (1.20.1)
# ---------------------------------------------------------------------------
class TestHeaterRule:
    MIN = 8.0

    def test_demand_zero_is_off_even_when_cold(self):
        assert Z.heater_is_on(0, 15.0, 21.0, self.MIN) is False

    def test_demand_above_zero_is_on_even_when_warm(self):
        assert Z.heater_is_on(1, 22.0, 21.0, self.MIN) is True

    def test_unknown_demand_uses_the_temperature_rule(self):
        assert Z.heater_is_on(Z.DEMAND_UNKNOWN, 20.0, 21.0, self.MIN) is True
        assert Z.heater_is_on(Z.DEMAND_UNKNOWN, 20.8, 21.0, self.MIN) is False
        assert Z.heater_is_on(Z.DEMAND_UNKNOWN, 5.0, 7.0, self.MIN) is False   # setpoint at the floor

    def test_offline_is_off_whatever_the_demand(self):
        assert Z.heater_is_on(80, 15.0, 21.0, self.MIN, offline=True) is False

    def test_missing_figures_are_off(self):
        assert Z.heater_is_on(Z.DEMAND_UNKNOWN, None, 21.0, self.MIN) is False
        assert Z.heater_is_on(None, "x", 21.0, self.MIN) is False


class TestHeaterWiring:
    @pytest.fixture
    def heated(self, wired):
        plug, devs = wired
        for d in devs.values():
            d.states.update({"hvacHeaterIsOn": False, "setpointHeat": 21.0,
                             "temperatureInput1": 15.0, "online": "true"})
        return plug, devs

    def heater_writes(self, dev):
        return [w for w in dev.written if "hvacHeaterIsOn" in w]

    def test_demand_zero_gives_off_when_cold(self, heated):
        plug, devs = heated
        devs[101].states["hvacHeaterIsOn"] = True
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")      # zone 3, demand 0
        plug._publish_zone_heat_states()
        assert devs[101].states["hvacHeaterIsOn"] is False

    def test_demand_above_zero_gives_on_when_warm(self, heated):
        plug, devs = heated
        devs[101].states["temperatureInput1"] = 23.0
        plug._parse_ramses_message(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0364", "ts")
        plug._publish_zone_heat_states()
        assert devs[101].states["hvacHeaterIsOn"] is True

    def test_unknown_demand_falls_back_to_temperature(self, heated):
        plug, devs = heated
        plug._publish_zone_heat_states()               # zone 4 has no demand, 15 < 20.7
        assert devs[102].states["hvacHeaterIsOn"] is True

    def test_demand_going_stale_falls_back(self, heated, monkeypatch):
        plug, devs = heated
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")      # demand 0: off though cold
        plug._publish_zone_heat_states()
        assert devs[101].states["hvacHeaterIsOn"] is False
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + Z.DEMAND_FRESH_SECONDS + 60)
        plug._publish_zone_heat_states()
        assert devs[101].states["heatDemand"] == -1
        assert devs[101].states["hvacHeaterIsOn"] is True     # the temperature says cold

    def test_a_temperature_report_does_not_override_fresh_demand(self, heated):
        plug, devs = heated
        plug._parse_ramses_message(REC_3150_ZONE3, "ts")      # demand 0
        plug._publish_zone_heat_states()
        plug._apply_temp_update(3, {"temp": 15.0, "ts": "2026-12-07T10:00:00"})
        assert devs[101].states["hvacHeaterIsOn"] is False
        assert not any(w.get("hvacHeaterIsOn") for w in devs[101].written)
        plug._parse_ramses_message(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0364", "ts")
        plug._publish_zone_heat_states()
        plug._apply_temp_update(3, {"temp": 25.0, "ts": "2026-12-07T10:05:00"})
        assert devs[101].states["hvacHeaterIsOn"] is True

    def test_a_temperature_report_with_unknown_demand_uses_the_temperature(self, heated):
        plug, devs = heated
        plug._apply_temp_update(4, {"temp": 15.0, "ts": "2026-12-07T10:00:00"})
        assert devs[102].states["hvacHeaterIsOn"] is True

    def test_offline_gives_off_and_stays_off(self, heated):
        plug, devs = heated
        plug._parse_ramses_message(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0364", "ts")
        plug._publish_zone_heat_states()
        assert devs[101].states["hvacHeaterIsOn"] is True
        plug._apply_offline_update(3)
        assert devs[101].states["hvacHeaterIsOn"] is False
        plug._publish_zone_heat_states()                      # demand still fresh: stays off
        assert devs[101].states["hvacHeaterIsOn"] is False

    def test_no_write_when_unchanged(self, heated):
        plug, devs = heated
        plug._publish_zone_heat_states()
        plug._publish_zone_heat_states()
        assert len(self.heater_writes(devs[102])) == 1
        plug._apply_temp_update(4, {"temp": 15.0, "ts": "2026-12-07T10:00:00"})
        assert len(self.heater_writes(devs[102])) == 1

    def test_a_device_without_the_state_is_not_written(self, wired):
        plug, devs = wired                                    # these have no hvacHeaterIsOn
        plug._parse_ramses_message(f"061  I --- {VALVE_A} --:------ {CTL} 3150 002 0364", "ts")
        plug._publish_zone_heat_states()
        plug._apply_temp_update(3, {"temp": 15.0, "ts": "2026-12-07T10:00:00"})
        plug._apply_offline_update(3)
        assert not any("hvacHeaterIsOn" in w for d in devs.values() for w in d.written)
