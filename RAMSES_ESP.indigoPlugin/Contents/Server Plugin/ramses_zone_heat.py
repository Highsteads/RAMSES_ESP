#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    ramses_zone_heat.py
# Description: A zone's window state (12B0) and heat demand (3150, with the controller's
#              0008 as a fallback), decoded from RAMSES-II packets the plugin already hears.
#              No Indigo import - this is the test seam.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0
#
# WHY THIS EXISTS. Each radiator valve tells the controller, about every twenty minutes and
# whenever it changes, how hard it wants heat (3150), and once an hour and whenever it
# changes, whether its own window detection thinks a window is open (12B0). Those two
# intervals come from ramses_rf's notes and one short passive listen on this house's gateway
# (07-12-2026), not from a long measurement. Until 1.20.0
# the plugin heard both and used them only as proof the valve was alive.
#
# Packet layouts, from ramses_rf (MIT, Copyright (c) 2021-2026 D. Bonnes and E. Broerse,
# https://github.com/ramses-rf/ramses_rf, read at commit dcb0a0b on 07-12-2026). No code was
# copied; the layouts below are re-stated from its payload notes and its recorded packets:
#
#   12B0  zz ww tt   zz the zone, ww 00 = window closed, C8 = open, FF (with tt FF) = not
#                    known. A valve sends it about once an hour and on a change
#                    (src/ramses_rf/payloads/hvac.py WindowState3BPayload; the 0.50.0
#                    parser accepted only 0000, C800 and FFFF after the zone byte).
#   3150  zz dd      zz the zone (or FC, the whole system), dd the demand 0-200, halving to
#                    a percentage. F0-FF is a fault or "not known" (F2 = unavailable); a
#                    little over 200 has been seen at full demand (ramses_rf issue #71, CA).
#                    (payloads/heating.py HeatDemand2BPayload, helpers.parse_valve_demand)
#   0008  zz dd      the controller's demand to a zone's own relay; ramses_rf falls back to
#                    it for a zone that sends no 3150 (its issue 1395).
#
# Measured on this house's gateway on 07-12-2026 (passive listen of the rx topic, radio
# addresses replaced with examples in the tests):
#
#   I --- 04:xxxxxx --:------ 01:xxxxxx 3150 002 0300     a valve: zone 3, demand 0
#   I --- 04:xxxxxx --:------ 01:xxxxxx 3150 002 0A00     a valve: zone 10, demand 0
#
# A packet a valve ADDRESSES TO THE CONTROLLER carries the zone as payload byte 0 (the rule
# ramses_trv.trv_zone_from_fields already relies on); a packet a valve sends to itself does
# not, so those are never read here.

import math
import time

OPCODE_WINDOW       = "12B0"
OPCODE_HEAT_DEMAND  = "3150"
OPCODE_RELAY_DEMAND = "0008"
OPCODES = (OPCODE_WINDOW, OPCODE_HEAT_DEMAND, OPCODE_RELAY_DEMAND)

WINDOW_OPEN    = "open"
WINDOW_CLOSED  = "closed"
WINDOW_UNKNOWN = "unknown"

DEMAND_UNKNOWN = -1                 # a percentage nobody has reported, as on the relay device

# How long a reading stands. A valve repeats 12B0 about hourly (ramses_rf's schema note) and
# 3150 about every twenty minutes (both figures from ramses_rf's notes and one short listen),
# so a window reading survives two lost repeats and a demand figure two or three, then turns
# to "not known" rather than claiming a stale fact.
WINDOW_FRESH_SECONDS = 3 * 3600
DEMAND_FRESH_SECONDS = 3600

LEVEL_MAX = 200

HEATER_HYSTERESIS_C = 0.3           # the temperature rule's margin below the setpoint

CLOCK_SKEW_SECONDS = 60             # a saved time this far ahead of now is still believed

# Where a reading came from. "valve" covers a valve or an underfloor controller telling the
# controller its demand (3150); "zone relay" is the controller's own 0008 to a zone's relay,
# used only when no 3150 figure stands; "controller" is a 12B0 the controller sent itself.
SOURCE_VALVE      = "valve"
SOURCE_ZONE_RELAY = "zone relay"
SOURCE_CONTROLLER = "controller"

_VALVE_PREFIX      = "04:"   # HR92 / HR91 radiator valves
_UFH_PREFIX        = "02:"   # HCE80 / HCC80 underfloor controllers (from the documents)
_CONTROLLER_PREFIX = "01:"

# Sender classes whose reports have been seen working in a running plugin on this house.
# None yet: the valves' 3150 and 12B0 packets were heard in a listen, but no open window has
# been heard and the states have not been seen in a running plugin, so every kind is
# "built from the documents, not yet proven" and the plugin says so once when it is first
# used. Add a pair here only once it has been seen live.
PROVEN_HERE = set()


def _clean(payload_hex):
    """The payload as upper-case hex with no spaces, or None when it is not text."""
    if not isinstance(payload_hex, str):
        return None
    return payload_hex.strip().replace(" ", "").upper()


def _level_to_percent(raw):
    """0-200 to a whole percentage; None for a fault or 'not known' (F0-FF, EF)."""
    if raw == 0xEF or raw & 0xF0 == 0xF0:
        return None
    return int(round(min(raw, LEVEL_MAX) * 100 / LEVEL_MAX))


def parse_window(payload_hex):
    """Decode a 12B0 payload into (zone_byte, state), or None when it cannot be read.

    Three bytes is what a valve sends; two is accepted as ramses_rf does. The state is
    "open", "closed" or "unknown". Any other flag value is a layout this plugin does not
    know, and returns None rather than a guess (ramses_rf now reads any non-zero as open;
    its older parser refused anything but 00, C8 and FF, which is followed here).
    """
    p = _clean(payload_hex)
    if p is None or len(p) not in (4, 6):
        return None
    try:
        zone = int(p[0:2], 16)
        flag = int(p[2:4], 16)
        trailer = int(p[4:6], 16) if len(p) == 6 else None
    except ValueError:
        return None
    if flag == 0x00:
        return zone, WINDOW_CLOSED
    if flag == 0xC8:
        return zone, WINDOW_OPEN
    if flag == 0xFF and trailer in (None, 0xFF):
        return zone, WINDOW_UNKNOWN
    return None


def parse_demand(payload_hex):
    """Decode a two-byte 3150 or 0008 entry into (index_byte, percent), or None.

    The percent is None when the sender says it does not know or has a fault. Any length
    other than two bytes is refused: longer 3150 payloads are underfloor circuit arrays, and
    reading one as a zone would put a circuit's demand on the wrong room.
    """
    p = _clean(payload_hex)
    if p is None or len(p) != 4:
        return None
    try:
        index = int(p[0:2], 16)
        raw = int(p[2:4], 16)
    except ValueError:
        return None
    return index, _level_to_percent(raw)


def _addr(fields, i):
    try:
        return fields[i].strip()
    except (IndexError, AttributeError):
        return ""


def zone_report(fields, payload_hex, opcode, controller_id, max_zones):
    """What one packet says about a zone, or None when it says nothing this module reads.

    Returns {"kind": "window"|"demand", "src", "zone", "value", "source"} where value is a
    window state or a percent (None for "not known"). Raises nothing.

    Only our own controller's system is read: a packet must be sent BY our controller, or by
    a valve or underfloor controller TO it. With no controller known yet, nothing is read, so
    a neighbour's valve can never open a window in this house.
    The caller passes "unreadable" packets through `zone_report_problem` to log and skip them.
    """
    try:
        if opcode not in OPCODES or not controller_id or len(fields) < 6:
            return None
        src = _addr(fields, 3)
        dests = {_addr(fields, 4), _addr(fields, 5)}
        from_controller = src == controller_id
        to_controller = controller_id in dests and src != controller_id
        if opcode == OPCODE_WINDOW:
            if from_controller:
                source = SOURCE_CONTROLLER
            elif to_controller and src.startswith(_VALVE_PREFIX):
                source = SOURCE_VALVE
            else:
                return None
            decoded = parse_window(payload_hex)
            if decoded is None:
                return None
            zone, state = decoded
            if zone >= max_zones:
                return None
            return {"kind": "window", "src": src, "zone": zone, "value": state,
                    "source": source}
        if opcode == OPCODE_HEAT_DEMAND:
            if not (from_controller or (to_controller and (
                    src.startswith(_VALVE_PREFIX) or src.startswith(_UFH_PREFIX)))):
                return None
            source = SOURCE_VALVE
        else:   # 0008: only the controller's demand to a zone's relay
            if not from_controller:
                return None
            source = SOURCE_ZONE_RELAY
        decoded = parse_demand(payload_hex)
        if decoded is None:
            return None
        index, pct = decoded
        if index >= max_zones:      # FC (the system), F9/FA (hot water) and the like
            return None
        return {"kind": "demand", "src": src, "zone": index, "value": pct, "source": source}
    except Exception:
        return None


def zone_report_problem(fields, payload_hex, opcode, controller_id):
    """A short reason when a packet that SHOULD carry a zone reading could not be read.

    None when the packet is not one of ours to read at all (another opcode, a neighbour's
    system, a domain entry such as FC), so only a real surprise - a valve or our controller
    sending a layout this plugin does not know - is reported. Raises nothing.
    """
    try:
        if opcode not in OPCODES or not controller_id or len(fields) < 6:
            return None
        src = _addr(fields, 3)
        dests = {_addr(fields, 4), _addr(fields, 5)}
        ours = src == controller_id or (controller_id in dests and (
            src.startswith(_VALVE_PREFIX) or src.startswith(_UFH_PREFIX)))
        if not ours:
            return None
        if opcode == OPCODE_RELAY_DEMAND and src != controller_id:
            return None
        if opcode == OPCODE_WINDOW and src.startswith(_UFH_PREFIX):
            return None
        p = _clean(payload_hex)
        if opcode == OPCODE_WINDOW:
            if parse_window(p) is None:
                return f"{len(p or '') // 2}-byte payload {p or '(none)'}"
            return None
        if parse_demand(p) is None:
            # A domain or array form is known and simply not a zone reading.
            if p and len(p) >= 4 and len(p) % 4 == 0 and src.startswith(_UFH_PREFIX):
                return None
            return f"{len(p or '') // 2}-byte payload {p or '(none)'}"
        return None
    except Exception:
        return "a payload that could not be read"


def proven_here(opcode, src):
    """True when this kind of report from this kind of sender has been seen on this house."""
    return (opcode, (src or "")[:3]) in PROVEN_HERE


class ZoneHeatRegistry:
    """The latest window and demand reading from each sender, for each zone.

    Keyed by (sender, zone): a zone can have two valves, and the controller and a valve can
    both speak for it. A sender's 3150 figure and its 0008 figure are kept apart, because
    the 0008 one is only a fallback. A zone's answer is worked out from fresh readings only.
    """

    _DEMAND_FIELDS = {SOURCE_VALVE: ("demand", "demand_ts"),
                      SOURCE_ZONE_RELAY: ("relay_demand", "relay_demand_ts")}

    def __init__(self):
        self._rec = {}     # (src, zone) -> dict of the fields in _blank()

    @staticmethod
    def _blank():
        return {"window": None, "window_ts": None, "demand": None, "demand_ts": None,
                "relay_demand": None, "relay_demand_ts": None}

    def record(self, report, ts):
        """Store one zone_report() result, stamped with ts. A 'not known' replaces a figure."""
        if not report:
            return
        rec = self._rec.setdefault((report["src"], int(report["zone"])), self._blank())
        if report["kind"] == "window":
            rec["window"] = report["value"]
            rec["window_ts"] = float(ts)
            return
        value_key, ts_key = self._DEMAND_FIELDS.get(report.get("source"),
                                                    self._DEMAND_FIELDS[SOURCE_VALVE])
        rec[value_key] = report["value"]
        rec[ts_key] = float(ts)

    def zones(self):
        return sorted({z for (_src, z) in self._rec})

    def zone_view(self, zone, now):
        """{"window": state, "demand": percent or DEMAND_UNKNOWN}, or None if never heard.

        Window: open when any fresh reading says open, closed when the fresh ones all say
        closed, otherwise not known. Demand: the highest fresh 3150 figure (a zone is asking
        as hard as its hungriest valve); with none, the controller's fresh 0008 figure for
        the zone; otherwise not known.
        """
        recs = [r for (_s, z), r in self._rec.items() if z == zone]
        if not recs:
            return None
        windows = [r["window"] for r in recs
                   if r["window_ts"] is not None and now - r["window_ts"] <= WINDOW_FRESH_SECONDS
                   and r["window"] in (WINDOW_OPEN, WINDOW_CLOSED)]
        if WINDOW_OPEN in windows:
            window = WINDOW_OPEN
        elif windows:
            window = WINDOW_CLOSED
        else:
            window = WINDOW_UNKNOWN

        def fresh(value_key, ts_key):
            return [r[value_key] for r in recs
                    if r[value_key] is not None and r[ts_key] is not None
                    and now - r[ts_key] <= DEMAND_FRESH_SECONDS]

        figures = fresh("demand", "demand_ts") or fresh("relay_demand", "relay_demand_ts")
        demand = max(figures) if figures else DEMAND_UNKNOWN
        return {"window": window, "demand": demand}

    def to_dict(self):
        return {"version": 1,
                "zones": [{"src": s, "zone": z, **r} for (s, z), r in sorted(self._rec.items())]}

    def load_dict(self, data, max_zones=12, now=None):
        """Restore from disk, skipping anything malformed. Returns the number restored."""
        if not isinstance(data, dict):
            return 0
        now = time.time() if now is None else now
        loaded = 0
        for item in data.get("zones") or []:
            try:
                src = str(item["src"])
                zone = int(item["zone"])
                if not 0 <= zone < max_zones:
                    continue
                if item.get("window") not in (WINDOW_OPEN, WINDOW_CLOSED, WINDOW_UNKNOWN, None):
                    continue
                rec = self._blank()
                rec["window"] = item.get("window")
                for key in ("demand", "relay_demand"):
                    value = item.get(key)
                    value = None if value is None else int(value)
                    if value is not None and not 0 <= value <= 100:
                        raise ValueError(key)
                    rec[key] = value
                for key in ("window_ts", "demand_ts", "relay_demand_ts"):
                    value = item.get(key)
                    value = None if value is None else float(value)
                    # A time that is not a finite number, or lies ahead of the clock by
                    # more than a little skew, would keep a reading "fresh" for ever.
                    if value is not None and (not math.isfinite(value)
                                              or value > now + CLOCK_SKEW_SECONDS):
                        raise ValueError(key)
                    rec[key] = value
                self._rec[(src, zone)] = rec
                loaded += 1
            except (KeyError, TypeError, ValueError):
                continue
        return loaded


def heater_is_on(demand, temp_c, setpoint, setpoint_min, offline=False):
    """Whether a zone's Heating indicator (hvacHeaterIsOn) reads on. The one owner of the rule.

    A zone marked offline is off. A known demand (0 or more) decides alone: on exactly when
    it is above 0, whatever the temperature. With no fresh demand figure (DEMAND_UNKNOWN, or
    None) the old temperature rule stands: on when the room is more than 0.3 degC below a
    setpoint above setpoint_min, and off when either figure is missing or unreadable.
    """
    if offline:
        return False
    try:
        if demand is not None and int(demand) >= 0:
            return int(demand) > 0
    except (TypeError, ValueError):
        pass
    try:
        temp = float(temp_c)
        target = float(setpoint)
        if not (math.isfinite(temp) and math.isfinite(target)):
            return False
        return temp < (target - HEATER_HYSTERESIS_C) if target > setpoint_min else False
    except (TypeError, ValueError):
        return False


def demand_words(demand):
    """'45%' or 'unknown', for the state's shown value."""
    return "unknown" if demand is None or demand < 0 else f"{int(demand)}%"
