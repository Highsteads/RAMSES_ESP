#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin.py
# Description: RAMSES ESP gateway bridge plugin for Indigo home automation.
#              Connects to RAMSES-ESP wireless HVAC gateway via MQTT, auto-discovers
#              the gateway ID and Evohome zone thermostats from the RAMSES-II radio
#              message stream, and creates/updates Indigo custom devices for each zone.
# Author:      CliveS & Claude Opus 5, Claude Opus 5.5, Claude Fable 5.2; Claude Opus 5.6 (1.21.1)
# Date:        28-12-2026 UK
# Version:     1.21.1
#
# Release history: docs/changelog.md in the repository.

try:
    import indigo
except ImportError:
    pass

try:
    import paho.mqtt.client as mqtt
    PAHO_AVAILABLE = True
except ImportError:
    PAHO_AVAILABLE = False

import json
import math
import queue
import re
import tempfile
import threading
import time
import traceback
import uuid
from datetime import datetime

import os as _os
import sys as _sys
_sys.path.insert(0, _os.getcwd())   # bundled plugin_utils.py
_sys.path.insert(0, "/Library/Application Support/Perceptive Automation")  # shared IndigoSecrets.py

# Per-key secrets imports — a missing single key must not blank the others.
# Master file: IndigoSecrets.py (renamed from secrets.py on 10-May-2026 to
# avoid shadowing Python's stdlib `secrets` module).
try:
    from IndigoSecrets import MQTT_BROKER
except ImportError:
    MQTT_BROKER = ""
try:
    from IndigoSecrets import MQTT_PORT
except ImportError:
    MQTT_PORT = ""
try:
    from IndigoSecrets import MQTT_USERNAME
except ImportError:
    MQTT_USERNAME = ""
try:
    from IndigoSecrets import MQTT_PASSWORD
except ImportError:
    MQTT_PASSWORD = ""

try:
    from plugin_utils import log_startup_banner
except ImportError:
    log_startup_banner = None
try:
    from plugin_utils import install_timestamp_filter
except ImportError:
    install_timestamp_filter = None
try:
    from plugin_utils import as_bool
except ImportError:
    # Local fallback so a stale bundled plugin_utils cannot break a pref read.
    def as_bool(value, default=False):
        if isinstance(value, bool):
            return value
        if value is None or value == "":
            return default
        s = str(value).strip().lower()
        if s in ("true", "1", "yes", "on", "t"):
            return True
        if s in ("false", "0", "no", "off", "f"):
            return False
        return default

# Per-valve liveness + battery. Kept in its own module with no indigo import so the
# decoding can be driven by tests without a gateway.
from ramses_trv import (            # noqa: E402
    OPCODE_BATTERY,
    TrvRegistry,
    describe,
    parse_battery,
    trv_source,
    trv_zone_from_fields,
    unheard_summary,
)

# The boiler relay (BDR91) and the controller's boiler demand. Same reason as above:
# no indigo import, so the decode is testable without a gateway.
from ramses_relay import (          # noqa: E402
    OPCODE_ACTUATOR_STATE,
    OPCODE_HEAT_DEMAND,
    OPCODE_RELAY_DEMAND,
    controller_source,
    is_boiler_demand_unknown,
    parse_boiler_demand,
    parse_relay_state,
    relay_controller_pair,
    relay_is_closed,
    relay_source,
)
from ramses_relay import describe as describe_relay   # noqa: E402
import ramses_timetable as timetable                  # noqa: E402
from ramses_alerts import (          # noqa: E402
    KIND_OFFLINE,
    KIND_RESTORED,
    AlertOutbox,
    clock_words,
    count_words,
    duration_words,
    explain_failure,
    ordinal_words,
)
# How long the plugin has really been able to hear the radio (heating deep review, 07-12-2026).
from ramses_listening import ListeningClock   # noqa: E402
# A zone's window state and heat demand (1.20.0). No indigo import, like the modules above.
from ramses_zone_heat import (       # noqa: E402
    DEMAND_UNKNOWN,
    WINDOW_CLOSED,
    WINDOW_OPEN,
    WINDOW_UNKNOWN,
    ZoneHeatRegistry,
    OPCODES as ZONE_HEAT_OPCODES,
    demand_words,
    heater_is_on,
    proven_here,
    zone_report,
    zone_report_problem,
)

# ==============================================================================
# CONSTANTS
# ==============================================================================

# PLUGIN_VERSION is read dynamically from Info.plist by Indigo and passed to
# Plugin.__init__ as `plugin_version` (exposed as self.pluginVersion).  Do NOT
# add a hardcoded version constant here — Info.plist is the single source of truth.

# The Evohome timetables are read once a day at this local time (and on request). A full
# read of 12 zones is about 36 radio exchanges, a minute or so, measured 29-09-2026.
TIMETABLE_READ_MINUTE  = 3 * 60 + 15   # 03:15
TIMETABLE_ASK_TIMEOUT  = 4.0           # seconds to wait for each fragment
TIMETABLE_ASK_TRIES    = 3
TIMETABLE_ASK_GAP      = 0.5           # seconds between requests, to be gentle on the radio
TIMETABLE_STARTUP_WAIT = 120           # seconds after subscribing before a first-ever read
TIMETABLE_RETRY_SECONDS = 3600         # after a failed read, try again this much later
TIMETABLE_TRIES_A_DAY  = 3             # then wait until tomorrow

MQTT_KEEPALIVE         = 60            # seconds for MQTT keepalive ping
MQTT_RECONNECT_DELAY   = 60            # longest wait between paho's own reconnect attempts
GATEWAY_OFFLINE_DELAY  = 300           # seconds to wait before sending offline Pushover alert
# paho reconnects by itself (07-12-2026): the main loop no longer tears the client down and
# sleeps a minute each time the link drops. A client that has still not got back after this
# long is replaced, in case paho itself has stopped trying.
MQTT_REBUILD_SECONDS   = 600
# The plugin's own link to the broker is down this long before one Pushover says so. Every
# setting EvoHomeControl sends is refused while it is down, so it is worth a message.
BROKER_ALERT_SECONDS   = 300

RAMSES_ROOT            = "RAMSES/GATEWAY"
# Discovery: the firmware publishes RAMSES/GATEWAY/<gw_id> = "online" (retained) as the
# gateway presence topic, with an MQTT LWT of "offline". The single-level '+' wildcard below
# matches ONLY that 3-segment presence topic — the deeper .../info/firmware and .../info/version
# sub-topics are intentionally NOT subscribed (the plugin doesn't use the firmware metadata).
TOPIC_INFO_WILDCARD    = "RAMSES/GATEWAY/+"

# RAMSES-II opcodes (v1.0 scope: zone thermostat messages only)
OPCODE_ZONE_NAME       = "0004"        # zone name (broadcast by controller)
OPCODE_ZONE_TEMP       = "30C9"        # current zone temperatures (broadcast)
OPCODE_ZONE_SETPOINT   = "2309"        # zone setpoints (broadcast)
OPCODE_ZONE_MODE       = "2349"        # zone mode / override

# Temperature encoding
TEMP_UNKNOWN_RAW       = 0x7FFF        # sentinel value meaning unknown / not set
TEMP_SCALE             = 100.0         # raw int / TEMP_SCALE = degrees C
# Every raw value RAMSES uses for "no reading" (07-12-2026, finding 74): 0x7FFF unknown,
# 0x7EFF not available and 0x31FF N/A, as ramses_rf decodes them. Read as figures they were
# 327.67, 325.11 and 127.99 degrees.
TEMP_NO_READING_RAW    = (0x7FFF, 0x7EFF, 0x31FF)
# A reported figure outside these is no reading either: no room is colder or hotter, and no
# zone can be set outside the setpoint range. Dropped, with one debug line per zone and value.
ROOM_TEMP_MIN_C        = -20.0
ROOM_TEMP_MAX_C        = 60.0
REPORTED_SETPOINT_MIN_C = 5.0
REPORTED_SETPOINT_MAX_C = 35.0

# Zone mode codes (byte 3 of 2349 payload)
ZONE_MODE_SCHEDULE     = 0x00          # following schedule
ZONE_MODE_ADVANCED     = 0x01          # advanced override (until the next switch point)
ZONE_MODE_PERMANENT    = 0x02          # permanent override
ZONE_MODE_COUNTDOWN    = 0x03          # countdown override (for a number of minutes)
ZONE_MODE_TEMPORARY    = 0x04          # temporary override (until a date and time)

# A temporary override holds the setpoint until a time, then the zone goes back to the
# Evohome timetable by itself. PROVEN LIVE 28-09-2026 on controller 01:200001: a W 2349
# 013 with mode 04 was echoed at once, and when it ran out the controller broadcast
# I 2349 007 ...00FFFFFF (schedule) with the timetable setpoint. The lapse came at
# 19:21:01 for an until of 19:22, so this controller's clock runs about a minute fast.
TEMP_OVERRIDE_MIN_MINUTES = 10
TEMP_OVERRIDE_MAX_MINUTES = 24 * 60
TEMP_OVERRIDE_DEFAULT_MINUTES = 120
TEMP_OVERRIDE_MAX_DAYS    = 366          # an explicit end time may be up to a year ahead
ZONE_MODE_NAMES = {
    ZONE_MODE_SCHEDULE:  "schedule",
    ZONE_MODE_ADVANCED:  "advanced override",
    ZONE_MODE_PERMANENT: "permanent override",
    ZONE_MODE_COUNTDOWN: "countdown override",
    ZONE_MODE_TEMPORARY: "temporary override",
}

# Indigo device type ID (must match Devices.xml)
DEVICE_TYPE_ID         = "ramsesZoneThermostat"

# Evohome supports at most 12 heating zones (indices 0-11). RAMSES domain codes such as
# 0xF9 (CH), 0xFA (DHW), 0xFC (boiler relay) also appear as the "zone" byte in 30C9/2309
# broadcasts — they are NOT zones and must never spawn a spurious "RAMSES Zone 252" device.
MAX_ZONES              = 12

# Device folder name — all zone devices are created inside this Indigo folder
DEVICE_FOLDER_NAME     = "RAMSES"

# Zone state `gatewayStatus`: whether the RAMSES-ESP GATEWAY itself is alive, from the
# retained presence message it publishes ("online") and its MQTT last will ("offline").
# Deliberately separate from the older `online` state, which follows THIS plugin's link to
# the broker and so stays "true" when the gateway dies with the broker still up. Three
# values because "we cannot tell" is a real answer: before the first presence message, or
# while our own broker link is down and nothing from the gateway can reach us.
GATEWAY_STATUS_UNKNOWN = "unknown"
GATEWAY_STATUS_ONLINE  = "online"
GATEWAY_STATUS_OFFLINE = "offline"

# Main thread polling interval
MAIN_LOOP_SLEEP        = 5.0           # seconds

# Gateway timestamps earlier than this year are treated as pre-NTP-sync junk.
# The RAMSES-ESP firmware publishes epoch time (1970) until NTP syncs successfully.
EPOCH_SENTINEL_YEAR    = 2020

# Setpoint limits. The Evohome/RAMSES controller enforces a frost floor of ~8 degC, so a
# command below 8 is silently clamped to ~8 by the controller. We mirror that floor here so
# the plugin never sends a temperature the controller would change. setpointHeat itself moves
# only when the controller reports the zone's setting (since 1.11.0), never on a send.
SETPOINT_MIN_C         = 8.0
SETPOINT_MAX_C         = 35.0

# --- Per-valve tracking -------------------------------------------------------
# A zone device's `online` and `lastSeen` are about the GATEWAY and the CONTROLLER, not
# the valve: the controller keeps broadcasting a zone whether or not the TRV in it still
# answers, so a dead valve is invisible until the room goes cold. These states are about
# the valves themselves, built from the packets they send for themselves.
#
# The threshold is generous ON PURPOSE. An HR92 is a battery device that transmits when it
# has something to say, so silence is normal for a while and only a LONG silence means
# anything. MEASURED on this gateway on 12-09-2026 over a 35-minute capture of every packet:
# 10 of the 12 valves were heard at all, and the gap between one valve's consecutive packets
# had a MEDIAN of 3.3 minutes and a MAXIMUM of 20.0 minutes (38 gaps). Six hours is eighteen
# times that worst case, so an ordinary quiet spell cannot reach it and a flat cell or a lost
# valve will. Re-measure if the valves are ever replaced, or if the heating is left off for a
# season — this capture was taken in September with every zone at its summer setpoint.
TRV_STALE_HOURS_DEFAULT = 6
TRV_STALE_HOURS_MIN     = 1
TRV_STALE_HOURS_MAX     = 168
TRV_STATE_FILENAME      = "trv_state.json"
TRV_SAVE_INTERVAL       = 300          # seconds between writes of the valve record
TRV_BATTERY_UNKNOWN     = -1           # a percentage nobody has measured
ZONE_HEAT_FILENAME      = "zone_heat.json"   # window and heat demand readings (1.20.0)
ZONE_HEAT_ODD_MAX       = 20           # distinct unreadable layouts said at INFO, at most

# --- Power-cycle watchdog: proving a plug command actually landed -------------
# indigo.device.turnOff()/turnOn() are FIRE AND FORGET. Indigo queues the command to the
# plug's owning plugin and returns, so a command to an unreachable plug raises NOTHING.
# On 19-Sep-2026 the IoT WiFi dropped, the watchdog fired three cycles at a plug it could
# not reach, logged all six commands as successful, sent two Pushovers saying it had cycled
# the gateway, spent the whole daily cap and then asked for a human. Every claim was false.
# So the plug's own reported state is the evidence, never the absence of an exception.
# --- The boiler relay (BDR91) ---------------------------------------------------
# One device per relay heard on the air, holding whether it is calling the boiler for heat.
# Native sensor type, so onOffState gives Indigo's own on/off icon, "turns on" triggers and
# SQL Logger history. See ramses_relay.py for the packets and their decoding.
RELAY_TYPE_ID            = "ramsesBoilerRelay"
RELAY_DEVICE_NAME        = "Boiler Relay"
# MEASURED 27-09-2026: the BDR91 sent 3EF0 at 11:48:09 and again at 11:58:09 - every ten
# minutes, one report per heating cycle, whether the boiler is running or not. An hour is
# six missed reports in a row, which one lost packet or a busy moment cannot reach.
# The same hour serves twice (07-12-2026, findings 91 and 94): an hour of LISTENING with
# nothing from the relay makes it silent (its error state), and an hour of CLOCK time with
# no report of its state, or of the controller's boiler demand, makes that state "unknown",
# whatever the reason nothing was heard: a relay off the air and a gateway that cannot hear
# it leave the plugin equally unable to say whether the boiler is being called.
RELAY_SILENT_MINUTES     = 60
RELAY_HEARD_WRITE_EVERY  = 600          # seconds; lastHeard alone is written no more often
RELAY_DEMAND_UNKNOWN     = -1           # a percentage nobody has reported
RELAY_ERROR_TEXT         = "relay silent"
RELAY_TS_FORMAT          = "%Y-%m-%d %H:%M:%S"
RELAY_CREATE_RETRY_SECONDS = 3600       # a relay device that could not be made is tried hourly

# A gateway can stay connected to the broker, and keep saying it is online, while it
# passes on no radio messages at all. MEASURED 28-09-2026: the controller broadcasts
# every zone's temperature and setpoint about every 3 minutes, and the valves send in
# between, so 15 minutes of nothing is five missed broadcasts. Treated as offline.
GATEWAY_DEAF_SECONDS   = 900
# The controller broadcasts every three minutes or so. Five missed in a row, while the
# gateway still passes on other devices, means the gateway has stopped hearing it (its
# receiver lost sensitivity on 23-Nov-2026 and only a power cycle cleared it) or the
# controller itself is off the air. Either way nothing we send will be confirmed.
CONTROLLER_SILENT_SECONDS = 900
# A setting that arrives while the first broker connection is still being made waits this
# long for it instead of being refused (1.19.1). From 1.19.3 the clock starts when startup()
# says "ready", not when the connection starts: runConcurrentThread sleeps 2 s before it
# connects, and EvoHomeControl sends within a tenth of a second of "ready", so a clock started
# by the connection never ran for those first settings. 2 s sleep + connect + slack.
MQTT_START_GRACE_SECONDS  = 6.0
DEAF_RADIO             = "radio"        # the gateway passes on nothing at all
DEAF_CONTROLLER        = "controller"   # it passes on other devices, never our controller
# The controller's room temperatures (30C9) can stop while it is still heard sending other
# messages. On 17-10-2026 they stopped for an hour and nothing said so. They arrive about every
# 3 minutes all year. Measured 07-12-2026 from this house's SQL Logger history: over 72 hours
# in December the median gap was 181 s and the longest 361 s (one broadcast missed), never over
# 600 s; from June to September the median was 179 s and 99.9% of gaps were under 367 s, the
# longer ones only during outages. So 20 minutes is six missed in a row. Any zone's reading
# counts: one zone can drop out of the broadcast for hours while its valve is still heard (one
# zone here does, two or three times a day), and that must not set this off. This is not a
# gateway outage: nothing is refused and nothing is restarted for it, it is only said.
TEMP_FEED_SILENT_SECONDS = 1200
# An alert about the room temperatures still open when the plugin stops, kept so the "arriving
# again" message can still be sent after a restart (audit of batch B1, N1).
TEMP_FEED_FILENAME       = "temp_feed.json"
# While that alert is open the plugin asks the controller for a temperature (RQ 30C9 001 00)
# and logs whether it answers (1.21.0). An answer shows the controller still hears the gateway
# and its 30C9 code still works, so the missing piece is its own broadcast; no answer points at
# the controller or the radio path to it. At most one ask every 30 minutes and four a spell,
# kept across a restart, so a long outage costs four radio messages, not one per pass. The
# answer (RP, zone 00 only) never moves the feed clock and never closes the alert. The
# controller answered within the same second when measured (07-12-2026), so 60 s is generous.
TEMP_FEED_PROBE_INTERVAL_SECONDS = 1800
TEMP_FEED_PROBES_PER_SPELL       = 4
TEMP_FEED_PROBE_ANSWER_SECONDS   = 60
# After the plugin starts, nothing is asked and temperatureFeed stays unknown until this much
# time has been spent listening: more than one broadcast period (about 3 minutes, above), so a
# broadcast that is still arriving has had its chance to be heard first. It also bounds the
# asks if the record of them cannot be written and the plugin keeps restarting: one a start,
# never sooner than this after it (audit of 1.21.0, lows 1 and 2).
TEMP_FEED_START_LISTEN_SECONDS   = 240
# The temperatureFeed state on every zone device: the controller's broadcast is arriving,
# has stopped (the alert above is open), or cannot be judged (just started, broker or gateway
# down, or no broadcast heard in the last 20 minutes without an alert yet).
TEMP_FEED_ARRIVING = "arriving"
TEMP_FEED_STOPPED  = "stopped"
TEMP_FEED_UNKNOWN  = "unknown"

# Pushover is handed each alert on a thread of its own (07-12-2026): the Pushover plugin's
# send has no time limit, and a slow one stalled the whole main loop. The main loop waits this
# long for an answer, then carries on and collects the answer on a later pass.
PUSHOVER_PLUGIN_ID     = "io.thechad.indigoplugin.pushover"
PUSHOVER_WAIT_SECONDS  = 10.0
PUSHOVER_ABANDON_SECONDS = 300          # a send with no answer by then is counted as failed
PUSHOVER_STUCK_MAX     = 3              # sends still hanging before no more are started

# Pushover titles. Plain words that carry the news at a glance (07-12-2026).
TITLE_GATEWAY_LOST     = "The heating gateway is offline"
TITLE_GATEWAY_DEAF     = "The heating gateway is hearing nothing"
TITLE_GATEWAY_BACK     = "The heating gateway is back"
TITLE_CONTROLLER_LOST  = "Evohome controller not heard"
TITLE_CONTROLLER_BACK  = "Evohome controller heard again"
TITLE_RESTARTED        = "The heating gateway was restarted"
TITLE_GIVING_UP        = "The heating gateway needs looking at"
TITLE_CANNOT_RESTART   = "The heating gateway could not be restarted"
TITLE_NEEDS_HELP       = "The heating gateway may have no power"
TITLE_BROKER_LOST      = "The heating plugin has lost its MQTT broker"
TITLE_BROKER_BACK      = "The heating plugin has its MQTT broker back"
TITLE_TEMPS_LOST       = "Room temperatures have stopped arriving"
TITLE_TEMPS_BACK       = "Room temperatures are arriving again"

# A setpoint is shown only once the controller reports it back. Until then it is resent
# every SETPOINT_RESEND_SECONDS, SETPOINT_MAX_SENDS times in all; a command still not
# reported after SETPOINT_GIVE_UP_SECONDS (more than one 3-minute broadcast) is warned
# about once. A report within SETPOINT_MATCH_C of what was sent counts - half a step of
# the controller's 0.5 degC resolution, so an old value one step away never does.
SETPOINT_SEND_GAP_SECONDS = 5
SETPOINT_QUEUE_MAX_SECONDS = 120
SETPOINT_RESEND_SECONDS = 15
SETPOINT_MAX_SENDS      = 5
SETPOINT_GIVE_UP_SECONDS = 300
# A last resort, not a working limit (07-12-2026, finding 137): the give-up above, or the
# two-minute limit on a command never sent, always comes first while the main loop runs
# every few seconds. This is reached only if the loop stalls for about 25 minutes.
SETPOINT_FORGET_SECONDS = 1800
SETPOINT_MATCH_C        = 0.26
# The reason given when a device's address is not a zone number (callers compare against it).
NO_ZONE_NUMBER = "the device has no zone number"
NOT_A_TEMPERATURE = "the setpoint is not a number"
# A refusal's reason in the words the Event Log uses. EvoHomeControl reads the reasons
# themselves, so they are not changed; only "MQTT is not connected" reads badly in a sentence.
REFUSAL_WORDS = {"MQTT is not connected": "the plugin is not connected to its MQTT broker"}
# The reason Set Temporary Setpoint gives when something inside it fails. Fixed words, so a
# caller that warns whenever the reason changes warns once; the error itself, with its
# traceback, goes in RAMSES ESP's own ERROR line (07-12-2026, audit of batch B2, N7).
ACTION_ERROR_REASON = "RAMSES ESP hit an error, see its log"

# Who changed a zone (1.15.0). A setpoint or mode change the controller reports is ours
# when this plugin sent that setpoint within the last SOURCE_WINDOW_SECONDS; a change to
# "schedule" is the Evohome timetable (or one of our timed settings running out); any
# other change came from outside Indigo - the controller's screen, a valve's wheel or the
# Evohome app. EvoHomeControl leaves a room changed by hand alone for a while.
SOURCE_WINDOW_SECONDS   = 900
SENT_HISTORY_MAX        = 6       # our recent commands kept per zone, to recognise a late echo
SOURCE_INDIGO           = "indigo"
SOURCE_TIMETABLE        = "timetable"
SOURCE_MANUAL           = "manual"
# Our recent commands are kept in this file beside the valve record (07-12-2026, findings 71,
# 78 and 117), so the controller's report of a setting sent just before a restart is still
# known as ours after it.
SENT_HISTORY_FILENAME   = "sent_history.json"
# When the controller's setpoint report shows a change no mode report explained, the zone's
# mode is asked for (RQ 2349), at most once per zone in this long (07-12-2026, finding 19).
MODE_ASK_EVERY_SECONDS  = 600
# The controller answers a W 2349 at once (measured 28-09-2026). A report with our mode and
# end time but another temperature, heard this soon after our send, is the controller holding
# the room at its own limit rather than someone changing it (07-12-2026, finding 79).
CLAMP_ECHO_SECONDS      = 10
# A save of the record of settings sent waits this long for a send in progress, so a save at
# shutdown can never hang on it (07-12-2026, audit of batch B2, N5).
SAVE_LOCK_TIMEOUT_SECONDS = 2.0

WD_VERIFY_SECONDS      = 8.0           # how long to wait for the plug to report the new state
WD_VERIFY_POLL         = 0.5           # seconds between reads while waiting


def _tri(value, yes, no):
    """A three-valued flag as the word Indigo stores. None is a real answer.

    The two callers use DIFFERENT vocabularies on purpose: Indigo builds a boolean
    sub-state per List option, so "trvStatus.silent" and "trvBatteryWarn.low" say
    what a trigger is for, where a shared yes/no would give "trvStatus.no".
    """
    if value is None:
        return "unknown"
    return yes if value else no


def _liveness(value):
    """Is the zone's valve answering? unknown / answering / silent."""
    return _tri(value, "answering", "silent")


def _battery_warn(value):
    """Is a valve warning about its battery? unknown / low / ok."""
    return _tri(value, "low", "ok")


def _clean_hex(payload_hex):
    """A payload as compact upper-case text, or "" when it is not text."""
    return payload_hex.strip().replace(" ", "").upper() if isinstance(payload_hex, str) else ""


def _write_json_atomic(path, data):
    """Write data as JSON through a temporary file of its own in the same folder, then
    swap it in: a reader never sees half a file, and two writers at the same moment can
    never share a temporary name, as they could when it was named by process id alone
    (07-12-2026, audit of batch B2, N5). Raises on failure, and the temporary file goes."""
    fd, tmp = tempfile.mkstemp(dir=_os.path.dirname(path) or ".",
                               prefix=_os.path.basename(path) + ".", suffix=".tmp")
    try:
        with _os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            _os.fsync(fh.fileno())
        _os.replace(tmp, path)
    except BaseException:
        try:
            _os.unlink(tmp)
        except OSError:
            pass
        raise


# ==============================================================================
# PLUGIN CLASS
# ==============================================================================

class Plugin(indigo.PluginBase):

    # --------------------------------------------------------------------------
    # Lifecycle
    # --------------------------------------------------------------------------

    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs):
        super(Plugin, self).__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs)

        self.timestamp_enabled = bool(plugin_prefs.get("timestampEnabled", True))
        if install_timestamp_filter:
            self._ts_filter = install_timestamp_filter(self, enabled=self.timestamp_enabled)
        else:
            self._ts_filter = None

        # Startup banner moved to showPluginInfo on demand (revised 25-May-2026 per Jay).

        self.debug = False

        # MQTT client state
        self.mqtt_client        = None
        self.mqtt_connected     = False
        self._first_connect_started = None   # when the first broker connection was started
        self.mqtt_lock          = threading.Lock()   # protects mqtt_client access

        # Gateway identity
        self.gateway_id         = ""                 # e.g. "18:730"
        self.gateway_subscribed = False              # True once subscribed to gw rx topic

        # Pending zone state updates from MQTT callbacks -> processed by main thread
        # Structure: {zone_idx(int): {"temp": float, "setpoint": float, "mode": str,
        #                             "mode_byte": int, "controller_id": str, "ts": str}}
        # Dict keys are overwritten on repeat updates (only latest value matters)
        self.pending_updates    = {}
        # Pending zone name updates from 0004 messages -> {zone_idx(int): name(str)}
        # Applied by main thread: stores state and optionally renames the Indigo device.
        self.pending_zone_names = {}
        self.pending_lock       = threading.Lock()   # protects pending_updates, pending_zone_names, pending_gateway_id

        # New gateway ID discovered by MQTT callback thread, pending persist by main thread.
        # Writing pluginPrefs from the MQTT callback thread triggers closedPrefsConfigUi
        # which disconnects MQTT - so we defer the prefs write to the main thread.
        self.pending_gateway_id = ""                 # guarded by pending_lock

        # Our Evohome controller. Learned once (prefs, else the zone devices, else the
        # first controller heard) and then every other controller is ignored, so a
        # neighbour's system in radio range cannot write into our zones.
        self.controller_id         = ""
        self.pending_controller_id = ""     # guarded by pending_lock; persisted by the main thread
        self._foreign_controllers  = set()  # other controllers already mentioned once

        # When a radio message last arrived, and since when we have been listening for
        # them. A gateway connected to the broker but passing on nothing is "deaf".
        self._last_rx_time         = 0.0
        self._rx_listen_since      = time.time()
        self.gateway_deaf          = False  # guarded by pending_lock
        # Why it is deaf (DEAF_RADIO / DEAF_CONTROLLER, "" when it is not), when our own
        # controller was last heard, and which kind of outage the last alert described.
        self._deaf_reason          = ""     # guarded by pending_lock
        self._last_ctl_rx_time     = 0.0
        self._alerted_reason       = ""     # main thread only
        self._alerted_since        = None   # when the outage the last alert described began
        # The controller's room temperatures (30C9), watched apart from the controller being
        # heard at all: when the last one arrived, when a "stopped" alert went out (None if
        # none) and when the quiet spell it described began.
        self._last_ctl_temp_time   = 0.0
        self._temp_feed_alerted    = None   # main thread only
        self._temp_feed_quiet_since = 0.0   # main thread only
        self._temp_feed_from_before = False # the alert was raised before the last restart
        # The asks sent while that alert is open (1.21.0): how many this spell, when the last
        # went, when one still waits for its answer (None if none), and when the controller's
        # last reply (RP 30C9) arrived. The reply time is written by the MQTT thread.
        self._temp_feed_probes      = 0     # main thread only
        self._temp_feed_probe_at    = 0.0   # main thread only
        self._temp_feed_probe_wait  = None  # main thread only
        # The last ask's time.monotonic() in this run. Never reset when an alert closes and
        # never taken from the file, so asks stay 30 minutes apart even if the file cannot be
        # written or the alert opens and closes quickly (audit of 1.21.0, low 2).
        self._temp_feed_last_ask    = None  # main thread only
        # True once TEMP_FEED_START_LISTEN_SECONDS of listening have passed since start.
        self._temp_feed_settled     = False # main thread only
        # When the broker link last came up (time.time(), written by the MQTT thread), so an
        # ask whose answer could not have been heard is not called unanswered (low 3).
        self._mqtt_up_at            = 0.0
        self._last_ctl_temp_rp_time = 0.0
        # Last temperatureFeed WRITTEN per zone device ID, as for gatewayStatus.
        self._temp_feed_written     = {}

        # Setpoints sent but not yet reported back by the controller.
        # {zone_idx: {"sp": float, "first": ts, "last": ts, "sends": int}}; pending_lock.
        # Their times ("queued", "first", "last", "budget_first") and _last_setpoint_send are
        # time.monotonic(), so the Mac's clock being set back cannot stall the sends (07-12-2026,
        # finding 72); so are the "rx" and "sp_rx" stamps of the reports judged against them.
        self.pending_setpoints     = {}
        self._setpoint_tx_lock     = threading.RLock()
        self._last_setpoint_send   = None
        # Zones already told they cannot be set during this outage, so it is said once.
        self._setpoint_refused     = set()
        # Rooms whose refused setting from Indigo's own thermostat actions has been said, so it
        # is said once per room until a setting gets through (07-12-2026, finding 70).
        self._indigo_refused       = set()
        # The last setpoint this plugin sent to each zone, and when: {zone: (setpoint, ts)}.
        # Kept after confirmation, to tell our own changes from ones made by hand.
        self._sent_log             = {}
        # Our recent commands per zone, newest last (1.18.0), and the last mode report seen per
        # zone: {zone: (mode, until, setpoint)}. Attribution is judged against these. The times
        # in these two are time.time(): they are kept in a file across a restart.
        self._sent_history         = {}
        self._attr_seen            = {}
        # Asks for a zone's mode report waiting their turn in the paced queue, and when each
        # zone was last asked about: {zone: time.monotonic()} both (finding 19).
        self._mode_asks            = {}
        self._mode_asked_at        = {}
        # Zones whose name (RQ 0004) is still to be asked for, in order. They wait their turn
        # in the same paced queue (07-12-2026, finding 97); _setpoint_tx_lock.
        self._name_asks            = []
        # The limit last said for each zone the controller holds at its own limit: {zone: (side,
        # limit)}, so it is said once (finding 79). And report values already said to be no
        # reading, so each is said once per zone (finding 74).
        self._clamps_said          = {}
        self._odd_values_said      = set()

        # Set here as well as in startup(): startup() returns early when paho is missing,
        # and the main loop reads this every pass.
        self._zone_names_requested = False
        self._mqtt_connected_before = False

        # Evohome timetables (1.13.0). One reader thread at a time; replies are handed to it
        # from the MQTT thread through a queue, and its results back to the main loop,
        # which alone writes device states.
        self._timetable_lock      = threading.Lock()
        self._timetable_replies   = queue.Queue()
        self._timetable_requested = False       # set and cleared under pending_lock
        self._timetable_wait_said = False       # a request was told it must wait
        self._timetable_last_date = ""          # local date of the last completed read
        self._timetable_date_checked = False    # the devices were asked for it, and it came back blank
        self._timetable_retry_at  = 0.0         # epoch before which a failed read is not retried
        self._timetable_tries     = ("", 0)     # (local date, failed reads that day)
        self._timetable_results   = None        # (results, failed) for the main loop; pending_lock
        self._stopping            = threading.Event()

        # Gateway online/offline monitoring
        self.gateway_online        = None   # None=unknown, True=online, False=offline
        self.gateway_alert_sent    = False  # True after offline Pushover sent; reset on restore
        self.gateway_offline_since = None   # time.time() when offline first detected; None if not offline
        self.pending_gateway_alert = None   # "restored" alert — drained by runConcurrentThread
        # Pushover alerts that could not be sent, kept to try again (main thread only).
        self.alert_outbox          = AlertOutbox()
        # A send still under way on its own thread, and the threads of sends that never
        # answered (main thread only). See _pushover_try.
        self._pushover_job         = None
        self._pushover_stuck       = []
        # Hand-overs given up on after PUSHOVER_ABANDON_SECONDS, watched in case they finish
        # after all (audit of batch B1, N4).
        self._pushover_abandoned   = []

        # Power-cycle watchdog state (prefs loaded in _read_prefs; main thread only).
        # The off/on cycle runs inside a SINGLE main-loop tick (see _power_cycle_plug) with a
        # try/finally restore, so there is no cross-tick "plug is off" state that a reload or
        # crash could strand. The daily counters are persisted so a reload can't reset the cap.
        self.wd_enabled         = False
        self.wd_plug_id         = 0      # Indigo relay device powering the gateway
        self.wd_offline_minutes = 15
        self.wd_off_seconds     = 10
        self.wd_max_cycles      = 3
        self.wd_last_cycle_ts   = 0.0    # time.time() the last cycle started (persisted)
        self.wd_cycle_day       = ""     # "YYYY-MM-DD" the daily counter belongs to (persisted)
        self.wd_cycles_today    = 0      # cycles done today, capped at wd_max_cycles (persisted)
        self.wd_gave_up_alerted = False  # one "giving up" Pushover per outage
        # A cycle only counts against wd_cycles_today once the plug has been SEEN to move.
        # These track the attempts that never happened, so an unreachable plug cannot quietly
        # eat the daily cap (19-Sep-2026).
        self.wd_no_cycle_streak  = 0     # consecutive attempts that did not cycle the plug
        self.wd_no_cycle_alerted = False # one "could not cycle" Pushover per outage
        self._wd_power_lost      = False # the last cycle left the plug off (main thread only)

        # Known zone -> Indigo device ID mapping (rebuilt from existing devs at startup)
        self.zone_devices       = {}                 # {zone_idx(int): indigo_dev_id(int)}
        self.zone_lock          = threading.Lock()   # protects zone_devices

        # MQTT connection settings (loaded from pluginPrefs in startup / closedPrefsConfigUi)
        self.broker_host        = MQTT_BROKER
        self.broker_port        = 1883
        self.broker_username    = MQTT_USERNAME
        self.broker_password    = MQTT_PASSWORD

        # Timestamp of last _mqtt_connect() call; prevents the main-loop health check
        # from triggering a reconnect before paho's async on_connect has had time to fire.
        self._last_connect_time = 0.0
        # Saving Configure with new broker settings asks the main loop to reconnect, so the
        # connecting never happens on Indigo's dialog thread (07-12-2026).
        self._reconnect_requested = False
        # When the plugin's own link to the broker went down (None while it is up), and
        # whether the one Pushover about it has gone out (main thread only).
        self._mqtt_down_since   = None
        self._broker_alerted    = False
        # Things about the broker link already said once in this spell ("start", "refused",
        # "dropped", "unreachable", "rebuild"). Cleared when the link comes back.
        self._link_said         = set()
        # Refusals already said once in this spell ("mqtt", "nogateway").
        self._refusals_said     = set()
        # Set Temporary Setpoint: the errors said per zone, and the disabled zones said,
        # each once until a call for that zone gets through (audit of B2 N7, finding 107).
        self._action_errors_said = {}
        self._timed_disabled_said = set()
        # Zones refused for an address that is not a zone number, said once per zone until
        # that zone is accepted (audit of B3, N1).
        self._zone_number_said  = set()
        # Faults in a main-loop stage already warned about: {stage: text}.
        self._pass_errors       = {}

        # Per-valve liveness + battery. Written from the MQTT callback thread and read
        # from the main thread, hence its own lock — a separate one from pending_lock so
        # a radio packet never has to wait on the zone-update drain.
        self.trv          = TrvRegistry()
        self.trv_lock     = threading.Lock()
        self.trv_stale_hours = TRV_STALE_HOURS_DEFAULT
        self.trv_report_faults = True
        # Defaulted here as well as in the pref read: _publish_trv_states runs from the
        # worker and swallows its own exceptions at DEBUG, so an attribute missing on an
        # early pass would take valve tracking out silently.
        self.trv_expect_every_zone = True
        # Last summary WRITTEN per zone, with the words written for it, so an unchanged one
        # costs no Indigo call: {zone: (summary, words)}.
        self._trv_published  = {}
        # Zones that have had valve states written, so a zone whose valves are forgotten is
        # put back to "unknown"; and the last write fault said per zone.
        self._trv_zones_written = set()
        self._trv_write_failed  = {}
        # The spells the plugin was able to hear the radio. A valve or the relay is called
        # silent only over time spent listening, never across an outage (07-12-2026).
        self._listening       = ListeningClock()
        self._trv_state_dirty = False
        self._trv_warned      = set()   # zones already warned about, so silence is said once
        self._trv_saved_at    = 0.0
        # Set in startup(); a valve cannot be called silent for a stretch nobody heard.
        self._trv_listening_since = time.time()
        # Whether Indigo accepts clearErrorState on a BATCH state write. None until the
        # first write finds out; see _write_states.
        self._batch_keeps_error = None
        # Last gatewayStatus WRITTEN per zone device ID, so an unchanged value costs no
        # Indigo call on each 5-second pass.
        self._gw_status_written = {}

        # Boiler relay. The MQTT thread records what the relay and the controller said,
        # under relay_lock; the main thread turns that into device states. The DEVICE owns
        # "when it last switched" (relayLastChanged), because it survives a restart and
        # this dict does not.
        self.relay_lock     = threading.Lock()
        # {addr: {"first": ts, "heard": ts, "level": pct|None, "level_ts": ts,
        #         "switch_ts": ts|None}}; switch_ts is a switch HEARD, both sides of it
        self.relay_heard    = {}
        self.boiler_demand  = {"heat": None, "relay": None}   # FC domain, whole percent
        self.boiler_demand_ts = {"heat": None, "relay": None}   # when each was reported

        # A zone's window state (12B0) and heat demand (3150, 0008), 1.20.0. The MQTT thread
        # records under zone_heat_lock; the main thread writes the zone states.
        self.zone_heat            = ZoneHeatRegistry()
        self.zone_heat_lock       = threading.Lock()
        self._zone_heat_dirty     = False
        self._zone_heat_saved_at  = 0.0
        self._zone_heat_published = {}      # zone -> (window, demand) last written
        self._zone_heat_failed    = {}      # zone -> last write fault said
        self._zone_heat_odd_said  = set()   # (opcode, sender class, length) said once each
        self._zone_heat_new_said  = set()   # (opcode, sender class) not proven here, said once
        self.relay_devices  = {}     # {addr: indigo_dev_id}; guarded by relay_lock
        # {relay addr: {controller addrs heard addressing it}}; only a relay our own
        # controller addresses is made a device (07-12-2026, finding 92).
        self.relay_owners   = {}
        self._relay_not_ours_said = set()   # relays said once to be someone else's
        self._relay_create_failed = {}      # {addr: {"retry": ts, "said": set of texts}}
        self._relay_written = {}     # {dev_id: last states written}, so unchanged costs nothing
        self._relay_heard_written = {}   # {dev_id: ts of the last lastHeard written}
        self._relay_warned  = set()  # dev ids already warned about as silent
        self._relay_listening_since = time.time()
        self._relay_demand_note = False   # said once that demand cannot be attributed
        self._relay_pass_error  = None    # last relay-pass fault warned about
        # Relays the user deleted, by address: never created again (1.14.0). Loaded from
        # and saved to the prefs, so a restart does not bring one back.
        self.ignored_relays     = set()
        # Burner time per relay per clock hour, for the hourly summary (1.14.0).
        # {dev_id: {"hour": datetime, "on_secs": float, "calls": int, "last": ts, "on": bool}}
        self._relay_hours       = {}

    # --------------------------------------------------------------------------

    def startup(self):
        # One summary line at the end of startup; the detail goes to DEBUG (house rule:
        # Indigo's own "Started plugin" line plus at most one of ours).
        if not PAHO_AVAILABLE:
            # Indigo installs paho-mqtt from the bundle's requirements.txt the first time the
            # plugin starts, into Contents/Packages. When that install did not finish (most
            # often no internet at the time), say how to make Indigo try again.
            sentinel = (f"{_sys.version_info.major}.{_sys.version_info.minor}"
                        f"-pip-install-log-success.txt")
            self.logger.error(
                "The paho-mqtt library is missing, so the plugin cannot run. Indigo installs it "
                "from the plugin's requirements.txt the first time the plugin starts, and that "
                "install did not complete (most often because there was no internet at the "
                "time). Reload the plugin with the internet up. If it is still missing, delete "
                f"Contents/Packages/{sentinel} inside the plugin bundle and reload again."
            )
            return

        self._read_prefs()

        # Rebuild zone_devices index from any existing Indigo devices (e.g. after restart)
        restored = 0
        for dev in indigo.devices.iter(f"self.{DEVICE_TYPE_ID}"):
            try:
                zone_idx = int(dev.address)
                with self.zone_lock:
                    self.zone_devices[zone_idx] = dev.id
                self.logger.debug(f"  Restored Zone {zone_idx}: '{dev.name}' (dev ID {dev.id})")
                restored += 1

                # Force state-list refresh BEFORE seeding (v1.2.8 snake_case ->
                # camelCase rename means existing devices need Indigo to re-read
                # the new state IDs from Devices.xml).
                try:
                    dev.stateListOrDisplayStateIdChanged()
                    dev = indigo.devices[dev.id]
                except Exception as exc:
                    self.logger.debug(f"    state list refresh failed for '{dev.name}': {exc}")

                # Seed zoneName from device name if still empty: the device name without a
                # trailing " Radiator". A zone name (0004) from the controller overwrites it
                # when one arrives, whether broadcast or asked for (_request_zone_names says
                # what is and is not known about the controller answering the ask).
                if not dev.states.get("zoneName", ""):
                    derived = dev.name
                    if derived.endswith(" Radiator"):
                        derived = derived[:-len(" Radiator")]
                    try:
                        self._write_states(dev, [{"key": "zoneName", "value": derived}])
                        self.logger.debug(f"    zoneName seeded from device name: '{derived}'")
                    except Exception as exc:
                        self.logger.warning(f"    Could not seed zoneName for '{dev.name}': {exc}")

            except (ValueError, Exception) as exc:
                self.logger.warning(f"  Could not restore zone device '{dev.name}': {exc}")

        if not self.controller_id:
            self.controller_id = self._controller_from_zone_devices()
        for dev in indigo.devices.iter(f"self.{RELAY_TYPE_ID}"):
            with self.relay_lock:
                self.relay_devices[dev.address] = dev.id
        # Silence is only meaningful once we have listened for longer than it takes.
        self._relay_listening_since = time.time()
        # Valve records are restored, but the clock that decides whether SILENCE means
        # anything starts NOW — nothing can be called silent for a stretch when this
        # plugin was not listening to it.
        self._load_trv_state()
        self._trv_listening_since = time.time()
        # Window and heat demand readings, with their times, so a restart does not blank them.
        self._load_zone_heat_state()
        # Our settings sent in the last fifteen minutes before the restart, so the controller's
        # report of one is not taken for a change made by hand (07-12-2026, finding 71).
        self._load_sent_history()
        # A room-temperature alert still open when the plugin stopped (audit of batch B1, N1).
        self._load_temp_feed_state()
        self.logger.info(
            f"RAMSES ESP ready: {restored} zone(s), broker {self.broker_host}:{self.broker_port}, "
            f"gateway {self.gateway_id or '(awaiting discovery)'}, "
            f"controller {self.controller_id or '(awaiting first message)'}"
        )
        # Note: MQTT connection is started in runConcurrentThread after a short delay.
        # Start the first-connection wait now (1.19.3), so a setting that arrives in that
        # delay waits for the broker instead of being refused and lost.
        self._first_connect_started = time.time()

        # True once the zone-name asks (RQ 0004) are queued. Set False here so the names
        # are asked for again on every start.
        self._zone_names_requested = False

    # --------------------------------------------------------------------------

    def shutdown(self):
        self._stopping.set()
        self.logger.info("RAMSES ESP Plugin shutting down")
        self._save_trv_state()
        self._save_zone_heat_state()
        self._save_sent_history()
        self._mqtt_disconnect()

    # --------------------------------------------------------------------------

    def runConcurrentThread(self):
        """Main plugin loop. Starts MQTT, drains pending zone updates every 5s.

        Each pass is wrapped so one unexpected error LOGS AND CONTINUES rather than
        killing the loop (and with it all zone updates + the watchdog). self.StopThread
        is always re-raised so the plugin still shuts down cleanly.
        """
        try:
            if not PAHO_AVAILABLE:
                # startup() has said why once. Nothing can run without paho, so wait quietly
                # for a reload rather than failing every pass.
                while True:
                    self.sleep(60)

            # Give startup() a moment to complete before connecting
            self.sleep(2)
            self._mqtt_connect()

            while True:
                try:
                    self._main_loop_pass()
                except self.StopThread:
                    raise
                except Exception as exc:
                    self.logger.error(f"[MainLoop] Unhandled error this pass, carrying on: {exc}")
                    self.sleep(MAIN_LOOP_SLEEP)

        except self.StopThread:
            pass

    def _main_loop_pass(self):
        """One pass of the main loop: drain the MQTT-callback queues, apply the updates,
        run the watchdog, then sleep. Extracted from runConcurrentThread so the loop can
        wrap it in a single try/except for per-pass failure isolation."""
        # --- Drain pending updates from MQTT callbacks ---
        with self.pending_lock:
            updates    = dict(self.pending_updates)
            self.pending_updates.clear()
            zone_names = dict(self.pending_zone_names)
            self.pending_zone_names.clear()
            new_gw_id     = self.pending_gateway_id
            self.pending_gateway_id = ""
            new_ctrl_id   = self.pending_controller_id
            self.pending_controller_id = ""
            gateway_alert = self.pending_gateway_alert
            self.pending_gateway_alert = None

        # Persist new gateway ID to prefs (must be done on main thread)
        if new_gw_id:
            self._persist_gateway_id(new_gw_id)
        if new_ctrl_id:
            self._persist_controller_id(new_ctrl_id)

        now = time.time()

        # The plugin's own link to the broker. paho reconnects by itself; this only says so
        # when it stays down, acts on a Configure save, and replaces a client that never
        # gets back (07-12-2026). It never sleeps, so the rest of the pass always runs.
        self._mqtt_watch(now)

        # A gateway that is connected but passing on nothing counts as offline, so the
        # alert and the power-cycle watchdog below act on it too.
        self._check_gateway_deaf(now)

        # Whether the radio can be heard at all, so valve and relay silence is measured
        # only over time spent listening.
        self._note_listening(now)

        # Evohome timetables: publish a finished read, then start one if it is due.
        try:
            self._apply_timetable_results(datetime.now())
            self._maybe_start_timetable_read(datetime.now())
        except Exception as exc:
            self.logger.warning(f"Timetable pass failed: {exc}")

        # Send gateway "restored" Pushover alert if queued
        if gateway_alert:
            self._send_gateway_alert(gateway_alert)

        # Send the delayed "offline" alert once GATEWAY_OFFLINE_DELAY has passed. The latch
        # is set in the same locked step that decides to send (07-12-2026): set after the
        # send, it could stick on when the gateway came back during the send, and then the
        # next outage was never alerted.
        with self.pending_lock:
            offline_since = self.gateway_offline_since
            due = (offline_since is not None and not self.gateway_alert_sent
                   and time.time() - offline_since >= GATEWAY_OFFLINE_DELAY)
            if due:
                self.gateway_alert_sent = True
        if due:
            self._send_gateway_alert("offline")

        # Power-cycle watchdog - recover a gateway that stays offline. Read again, as the
        # gateway may have come back while the alert was being sent.
        with self.pending_lock:
            offline_since = self.gateway_offline_since
        self._watchdog_tick(offline_since)

        # Try again any Pushover alert that could not be sent (no internet, say).
        self._retry_alerts(time.time())

        # Whether the gateway itself is alive, onto every zone device. Cheap: a value
        # that has not moved writes nothing.
        try:
            self._publish_gateway_status()
            self._pass_ok("gateway status")
        except Exception as exc:
            self._pass_failed("gateway status", "Gateway status update failed", exc)

        # Per-valve liveness + battery. Cheap: a summary that has not moved writes nothing.
        try:
            self._publish_trv_states()
            if self._trv_state_dirty and time.time() - self._trv_saved_at > TRV_SAVE_INTERVAL:
                self._save_trv_state()
                self._trv_saved_at = time.time()
            self._pass_ok("valves")
        except Exception as exc:
            self._pass_failed("valves", "Valve tracking update failed", exc)

        # The boiler relay. Cheap: states that have not moved write nothing.
        try:
            self._publish_relay_states()
        except Exception as exc:
            # Said once per distinct fault: a DEBUG line would hide a relay device that
            # quietly stopped updating, which is the one thing this feature exists to show.
            if str(exc) != self._relay_pass_error:
                self._relay_pass_error = str(exc)
                self.logger.warning(f"Boiler relay update failed: {exc}")

        # Whether the controller's room temperatures are arriving, onto every zone device.
        try:
            self._publish_temp_feed_state(time.time())
            self._pass_ok("temperature feed")
        except Exception as exc:
            self._pass_failed("temperature feed", "Temperature feed state update failed", exc)

        # A zone's window state and heat demand. Cheap: unchanged values write nothing.
        try:
            self._publish_zone_heat_states()
            if self._zone_heat_dirty and time.time() - self._zone_heat_saved_at > TRV_SAVE_INTERVAL:
                self._save_zone_heat_state()
                self._zone_heat_saved_at = time.time()
            self._pass_ok("zone heat")
        except Exception as exc:
            self._pass_failed("zone heat", "Window and heat demand update failed", exc)

        # Apply zone name updates (store state + auto-rename device)
        for zone_idx, name in zone_names.items():
            try:
                self._apply_zone_name_update(zone_idx, name)
            except Exception as exc:
                self.logger.error(f"Error applying name for Zone {zone_idx}: {exc}")

        for zone_idx, data in updates.items():
            try:
                # Apply setpoint/mode BEFORE temp so a same-tick temperature update's
                # hvacHeaterIsOn calc sees the new setpoint (no one-tick-stale indicator).
                # A 2349 (mode) and a 2309 (setpoint) heard in the same pass each take their
                # own path, in the order they were heard (07-12-2026, finding 81). Until then
                # the 2309's temperature stood in for the 2349's, and the 2309's own
                # confirmation step never ran.
                for apply, report in self._zone_reports(data):
                    apply(zone_idx, report)
                if "temp" in data:
                    self._apply_temp_update(zone_idx, data)
                # The broker link dropped after these readings were heard (07-12-2026): they
                # are still true, so they are applied first and the zone is then marked
                # offline. A reading heard after the drop removes the flag (_fresh_pending).
                if data.get("offline"):
                    self._apply_offline_update(zone_idx)
            except Exception as exc:
                self.logger.error(f"Error applying update for Zone {zone_idx}: {exc}")

        # Setpoints the controller has not reported back yet: resend, or give up.
        try:
            self._retry_setpoints(time.monotonic())
        except Exception as exc:
            self.logger.warning(f"Setpoint retry pass failed: {exc}")

        # --- Zone names, asked for once a start ---
        # Queue an ask (RQ 0004) for every zone once the broker is connected and the gateway
        # known. The paced queue sends them one at a time, once the controller is known too,
        # so zoneName need not wait for the controller to broadcast its names.
        if not self._zone_names_requested and self.mqtt_connected and self.gateway_id:
            if self._request_zone_names():
                self._zone_names_requested = True

        self.sleep(MAIN_LOOP_SLEEP)

    def _zone_reports(self, data):
        """The mode report (2349) and setpoint report (2309) in one zone's waiting update,
        each as a report of its own, in the order they were heard: [(apply, report)].

        The 2349's temperature waits under "mode_setpoint" and is handed to the mode path
        as its "setpoint"; the 2309's stays "setpoint" for the setpoint path. A tie, or a
        stamp missing, puts the mode report first, as before."""
        reports = []
        if "mode" in data:
            mode = {k: v for k, v in data.items()
                    if k not in ("setpoint", "sp_rx", "mode_setpoint")}
            if "mode_setpoint" in data:
                mode["setpoint"] = data["mode_setpoint"]
            reports.append((data.get("rx"), self._apply_mode_update, mode))
        if "setpoint" in data:
            setpoint = {k: v for k, v in data.items()
                        if k not in ("mode", "mode_byte", "until", "rx", "mode_setpoint")}
            reports.append((data.get("sp_rx"), self._apply_setpoint_update, setpoint))
        if len(reports) == 2 and reports[0][0] is not None and reports[1][0] is not None:
            reports.sort(key=lambda r: r[0])
        return [(apply, report) for _heard, apply, report in reports]

    def _pass_failed(self, stage, what, exc):
        """A main-loop stage failed: warn once per distinct fault, then keep it to DEBUG.

        These used to be DEBUG only, so a stage that failed on every pass (and with it the
        gateway status or valve states) went unnoticed (07-12-2026)."""
        text = f"{what}: {exc}"
        if self._pass_errors.get(stage) == text:
            self.logger.debug(text)
            return
        self._pass_errors[stage] = text
        self.logger.warning(text)

    def _pass_ok(self, stage):
        """A stage ran cleanly, so its next fault is news again."""
        self._pass_errors.pop(stage, None)

    def _listening_now(self):
        """True while the radio can really be heard: connected to the broker, subscribed to
        the gateway's radio, the gateway online and not deaf for any reason."""
        with self.pending_lock:
            online = self.gateway_online
            deaf   = self.gateway_deaf
        return bool(self.mqtt_connected and self.gateway_subscribed
                    and online is True and not deaf)

    def _note_listening(self, now):
        """Note on the listening clock whether the radio can be heard. Every pass."""
        self._listening.note(now, self._listening_now())

    # --------------------------------------------------------------------------
    # Plugin Prefs
    # --------------------------------------------------------------------------

    def validatePrefsConfigUi(self, values_dict):
        errors_dict = indigo.Dict()

        # Host and port may be left blank when IndigoSecrets.py supplies them, because
        # _read_prefs reads the file first and these fields only as a fallback. Refusing
        # a blank field there made the dialog unsaveable for anyone using the file.
        port_str = str(values_dict.get("mqtt_broker_port", "1883")).strip()
        if port_str or self._secret_broker_port() is None:
            try:
                port = int(port_str)
                if not (1 <= port <= 65535):
                    errors_dict["mqtt_broker_port"] = "Port must be between 1 and 65535"
            except ValueError:
                errors_dict["mqtt_broker_port"] = "Port must be a whole number"

        if not str(values_dict.get("mqtt_broker_host", "")).strip() and not MQTT_BROKER:
            errors_dict["mqtt_broker_host"] = (
                "Broker host is required (or set MQTT_BROKER in IndigoSecrets.py)"
            )

        # Validate and auto-correct the gateway ID field.
        # Valid format: NN:NNNNNN (e.g. "18:200002"). Empty = auto-discover.
        # If the user typed it multiple times (e.g. "18:20000218:20000218:..."),
        # try to extract the first valid segment automatically.
        raw_gw = values_dict.get("discovered_gateway_id", "").strip()
        if raw_gw:
            clean = self._sanitise_gateway_id(raw_gw)
            if clean:
                values_dict["discovered_gateway_id"] = clean
            else:
                errors_dict["discovered_gateway_id"] = (
                    "Gateway ID must be in format NN:NNNNNN (e.g. 18:200002). "
                    "Clear the field to let the plugin discover it automatically."
                )
        else:
            values_dict["discovered_gateway_id"] = ""

        # Power-cycle watchdog fields
        if values_dict.get("watchdog_enabled", False):
            plug_str = str(values_dict.get("watchdog_plug_device", "")).strip()
            if not plug_str or plug_str == "0" or not plug_str.isdigit():
                errors_dict["watchdog_plug_device"] = (
                    "Select the smart plug that powers the gateway"
                )
        for key, label, lo, hi in (
            ("watchdog_offline_minutes", "Offline minutes", 5, 1440),
            ("watchdog_off_seconds",     "Off seconds",     3, 120),
            ("watchdog_max_cycles",      "Max cycles/day",  1, 20),
        ):
            raw = str(values_dict.get(key, "")).strip()
            if raw:
                try:
                    val = int(raw)
                    if not (lo <= val <= hi):
                        errors_dict[key] = f"{label} must be between {lo} and {hi}"
                except ValueError:
                    errors_dict[key] = f"{label} must be a whole number"

        if len(errors_dict) > 0:
            return (False, values_dict, errors_dict)
        return (True, values_dict)

    def closedPrefsConfigUi(self, values_dict, user_cancelled):
        if user_cancelled:
            return

        old_broker = (self.broker_host, self.broker_port,
                      self.broker_username, self.broker_password)
        old_gw     = self.gateway_id

        kept = self._internal_values()
        self._read_prefs()
        self._put_back_internal_values(kept)

        # A new user name or password counts too (finding 135): before 07-12-2026 only the
        # host and port did, so new credentials waited for a restart.
        broker_changed = (self.broker_host, self.broker_port,
                          self.broker_username, self.broker_password) != old_broker

        if broker_changed:
            # This runs on Indigo's dialog thread. The main loop does the reconnecting on its
            # next pass, so a client is only ever made from one thread.
            self.logger.info("Broker settings changed - reconnecting MQTT")
            self._reconnect_requested = True

        if self.gateway_id != old_gw:
            self._switch_gateway(old_gw, resubscribe=not broker_changed)

    def _internal_values(self):
        """The values the plugin keeps in its own prefs, as they stand in memory now."""
        return {
            "wd_cycle_day":      self.wd_cycle_day,
            "wd_cycles_today":   self.wd_cycles_today,
            "wd_last_cycle_ts":  self.wd_last_cycle_ts,
            "controller_id":     self.controller_id,
            "ignored_relays":    set(self.ignored_relays),
            "timestamp_enabled": self.timestamp_enabled,
        }

    def _put_back_internal_values(self, kept):
        """After a Configure save, put back what the plugin wrote into its prefs while the
        dialog was open (07-12-2026, finding 104).

        The dialog hands back the values it opened with, and a save replaced the prefs with
        them: a watchdog cycle made meanwhile lost its spacing timer and its place in the
        daily count, so the plug could be cycled again at once, and a relay deleted meanwhile
        came back. These values have no field in the dialog, so memory holds the true ones."""
        self.wd_cycle_day      = kept["wd_cycle_day"]
        self.wd_cycles_today   = kept["wd_cycles_today"]
        self.wd_last_cycle_ts  = kept["wd_last_cycle_ts"]
        if kept["controller_id"]:
            self.controller_id = kept["controller_id"]
        self.ignored_relays    = kept["ignored_relays"]
        self.timestamp_enabled = kept["timestamp_enabled"]
        try:
            prefs = self.pluginPrefs
            prefs["wd_cycle_day"]     = self.wd_cycle_day
            prefs["wd_cycles_today"]  = str(self.wd_cycles_today)
            prefs["wd_last_cycle_ts"] = str(self.wd_last_cycle_ts)
            if self.controller_id:
                prefs["controller_id"] = self.controller_id
            prefs["ignoredRelays"]    = ",".join(sorted(self.ignored_relays))
            prefs["timestampEnabled"] = self.timestamp_enabled
            self.pluginPrefs = prefs
        except Exception as exc:
            self.logger.warning(f"Could not keep the plugin's own settings after Configure "
                                f"was saved: {exc}")

    def _switch_gateway(self, old_gw, resubscribe=True):
        """The gateway ID was cleared or changed in Configure (07-12-2026, finding 63).

        What was known about the old gateway is forgotten, its radio stream is dropped,
        and the presence topics are subscribed again so the broker resends the retained
        presence at once. Before this, clearing the ID left the plugin waiting for a
        presence message that never came, and every setting was refused until a restart.
        With a broker change as well, the new client does the subscribing when it connects.
        """
        with self.pending_lock:
            self.gateway_online        = None
            self.gateway_deaf          = False
            self._deaf_reason          = ""
            self.gateway_offline_since = None
            self.gateway_alert_sent    = False
            self.pending_gateway_alert = None
        self.gateway_subscribed = False
        if resubscribe and self.mqtt_connected:
            try:
                with self.mqtt_lock:
                    client = self.mqtt_client
                    if client is not None:
                        if old_gw:
                            client.unsubscribe(f"{RAMSES_ROOT}/{old_gw}/rx")
                        client.subscribe(TOPIC_INFO_WILDCARD, qos=0)
            except Exception as exc:
                self.logger.warning(f"Could not drop the old gateway's messages: {exc}")
            if self.gateway_id:
                self._resubscribe_to_gateway()
        if self.gateway_id:
            self.logger.info(f"Gateway ID changed {old_gw or '(none)'} -> {self.gateway_id}")
        else:
            self.logger.info("Gateway ID cleared - will re-discover on next MQTT message")

    # --------------------------------------------------------------------------
    # Device Lifecycle
    # --------------------------------------------------------------------------

    def deviceStartComm(self, dev):
        super(Plugin, self).deviceStartComm(dev)
        if dev.deviceTypeId == RELAY_TYPE_ID:
            self._start_relay_device(dev)
            return
        # Force Indigo to re-read Devices.xml state list. This is required
        # whenever <State> IDs in Devices.xml change (e.g. v1.2.8 snake_case
        # -> camelCase rename). Without this, existing devices keep their
        # cached state list and updateStatesOnServer() on the new state IDs
        # silently fails with "state key X not defined".
        try:
            dev.stateListOrDisplayStateIdChanged()
            dev = indigo.devices[dev.id]
        except Exception as exc:
            self.logger.debug(f"stateListOrDisplayStateIdChanged failed for '{dev.name}': {exc}")
        # Lock thermostat capabilities to heat-only on every start, with the same values as
        # the hidden defaults in Devices.xml (finding 141). replacePluginPropsOnServer() makes
        # Indigo rebuild the device's state list from the props, and a props change restarts
        # the device, so it is called only when a value differs.
        try:
            props = dev.pluginProps
            changed = False
            capability_defaults = {
                "NumTemperatureInputs":         "1",
                "NumHumidityInputs":            "0",
                "SupportsHeatSetpoint":         True,
                "SupportsCoolSetpoint":         False,
                # SupportsHvacOperationMode must be True for the hvacOperationMode state to
                # exist. With False, the state is never created and updateStatesOnServer() fails.
                # We keep mode locked to Heat in actionControlThermostat() SetHvacMode handler.
                "SupportsHvacOperationMode":    True,
                "SupportsHvacFanMode":          False,
                # ShowCoolHeatEquipmentStateUI must be True for hvacHeaterIsOn to exist.
                # This is the "flame on" indicator used by HomeKit to show active heating.
                "ShowCoolHeatEquipmentStateUI": True,
                # SupportsBatteryLevel is DELIBERATELY NOT SET HERE. Declaring it creates
                # Indigo's native batteryLevel, which is born as 0 — and 0% reads to every
                # battery sweep in the house as a flat cell. It is set in _write_trv_states
                # the moment a real reading arrives, so the native state never exists
                # holding a number nobody measured.
            }
            for key, val in capability_defaults.items():
                if props.get(key) != val:
                    props[key] = val
                    changed = True
            if changed:
                dev.replacePluginPropsOnServer(props)
                # Re-fetch: replacePluginPropsOnServer() creates new built-in thermostat
                # states (hvacOperationMode, hvacHeaterIsOn) but the local dev object is
                # stale until refreshed. Without this, updateStatesOnServer() below fails.
                dev = indigo.devices[dev.id]

            # Ensure hvacOperationMode is always Heat.
            # Indigo defaults this to Off (0) which makes HomeKit and other integrations
            # show the device as "OFF". Evohome zones are heat-only — always in Heat mode.
            self._write_states(dev, [{"key": "hvacOperationMode",
                                       "value": indigo.kHvacMode.Heat}])
        except Exception as exc:
            self.logger.warning(f"deviceStartComm: could not set thermostat props for '{dev.name}': {exc}")

        self._seed_trv_states(dev)
        # A device (re)started gets its window and heat demand written on the next pass,
        # even if the values have not moved (a re-made device starts with blank states).
        try:
            self._zone_heat_published.pop(int(dev.address), None)
        except (TypeError, ValueError):
            pass

    def _seed_trv_states(self, dev):
        """Give the valve states an honest starting value, once, without asserting.

        Indigo materialises a new Integer as 0 and a new List as an empty string, so a zone
        whose valve has never spoken would otherwise show a flat battery and a blank verdict.
        Seed the honest answer and never overwrite a real one.

        WRITTEN IN ITS OWN CALL, NOT ALONGSIDE hvacOperationMode. A single unacceptable value
        makes the server drop the WHOLE updateStatesOnServer batch — silently, with nothing in
        the plugin log or the event log — so a seed that goes wrong must not be able to take
        the thermostat mode with it. That is not hypothetical: it happened here, and the mode
        write rode in the same batch.
        """
        try:
            seed = []
            if not dev.states.get("trvStatus"):
                seed.append({"key": "trvStatus", "value": "unknown"})
            if not dev.states.get("trvBatteryWarn"):
                seed.append({"key": "trvBatteryWarn", "value": "unknown"})
            if not dev.states.get("trvSummary"):
                seed.append({"key": "trvSummary", "value": describe(None, time.time())})
            if dev.states.get("trvBattery", 0) in (0, None):
                seed.append({"key": "trvBattery", "value": TRV_BATTERY_UNKNOWN,
                             "uiValue": "unknown"})
            if seed:
                self._write_states(dev, seed)
        except Exception as exc:
            self.logger.warning(f"deviceStartComm: could not seed valve states for '{dev.name}': {exc}")

    def deviceStopComm(self, dev):
        super(Plugin, self).deviceStopComm(dev)

    @staticmethod
    def didDeviceCommPropertyChange(oldDevice, newDevice):
        """Suppress unnecessary deviceStopComm/deviceStartComm cycles.

        Zone devices are auto-discovered from RAMSES-II radio traffic and have
        no user-editable pluginProps that justify a comm restart. Returning
        False prevents Indigo from cycling comm on every internal
        replacePluginPropsOnServer write.
        """
        return False

    def deviceDeleted(self, dev):
        """Remove the device from the zone_devices index when deleted by the user."""
        if dev.deviceTypeId == RELAY_TYPE_ID:
            # Until 1.14.0 the address stayed in relay_heard, so the next pass created the
            # device again within seconds. A relay the user deletes now stays deleted.
            with self.relay_lock:
                if self.relay_devices.get(dev.address) == dev.id:
                    del self.relay_devices[dev.address]
                self.relay_heard.pop(dev.address, None)
                self.ignored_relays.add(dev.address)
            self._relay_written.pop(dev.id, None)
            self._relay_heard_written.pop(dev.id, None)
            self._relay_hours.pop(dev.id, None)
            self._save_ignored_relays()
            self.logger.info(f"Relay {dev.address} deleted. It will not be created again. "
                             f"Plugins > RAMSES ESP > Bring Back Deleted Relays undoes that.")
            return
        try:
            zone_idx = int(dev.address)
            with self.zone_lock:
                if zone_idx in self.zone_devices and self.zone_devices[zone_idx] == dev.id:
                    del self.zone_devices[zone_idx]
                    self.logger.info(f"Zone {zone_idx} device deleted from index")
        except (ValueError, Exception):
            pass

    # --------------------------------------------------------------------------
    # Thermostat Actions (built-in Indigo thermostat callback)
    # --------------------------------------------------------------------------

    def actionControlThermostat(self, action, dev):
        """
        Handle built-in Indigo thermostat actions.
        Called by Indigo for SetHeatSetpoint, Increase/DecreaseHeatSetpoint,
        and status-request actions from action groups, schedules, and triggers.
        Cool setpoint / HVAC mode / fan mode are not supported (heat-only zones).
        """
        try:
            if not dev.enabled:
                self.logger.warning(f"'{dev.name}' is disabled - ignoring thermostat action")
                return

            # These stay permanent settings (EvoHomeControl returns a change made by hand after
            # its hour). Increase and Decrease step from a setting still on its way, not only
            # from the one Evohome last reported (07-12-2026, finding 66): setpointHeat moves
            # only on the controller's report, so three quick presses stepped once.
            if action.thermostatAction == indigo.kThermostatAction.SetHeatSetpoint:
                new_sp = float(action.actionValue)
                self._indigo_setting(dev, new_sp, "set")

            elif action.thermostatAction == indigo.kThermostatAction.IncreaseHeatSetpoint:
                new_sp = self._setpoint_on_its_way(dev) + float(action.actionValue)
                self._indigo_setting(dev, new_sp, "increase")

            elif action.thermostatAction == indigo.kThermostatAction.DecreaseHeatSetpoint:
                new_sp = self._setpoint_on_its_way(dev) - float(action.actionValue)
                self._indigo_setting(dev, new_sp, "decrease")

            elif action.thermostatAction == indigo.kThermostatAction.SetHvacMode:
                # Evohome zones are heat-only — ignore Off/Cool requests and lock to Heat.
                # HomeKit (and other integrations) may send SetHvacMode(Off) when the user
                # taps the thermostat off. We silently re-assert Heat so the zone stays on.
                requested = action.actionValue
                if requested != indigo.kHvacMode.Heat:
                    self.logger.info(
                        f"'{dev.name}' SetHvacMode({requested}) ignored "
                        f"- Evohome zones are heat-only; mode stays Heat"
                    )
                try:
                    self._write_states(dev, [
                        {"key": "hvacOperationMode", "value": indigo.kHvacMode.Heat},
                    ])
                except Exception as exc:
                    self.logger.warning(
                        f"Could not re-assert Heat mode for '{dev.name}': {exc}"
                    )

            elif action.thermostatAction in (
                indigo.kThermostatAction.RequestStatusAll,
                indigo.kThermostatAction.RequestSetpoints,
                indigo.kThermostatAction.RequestTemperatures,
                indigo.kThermostatAction.RequestMode,
                indigo.kThermostatAction.RequestEquipmentState,
            ):
                # Trigger an immediate zone refresh via RQ 30C9
                self.action_request_zone_update(action)

            else:
                # Cool setpoint / fan mode not applicable to Evohome heat zones
                if self.debug:
                    self.logger.debug(
                        f"'{dev.name}' thermostat action {action.thermostatAction} "
                        f"not supported (heat-only Evohome zone)"
                    )

        except Exception as exc:
            self.logger.error(f"Error in actionControlThermostat for '{dev.name}': {exc}")

    def _setpoint_on_its_way(self, dev):
        """The setting a step starts from: one still on its way to Evohome for this zone,
        else the one Evohome last reported."""
        try:
            zone_idx = int(dev.address)
        except (TypeError, ValueError):
            return dev.heatSetpoint
        with self.pending_lock:
            rec = self.pending_setpoints.get(zone_idx)
            if rec:
                return rec["sp"]
        return dev.heatSetpoint

    def _indigo_setting(self, dev, setpoint_c, action_str):
        """A setting from Indigo's own thermostat actions (the client, the Home app, an
        action group, EvoHomeControl's permanent settings). Indigo gives such an action no
        way to hand back a refusal, so one is said here, as a WARNING naming the room, the
        temperature and the reason, once per room until a setting gets through (07-12-2026,
        finding 70). A refused setting is never recorded as sent."""
        ok, reason = self._validate_and_publish_setpoint(dev, setpoint_c, action_str,
                                                         say_refusal=False)
        if ok:
            return
        text = (f"'{dev.name}' was not set to {round(float(setpoint_c), 1):g} degrees, because "
                f"{REFUSAL_WORDS.get(reason, reason)}. Nothing was sent to Evohome.")
        if reason == NO_ZONE_NUMBER:
            # Said once per device, shared with the timed action and re-armed only when
            # that zone is accepted. _indigo_refused is cleared by any accepted zone, so one
            # bad zone among good ones would warn on every call (07-12-2026, audit N2).
            if dev.id in self._zone_number_said:
                self.logger.debug(text)
                return
            self._zone_number_said.add(dev.id)
            self.logger.warning(text)
            return
        if dev.id in self._indigo_refused:
            self.logger.debug(text)
            return
        self._indigo_refused.add(dev.id)
        self.logger.warning(text)

    def _validate_and_publish_setpoint(self, dev, setpoint_c, action_str, until=None,
                                       say_refusal=True):
        """
        Clamp setpoint to valid range and publish a W 2349 override: temporary when
        `until` is given, else permanent.

        Returns (True, "") once the command is accepted for paced delivery, or (False, reason)
        when it was refused and never sent (1.18.0), so a caller can tell the two apart.
        With say_refusal False the caller says a refusal itself, and this logs it at DEBUG.

        setpointHeat is NOT written here. Until 1.11.0 it was written the moment the
        command left, so a command lost on the radio - or sent while the gateway was
        offline - still showed as set, and anything reading setpointHeat (EvoHomeControl
        decides whether to send by it) believed it. The state now changes only when the
        controller reports the new value; _retry_setpoints resends meanwhile.
        """
        # A device with no zone number is refused, not raised on (finding 107): a script
        # can hand Set Temporary Setpoint any device.
        try:
            zone_idx = int(str(dev.address).strip())
        except (TypeError, ValueError):
            zone_idx = -1
        if not 0 <= zone_idx < MAX_ZONES:
            # Keyed on the device, not the kind: an accepted zone clears the kinds, and one
            # bad zone among good ones then warned on every call.
            first = dev.id not in self._zone_number_said
            if say_refusal:
                self._zone_number_said.add(dev.id)
            text = (f"Cannot {action_str} setpoint for '{dev.name}' - its address "
                    f"'{dev.address}' is not an Evohome zone number (0 to {MAX_ZONES - 1})")
            if say_refusal and first:
                self.logger.warning(text)
            else:
                self.logger.debug(text)
            return False, NO_ZONE_NUMBER
        self._zone_number_said.discard(dev.id)
        # float() takes "nan" and "inf", and the bounding below would make a real setting of
        # 8 or 35 degrees out of either.
        setpoint_c = float(setpoint_c)
        if not math.isfinite(setpoint_c):
            self._say_refusal(
                "notanumber",
                f"Cannot {action_str} setpoint for '{dev.name}' - '{setpoint_c}' is not a "
                f"number", say=say_refusal)
            return False, NOT_A_TEMPERATURE
        # The same words as the paced queue uses when it is held, so the two cannot drift.
        why = self._gateway_unusable()
        if why:
            zone_key = dev.id
            if say_refusal and zone_key not in self._setpoint_refused:
                self._setpoint_refused.add(zone_key)
                self.logger.error(
                    f"Cannot {action_str} setpoint for '{dev.name}' - {why}, so Evohome "
                    f"would never receive it"
                )
            else:
                self.logger.debug(f"Cannot {action_str} setpoint for '{dev.name}' - {why}")
            return False, why
        self._setpoint_refused.clear()
        # These two refusals are said once per spell, as a warning (07-12-2026, findings 109
        # and 121). EvoHomeControl sends a setting for every room each cycle, so an ERROR on
        # every call filled the log while the broker was away.
        if not self._wait_for_first_connect():
            self._say_refusal(
                "mqtt",
                f"Cannot {action_str} setpoint for '{dev.name}' - the plugin is not connected "
                f"to its MQTT broker", say=say_refusal)
            return False, "MQTT is not connected"
        # No Pushover for a gateway never found (decided 07-12-2026, audit of batch B1, N8):
        # the ID is kept in the prefs once found, so this happens only on a fresh install or
        # after the ID is cleared in Configure, with someone at the Mac setting it up. A
        # gateway lost later has the offline alerts.
        if not self.gateway_id:
            self._say_refusal(
                "nogateway",
                f"Cannot {action_str} setpoint for '{dev.name}' - the gateway has not been "
                f"found yet", say=say_refusal)
            return False, "the gateway has not been found yet"

        setpoint_c = round(max(SETPOINT_MIN_C, min(setpoint_c, SETPOINT_MAX_C)), 2)
        accepted   = self._queue_setpoint(zone_idx, setpoint_c, until)
        if not accepted:
            return False, "the command could not be queued for the gateway"
        self._refusals_said.clear()
        self._indigo_refused.clear()

        # Debug only: the EvoHome script already logs the room action at INFO level.
        # Suppress at INFO to keep the Indigo event log clean during normal operation.
        self.logger.debug(
            f"'{dev.name}' (Zone {zone_idx}) setpoint {action_str} -> {setpoint_c:.1f} degC"
        )
        return True, ""

    def _say_refusal(self, kind, text, say=True):
        """A refused setting: a WARNING the first time in a spell, DEBUG after that. With
        say False the caller says it, so it is DEBUG here and does not count."""
        if not say or kind in self._refusals_said:
            self.logger.debug(text)
            return
        self._refusals_said.add(kind)
        self.logger.warning(text)

    # --------------------------------------------------------------------------
    # Custom Actions (defined in Actions.xml)
    # --------------------------------------------------------------------------

    def action_set_temporary_setpoint(self, plugin_action, dev=None, callerWaitingForResult=None):
        """Set a zone's temperature for a number of minutes, after which Evohome puts the
        zone back on its own timetable by itself.

        For an automation (EvoHomeControl renews it each hour) this is the safe way to
        hold a setpoint: if Indigo, this plugin or the automation stops, the house goes
        back to the timetable instead of holding the last command for ever, which is what
        a permanent override does. Call with executeAction("setTemporarySetpoint",
        deviceId=<zone>, props={"setpoint": "20.5", "minutes": "120"}) - the deviceId is
        required, as for any device action.

        Returns {"accepted": bool, "reason": str} (1.18.0). executeAction hands that back
        to a caller that waits, so EvoHomeControl can tell a refused command from a sent
        one; "accepted" means queued for paced delivery, not that the controller took it.
        An error inside it is answered the same way, as a refusal with the fixed reason
        ACTION_ERROR_REASON (07-12-2026, finding 69 and audit of batch B2, N7); the room,
        the error and its traceback go in an ERROR line, once per zone and error until a
        call for that zone gets through. It never reaches the caller as an exception.

        It checks the device as Indigo's own thermostat actions are checked (finding 107):
        deviceFilter limits only the dialog, so a script can pass any device. A device that
        is not one of our zones, a disabled zone and one with no zone number are refused.
        """
        def refused(reason):
            return {"accepted": False, "reason": reason}
        if dev is None:
            try:
                dev = indigo.devices[int(plugin_action.deviceId)]
            except Exception:
                self.logger.error("Set Temporary Setpoint: no zone device given")
                return refused("no zone device was given")
        try:
            if dev.deviceTypeId != DEVICE_TYPE_ID:
                self.logger.error(f"Set Temporary Setpoint: '{dev.name}' is not a RAMSES ESP "
                                  f"zone, so nothing was sent")
                return refused("the device is not a RAMSES ESP zone")
            if not dev.enabled:
                text = (f"'{dev.name}' is disabled in Indigo, so Set Temporary Setpoint was "
                        f"ignored for it")
                if dev.id in self._timed_disabled_said:
                    self.logger.debug(text)
                else:
                    self._timed_disabled_said.add(dev.id)
                    self.logger.warning(text)
                return refused("the zone is disabled")
            props = plugin_action.props or {}
            try:
                setpoint_c = float(str(props.get("setpoint", "")).strip())
                if not math.isfinite(setpoint_c):
                    raise ValueError("not a finite number")
            except (ValueError, TypeError):
                self.logger.error(f"Set Temporary Setpoint for '{dev.name}': the setpoint "
                                  f"'{props.get('setpoint', '')}' is not a number")
                return refused(NOT_A_TEMPERATURE)
            # An end time ("YYYY-MM-DD HH:MM") wins over a length (1.15.0). PROVEN LIVE
            # 29-09-2026: the controller accepts an end weeks or months ahead (14 Oct and
            # 1 June 2027 were both echoed back unchanged), which lets a seasonal hold run
            # out by itself on the day heating is due back.
            end_text = str(props.get("until", "") or "").strip()
            if end_text:
                try:
                    until = datetime.strptime(end_text[:16], "%Y-%m-%d %H:%M")
                except ValueError:
                    self.logger.error(f"Set Temporary Setpoint for '{dev.name}': the end time "
                                      f"'{end_text}' is not YYYY-MM-DD HH:MM")
                    return refused("the end time is not YYYY-MM-DD HH:MM")
                # Checked as real moments (07-12-2026, finding 73): in the hour the clocks
                # go back, a wall-clock end names the coming one of its two moments.
                now_epoch = time.time()
                until = self._coming_wall_time(until, now_epoch)
                if not (now_epoch < until.timestamp()
                        <= now_epoch + TEMP_OVERRIDE_MAX_DAYS * 86400):
                    self.logger.error(f"Set Temporary Setpoint for '{dev.name}': the end time "
                                      f"{end_text} must be in the next {TEMP_OVERRIDE_MAX_DAYS} days")
                    return refused(f"the end time must be in the next {TEMP_OVERRIDE_MAX_DAYS} days")
            else:
                try:
                    minutes = int(float(str(props.get("minutes", TEMP_OVERRIDE_DEFAULT_MINUTES)).strip()))
                except (ValueError, TypeError):
                    minutes = TEMP_OVERRIDE_DEFAULT_MINUTES
                minutes = max(TEMP_OVERRIDE_MIN_MINUTES, min(minutes, TEMP_OVERRIDE_MAX_MINUTES))
                until = self._end_after_minutes(time.time(), minutes)
            ok, reason = self._validate_and_publish_setpoint(dev, setpoint_c, "set", until=until)
            if ok:
                self._timed_disabled_said.discard(dev.id)
                self._action_errors_said.pop(dev.id, None)
            return {"accepted": bool(ok), "reason": reason}
        except Exception as exc:
            name = getattr(dev, "name", "a zone")
            said = self._action_errors_said.setdefault(getattr(dev, "id", None), set())
            if str(exc) in said:
                self.logger.debug(f"Set Temporary Setpoint for '{name}' hit the same error "
                                  f"again: {exc}")
            else:
                if len(said) >= 20:
                    said.clear()          # an error whose text never repeats: keep it bounded
                said.add(str(exc))
                self.logger.error(f"Set Temporary Setpoint for '{name}' hit an error, so "
                                  f"nothing was sent: {exc}\n{traceback.format_exc().rstrip()}")
            return refused(ACTION_ERROR_REASON)

    @staticmethod
    def _end_after_minutes(now_epoch, minutes):
        """The local wall-clock end of a setting that lasts `minutes` from `now_epoch`,
        rounded UP to the next whole minute (the wire carries whole minutes).

        Counted in real seconds and only then turned into house time (1.18.0). Adding
        minutes to the wall clock instead gave a two-hour setting started at 00:30 on the
        night the clocks go back 181 minutes, and 61 on the night they go forward.

        An end in the hour the clocks go back carries fold=1 when it is the second of that
        hour's two readings, so .timestamp() gives the real moment, and the plugin's own
        checks compare it that way (07-12-2026, finding 73). The radio frame has no room for
        it: the controller is sent the wall-clock reading alone."""
        end = (int(now_epoch // 60) + minutes + 1) * 60
        return datetime.fromtimestamp(end)

    @staticmethod
    def _coming_wall_time(when, now_epoch):
        """The coming moment a local wall-clock reading names. On the night the clocks go
        back each reading in that hour happens twice; once the first has passed, the second
        is the one meant (07-12-2026, finding 73). Every other reading names one moment."""
        first, second = when.replace(fold=0), when.replace(fold=1)
        if first.timestamp() <= now_epoch < second.timestamp():
            return second
        return first

    # --------------------------------------------------------------------------
    # Evohome timetables (1.13.0)
    # --------------------------------------------------------------------------

    def action_read_timetables(self, plugin_action=None):
        """Read every zone's timetable from the controller now, in the background.

        What it says matches what happens (07-12-2026, finding 139). It used to promise a
        result within about a minute even while no read could start, and a request made
        during a read started a second full read straight after the first. A request made
        during a read is now left to that read, and a request that has to wait says why and
        is read once the gateway can carry it."""
        reason = self._timetable_blocker()
        with self.pending_lock:
            running = self._timetable_lock.locked()
            if not running:
                self._timetable_requested = True
                self._timetable_wait_said = bool(reason)
        if running:
            self.logger.info("The Evohome timetables are being read already. Each room's "
                             "Timetable state updates when that read finishes.")
        elif reason:
            self.logger.info(f"The Evohome timetables cannot be read now, because {reason}. "
                             f"The plugin reads them as soon as it can, and says so here "
                             f"when it starts.")
        else:
            self.logger.info("Reading the Evohome timetables now. Each room's Timetable state "
                             "updates within about a minute.")

    def _timetable_blocker(self):
        """Why the timetables cannot be read now, in words, or "" when they can. The same
        checks as the read itself, so a request is told the truth (finding 139)."""
        if not self.mqtt_connected:
            return "the plugin is not connected to its MQTT broker"
        if not self.gateway_id:
            return "the gateway has not been found yet"
        unusable = self._gateway_unusable()
        if unusable:
            return unusable
        with self.pending_lock:
            online = self.gateway_online
        if online is not True:
            return "the gateway has not said it is online yet"
        if not self.gateway_subscribed:
            return "the plugin is not listening to the gateway yet"
        if not self.controller_id:
            return "the Evohome controller has not been heard yet"
        return ""

    def menuReadTimetables(self, valuesDict=None, typeId=None):
        self.action_read_timetables()
        return True

    def _note_timetable_reply(self, fields, payload_hex):
        """MQTT thread: hand a timetable fragment from OUR controller to the reader."""
        if not self._timetable_lock.locked():
            return
        if not self._zone_frame_controller(fields):
            return
        parsed = timetable.parse_reply(payload_hex)
        if parsed:
            self._timetable_replies.put(parsed)

    def _timetable_last_read_date(self):
        """The oldest local date a zone device says its timetable was read, "" when any zone
        has never been read. Used after a restart, when the day's failed tries are lost.

        It used to be the newest date (07-12-2026, finding 96): with eleven rooms read today
        and one failed, a restart took today as done and the failed room waited until the
        next morning, though the plugin had said it would try again in an hour."""
        oldest = None
        with self.zone_lock:
            dev_ids = list(self.zone_devices.values())
        for dev_id in dev_ids:
            try:
                stamp = str(indigo.devices[dev_id].states.get("timetableRead", "") or "")
            except Exception:
                continue
            day = stamp[:10]
            oldest = day if oldest is None else min(oldest, day)
        return oldest or ""

    @staticmethod
    def _timetable_due(now, last_date, requested, listening_for, retry_at=0.0, now_epoch=None):
        """Whether to start a read: on request, once a day at or after 03:15, or soon
        after the very first start when nothing has ever been read. After a failed read,
        not before `retry_at` (1.18.0): a failure used to start the whole read again on
        the next pass, all day."""
        if requested:
            return True
        if retry_at and (time.time() if now_epoch is None else now_epoch) < retry_at:
            return False
        if not last_date:
            return listening_for >= TIMETABLE_STARTUP_WAIT
        today = now.strftime("%Y-%m-%d")
        return last_date != today and now.hour * 60 + now.minute >= TIMETABLE_READ_MINUTE

    def _maybe_start_timetable_read(self, now):
        if self._timetable_lock.locked():
            return
        reason = self._timetable_blocker()
        if reason:
            with self.pending_lock:
                say = self._timetable_requested and not self._timetable_wait_said
                if say:
                    self._timetable_wait_said = True
            if say:
                self.logger.info(f"The Evohome timetables asked for cannot be read yet, "
                                 f"because {reason}. The plugin reads them as soon as it can.")
            return
        if not self._timetable_last_date and not self._timetable_date_checked:
            # A blank answer (a zone never read) is kept until a read result arrives, so the
            # devices are asked once, not on every 5 second pass (audit of B3, N2).
            self._timetable_last_date    = self._timetable_last_read_date()
            self._timetable_date_checked = not self._timetable_last_date
        with self.pending_lock:
            requested = self._timetable_requested
        if not self._timetable_due(now, self._timetable_last_date, requested,
                                   time.time() - self._rx_listen_since,
                                   retry_at=self._timetable_retry_at, now_epoch=time.time()):
            return
        # Take the lock and clear the request together, so a request made from now on is
        # seen as made during this read (finding 139).
        with self.pending_lock:
            if not self._timetable_lock.acquire(blocking=False):
                return
            self._timetable_requested = False
            waited, self._timetable_wait_said = self._timetable_wait_said, False
        if waited:
            self.logger.info("The Evohome timetables asked for earlier are being read now. "
                             "Each room's Timetable state updates within about a minute.")
        with self.zone_lock:
            zones = sorted(self.zone_devices)
        threading.Thread(target=self._read_timetables_worker, args=(zones,),
                         name="RAMSES-timetables", daemon=True).start()

    def _publish_raw(self, msg_str):
        """Send one RAMSES line through the gateway. True once paho has queued it."""
        with self.mqtt_lock:
            if self.mqtt_client is None or not self.mqtt_connected:
                return False
            info = self.mqtt_client.publish(self._gateway_tx_topic(),
                                            json.dumps({"msg": msg_str}), qos=0)
        rc = getattr(info, "rc", 0)
        return not (isinstance(rc, int) and rc != 0)

    def _ask_timetable_fragment(self, zone, frag, total):
        """One fragment of one zone, with retries; the (total, data) reply or None."""
        gw = self.gateway_id.replace("-", ":")
        msg = (f"RQ --- {gw} {self.controller_id} --:------ 0404 007 "
               f"{timetable.build_request(zone, frag, total)}")
        for _ in range(TIMETABLE_ASK_TRIES):
            if self._stopping.is_set():
                return None
            if not self._publish_raw(msg):
                return None
            deadline = time.time() + TIMETABLE_ASK_TIMEOUT
            while True:
                left = deadline - time.time()
                if left <= 0:
                    break
                try:
                    r_zone, r_frag, r_total, data = self._timetable_replies.get(timeout=left)
                except queue.Empty:
                    break
                if (r_zone, r_frag) == (zone, frag):
                    return r_total, data
            time.sleep(TIMETABLE_ASK_GAP)
        return None

    def _read_one_timetable(self, zone):
        first = self._ask_timetable_fragment(zone, 1, 0)
        if first is None:
            return None
        total, data = first
        fragments = [data]
        for frag in range(2, total + 1):
            time.sleep(TIMETABLE_ASK_GAP)
            nxt = self._ask_timetable_fragment(zone, frag, total)
            if nxt is None:
                return None
            fragments.append(nxt[1])
        try:
            return timetable.decode(fragments)
        except ValueError as exc:
            self.logger.debug(f"Timetable for zone {zone} could not be decoded: {exc}")
            return None

    def _read_timetables_worker(self, zones):
        """Background thread: read each zone in turn. Touches no Indigo device; the main
        loop publishes what it finds.

        Any error counts as a failed read and backs off like one (07-12-2026, finding 95).
        An error other than a decode error used to post no result, so the whole read started
        again on the next pass, all day. Only a decode error is called one now: an error
        while sending used to be logged as a decode error too."""
        results, failed, first_error = {}, [], ""
        try:
            while not self._timetable_replies.empty():
                self._timetable_replies.get_nowait()
            for zone in zones:
                if self._stopping.is_set():
                    return
                try:
                    week = self._read_one_timetable(zone)
                except Exception as exc:
                    first_error = first_error or f"zone {zone}: {exc}"
                    week = None
                if week is None:
                    failed.append(zone)
                else:
                    results[zone] = week
                time.sleep(TIMETABLE_ASK_GAP)
        except Exception as exc:
            first_error = first_error or str(exc)
            failed = [z for z in zones if z not in results]
        finally:
            try:
                if first_error:
                    self.logger.warning(f"Reading the Evohome timetables hit an error, so "
                                        f"what it could not read is tried again later: "
                                        f"{first_error}")
                if not self._stopping.is_set():
                    with self.pending_lock:
                        self._timetable_results = (results, failed)
            finally:
                self._timetable_lock.release()

    def _apply_timetable_results(self, now):
        """Main thread: write what the reader found to the zone devices."""
        with self.pending_lock:
            done, self._timetable_results = self._timetable_results, None
        if done is None:
            return
        self._timetable_date_checked = False
        results, failed = done
        stamp = now.strftime("%Y-%m-%d %H:%M")
        changed = []
        for zone, week in results.items():
            dev = self._find_zone_device(zone)
            if dev is None:
                continue
            data = timetable.to_json(week)
            before = str(dev.states.get("timetableData", "") or "")
            try:
                self._write_states(dev, [
                    {"key": "timetable",     "value": timetable.describe(week)},
                    {"key": "timetableData", "value": data},
                    {"key": "timetableRead", "value": stamp},
                ])
            except Exception as exc:
                self.logger.warning(f"Could not store the timetable for '{dev.name}': {exc}")
                continue
            if before and before != data:
                changed.append(dev.name)
                self.logger.info(f"The Evohome timetable for '{dev.name}' has changed. "
                                 f"It is now: {timetable.describe(week)}")
        if failed:
            names = []
            for zone in failed:
                dev = self._find_zone_device(zone)
                names.append(f"'{dev.name}'" if dev is not None else f"zone {zone}")
            joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
            today = now.strftime("%Y-%m-%d")
            day, tries = self._timetable_tries
            tries = tries + 1 if day == today else 1
            self._timetable_tries = (today, tries)
            if tries >= TIMETABLE_TRIES_A_DAY:
                self._timetable_last_date = today
                self._timetable_retry_at  = 0.0
                when = "tomorrow"
            else:
                self._timetable_retry_at = time.time() + TIMETABLE_RETRY_SECONDS
                when = f"in {TIMETABLE_RETRY_SECONDS // 3600} hour{'s' if TIMETABLE_RETRY_SECONDS >= 7200 else ''}"
            self.logger.warning(f"Could not read the Evohome timetable for {joined}. "
                                f"The plugin tries again {when}.")
        else:
            self._timetable_last_date = now.strftime("%Y-%m-%d")
            self._timetable_retry_at  = 0.0
            self._timetable_tries     = ("", 0)
        self.logger.debug(f"Read {len(results)} Evohome timetable(s); "
                          f"{len(changed)} changed, {len(failed)} could not be read")

    def action_request_zone_update(self, plugin_action=None):
        """Ask the controller for a temperature now (RQ 30C9).

        It answers with zone 00 only; all zones come in its own broadcast every
        three minutes.

        Says "Zone update requested" only once the broker has taken the request
        (07-12-2026, finding 98). The line used to follow the send whether or not anything
        went out. The controller asked is the plugin's own, as for every other send; a zone
        device's record of it is the fallback."""
        controller_id = str(self.controller_id or "")
        if not controller_id.startswith("01:"):
            controller_id = ""
            with self.zone_lock:
                dev_ids = list(self.zone_devices.values())
            for dev_id in dev_ids:
                try:
                    cid = str(indigo.devices[dev_id].states.get("zoneControllerId", "") or "")
                except Exception:
                    continue
                if cid.startswith("01:"):
                    controller_id = cid
                    break
        if not self.mqtt_connected:
            why = "the plugin is not connected to its MQTT broker"
        elif not self.gateway_id:
            why = "the gateway has not been found yet"
        elif not controller_id:
            why = "the Evohome controller has not been heard yet"
        else:
            why = self._gateway_unusable()
        if why:
            self.logger.warning(f"Could not ask Evohome for fresh zone temperatures, "
                                f"because {why}.")
            return
        gw_addr = self.gateway_id.replace("-", ":")
        msg_str = f"RQ --- {gw_addr} {controller_id} --:------ 30C9 001 00"
        try:
            sent = self._publish_raw(msg_str)
        except Exception as exc:
            self.logger.warning(f"Could not ask Evohome for fresh zone temperatures: {exc}")
            return
        if sent:
            self.logger.info(f"Zone update requested via {self._gateway_tx_topic()}: {msg_str}")
        else:
            self.logger.warning("Could not ask Evohome for fresh zone temperatures, because "
                                "the MQTT broker did not take the request.")

    # --------------------------------------------------------------------------
    # MQTT Client Management
    # --------------------------------------------------------------------------

    def _mqtt_watch(self, now):
        """Look after the plugin's own link to the broker, once a pass. Main thread only.

        paho reconnects by itself (reconnect_delay_set in _mqtt_connect), so a dropped link
        is left to it. Until 07-12-2026 the main loop tore the client down and slept a whole
        minute each time, so nothing else ran (07-12-2026, finding 10). This acts on a
        Configure save, makes a client when there is none, replaces one that has not got
        back for MQTT_REBUILD_SECONDS, and sends one Pushover when the link stays down for
        BROKER_ALERT_SECONDS and one when it is back. It never sleeps."""
        if self._reconnect_requested:
            # Asked for by closedPrefsConfigUi, which runs on Indigo's dialog thread.
            self._reconnect_requested = False
            self._mqtt_disconnect()
            self._last_connect_time = now
            self._mqtt_connect()
            return

        if self.mqtt_connected:
            if self._mqtt_down_since is not None and self._broker_alerted:
                gone = duration_words(now - self._mqtt_down_since)
                self.logger.info(f"The MQTT broker is reachable again after {gone}")
                self._send_pushover(
                    "broker", "Broker", TITLE_BROKER_BACK,
                    f"The heating plugin is connected to its MQTT broker again after {gone}, "
                    f"so radiator changes can reach Evohome as normal.",
                    "0", kind=KIND_RESTORED)
            self._mqtt_down_since = None
            self._broker_alerted  = False
            return

        if self._mqtt_down_since is None:
            self._mqtt_down_since = now
        down_for = now - self._mqtt_down_since
        # With no broker set up at all, the start-up error has said so already. There is no
        # broker to have lost, so no alert.
        if (down_for >= BROKER_ALERT_SECONDS and not self._broker_alerted
                and self.broker_host):
            self._broker_alerted = True
            gone = duration_words(down_for)
            self.logger.warning(
                f"The plugin has not been able to reach its MQTT broker at "
                f"{self.broker_host}:{self.broker_port} for {gone}. Settings sent to the "
                f"radiators are refused until it is back")
            self._send_pushover(
                "broker", "Broker", TITLE_BROKER_LOST,
                f"The heating plugin has not been able to reach its MQTT broker for {gone}, "
                f"so no radiator changes can reach Evohome until it is back.",
                "1", kind=KIND_OFFLINE)

        with self.mqtt_lock:
            client = self.mqtt_client
        if client is None:
            # No client at all: the first connection failed before paho could take over.
            if now - self._last_connect_time >= MQTT_RECONNECT_DELAY:
                self._mqtt_connect()
            return
        if (down_for >= MQTT_REBUILD_SECONDS
                and now - self._last_connect_time >= MQTT_REBUILD_SECONDS):
            line = (f"The MQTT link has been down for {duration_words(down_for)}, so a fresh "
                    f"connection to {self.broker_host}:{self.broker_port} is being made")
            if "rebuild" in self._link_said:
                self.logger.debug(line)
            else:
                self._link_said.add("rebuild")
                self.logger.info(line)
            self._mqtt_connect()

    def _mqtt_connect(self):
        """Create a paho client and start it connecting. Never blocks: connect_async hands
        the connecting, and every reconnect after a drop, to paho's own thread. Called from
        the main loop only (07-12-2026), so two clients are never made at once."""
        if not PAHO_AVAILABLE:
            return

        client = None
        try:
            # Cleanly stop any existing client first. loop_stop() waits for paho's thread,
            # and that thread can itself be waiting for mqtt_lock (_resubscribe_to_gateway on
            # first discovery), so the lock is released before stopping - holding it across
            # loop_stop() could freeze the plugin (1.14.0).
            with self.mqtt_lock:
                old_client = self.mqtt_client
                self.mqtt_client = None
                self.mqtt_connected = False
            if old_client is not None:
                try:
                    old_client.loop_stop()
                    old_client.disconnect()
                except Exception:
                    pass

            # A random part, so two clients made in the same second never share an id. A
            # broker drops the older of two connections with the same id (finding 62).
            client_id = f"indigo-ramses-esp-{uuid.uuid4().hex[:12]}"

            # paho 2.x (v1.5.0): callback_api_version is a REQUIRED first
            # positional — omit it and 2.x raises, so the gateway never connects.
            # VERSION2 also changes the connect/disconnect callback signatures;
            # see _on_connect / _on_disconnect below. clean_session stays valid
            # because the default protocol is still MQTTv311.
            client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id=client_id,
                clean_session=True,
                userdata=None
            )

            client.on_connect      = self._on_connect
            client.on_disconnect   = self._on_disconnect
            client.on_message      = self._on_message
            client.on_connect_fail = self._on_connect_fail
            # paho waits 1 s after a drop, doubling up to this, before each new attempt.
            client.reconnect_delay_set(min_delay=1, max_delay=MQTT_RECONNECT_DELAY)

            if self.broker_username:
                client.username_pw_set(
                    username=self.broker_username,
                    password=self.broker_password
                )

            self._last_connect_time = time.time()
            if getattr(self, "_first_connect_started", None) is None:
                self._first_connect_started = self._last_connect_time
            self.logger.debug(f"Connecting to MQTT broker {self.broker_host}:{self.broker_port}")
            # In place before paho's thread starts, so its first callback finds this client
            # current and not stale (finding 61).
            with self.mqtt_lock:
                self.mqtt_client = client
            client.connect_async(
                host=self.broker_host,
                port=self.broker_port,
                keepalive=MQTT_KEEPALIVE
            )
            client.loop_start()

        except Exception as exc:
            with self.mqtt_lock:
                if client is not None and self.mqtt_client is client:
                    self.mqtt_client = None
                self.mqtt_connected = False
            line = f"MQTT connection failed: {exc}"
            if "start" in self._link_said:
                self.logger.debug(line)
            else:
                self._link_said.add("start")
                self.logger.error(line)

    def _wait_for_first_connect(self, now=None, pause=None):
        """True when the broker is connected. In the first MQTT_START_GRACE_SECONDS after
        the first connection was started, wait for it: EvoHomeControl sends its first
        settings within a tenth of a second of this plugin saying it is ready, and until
        1.19.1 those were refused and lost because paho had not yet reported the
        connection. The wait is measured from the start of the connection, not from each
        call, so a broker that is down costs every caller together at most the grace.
        From 1.19.3 startup() starts that clock when it logs "ready", so the wait also
        covers the 2 s before runConcurrentThread opens the connection.

        time.sleep is looked up when the wait runs, not when the method is defined, so a
        test of a setting's own path can stand in for it (07-12-2026, finding 122)."""
        if self.mqtt_connected:
            return True
        started = getattr(self, "_first_connect_started", None)
        if started is None:
            return False
        deadline = started + MQTT_START_GRACE_SECONDS
        clock = time.time if now is None else now
        pause = time.sleep if pause is None else pause
        while not self.mqtt_connected and clock() < deadline:
            pause(0.05)
        return bool(self.mqtt_connected)

    def _mqtt_disconnect(self):
        """Gracefully stop the paho client."""
        try:
            with self.mqtt_lock:
                old_client = self.mqtt_client
                self.mqtt_client = None
                self.mqtt_connected = False
            if old_client is not None:
                old_client.loop_stop()      # outside the lock - see _mqtt_connect
                old_client.disconnect()
            self.logger.debug("MQTT client disconnected")
        except Exception as exc:
            self.logger.warning(f"Error during MQTT disconnect: {exc}")

    # --------------------------------------------------------------------------
    # MQTT Callbacks (run on paho's background thread - NO Indigo API calls here)
    # --------------------------------------------------------------------------

    def _stale_client(self, client):
        """True for a callback from a client that has since been replaced. paho's thread
        for an old client can still call back after the new one is in place, and its news
        is about a connection that no longer matters (finding 62)."""
        current = self.mqtt_client
        return current is not None and client is not current

    def _say_link(self, key, level, line):
        """Say something about the broker link once in a spell, then keep it to DEBUG.
        A broker that keeps refusing used to log a line on every attempt."""
        if key in self._link_said:
            self.logger.debug(line)
            return
        self._link_said.add(key)
        getattr(self.logger, level)(line)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        """Called by paho when connection is established or fails.

        paho 2.x VERSION2 signature: `reason_code` is a ReasonCode object with
        .is_failure and a readable str(), `properties` is None on MQTT 3.1.1, and
        `flags` is a ConnectFlags dataclass (unused here).
        """
        if self._stale_client(client):
            return
        if not reason_code.is_failure:
            self._mqtt_up_at    = time.time()
            self.mqtt_connected = True
            # A new spell: the next drop or refusal is news again.
            self._link_said.clear()
            self._refusals_said.discard("mqtt")
            # The first connect is part of starting up; a REconnect is news.
            line = f"MQTT connected to {self.broker_host}:{self.broker_port}"
            if self._mqtt_connected_before:
                self.logger.info(line)
            else:
                self.logger.debug(line)
            self._mqtt_connected_before = True
            # Always subscribe to gateway discovery topic
            client.subscribe(TOPIC_INFO_WILDCARD, qos=0)
            self.logger.debug(f"Subscribed to {TOPIC_INFO_WILDCARD}")

            # If gateway already known from prefs, also subscribe to its rx topic now
            if self.gateway_id and not self.gateway_subscribed:
                rx_topic = f"{RAMSES_ROOT}/{self.gateway_id}/rx"
                client.subscribe(rx_topic, qos=0)
                self.gateway_subscribed = True
                self._rx_listen_since = time.time()
                self.logger.debug(f"Subscribed to {rx_topic}")
        else:
            self.mqtt_connected = False
            # str(ReasonCode) is already readable ("Not authorized", "Bad user
            # name or password", ...). Under VERSION2 even a 3.1.1 broker's
            # CONNACK errors arrive as MQTT-v5 reason codes, so the old 1-5 int
            # label table could never have matched again — deleted in v1.5.0.
            self._say_link("refused", "error", f"MQTT connection refused: {reason_code}")

    def _on_disconnect(self, client, userdata, disconnect_flags,
                       reason_code, properties=None):
        """Called by paho when disconnected. paho 2.x VERSION2 signature."""
        if self._stale_client(client):
            return
        self.mqtt_connected = False
        self.gateway_subscribed = False
        # Normalise the ReasonCode to an int at the boundary so the clean-vs-
        # unexpected test keeps its old meaning (0 = clean). A ReasonCode that
        # will not convert is treated as unexpected, which is the safe way round:
        # it reconnects rather than assuming a tidy shutdown.
        try:
            rc_val = int(reason_code.value)
        except (AttributeError, TypeError, ValueError):
            rc_val = 0 if reason_code in (0, None) else 1
        if rc_val != 0:
            self._say_link(
                "dropped", "warning",
                f"MQTT link to the broker dropped ({reason_code}). paho is reconnecting by "
                f"itself")
        else:
            self.logger.info("MQTT disconnected cleanly")

        # Queue offline status for all zone devices (applied by main thread)
        with self.pending_lock:
            with self.zone_lock:
                for zone_idx in self.zone_devices:
                    if zone_idx not in self.pending_updates:
                        self.pending_updates[zone_idx] = {}
                    self.pending_updates[zone_idx]["offline"] = True

    def _on_connect_fail(self, client, userdata):
        """Called by paho when an attempt to connect could not reach the broker at all."""
        if self._stale_client(client):
            return
        self.mqtt_connected = False
        self._say_link(
            "unreachable", "warning",
            f"Cannot reach the MQTT broker at {self.broker_host}:{self.broker_port}. paho "
            f"keeps trying by itself")

    def _on_message(self, client, userdata, msg):
        """Called by paho for every received MQTT message. Must not call Indigo API."""
        try:
            if self._stale_client(client):
                return
            topic   = msg.topic
            payload = msg.payload.decode("utf-8", errors="replace")

            if self.debug:
                self.logger.debug(f"MQTT rx [{topic}]: {payload[:200]}")

            parts = topic.split("/")
            # RAMSES/GATEWAY/<gw_id>          -> 3 parts: presence/status topic (payload="online")
            # RAMSES/GATEWAY/<gw_id>/info/...  -> 5 parts: firmware info (NOT subscribed - never seen here)
            # RAMSES/GATEWAY/<gw_id>/rx        -> 4 parts: radio message stream
            if len(parts) == 3 and parts[0] == "RAMSES" and parts[1] == "GATEWAY":
                self._handle_info_message(topic, payload, parts)
            elif (len(parts) == 4 and parts[0] == "RAMSES" and parts[1] == "GATEWAY"
                  and parts[3] == "rx" and parts[2] == self.gateway_id):
                # Only our gateway's radio. Frames still arriving from a gateway the user has
                # just replaced in Configure are dropped (07-12-2026).
                self._handle_rx_message(payload)

        except Exception as exc:
            self.logger.error(f"Error in _on_message: {exc}")

    # --------------------------------------------------------------------------
    # Gateway Discovery
    # --------------------------------------------------------------------------

    def _handle_info_message(self, topic, payload, parts):
        """
        Extract gateway ID from RAMSES/GATEWAY/<gw_id> presence topic.
        The firmware publishes this with payload "online" (retained) when it connects.
        Topic parts (pre-split by caller): ['RAMSES', 'GATEWAY', '<gw_id>']
        """
        try:
            discovered_id = parts[2].strip()
            if not discovered_id:
                return

            if self.gateway_id == discovered_id:
                payload_lower = payload.strip().lower()
                with self.pending_lock:
                    if payload_lower == "offline":
                        self.gateway_online = False
                        # Start the delay timer only on the first "offline" detection.
                        # runConcurrentThread sends the alert after GATEWAY_OFFLINE_DELAY
                        # seconds — if the gateway recovers before then, the timer is
                        # cancelled and no alert is sent.
                        self._arm_outage(time.time())
                    elif payload_lower == "online":
                        prev_online = self.gateway_online
                        self.gateway_online = True
                        # A gateway that has just (re)joined gets a fresh listening window
                        # before it can be called deaf again - after a power cycle, say.
                        self._rx_listen_since = time.time()
                        if self.gateway_deaf:
                            # Rejoining the broker proves nothing about the radio: only a
                            # radio message ends a deaf spell (see _note_rx), and only our
                            # controller ends a controller one. Ending it here restarted the
                            # watchdog's clock on every rejoin and sent "back" for a
                            # gateway still hearing nothing (07-12-2026, finding 13).
                            return
                        self.gateway_offline_since = None   # cancel any pending offline timer
                        # Send "restored" only if the offline alert was actually sent. The
                        # latch is cleared either way, so a stale one cannot stop the next
                        # outage from being timed (finding 12).
                        if prev_online is False and self.gateway_alert_sent:
                            self.pending_gateway_alert = "restored"
                        self.gateway_alert_sent = False
                return

            if self.gateway_id:
                self.logger.warning(
                    f"Second gateway seen: '{discovered_id}' "
                    f"(already using '{self.gateway_id}') - ignoring"
                )
                return

            self.logger.info(f"Gateway discovered: {discovered_id}")
            self._set_gateway_id(discovered_id)

            # Honour the retained presence payload on first discovery. A gateway that has
            # died leaves a RETAINED 'offline' LWT on this topic; treating it as online would
            # mean that after a plugin restart during an outage gateway_offline_since is never
            # set and the power-cycle watchdog can never arm. So inspect the payload here too.
            payload_lower = payload.strip().lower()
            with self.pending_lock:
                if payload_lower == "offline":
                    self.gateway_online = False
                    self._arm_outage(time.time())
                else:
                    self.gateway_online = True

        except Exception as exc:
            self.logger.error(f"Error in _handle_info_message: {exc}")

    # --------------------------------------------------------------------------
    # Our controller, the radio stream, and setpoint confirmation (1.11.0)
    # --------------------------------------------------------------------------

    def _controller_from_zone_devices(self):
        """The controller every zone device already names, or "" if they disagree or
        none does. Seeds the learned controller on an install that predates 1.11.0,
        so the first controller heard after an upgrade never gets to decide."""
        seen = set()
        with self.zone_lock:
            dev_ids = list(self.zone_devices.values())
        for dev_id in dev_ids:
            try:
                cid = str(indigo.devices[dev_id].states.get("zoneControllerId", "")).strip()
            except Exception:
                continue
            if cid.startswith("01:"):
                seen.add(cid)
        if len(seen) == 1:
            cid = seen.pop()
            with self.pending_lock:
                self.pending_controller_id = cid
            return cid
        return ""

    def _zone_frame_controller(self, fields):
        """The sender, when a zone frame was SENT by our controller; "" otherwise.

        MQTT thread. A frame from another controller is a neighbour's system and is
        ignored, mentioned once per controller. With no controller known yet, the first
        one heard becomes ours and is saved to the prefs by the main thread."""
        src = controller_source(fields)
        if not src:
            return ""
        if not self.controller_id:
            self.controller_id = src
            with self.pending_lock:
                self.pending_controller_id = src
            return src
        if src != self.controller_id:
            if src not in self._foreign_controllers:
                self._foreign_controllers.add(src)
                self.logger.info(
                    f"Another Evohome controller ({src}) is in radio range - its "
                    f"messages are ignored; ours is {self.controller_id}"
                )
            return ""
        return src

    def _persist_controller_id(self, cid):
        """Save the learned controller to the prefs. Main thread only."""
        try:
            prefs = self.pluginPrefs
            if prefs.get("controller_id") == cid:
                return
            prefs["controller_id"] = cid
            self.pluginPrefs = prefs
            self.logger.info(f"Evohome controller {cid} saved; other controllers are ignored")
        except Exception as exc:
            self.logger.warning(f"Could not save controller ID to prefs: {exc}")

    def _note_rx(self, now, from_controller=False):
        """A radio message arrived. MQTT thread. Ends a deaf spell if there was one.

        A spell declared because our controller went unheard ends only when the
        controller itself is heard: the valves were arriving all along."""
        self._last_rx_time = now
        if from_controller:
            self._last_ctl_rx_time = now
        if not self.gateway_deaf:
            return
        with self.pending_lock:
            if not self.gateway_deaf:
                return
            reason = self._deaf_reason
            if reason == DEAF_CONTROLLER and not from_controller:
                return
            self.gateway_deaf = False
            self._deaf_reason = ""
            self.gateway_offline_since = None
            # A fresh window for the controller and the room temperatures: after a long
            # spell, the first thing heard is often a valve, and the controller's last
            # message is from before the spell (finding 82).
            self._rx_listen_since = now
            if self.gateway_alert_sent:
                self.pending_gateway_alert = "restored"
                self.gateway_alert_sent    = False
        if reason == DEAF_CONTROLLER:
            self.logger.info("The Evohome controller is being heard again, so radiator "
                             "settings can reach it")
        else:
            self.logger.info("Radio messages are arriving from the gateway again")

    def _is_from_our_controller(self, msg_str):
        """True when this radio message was sent by our own controller. MQTT thread.
        Any verb counts: this is about whether the gateway can hear it, not what it said."""
        cid = self.controller_id
        if not cid:
            return False
        fields = msg_str.split()
        return len(fields) > 3 and fields[3] == cid

    def _arm_outage(self, now):
        """Start timing an outage, unless one is already being timed. Caller holds
        pending_lock.

        Starting one also clears the "alert sent" latch (07-12-2026, finding 12). A latch
        left over from an earlier outage used to stop the next one being timed at all, so
        it was never alerted and the watchdog never acted on it."""
        if self.gateway_offline_since is None:
            self.gateway_offline_since = now
            self.gateway_alert_sent    = False

    @staticmethod
    def _gateway_is_deaf(now, connected, online, subscribed, last_rx, listen_since,
                         limit=GATEWAY_DEAF_SECONDS):
        """True when the gateway says it is online and we are listening, but nothing
        has arrived for longer than the limit. Only a gateway that claims to be online
        can be deaf: an offline one is already handled by its last will."""
        if not (connected and online is True and subscribed):
            return False
        return now - max(last_rx, listen_since) > limit

    def _check_gateway_deaf(self, now):
        """Main thread. Declare the gateway deaf once, and arm the offline alert and the
        power-cycle watchdog through gateway_offline_since, exactly as a last will does."""
        with self.pending_lock:
            online = self.gateway_online
            if self.gateway_deaf:
                self._arm_outage(now)
                return
        if not self._gateway_is_deaf(now, self.mqtt_connected, online,
                                     self.gateway_subscribed, self._last_rx_time,
                                     self._rx_listen_since):
            self._check_controller_silent(now, online)
            if not self.gateway_deaf:
                self._check_temp_feed(now)
            return
        quiet = now - max(self._last_rx_time, self._rx_listen_since)
        with self.pending_lock:
            self.gateway_deaf = True
            self._deaf_reason = DEAF_RADIO
            self._arm_outage(now)
        self.logger.warning(
            f"The gateway says it is online but has passed on no radio messages for "
            f"{quiet / 60:.0f} minutes, so it is being treated as offline. Evohome cannot "
            f"be sent anything until messages arrive again."
        )
        # Cheap, and rules out our own subscription having been lost.
        self._resubscribe_to_gateway()

    def _check_controller_silent(self, now, online):
        """Main thread. The gateway is passing on radio messages, but is our controller
        among them? If it has not been heard for CONTROLLER_SILENT_SECONDS, treat the
        gateway as deaf: the same alert, refusal of settings and power-cycle watchdog."""
        if not self.controller_id:
            return      # not learned yet, so there is nothing to miss
        if not self._gateway_is_deaf(now, self.mqtt_connected, online,
                                     self.gateway_subscribed, self._last_ctl_rx_time,
                                     self._rx_listen_since,
                                     limit=CONTROLLER_SILENT_SECONDS):
            return
        quiet = now - max(self._last_ctl_rx_time, self._rx_listen_since)
        with self.pending_lock:
            self.gateway_deaf = True
            self._deaf_reason = DEAF_CONTROLLER
            self._arm_outage(now)
        self.logger.warning(
            f"The gateway has heard nothing from the Evohome controller "
            f"{self.controller_id} for {quiet / 60:.0f} minutes, though other heating "
            f"devices are still being heard. Radiator settings cannot reach Evohome "
            f"until it is heard again, so the gateway is being treated as offline."
        )

    def _check_temp_feed(self, now):
        """Main thread. The controller's room temperatures (30C9), watched on their own
        (07-12-2026, finding 17).

        On 17-10-2026 they stopped for an hour while the controller was still heard, so
        nothing called it an outage and nothing said so. This says it once, in the log and
        by Pushover, and once more when they arrive again. It is not a gateway outage:
        settings still reach the controller, so nothing is refused and the watchdog does
        not restart the gateway for it. No request is sent to the controller either.

        The quiet spell runs from the feed's own last reading and counts only time spent
        listening (audit of batch B1, N2). It used to start again whenever the gateway said
        "online" or the plugin resubscribed, so a link that rejoined every few minutes never
        let it fire. An alert still open at a restart is kept in a file, so its "arriving
        again" can still be said (N1). The caller runs this only while the gateway is not
        deaf.

        From 1.21.0, while the alert is open the controller is asked for a temperature now
        and then (_probe_temp_feed), and the log says whether it answered."""
        last    = self._last_ctl_temp_time
        alerted = self._temp_feed_alerted
        if alerted is not None:
            if last > alerted:
                self._say_temp_feed_back(last)
            else:
                self._probe_temp_feed(now)
            return
        # Only while everything else is working: a gateway or broker outage already
        # explains the silence, and has alerts of its own.
        if not (self.controller_id and self.mqtt_connected and self.gateway_subscribed
                and self.gateway_online is True):
            return
        quiet = self._listening.listened(last, now)
        if quiet < TEMP_FEED_SILENT_SECONDS:
            return
        since = last if last else now - quiet
        self._temp_feed_alerted     = now
        self._temp_feed_quiet_since = since
        self._temp_feed_from_before = False
        self._save_temp_feed_state()
        gap = duration_words(now - since)
        self.logger.warning(
            f"The Evohome controller {self.controller_id} is still being heard, but it has "
            f"sent no room temperatures for {gap}. The room temperatures in Indigo are not "
            f"being updated until they arrive again")
        self._send_pushover(
            "tempfeed", "Temperatures", TITLE_TEMPS_LOST,
            f"The Evohome controller is still being heard, but it has sent no room "
            f"temperatures for {gap}, when it normally sends them about every 3 minutes. "
            f"The room temperatures in Indigo are not being updated until they arrive again.",
            "0", kind=KIND_OFFLINE)
        self._probe_temp_feed(now)

    def _probe_temp_feed(self, now):
        """Main thread, only while the room-temperature alert is open and the gateway is not
        deaf. First judge an ask that is waiting for its answer, then send the next one if
        it is due: at most one every TEMP_FEED_PROBE_INTERVAL_SECONDS and
        TEMP_FEED_PROBES_PER_SPELL a spell. Never restarts the gateway.

        The ask shares the setting queue's 5 second spacing, so it never goes out on top of
        a radiator setting, and waits while the nightly timetable read has the radio. One
        that cannot go now is tried on a later pass and is not counted."""
        waiting = self._temp_feed_probe_wait
        if waiting is not None:
            answered = self._last_ctl_temp_rp_time
            if answered >= waiting:
                self._temp_feed_probe_wait = None
                self.logger.info(
                    f"The Evohome controller {self.controller_id} answered the request for a "
                    f"room temperature after {max(0, round(answered - waiting))} seconds, so it "
                    f"still hears the gateway. Only its own broadcast of the room temperatures "
                    f"is missing.")
            elif now < waiting:
                # The clock went back while waiting: the answer's time cannot be compared
                # with the ask's, so it is not judged, and the next ask is not held for it.
                self._temp_feed_probe_wait = None
                self.logger.debug("The clock went back while waiting for the controller's "
                                  "answer, so the answer was not judged")
            elif now - waiting >= TEMP_FEED_PROBE_ANSWER_SECONDS:
                self._temp_feed_probe_wait = None
                if (self._mqtt_up_at > waiting or not self.mqtt_connected
                        or not self.gateway_subscribed):
                    # The link to the broker dropped while waiting, so an answer may have
                    # come and gone unheard. That says nothing about the controller.
                    self.logger.info(
                        f"The answer to the request for a room temperature from the Evohome "
                        f"controller {self.controller_id} could not be heard, as the link to "
                        f"the MQTT broker dropped while waiting for it.")
                    return
                self.logger.warning(
                    f"The Evohome controller {self.controller_id} did not answer the request "
                    f"for a room temperature within {TEMP_FEED_PROBE_ANSWER_SECONDS} seconds, "
                    f"so the fault may be the controller itself or the radio path to it.")
            else:
                return
        if self._temp_feed_probes >= TEMP_FEED_PROBES_PER_SPELL:
            return
        if not self._temp_feed_listened_enough(now):
            return
        last_ask = self._temp_feed_last_ask
        if (last_ask is not None
                and time.monotonic() - last_ask < TEMP_FEED_PROBE_INTERVAL_SECONDS):
            return
        # A clock set back is not a reason to wait longer than the interval.
        if (self._temp_feed_probe_at
                and 0 <= now - self._temp_feed_probe_at < TEMP_FEED_PROBE_INTERVAL_SECONDS):
            return
        if not (self.controller_id and self.gateway_id and self.mqtt_connected
                and self.gateway_subscribed and self.gateway_online is True):
            return
        if self._gateway_unusable():
            return
        if self._timetable_lock.locked():
            return
        gw_addr = self.gateway_id.replace("-", ":")
        msg_str = f"RQ --- {gw_addr} {self.controller_id} --:------ 30C9 001 00"
        # Under the setting queue's lock, as every other paced send is, so the spacing check
        # and the send cannot interleave with a radiator setting (audit of 1.21.0, low 4).
        with self._setpoint_tx_lock:
            last_send = self._last_setpoint_send
            mono = time.monotonic()
            if last_send is not None and mono - last_send < SETPOINT_SEND_GAP_SECONDS - 1:
                return
            try:
                sent = self._publish_raw(msg_str)
            except Exception as exc:
                self.logger.debug(f"Room-temperature request not sent: {exc}")
                return
            if not sent:
                return
            self._last_setpoint_send = mono
        self._temp_feed_last_ask   = mono
        self._temp_feed_probes    += 1
        self._temp_feed_probe_at   = now
        self._temp_feed_probe_wait = now
        self._save_temp_feed_state()
        left = TEMP_FEED_PROBES_PER_SPELL - self._temp_feed_probes
        more = (f"{left} more at most, {TEMP_FEED_PROBE_INTERVAL_SECONDS // 60} minutes apart"
                if left else "the last for this spell")
        self.logger.info(f"Asked the Evohome controller for a room temperature to see whether it "
                         f"still answers ({more}): {msg_str}")

    def _temp_feed_listened_enough(self, now):
        """True once TEMP_FEED_START_LISTEN_SECONDS have been spent listening since this run
        started, and from then on. The listening clock is new each run, so all of it counts."""
        if not self._temp_feed_settled:
            if self._listening.listened(0.0, now) >= TEMP_FEED_START_LISTEN_SECONDS:
                self._temp_feed_settled = True
        return self._temp_feed_settled

    def _reset_temp_feed_probes(self):
        self._temp_feed_probes     = 0
        self._temp_feed_probe_at   = 0.0
        self._temp_feed_probe_wait = None

    def _temp_feed_word(self, now):
        """The temperatureFeed value from what is known (1.21.0). Unknown until the plugin
        has listened for one broadcast period since it started, even with an alert kept
        from before a restart."""
        if not self._temp_feed_listened_enough(now):
            return TEMP_FEED_UNKNOWN
        if self._temp_feed_alerted is not None:
            return TEMP_FEED_STOPPED
        with self.pending_lock:
            online = self.gateway_online
            deaf   = self.gateway_deaf
        if not self.mqtt_connected or online is not True or deaf:
            return TEMP_FEED_UNKNOWN
        last = self._last_ctl_temp_time
        if last and now - last < TEMP_FEED_SILENT_SECONDS:
            return TEMP_FEED_ARRIVING
        return TEMP_FEED_UNKNOWN

    def _publish_temp_feed_state(self, now):
        """Write temperatureFeed to each zone device whose written value is out of date.
        Unchanged values cost nothing; the error state is left alone."""
        value = self._temp_feed_word(now)
        with self.zone_lock:
            dev_ids = list(self.zone_devices.values())
        for dev_id in dev_ids:
            if self._temp_feed_written.get(dev_id) == value:
                continue
            try:
                dev = indigo.devices[dev_id]
            except KeyError:
                continue
            try:
                dev.updateStateOnServer("temperatureFeed", value, clearErrorState=False)
                self._temp_feed_written[dev_id] = value
            except Exception as exc:
                self.logger.debug(f"Could not write temperatureFeed on '{dev.name}': {exc}")

    def _say_temp_feed_back(self, last):
        """The room temperatures are arriving again after an alert: say so once, and close
        the alert. Across a restart the plugin cannot know when they came back, so it says
        when they stopped instead of how long they were away."""
        if self._temp_feed_from_before:
            stopped = clock_words(self._temp_feed_quiet_since)
            if (datetime.fromtimestamp(self._temp_feed_quiet_since).date()
                    != datetime.fromtimestamp(last).date()):
                stopped += f" on {self._day_words(self._temp_feed_quiet_since)}"
            line = (f"Room temperatures from the Evohome controller are arriving again. They "
                    f"had stopped at {stopped}, and the plugin restarted since, so they may "
                    f"have come back sooner")
            body = (f"Room temperatures from the Evohome controller are arriving again, so "
                    f"the room temperatures in Indigo are up to date again. They had stopped "
                    f"at {stopped}, and the plugin restarted since, so they may have come "
                    f"back sooner.")
        else:
            gap  = duration_words(last - self._temp_feed_quiet_since)
            line = (f"Room temperatures from the Evohome controller are arriving again "
                    f"after {gap}")
            body = (f"Room temperatures from the Evohome controller are arriving again after "
                    f"{gap}, so the room temperatures in Indigo are up to date again.")
        self.logger.info(line)
        self._send_pushover("tempfeed", "Temperatures", TITLE_TEMPS_BACK, body, "0",
                            kind=KIND_RESTORED)
        self._temp_feed_alerted     = None
        self._temp_feed_quiet_since = 0.0
        self._temp_feed_from_before = False
        self._reset_temp_feed_probes()
        self._save_temp_feed_state()

    @staticmethod
    def _day_words(epoch):
        """A date as a person says it: "6 December"."""
        when = datetime.fromtimestamp(epoch)
        return f"{when.day} {when.strftime('%B')}"

    def _temp_feed_path(self):
        """Beside the valve record: <install>/Preferences/Plugins/<bundle id>/."""
        return _os.path.join(_os.path.dirname(self._trv_state_path()), TEMP_FEED_FILENAME)

    def _save_temp_feed_state(self):
        """Keep an open room-temperature alert in a file, or remove the file once the alert
        is closed. Never raises."""
        try:
            path = self._temp_feed_path()
            if self._temp_feed_alerted is None:
                try:
                    _os.remove(path)
                except FileNotFoundError:
                    pass
                return
            _write_json_atomic(path, {"alerted":     self._temp_feed_alerted,
                                      "quiet_since": self._temp_feed_quiet_since,
                                      "probes":      self._temp_feed_probes,
                                      "probe_at":    self._temp_feed_probe_at})
        except Exception as exc:
            self.logger.debug(f"Could not save the room-temperature alert: {exc}")

    def _load_temp_feed_state(self):
        """At startup, take back a room-temperature alert that was still open when the
        plugin stopped. No file is the normal case; a damaged one is set aside with one
        line, and then nothing closes the old alert, as before the file was kept."""
        try:
            with open(self._temp_feed_path(), "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            alerted, since = float(raw["alerted"]), float(raw["quiet_since"])
            # Asks already sent this spell (1.21.0). A record from before 1.21.0 has none.
            probes   = int(raw.get("probes", 0))
            probe_at = float(raw.get("probe_at", 0.0))
            if not (0 <= probes <= TEMP_FEED_PROBES_PER_SPELL) or probe_at != probe_at:
                raise ValueError("ask count or time out of range")
        except FileNotFoundError:
            return
        except Exception as exc:
            # One warning per start, said after the move is tried so it claims only what happened.
            moved, move_error = False, ""
            try:
                path = self._temp_feed_path()
                _os.replace(path, path + ".bad")
                moved = True
            except Exception as move_exc:
                move_error = str(move_exc)
            if moved:
                self.logger.warning(f"The record of an open room-temperature alert could not be "
                                    f"read, so it was ignored and set aside as "
                                    f"{TEMP_FEED_FILENAME}.bad: {exc}")
            else:
                self.logger.warning(f"The record of an open room-temperature alert could not be "
                                    f"read ({exc}), so it was ignored, and it could not be "
                                    f"moved aside: {move_error}")
            return
        self._temp_feed_alerted     = alerted
        self._temp_feed_quiet_since = since
        self._temp_feed_from_before = True
        self._temp_feed_probes      = probes
        self._temp_feed_probe_at    = probe_at

    def _queue_setpoint(self, zone_idx, setpoint_c, until=None):
        """Accept the latest intent per zone; the worker spaces physical sends.

        A renewal of an unconfirmed command at the same temperature (a new end time, as
        EvoHomeControl sends each hour) keeps the old command's give-up clock, so a
        five-minute control cycle cannot wipe out every failure, and the newest end time
        replaces the old one. It is still sent at least once before that clock can give it
        up (07-12-2026, findings 67 and 110): a renewal arriving as the clock ran out was
        given up unsent, and the caller was told it "could not be queued for the gateway".

        The times are time.monotonic(). If sending raises, the zone's earlier intent is put
        back and the error goes to the caller, which answers it as a refusal (finding 69).
        """
        now = time.monotonic()
        with self._setpoint_tx_lock:
            with self.pending_lock:
                old = self.pending_setpoints.get(zone_idx)
                same = old and abs(old["sp"] - setpoint_c) < 0.01
                if same and old.get("until") == until:
                    return True
                budget_first = (old.get("budget_first") or old.get("first")) if same else None
                self.pending_setpoints[zone_idx] = {
                    "sp": setpoint_c, "until": until, "first": None, "last": None,
                    "sends": min(old["sends"], SETPOINT_MAX_SENDS - 1) if same else 0, "sp_ok": False, "queued": now,
                    "budget_first": budget_first}
            try:
                self._retry_setpoints(now)
            except Exception:
                with self.pending_lock:
                    if old is None:
                        self.pending_setpoints.pop(zone_idx, None)
                    else:
                        self.pending_setpoints[zone_idx] = old
                raise
            # A failed immediate publish removes the record and returns a refusal.
            with self.pending_lock:
                return zone_idx in self.pending_setpoints

    def _note_setpoint_sent(self, zone_idx, setpoint_c, now, until=None):
        """Record a command waiting for the controller to report it. A new value for
        the zone replaces the old one; a repeat of the same value counts as a resend.
        A temporary override keeps its end time, so a resend is the same command.
        The sent log keeps the whole command (1.17.0), so a change at the same
        temperature but a different mode or end time is not mistaken for ours.

        `now` is time.monotonic(), for the pending record. The sent log and history are
        stamped with time.time() and saved to a file at once, so the controller's report of
        this command is still known as ours after a restart (07-12-2026, finding 71)."""
        wall = time.time()
        self._sent_log[zone_idx] = (setpoint_c, wall, until)
        recent = [c for c in self._sent_history.get(zone_idx, [])
                  if wall - c[1] <= SOURCE_WINDOW_SECONDS]
        recent.append((setpoint_c, wall, until))
        self._sent_history[zone_idx] = recent[-SENT_HISTORY_MAX:]
        self._save_sent_history()
        with self.pending_lock:
            rec = self.pending_setpoints.get(zone_idx)
            if rec and abs(rec["sp"] - setpoint_c) < 0.01 and rec.get("until") == until:
                rec["last"] = now
                rec["sends"] += 1
                if rec["first"] is None:
                    rec["first"] = now
                if rec.get("budget_first") is None:
                    rec["budget_first"] = now
            else:
                self.pending_setpoints[zone_idx] = {
                    "sp": setpoint_c, "first": now, "last": now, "sends": 1, "until": until,
                    "sp_ok": False, "budget_first": now}

    @staticmethod
    def _command_mode(until):
        """The zone mode and end time ("YYYY-MM-DD HH:MM", or "") the controller reports
        once it has taken a command: temporary with that end, or permanent with none."""
        if until is None:
            return ZONE_MODE_NAMES[ZONE_MODE_PERMANENT], ""
        return ZONE_MODE_NAMES[ZONE_MODE_TEMPORARY], until.strftime("%Y-%m-%d %H:%M")

    @staticmethod
    def _heard_after(rec, data, key="rx"):
        """A report counts only when it was heard after the command first left. A frame
        heard earlier can still be waiting in pending_updates when the command goes.
        "rx" stamps a 2349 (mode) frame, "sp_rx" a 2309 (setpoint) frame."""
        if rec.get("first") is None:
            return False
        rx = data.get(key) if data else None
        return rx is None or rx >= rec["first"]

    def _confirm_setpoint(self, zone_idx, reported_c, data=None):
        """The controller's 2309 reported this zone's setpoint. That carries the
        temperature only, so it confirms the temperature only: the command stays
        pending until a 2349 reports the same mode and end time (1.17.0). EvoHomeControl
        renews a timed setting at the same temperature, and the 2309 broadcast used to
        clear a renewal that had never landed."""
        with self._setpoint_tx_lock, self.pending_lock:
            rec = self.pending_setpoints.get(zone_idx)
            if not rec or abs(rec["sp"] - reported_c) >= SETPOINT_MATCH_C:
                return
            if not self._heard_after(rec, data, "sp_rx"):
                return
            rec["sp_ok"] = True
        self.logger.debug(f"Zone {zone_idx}: controller reports {reported_c:.1f} degC; "
                          f"waiting for its zone mode report")

    def _confirm_mode(self, zone_idx, data):
        """The controller's 2349 reported this zone's mode: clear the pending command
        when it reports the same command back - mode and end time always, and the
        temperature too, or a 2309 since the command has already reported it."""
        with self._setpoint_tx_lock, self.pending_lock:
            rec = self.pending_setpoints.get(zone_idx)
            if not rec or not self._heard_after(rec, data):
                return
            want_mode, want_until = self._command_mode(rec.get("until"))
            if data.get("mode") != want_mode or (data.get("until") or "") != want_until:
                return
            reported = data.get("setpoint")
            if reported is None:
                if not rec.get("sp_ok"):
                    return
            elif abs(rec["sp"] - reported) >= SETPOINT_MATCH_C:
                return
            del self.pending_setpoints[zone_idx]
        self.logger.debug(f"Zone {zone_idx}: controller confirmed {rec['sp']:.1f} degC, "
                          f"{want_mode}{' until ' + want_until if want_until else ''}")

    def _retry_setpoints(self, now):
        """Send at most one command per gap, including retries; never block a callback.

        One pending record owns each zone's latest intent. Unsent commands take priority
        over retries. Confirmation only counts after a command has actually left.
        """
        with self._setpoint_tx_lock:
            self._send_next_setpoint(now)

    def _send_next_setpoint(self, now):
        """One paced send, `now` being time.monotonic(): the oldest waiting setting first,
        then resends, then an ask for a zone's mode report (finding 19), then an ask for a
        zone's name (finding 97)."""
        with self.pending_lock:
            items = {z: dict(r) for z, r in self.pending_setpoints.items()}
        held = self._gateway_unusable()
        wall = time.time()
        ready = []
        for zone_idx, rec in items.items():
            first = rec.get("first")
            budget_first = rec.get("budget_first")
            age = now - (budget_first if budget_first is not None else (first if first is not None else rec["queued"]))
            dev = self._find_zone_device(zone_idx)
            if dev is None or not getattr(dev, "enabled", True):
                with self.pending_lock:
                    self.pending_setpoints.pop(zone_idx, None)
                self.logger.debug(f"Zone {zone_idx}: waiting setpoint cancelled because the zone is disabled or gone")
                continue
            # Time in the queue counts from when this intent was queued, not from the
            # carried-over give-up clock, or a renewal is dropped before it is ever sent.
            queued_expired = (first is None
                              and now - rec.get("queued", now) >= SETPOINT_QUEUE_MAX_SECONDS)
            # The end time is compared as a real moment (07-12-2026, finding 73). As wall-clock
            # readings, a setting ending in the hour the clocks go back looked finished an hour
            # early, and was dropped before it was even sent.
            expired = rec.get("until") is not None and rec["until"].timestamp() <= wall
            if queued_expired or expired or age >= SETPOINT_FORGET_SECONDS:
                with self.pending_lock:
                    self.pending_setpoints.pop(zone_idx, None)
                self._say_setting_dropped(dev, rec, queued_expired, expired, age, held)
                continue
            # Given up only once this very command has gone out at least once (findings 67
            # and 110): a renewal carries the old give-up clock, and one arriving as that
            # clock ran out was given up before it was sent.
            if budget_first is not None and first is not None and age >= SETPOINT_GIVE_UP_SECONDS:
                with self.pending_lock:
                    self.pending_setpoints.pop(zone_idx, None)
                dev = self._find_zone_device(zone_idx)
                name = dev.name if dev is not None else f"Zone {zone_idx}"
                if not self.mqtt_connected:
                    self.logger.warning(
                        f"The setting of {rec['sp']:.1f} degrees for '{name}' was given up "
                        f"after {duration_words(age)}, because the plugin lost its connection "
                        f"to its MQTT broker before Evohome reported it.")
                else:
                    self.logger.warning(
                        f"Evohome has not confirmed {rec['sp']:.1f} degC for '{name}' after "
                        f"{rec['sends']} attempts over {age / 60:.0f} minutes. The controller "
                        f"may not have received it.")
                continue
            if rec["sends"] < SETPOINT_MAX_SENDS and (
                    first is None or now - rec["last"] >= SETPOINT_RESEND_SECONDS):
                ready.append((rec["sends"] > 0, rec.get("last") or rec.get("queued", 0), zone_idx, rec))
        asks = self._waiting_mode_asks(now)
        names = self._waiting_name_asks()
        if held or not self.mqtt_connected or not (ready or asks or names):
            return
        # The main loop runs every MAIN_LOOP_SLEEP seconds, so allow a second of slack:
        # a strict 5 s test against a 5 s loop skips every other pass and doubles the gap.
        if (self._last_setpoint_send is not None
                and now - self._last_setpoint_send < SETPOINT_SEND_GAP_SECONDS - 1):
            return
        if not ready:
            if asks:
                self._send_mode_ask(asks[0], now)
            else:
                self._send_name_ask(names[0], now)
            return
        _, _, zone_idx, rec = min(ready)
        if self._publish_setpoint(zone_idx, rec["sp"], rec.get("until")):
            self._last_setpoint_send = now
            self._note_setpoint_sent(zone_idx, rec["sp"], now, rec.get("until"))
            if rec["sends"]:
                self.logger.debug(f"Zone {zone_idx}: setpoint resent (attempt {rec['sends'] + 1})")
        else:
            with self.pending_lock:
                self.pending_setpoints.pop(zone_idx, None)
            self.logger.warning(f"Zone {zone_idx}: queued setpoint could not be sent")

    def _gateway_unusable(self):
        """Why the gateway cannot carry a setting now, in words, or "" when it can."""
        with self.pending_lock:
            gateway_online = self.gateway_online
            gateway_deaf   = self.gateway_deaf
            deaf_reason    = self._deaf_reason
        if gateway_online is False:
            return "the gateway is offline"
        if gateway_deaf:
            if deaf_reason == DEAF_CONTROLLER:
                return "the gateway is not hearing the Evohome controller"
            return "the gateway is passing on no radio messages"
        return ""

    @staticmethod
    def _end_words(until):
        """An end time as a person says it: "2:02pm", with the date when it is not today."""
        words = timetable.clock(until.hour * 60 + until.minute)
        if until.date() != datetime.fromtimestamp(time.time()).date():
            words += f" on {until.day} {until.strftime('%B')}"
        return words

    def _say_setting_dropped(self, dev, rec, never_sent, ran_out, age, held):
        """Say why a waiting setting was dropped, naming the room (07-12-2026, finding 68).
        One line, "waiting setpoint expired without confirmation" by zone number, covered
        three causes, and read as if Evohome had ignored a setting that never left."""
        setting = f"the setting of {rec['sp']:.1f} degrees for '{dev.name}'"
        if not self.mqtt_connected:
            why = "the plugin had no connection to its MQTT broker"
        else:
            why = held
        if never_sent:
            if why:
                line = f"{setting} was never sent, because {why}."
            else:
                line = (f"{setting} was never sent in the "
                        f"{duration_words(SETPOINT_QUEUE_MAX_SECONDS)} it waited for its turn.")
        elif ran_out and rec.get("first") is None:
            line = (f"{setting} was never sent before its end time of "
                    f"{self._end_words(rec['until'])} passed"
                    + (f", because {why}." if why else "."))
        elif ran_out:
            line = (f"Evohome did not confirm {setting} before its end time of "
                    f"{self._end_words(rec['until'])} passed, so it was dropped.")
        else:
            line = (f"Evohome did not confirm {setting} in {duration_words(age)}, "
                    f"so it was dropped.")
        self.logger.warning(line[0].upper() + line[1:])

    # --------------------------------------------------------------------------
    # Asking for a zone's mode report (07-12-2026, finding 19)
    # --------------------------------------------------------------------------

    def _ask_zone_mode(self, zone_idx):
        """Ask for a zone's mode report (RQ 2349) when its setpoint report shows a change
        no mode report explained. The ask waits in the paced queue behind any settings, and
        a zone is asked about at most once in MODE_ASK_EVERY_SECONDS. True when queued."""
        now = time.monotonic()
        with self._setpoint_tx_lock:
            last = self._mode_asked_at.get(zone_idx)
            if zone_idx in self._mode_asks or (
                    last is not None and now - last < MODE_ASK_EVERY_SECONDS):
                return False
            self._mode_asks[zone_idx] = now
        return True

    def _cancel_mode_ask(self, zone_idx):
        """A mode report for the zone has arrived, so an ask still waiting is not needed."""
        with self._setpoint_tx_lock:
            self._mode_asks.pop(zone_idx, None)

    def _waiting_mode_asks(self, now):
        """Zones whose mode report is to be asked for, oldest first. Caller holds
        _setpoint_tx_lock. An ask that could not go out for SETPOINT_QUEUE_MAX_SECONDS
        (gateway or broker down) is dropped; it does not count against the zone's limit."""
        for zone_idx, queued in list(self._mode_asks.items()):
            if now - queued >= SETPOINT_QUEUE_MAX_SECONDS:
                del self._mode_asks[zone_idx]
                self.logger.debug(f"Zone {zone_idx}: the ask for its zone mode was dropped unsent")
        return sorted(self._mode_asks, key=self._mode_asks.get)

    def _send_mode_ask(self, zone_idx, now):
        """Send one ask for a zone's mode report. Caller holds _setpoint_tx_lock."""
        self._mode_asks.pop(zone_idx, None)
        controller = self.controller_id or ""
        if not controller.startswith("01:") or not self.gateway_id:
            return
        gw = self.gateway_id.replace("-", ":")
        # Two payload bytes, the zone then 00, as ramses_rf polls 2349 (07-12-2026, heating
        # review B9). Until 1.19.10 it sent one byte, which ramses_rf's schema also accepts; which
        # form the controller answers has not been seen.
        if self._publish_raw(f"RQ --- {gw} {controller} --:------ 2349 002 {zone_idx:02X}00"):
            self._last_setpoint_send = now
            self._mode_asked_at[zone_idx] = now
            self.logger.debug(f"Zone {zone_idx}: asked the controller for its zone mode, as "
                              f"its setpoint changed with no mode report")
        else:
            self.logger.debug(f"Zone {zone_idx}: the ask for its zone mode could not be sent")

    def _set_gateway_id(self, gw_id):
        """Store gateway ID and queue persist to prefs (done by main thread). Subscribe to rx."""
        self.gateway_id = gw_id
        self._refusals_said.discard("nogateway")

        # Queue prefs write for the main thread - writing pluginPrefs from the MQTT
        # callback thread triggers closedPrefsConfigUi which disconnects MQTT.
        with self.pending_lock:
            self.pending_gateway_id = gw_id

        self._resubscribe_to_gateway()

    def _persist_gateway_id(self, gw_id):
        """Save gateway ID to plugin prefs. Called from main thread only."""
        try:
            prefs = self.pluginPrefs
            prefs["discovered_gateway_id"] = gw_id
            self.pluginPrefs = prefs
            self.logger.info(f"Gateway ID saved to plugin prefs: {gw_id}")
        except Exception as exc:
            self.logger.warning(f"Could not save gateway ID to prefs: {exc}")

    def _resubscribe_to_gateway(self):
        """Subscribe to RAMSES/GATEWAY/<gw_id>/rx once gateway ID is known."""
        if not self.gateway_id or not self.mqtt_connected:
            return

        rx_topic = f"{RAMSES_ROOT}/{self.gateway_id}/rx"
        try:
            with self.mqtt_lock:
                if self.mqtt_client is not None:
                    self.mqtt_client.subscribe(rx_topic, qos=0)
                    self.gateway_subscribed = True
                    self._rx_listen_since = time.time()
                    self.logger.debug(f"Subscribed to {rx_topic}")
        except Exception as exc:
            self.logger.error(f"Failed to subscribe to {rx_topic}: {exc}")

    # --------------------------------------------------------------------------
    # RAMSES-II Message Parsing
    # --------------------------------------------------------------------------

    def _handle_rx_message(self, json_str):
        """Parse JSON payload from rx topic and dispatch RAMSES message."""
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as exc:
            self.logger.warning(f"Invalid JSON on rx topic: {exc}")
            return

        msg_str = data.get("msg", "").strip()
        ts      = data.get("ts", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

        if not msg_str:
            return

        self._note_rx(time.time(), self._is_from_our_controller(msg_str))

        self._parse_ramses_message(msg_str, ts)

    def _parse_ramses_message(self, msg_str, ts):
        """
        Parse RAMSES-II message string and dispatch to opcode handlers.

        Message format (9+ whitespace-separated fields):
          [0]  aaa    = RSSI or '---'
          [1]  XX     = verb: 'I', 'RQ', 'RP', 'W'
          [2]  bbb    = sequence '---'
          [3]  DEV1   = device address e.g. '01:123456'
          [4]  DEV2   = device address or '--:------'
          [5]  DEV3   = device address or '--:------'
          [6]  CODE   = 4-char hex opcode e.g. '30C9'
          [7]  nnn    = payload length (decimal bytes)
          [8]  PAYLOAD = hex-encoded payload string
        """
        try:
            fields = msg_str.split()
            if len(fields) < 9:
                if self.debug:
                    self.logger.debug(f"Short RAMSES msg ({len(fields)} fields): {msg_str}")
                return

            verb        = fields[1].strip()
            opcode      = fields[6].strip().upper()
            payload_hex = fields[8].strip().upper() if len(fields) > 8 else ""

            # Which controller addresses which relay, from any verb: the controller asking
            # its relay (RQ) is dropped just below, and is the plainest sign whose it is.
            self._note_relay_owner(fields)

            # Only process informational and reply messages
            if verb not in ("I", "RP"):
                return

            if self.debug:
                self.logger.debug(
                    f"RAMSES: verb={verb} opcode={opcode} "
                    f"len={fields[7]} payload={payload_hex[:40]}"
                )

            # Every packet a VALVE sends is evidence it is alive, whatever it says.
            # Done before the opcode dispatch so an opcode this plugin does not decode
            # still counts — liveness is about the sender, not the subject.
            self._note_trv_packet(fields, payload_hex, opcode)
            # Same principle for the boiler relay, and the controller's boiler demand.
            self._note_relay_packet(fields, payload_hex, opcode)
            # A zone's window state and heat demand (1.20.0): recorded only, never raises.
            self._note_zone_heat_packet(fields, payload_hex, opcode)

            if opcode == OPCODE_ZONE_NAME:
                self._parse_opcode_0004(fields, payload_hex, ts)
            elif opcode == OPCODE_ZONE_TEMP:
                self._parse_opcode_30c9(fields, payload_hex, ts)
            elif opcode == OPCODE_ZONE_SETPOINT:
                self._parse_opcode_2309(fields, payload_hex, ts)
            elif opcode == OPCODE_ZONE_MODE:
                self._parse_opcode_2349(fields, payload_hex, ts)
            elif opcode == timetable.OPCODE_TIMETABLE and verb == "RP":
                self._note_timetable_reply(fields, payload_hex)

        except ValueError as exc:
            # A garbled radio frame (a payload that is not hex) is weather, not a fault:
            # it used to log in red and reach the error watch.
            self.logger.debug(f"Unreadable RAMSES message '{msg_str[:80]}': {exc}")
        except Exception as exc:
            self.logger.error(
                f"Error parsing RAMSES message '{msg_str[:80]}': {exc}"
            )

    def _note_trv_packet(self, fields, payload_hex, opcode):
        """Record a valve as alive, and its battery when the packet carries one.

        Runs on the MQTT thread, so it touches nothing but the registry behind its own
        lock — no Indigo call may be made from here. Wrapped whole: liveness is a
        reporting nicety and must never cost the heating decode that follows it.
        """
        try:
            addr = trv_source(fields)
            if addr is None:
                return
            # A valve talking to ANOTHER controller is a neighbour's valve.
            dests = [f.strip() for f in fields[4:6] if f.strip().startswith("01:")]
            if self.controller_id and dests and self.controller_id not in dests:
                return
            zone = trv_zone_from_fields(fields, payload_hex, MAX_ZONES)
            pct = low = None
            if opcode == OPCODE_BATTERY:
                decoded = parse_battery(payload_hex)
                if decoded is None:
                    self.logger.debug(f"1060 from {addr}: unreadable payload {payload_hex}")
                else:
                    pct, low = decoded
                    self.logger.debug(f"1060: {addr} battery={pct} low={low}")
            with self.trv_lock:
                self.trv.record(addr, time.time(), zone=zone,
                                battery_pct=pct, battery_low=low)
                self._trv_state_dirty = True
        except Exception as exc:
            self.logger.debug(f"Could not note TRV packet: {exc}")

    def _note_relay_owner(self, fields):
        """Note a controller addressing a relay, or a relay answering a controller.

        A relay's own reports are broadcasts naming no controller, so until this review
        every 13: relay in radio range was made a device, a neighbour's included, and a second one
        stopped ours showing the boiler demand (07-12-2026, finding 92). Now a relay is made
        a device only once our own controller has been heard addressing it. MQTT thread:
        touches only relay_owners, under relay_lock; never raises."""
        try:
            pair = relay_controller_pair(fields)
            if pair is None:
                return
            ctl, relay = pair
            with self.relay_lock:
                owners = self.relay_owners.setdefault(relay, set())
                if ctl not in owners and len(owners) < 4:   # bounded: a few at most
                    owners.add(ctl)
        except Exception as exc:
            self.logger.debug(f"Could not note whose relay a frame names: {exc}")

    def _note_relay_packet(self, fields, payload_hex, opcode):
        """Record what the boiler relay and the controller said about the boiler.

        MQTT thread: touches only relay_heard / boiler_demand, under relay_lock, and makes
        no Indigo call. Any packet from a relay proves it is alive; only a 3EF0 says
        whether it is closed. Wrapped whole so it can never cost the zone decode.

        A switch is dated only when both sides of it were heard within the hour the state
        stands for (finding 93): after a restart, or after a gap longer than that, the
        relay may have switched at any moment nobody heard, so no time is claimed.
        Boiler demand is taken only from our own controller, once it is known, and each
        figure is stamped so it can age out (finding 94); a 'not known' reading replaces
        the figure rather than being dropped.
        """
        try:
            now = time.time()
            addr = relay_source(fields)
            if addr is not None and addr in self.ignored_relays:
                return
            if addr is not None:
                level = parse_relay_state(payload_hex) if opcode == OPCODE_ACTUATOR_STATE else None
                with self.relay_lock:
                    rec = self.relay_heard.setdefault(
                        addr, {"first": now, "heard": None, "level": None, "level_ts": None,
                               "switch_ts": None})
                    rec["heard"] = now
                    if level is not None:
                        was, was_ts = rec["level"], rec["level_ts"]
                        if was is None or was_ts is None \
                                or now - was_ts > RELAY_SILENT_MINUTES * 60:
                            rec["switch_ts"] = None          # nothing heard to switch from
                        elif relay_is_closed(was) != relay_is_closed(level):
                            rec["switch_ts"] = now           # both sides heard
                        rec["level"] = level
                        rec["level_ts"] = now
                if opcode == OPCODE_ACTUATOR_STATE:
                    self.logger.debug(f"3EF0: relay {addr} level={level} ({payload_hex})")
                return
            ctrl = controller_source(fields)
            if (ctrl and opcode in (OPCODE_HEAT_DEMAND, OPCODE_RELAY_DEMAND)
                    and self.controller_id and ctrl == self.controller_id):
                if is_boiler_demand_unknown(payload_hex):
                    pct = RELAY_DEMAND_UNKNOWN
                else:
                    pct = parse_boiler_demand(payload_hex)
                if pct is None:
                    return
                key = "heat" if opcode == OPCODE_HEAT_DEMAND else "relay"
                with self.relay_lock:
                    self.boiler_demand[key] = pct
                    self.boiler_demand_ts[key] = now
                self.logger.debug(f"{opcode}: boiler {key} demand {pct}%")
        except Exception as exc:
            self.logger.debug(f"Could not note relay packet: {exc}")

    def _parse_temp_bytes(self, payload_hex, byte_offset):
        """
        Extract a 16-bit big-endian signed temperature from payload_hex.

        Args:
            payload_hex:  hex string (2 chars per byte)
            byte_offset:  byte index (0-based) of the 2-byte temperature value

        Returns:
            float temperature in degrees C, or None if payload too short or the value is one
            of RAMSES's "no reading" values (TEMP_NO_READING_RAW: 0x7FFF, 0x7EFF, 0x31FF)
        """
        hex_start = byte_offset * 2
        if len(payload_hex) < hex_start + 4:
            return None

        raw_hex = payload_hex[hex_start : hex_start + 4]
        raw_int = int(raw_hex, 16)

        if raw_int in TEMP_NO_READING_RAW:
            return None

        # Convert to signed 16-bit
        if raw_int >= 0x8000:
            raw_int -= 0x10000

        return raw_int / TEMP_SCALE

    def _plausible(self, what, zone_idx, value, low, high):
        """True when a reported figure is one a zone can have. One that is not is no
        reading, and is said once per zone and value at DEBUG, so a new sentinel shows up
        without filling the log (07-12-2026, finding 74)."""
        if low <= value <= high:
            return True
        key = (what, zone_idx, value)
        if key not in self._odd_values_said:
            if len(self._odd_values_said) > 500:
                self._odd_values_said.clear()
            self._odd_values_said.add(key)
            self.logger.debug(f"{what}: Zone {zone_idx} reported {value:.2f} degC, which no "
                              f"zone can have, so it was not taken as a reading")
        return False

    def _parse_opcode_30c9(self, fields, payload_hex, ts):
        """
        30C9 - Zone temperatures.
        Payload: repeating 3-byte blocks - [zone_idx(1 byte)][temp_degC(2 bytes)]
        A single message may contain multiple zones.

        Temperature source priority:
        - Controller-sourced 30C9 (controller_id non-empty, i.e. contains '01:xxxxxx'):
          The Evohome controller broadcasts I 30C9 about every 3 minutes, covering every
          zone (036 bytes for twelve; measured 07-12-2026, see TEMP_FEED_SILENT_SECONDS).
          It reports the DESIGNATED zone-thermostat TRV's reading for each zone —
          one authoritative temperature per zone.  Always accepted.
        - TRV-sourced 30C9 (controller_id empty, packet from individual 04:xxxxxx device):
          Each TRV in a zone broadcasts its own local temperature independently.
          In multi-TRV zones these readings can differ significantly (e.g. one TRV in direct
          sunlight vs. one on a cold wall).  Accepting them causes temperatureInput1 to
          oscillate between TRVs, triggering spurious overheat detections every minute.
          IGNORED — only the controller's aggregated view is used.
        """
        controller_id = self._zone_frame_controller(fields)
        block_count   = len(payload_hex) // 6   # 3 bytes = 6 hex chars per block

        # Only the controller's own broadcast counts. A valve's 30C9 is ignored even
        # when it is addressed TO the controller, which the old check let through.
        if not controller_id:
            if self.debug:
                self.logger.debug("30C9: not sent by our controller - ignored")
            return
        # Any reply from our controller answers an ask, even one whose reading is unknown
        # (1.21.0). It is kept apart from the broadcast's clock below.
        if fields[1].strip() == "RP":
            self._last_ctl_temp_rp_time = time.time()

        for i in range(block_count):
            block_start = i * 6
            if len(payload_hex) < block_start + 6:
                break

            zone_idx = int(payload_hex[block_start : block_start + 2], 16)
            if zone_idx >= MAX_ZONES:
                continue   # domain code (0xF9/FA/FC etc.), not a real zone — never auto-create
            temp_c   = self._parse_temp_bytes(payload_hex, i * 3 + 1)

            if temp_c is None:
                continue
            if not self._plausible("30C9", zone_idx, temp_c, ROOM_TEMP_MIN_C, ROOM_TEMP_MAX_C):
                continue

            if self.debug:
                self.logger.debug(f"30C9: Zone {zone_idx} = {temp_c:.2f}degC")

            # The feed _check_temp_feed watches is the controller's own broadcast (I). Its
            # reply (RP) to Request Zone Update carries zone 00 only, and can arrive while
            # the broadcast is still missing (1.20.2).
            heard_at = time.time()
            if fields[1].strip() == "I":
                self._last_ctl_temp_time = heard_at
            with self.pending_lock:
                update = self._fresh_pending(zone_idx)
                update["temp"]          = temp_c
                update["controller_id"] = controller_id
                update["ts"]            = ts
                # When the Mac heard it, for temperatureSeen (07-12-2026, finding 80): the
                # gateway's clock adds nothing and may be wrong.
                update["temp_rx"]       = heard_at

    def _parse_opcode_2309(self, fields, payload_hex, ts):
        """
        2309 - Zone setpoints.
        Payload: same 3-byte block structure as 30C9.

        Only the controller's broadcast is taken. The valves send 2309 to the
        controller as well (captured 28-09-2026: I --- 04:200004 --:------ 01:200001
        2309 003 040320), reporting what THEY hold - which, just after a change, is the
        old value. Until 1.11.0 those flicked setpointHeat back to it.
        """
        controller_id = self._zone_frame_controller(fields)
        if not controller_id:
            return
        block_count   = len(payload_hex) // 6

        for i in range(block_count):
            block_start = i * 6
            if len(payload_hex) < block_start + 6:
                break

            zone_idx   = int(payload_hex[block_start : block_start + 2], 16)
            if zone_idx >= MAX_ZONES:
                continue   # domain code (0xF9/FA/FC etc.), not a real zone — never auto-create
            setpoint_c = self._parse_temp_bytes(payload_hex, i * 3 + 1)

            if setpoint_c is None:
                continue
            if not self._plausible("2309", zone_idx, setpoint_c,
                                   REPORTED_SETPOINT_MIN_C, REPORTED_SETPOINT_MAX_C):
                continue

            if self.debug:
                self.logger.debug(f"2309: Zone {zone_idx} setpoint = {setpoint_c:.2f}degC")

            with self.pending_lock:
                update = self._fresh_pending(zone_idx)
                update["setpoint"]      = setpoint_c
                update["controller_id"] = controller_id
                update["ts"]            = ts
                update["sp_rx"]         = time.monotonic()

    def _parse_opcode_2349(self, fields, payload_hex, ts):
        """
        2349 - Zone mode / override. Single zone per message (7+ bytes):
          byte 0:   zone_idx
          bytes 1-2: setpoint (same encoding as 30C9/2309)
          byte 3:   mode code (ZONE_MODE_NAMES: 0x00 schedule, 0x02 permanent override,
                    0x04 temporary override, others)
          bytes 4+: for a temporary override, its end time. _decode_2349_until reads it,
                    and it is needed: it confirms the plugin's own commands and tells them
                    from changes made by hand.
        """
        if len(payload_hex) < 8:   # need at least 4 bytes = 8 hex chars
            return

        controller_id = self._zone_frame_controller(fields)
        if not controller_id:
            return

        zone_idx   = int(payload_hex[0:2], 16)
        if zone_idx >= MAX_ZONES:
            return   # domain code (0xF9/FA/FC etc.), not a real zone — never auto-create
        setpoint_c = self._parse_temp_bytes(payload_hex, 1)
        if setpoint_c is not None and not self._plausible(
                "2349", zone_idx, setpoint_c, REPORTED_SETPOINT_MIN_C, REPORTED_SETPOINT_MAX_C):
            setpoint_c = None       # the mode still counts; the figure is no reading
        mode_byte  = int(payload_hex[6:8], 16)    # byte 3 = hex chars 6-7

        mode_str = ZONE_MODE_NAMES.get(mode_byte, f"mode 0x{mode_byte:02X}")
        # A 13-byte 2349 carries the time a temporary override ends; every other mode
        # has none, which clears a time left from an earlier override.
        until_str = self._decode_2349_until(payload_hex) if mode_byte == ZONE_MODE_TEMPORARY else ""

        if self.debug:
            sp_disp = f"{setpoint_c:.2f}" if setpoint_c is not None else "unknown"
            self.logger.debug(
                f"2349: Zone {zone_idx} setpoint={sp_disp}degC mode={mode_str}"
            )

        with self.pending_lock:
            update = self._fresh_pending(zone_idx)
            # Only carry setpoint when it is KNOWN. An unknown setpoint (raw 0x7FFF) must not
            # clobber a valid setpointHeat with 0.0 — _apply_mode_update skips it when absent.
            # Kept apart from a 2309's "setpoint" in the same pass (finding 81); a newer mode
            # report with no figure drops an older one's, so the two cannot be mixed.
            update.pop("mode_setpoint", None)
            if setpoint_c is not None:
                update["mode_setpoint"] = setpoint_c
            update["mode"]          = mode_str
            update["mode_byte"]     = mode_byte
            update["until"]         = until_str
            update["controller_id"] = controller_id
            update["ts"]            = ts
            update["rx"]            = time.monotonic()

    def _fresh_pending(self, zone_idx):
        """The zone's waiting update, for a reading just heard from our controller.
        Caller holds pending_lock.

        A reading heard now proves the link is up, so an "offline" flag queued by an
        earlier broker drop is removed (07-12-2026, finding 59). Before, a drop threw away
        every reading still waiting, and a quick reconnect left the zone marked offline
        with fresh readings discarded."""
        update = self.pending_updates.setdefault(zone_idx, {})
        update.pop("offline", None)
        return update

    def _parse_opcode_0004(self, fields, payload_hex, ts):
        """
        0004 - Zone name.

        Payload structure (variable length):
          byte 0:   zone_idx
          byte 1:   unknown / always 00
          bytes 2+: zone name, UTF-8 encoded, padded with 00 bytes to a fixed width (20 bytes total)

        The total payload is typically 22 bytes (44 hex chars):
          [zone_idx 1B][00 1B][name 20B]
        Name bytes after the first 0x00 are padding and should be stripped.

        Example:
          Payload: 00004C6976696E6720526F6F6D000000000000000000
          zone_idx = 0x00 = 0
          padding  = 0x00
          name_hex = "4C6976696E6720526F6F6D00..." -> decode -> "Living Room" (strip nulls)
        """
        if len(payload_hex) < 6:
            # Need at least zone_idx + padding + 1 char of name
            return
        if not self._zone_frame_controller(fields):
            return

        try:
            zone_idx = int(payload_hex[0:2], 16)
            if zone_idx >= MAX_ZONES:
                return   # domain code (0xF9/FA/FC etc.), not a real zone

            # Name starts at byte 2 (hex offset 4), strip null bytes (padding).
            # Trim a trailing half-byte so an odd-length payload still decodes its valid
            # leading bytes instead of bytes.fromhex() raising and dropping the whole name.
            name_hex  = payload_hex[4:]
            if len(name_hex) % 2:
                name_hex = name_hex[:-1]
            raw_bytes = bytes.fromhex(name_hex)
            # The name ends at the first padding byte: 0x00, or 0x7F, which Evohome uses to
            # pad an unnamed zone (07-12-2026, finding 76; ramses_rf reads it the same way).
            # str.strip() keeps DEL, so an unnamed zone was named twenty control characters.
            # Control characters inside a name are left out.
            raw_bytes = raw_bytes.split(b'\x00')[0].split(b'\x7f')[0]
            name = "".join(ch for ch in raw_bytes.decode("utf-8", errors="replace")
                           if ch.isprintable()).strip()

            if not name:
                if self.debug:
                    self.logger.debug(f"0004: Zone {zone_idx} name is empty - skipping")
                return

            if self.debug:
                self.logger.debug(f"0004: Zone {zone_idx} name = '{name}'")

            with self.pending_lock:
                self.pending_zone_names[zone_idx] = name

        except Exception as exc:
            self.logger.warning(f"Error parsing opcode 0004 payload '{payload_hex}': {exc}")

    # --------------------------------------------------------------------------
    # Zone / Indigo Device Management  (main thread only)
    # --------------------------------------------------------------------------

    def _find_zone_device(self, zone_idx):
        """
        Return the Indigo device for zone_idx, or None.
        Checks in-memory index first; falls back to iterating devices if stale.
        """
        with self.zone_lock:
            if zone_idx in self.zone_devices:
                dev_id = self.zone_devices[zone_idx]
                try:
                    return indigo.devices[dev_id]
                except KeyError:
                    # Device was deleted by the user
                    del self.zone_devices[zone_idx]

        # Fallback: scan all plugin devices by address
        for dev in indigo.devices.iter(f"self.{DEVICE_TYPE_ID}"):
            try:
                if int(dev.address) == zone_idx:
                    with self.zone_lock:
                        self.zone_devices[zone_idx] = dev.id
                    return dev
            except (ValueError, Exception):
                pass

        return None

    def _create_zone_device(self, zone_idx, controller_id):
        """
        Create a new Indigo custom device for a zone. Main thread only.
        All zones are numbered sequentially; no DHW special-casing (Combi boiler system).
        """
        device_name = f"RAMSES Zone {zone_idx}"

        self.logger.info(
            f"Auto-creating zone device: '{device_name}' (zone_idx={zone_idx}, "
            f"controller={controller_id})"
        )

        try:
            folder_id = self._get_or_create_folder(DEVICE_FOLDER_NAME)
            new_dev = indigo.device.create(
                protocol=indigo.kProtocol.Plugin,
                address=str(zone_idx),
                name=device_name,
                deviceTypeId=DEVICE_TYPE_ID,
                folder=folder_id
            )

            ts_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            # No temperature or setpoint, and the mode "unknown", until the controller reports
            # them (07-12-2026, finding 77): 0.00 degC and "schedule" were shown as if they
            # had been heard. The report that made the device writes the real figure in the
            # same pass, and the first mode report is the baseline, not a change.
            self._write_states(new_dev, [
                # hvacHeaterIsOn is NOT set here: it's a built-in thermostat state that Indigo
                # only creates after deviceStartComm() fires replacePluginPropsOnServer() to lock
                # the thermostat capability props.  Indigo defaults it to False automatically.
                {"key": "zoneMode",         "value": "unknown"},
                {"key": "zoneControllerId","value": controller_id},
                {"key": "zoneName",         "value": ""},
                {"key": "lastSeen",         "value": ts_now},
                {"key": "online",            "value": "true"},
            ])

            with self.zone_lock:
                self.zone_devices[zone_idx] = new_dev.id

            self.logger.info(f"Created '{device_name}' (Indigo dev ID {new_dev.id})")
            return new_dev

        except Exception as exc:
            self.logger.error(f"Failed to create device for Zone {zone_idx}: {exc}")
            return None

    def _apply_temp_update(self, zone_idx, data):
        """Update temperatureInput1 (built-in thermostat state). Creates device if not yet known."""
        dev = self._find_zone_device(zone_idx)
        if dev is None:
            dev = self._create_zone_device(zone_idx, data.get("controller_id", ""))
        if dev is None:
            return

        temp_c        = data["temp"]
        controller_id = data.get("controller_id", "")
        ts            = self._format_ts(data.get("ts", ""))
        # When the temperature was reported is when the Mac heard it (07-12-2026, finding 80).
        # The gateway's own clock, trusted until then, made every reading look fresh while it
        # ran fast and every one stale while it ran slow. A report with no receive time (none
        # in practice) falls back to the gateway's time, as before.
        heard_at = data.get("temp_rx")
        if heard_at is not None:
            seen       = datetime.fromtimestamp(heard_at).strftime("%Y-%m-%d %H:%M:%S")
            seen_epoch = int(heard_at)
        else:
            seen       = ts
            seen_epoch = self._ts_epoch(data.get("ts", ""))

        # hvacHeaterIsOn follows the valves' heat demand while a figure is fresh, and falls
        # back to "room more than 0.3 degC below setpoint" when none is (1.20.1). One rule,
        # in ramses_zone_heat.heater_is_on, shared with the heat demand publisher.
        try:
            setpoint   = float(dev.states.get("setpointHeat", 0.0))
        except Exception:
            setpoint   = 0.0
        is_heating = heater_is_on(self._zone_demand_now(zone_idx), temp_c, setpoint,
                                  SETPOINT_MIN_C)

        try:
            state_updates = [
                {"key": "temperatureInput1", "value": round(temp_c, 2),
                 "uiValue": f"{temp_c:.2f} degC"},
                {"key": "hvacOperationMode", "value": indigo.kHvacMode.Heat},
                {"key": "lastSeen",         "value": ts},
                # Only a temperature report moves this; setpoint and mode reports
                # move lastSeen alone, which kept a frozen reading looking fresh.
                {"key": "temperatureSeen",  "value": seen},
                # The same moment as seconds since the epoch (1.17.0). The text above is
                # local wall-clock time, which repeats an hour when the clocks go back.
                {"key": "temperatureSeenEpoch", "value": seen_epoch},
                {"key": "online",            "value": "true"},
            ]
            # Only update zoneControllerId if non-empty — direct TRV messages
            # (e.g. 04:xxxxxx --:------ 04:xxxxxx 30C9) carry no 01: controller
            # address and must not overwrite a valid stored ID with an empty string.
            if controller_id:
                state_updates.append({"key": "zoneControllerId", "value": controller_id})
            # Written only on a device that has the state (it exists only with
            # ShowCoolHeatEquipmentStateUI), and only when it would change.
            if "hvacHeaterIsOn" in dev.states and dev.states.get("hvacHeaterIsOn") != is_heating:
                state_updates.append({"key": "hvacHeaterIsOn", "value": is_heating})
            self._write_states(dev, state_updates)
            if self.debug:
                self.logger.debug(f"Zone {zone_idx} temp -> {temp_c:.2f}degC")
        except Exception as exc:
            self.logger.error(f"Error updating Zone {zone_idx} temp state: {exc}")

    def _apply_setpoint_update(self, zone_idx, data):
        """Update setpointHeat (built-in thermostat state). Creates device if not yet known.

        Called when a 2309 (setpoint-only) message arrives. Does NOT update zoneMode —
        a 2309 packet carries no mode information. The controller broadcasts I 2309 for all
        zones regularly, whatever the mode; inferring 'schedule' from it would overwrite
        a valid 'permanent override' state. zoneMode is updated ONLY from 2349 broadcasts.
        If a 2349 arrives in the same poll cycle, _apply_mode_update() runs instead.
        """
        dev = self._find_zone_device(zone_idx)
        if dev is None:
            dev = self._create_zone_device(zone_idx, data.get("controller_id", ""))
        if dev is None:
            return

        setpoint_c    = data["setpoint"]
        controller_id = data.get("controller_id", "")
        ts            = self._format_ts(data.get("ts", ""))
        self._confirm_setpoint(zone_idx, setpoint_c, data)
        # Before this 2309 moves setpointHeat, keep what the zone showed as the baseline the
        # next 2349 is judged against, if no 2349 has been seen yet (1.18.0, review finding 2).
        if zone_idx not in self._attr_seen:
            try:
                seen_sp = float(dev.states.get("setpointHeat", ""))
            except (TypeError, ValueError):
                seen_sp = None
            self._attr_seen[zone_idx] = (dev.states.get("zoneMode", ""),
                                         dev.states.get("zoneOverrideUntil", "") or "", seen_sp)
        # A change whose mode report was missed (07-12-2026, finding 19): ask the controller
        # for the zone's mode. Who changed it, and when, stay as they are until a real mode
        # report answers; this report moves setpointHeat alone, as before.
        if self._unexplained_setpoint(zone_idx, dev, setpoint_c):
            self._ask_zone_mode(zone_idx)

        try:
            state_updates = [
                {"key": "setpointHeat", "value": round(setpoint_c, 2),
                 "uiValue": f"{setpoint_c:.2f} degC"},
                {"key": "lastSeen",    "value": ts},
                {"key": "online",       "value": "true"},
            ]
            if controller_id:
                state_updates.append({"key": "zoneControllerId", "value": controller_id})
            self._write_states(dev, state_updates)
            if self.debug:
                self.logger.debug(f"Zone {zone_idx} setpoint -> {setpoint_c:.2f}degC")
        except Exception as exc:
            self.logger.error(f"Error updating Zone {zone_idx} setpoint state: {exc}")

    def _unexplained_setpoint(self, zone_idx, dev, setpoint_c):
        """True when a setpoint report (2309) moves the zone from what it shows to a
        temperature that neither the last mode report gave nor this plugin sent in the last
        SOURCE_WINDOW_SECONDS: the mode report (2349) for that change was missed, so who
        made it is not known (07-12-2026, finding 19). Read before the report is written."""
        try:
            shown = float(dev.states.get("setpointHeat", ""))
        except (TypeError, ValueError):
            return False          # nothing shown yet, so no change to explain
        if abs(setpoint_c - shown) <= 0.05:
            return False
        seen = self._attr_seen.get(zone_idx)
        if seen is not None and seen[2] is not None and abs(seen[2] - setpoint_c) <= 0.05:
            return False
        now = time.time()
        return not any(abs(c[0] - setpoint_c) < SETPOINT_MATCH_C
                       and now - c[1] <= SOURCE_WINDOW_SECONDS
                       for c in self._sent_history.get(zone_idx, ()))

    @staticmethod
    def _change_source(new_setpoint, new_mode, sent, now, new_until="", history=()):
        """Who made a change the controller has just reported: this plugin, the
        timetable, or someone outside Indigo.

        Ours only when the temperature, the mode AND the end time all match a command
        sent within the window (1.17.0). Matching the temperature alone called a person
        who held a room for good at the temperature Indigo had just set "indigo", and
        EvoHomeControl then overwrote them. Any of our recent commands counts, not only
        the latest (1.18.0): an earlier one of ours can land after we sent a newer one."""
        candidates = list(history or ())
        if sent is not None:
            candidates.append(sent)
        for cmd in candidates:
            sent_sp, sent_ts, sent_until = (tuple(cmd) + (None,))[:3]
            want_mode, want_until = Plugin._command_mode(sent_until)
            # A mode report that carries no temperature (raw 0x7FFF) is judged on its mode
            # and end time alone; it cannot contradict our temperature (1.18.0).
            temp_ok = new_setpoint is None or abs(sent_sp - new_setpoint) < SETPOINT_MATCH_C
            if (temp_ok
                    and now - sent_ts <= SOURCE_WINDOW_SECONDS
                    and new_mode == want_mode
                    and (new_until or "") == want_until):
                return SOURCE_INDIGO
        if new_mode == "schedule":
            return SOURCE_TIMETABLE
        return SOURCE_MANUAL

    def _source_states(self, dev, zone_idx, data, ours=False):
        """The setpointSource / setpointChangedAt states for a 2349 that changes what
        the zone is doing, or [] when it only repeats what the device already shows.

        `ours` is a report already known to be our command, held by the controller at the
        room's own limit (07-12-2026, finding 79). The first mode report for a zone whose
        mode is not known yet is the baseline, not a change (finding 77)."""
        new_mode = data.get("mode", "schedule")
        new_sp   = data.get("setpoint")
        new_end  = data.get("until", "") or ""
        # Judged against the last mode report, not against setpointHeat: a 2309 between two
        # 2349s may already have moved setpointHeat, and then a real change looked like a
        # repeat and kept the old source and time (1.18.0, review finding 2).
        seen = self._attr_seen.get(zone_idx)
        if seen is None:
            try:
                seen_sp = float(dev.states.get("setpointHeat", ""))
            except (TypeError, ValueError):
                seen_sp = None
            seen = (dev.states.get("zoneMode", ""),
                    dev.states.get("zoneOverrideUntil", "") or "", seen_sp)
        old_mode, old_end, old_sp = seen
        self._attr_seen[zone_idx] = (new_mode, new_end, new_sp if new_sp is not None else old_sp)
        changed = (new_mode != old_mode
                   or new_end != old_end
                   or (new_sp is not None and (old_sp is None or abs(new_sp - old_sp) > 0.05)))
        if not changed:
            return []
        now = time.time()
        recent = list(self._sent_history.get(zone_idx, ()))
        if ours:
            source = SOURCE_INDIGO
        elif (new_mode == old_mode and new_end == old_end and new_sp is not None
                and any(abs(c[0] - new_sp) < SETPOINT_MATCH_C
                        and now - c[1] <= SOURCE_WINDOW_SECONDS for c in recent)):
            # Only the temperature moved, to one we sent: our command has landed before the
            # mode report caught up. Ours, and still waiting for that mode report (1.18.0).
            source = SOURCE_INDIGO
        else:
            source = self._change_source(new_sp, new_mode, self._sent_log.get(zone_idx), now,
                                         new_end, recent)
        if old_mode in ("", "unknown") and source != SOURCE_INDIGO:
            # Nothing had been heard of this zone's mode (a new device, finding 77): unless it
            # is our own command, what the controller reports now is where the zone stands,
            # and who set it is not known. Called a change, the first report on a new zone
            # named someone outside Indigo for it.
            return []
        if source == SOURCE_MANUAL:
            # A change by hand supersedes any command of ours still waiting for this zone:
            # left pending, the retry would send the old target back over it (1.18.0, review
            # finding 1). "By hand" already excludes every recent command of ours, so a late
            # echo of an earlier one does not cancel the newer one. That includes the common
            # case of a dial turned while ours was pending, which keeps our end time.
            with self._setpoint_tx_lock, self.pending_lock:
                waiting = self.pending_setpoints.get(zone_idx)
                accepted_at = (waiting.get("queued") or waiting.get("first")) if waiting else None
                report_at = data.get("rx", time.monotonic())   # both monotonic (finding 72)
                if waiting and accepted_at is not None and report_at >= accepted_at:
                    self.pending_setpoints.pop(zone_idx, None)
                    self.logger.debug(f"Zone {zone_idx}: our waiting command was dropped, "
                                      f"superseded by a change made by hand")
            if new_mode == "permanent override":
                how = "until it is changed back"
            elif new_end:
                # With the date when the end is not today (07-12-2026, finding 138): a change
                # for several days, made in the app, read as if it ended today.
                try:
                    how = "until " + self._end_words(datetime.strptime(new_end, "%Y-%m-%d %H:%M"))
                except (ValueError, TypeError):
                    how = "for now"
            else:
                how = "until the next timetable change"
            what = f"{new_sp:g} degrees" if new_sp is not None else f"'{new_mode}'"
            self.logger.info(f"{dev.name} was set to {what} {how} from outside Indigo "
                             f"(the Evohome controller, the valve or the app).")
        return [{"key": "setpointSource",         "value": source},
                {"key": "setpointChangedAt",      "value": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")},
                {"key": "setpointChangedAtEpoch", "value": int(now)}]

    def _apply_mode_update(self, zone_idx, data):
        """Update zoneMode (and setpointHeat when known) from a 2349 message.

        A 2349 with an unknown setpoint (raw 0x7FFF) carries no 'setpoint' key, so only
        zoneMode is updated and the last-known setpointHeat is left untouched."""
        dev = self._find_zone_device(zone_idx)
        if dev is None:
            dev = self._create_zone_device(zone_idx, data.get("controller_id", ""))
        if dev is None:
            return

        mode_str      = data.get("mode", "schedule")
        controller_id = data.get("controller_id", "")
        ts            = self._format_ts(data.get("ts", ""))

        try:
            # Any mode report for the zone answers an ask still waiting for one (finding 19).
            self._cancel_mode_ask(zone_idx)
            clamped = self._clamped_echo(zone_idx, data)
            if clamped is not None:
                self._say_clamp(dev, zone_idx, *clamped)
            source_updates = self._source_states(dev, zone_idx, data, ours=clamped is not None)
            state_updates = source_updates + [
                {"key": "zoneMode",  "value": mode_str},
                {"key": "zoneOverrideUntil", "value": data.get("until", "")},
                {"key": "lastSeen", "value": ts},
                {"key": "online",    "value": "true"},
            ]
            self._confirm_mode(zone_idx, data)
            if "setpoint" in data:
                setpoint_c = data["setpoint"]
                state_updates.insert(0, {"key": "setpointHeat", "value": round(setpoint_c, 2),
                                         "uiValue": f"{setpoint_c:.2f} degC"})
            if controller_id:
                state_updates.append({"key": "zoneControllerId", "value": controller_id})
            self._write_states(dev, state_updates)
            if self.debug:
                self.logger.debug(f"Zone {zone_idx} mode -> {mode_str}")
        except Exception as exc:
            self.logger.error(f"Error updating Zone {zone_idx} mode state: {exc}")

    def _clamped_echo(self, zone_idx, data):
        """Our command, held by the controller at the room's own limit (07-12-2026, finding
        79): a mode report heard within CLAMP_ECHO_SECONDS of our latest send of the waiting
        command, with its mode and end time, at another temperature. Evohome keeps each
        room between a lowest and a highest setting and answers at once with the value it
        kept. Taken for a change by hand, the plugin named someone outside Indigo for its
        own setting and EvoHomeControl held the room for an hour. Clears the command, as
        taken, and returns (sent, held); None for any other report.

        Only a report within seconds counts: a person who turns a valve while ours waits
        keeps our end time, and that change is still theirs (1.18.0). And a report of an
        earlier setting of ours, with the same mode and end time, is that setting landing
        late, not a limit: two settings a few seconds apart, or two timed ones in the same
        minute, would otherwise drop the newer one from the queue with a false warning
        (07-12-2026, audit of batch B2, N1)."""
        rx       = data.get("rx")
        reported = data.get("setpoint")
        if rx is None or reported is None:
            return None
        with self._setpoint_tx_lock, self.pending_lock:
            rec = self.pending_setpoints.get(zone_idx)
            if not rec or rec.get("first") is None or rec.get("last") is None:
                return None
            if not 0 <= rx - rec["last"] <= CLAMP_ECHO_SECONDS:
                return None
            want_mode, want_until = self._command_mode(rec.get("until"))
            if data.get("mode") != want_mode or (data.get("until") or "") != want_until:
                return None
            if abs(rec["sp"] - reported) < SETPOINT_MATCH_C:
                return None
            now = time.time()
            for sp, at, until in self._sent_history.get(zone_idx, ()):
                if (abs(sp - reported) < SETPOINT_MATCH_C
                        and now - at <= SOURCE_WINDOW_SECONDS
                        and self._command_mode(until) == (want_mode, want_until)):
                    return None
            del self.pending_setpoints[zone_idx]
        return rec["sp"], reported

    def _say_clamp(self, dev, zone_idx, sent, held):
        """Say once per room and limit that Evohome holds the room at its own limit."""
        side = "above" if held < sent else "below"
        if self._clamps_said.get(zone_idx) == (side, round(held, 2)):
            self.logger.debug(f"Zone {zone_idx}: held at {held:.1f} degC, its limit, again")
            return
        self._clamps_said[zone_idx] = (side, round(held, 2))
        self.logger.warning(
            f"Evohome will not set '{dev.name}' {side} {round(held, 1):g} degrees, the room's "
            f"own limit on the controller, so it holds the room at {round(held, 1):g} instead "
            f"of the {round(sent, 1):g} degrees sent.")

    def _apply_offline_update(self, zone_idx):
        """Mark a zone device offline after an MQTT disconnect.

        Clears hvacHeaterIsOn so HomeKit (and other integrations) don't show a dead zone as
        actively heating, and leaves lastSeen as the last REAL timestamp — the online=false
        state already conveys the drop, so lastSeen is not overwritten with status text."""
        dev = self._find_zone_device(zone_idx)
        if dev is None:
            return
        try:
            states = [{"key": "online", "value": "false"}]
            if "hvacHeaterIsOn" in dev.states:
                states.append({"key": "hvacHeaterIsOn",
                               "value": heater_is_on(DEMAND_UNKNOWN, None, None,
                                                     SETPOINT_MIN_C, offline=True)})
            self._write_states(dev, states)
        except Exception as exc:
            self.logger.error(f"Error setting Zone {zone_idx} offline: {exc}")

    def _write_states(self, dev, states):
        """Write a batch of states WITHOUT touching the device's error state.

        Indigo's state writes clear a device's error by default. The only error this
        plugin sets is "valve silent", owned by _write_trv_states, and a routine zone
        write (a controller temperature broadcast, about every 3 minutes) used to wipe it
        within minutes, so Device Health Monitor rarely saw it. Every write except the
        valve code's own setErrorStateOnServer now leaves the error alone.

        The official docs show clearErrorState only on the single-state
        updateStateOnServer. The batch call is tried with it first, because one batch is
        one SQL Logger row where single writes are one row each; if Indigo refuses the
        argument (TypeError), the states go one at a time through the documented form,
        and that choice is remembered.
        """
        if self._batch_keeps_error is not False:
            try:
                dev.updateStatesOnServer(states, clearErrorState=False)
                self._batch_keeps_error = True
                return
            except TypeError:
                if self._batch_keeps_error is True:
                    raise   # it has worked before, so this TypeError is a real fault
                self._batch_keeps_error = False
                self.logger.info(
                    "Indigo does not accept clearErrorState on a batch state write - "
                    "writing zone states one at a time so a valve error is kept"
                )
        for item in states:
            extra = {k: item[k] for k in ("uiValue", "decimalPlaces") if k in item}
            dev.updateStateOnServer(item["key"], item["value"],
                                    clearErrorState=False, **extra)

    @staticmethod
    def _gateway_status(mqtt_connected, gateway_online, deaf=False):
        """The gatewayStatus word from what we know. Our own broker link comes first:
        with it down nothing the gateway says can reach us, so any verdict is stale.
        A deaf gateway - connected, but passing on no radio messages - is offline for
        every purpose that matters."""
        if not mqtt_connected or gateway_online is None:
            return GATEWAY_STATUS_UNKNOWN
        if deaf:
            return GATEWAY_STATUS_OFFLINE
        return GATEWAY_STATUS_ONLINE if gateway_online else GATEWAY_STATUS_OFFLINE

    def _publish_gateway_status(self):
        """Write gatewayStatus to each zone device whose written value is out of date.

        Written with clearErrorState=False: a zone may be carrying the "valve silent"
        error that Device Health Monitor reads, and a gateway-status write must never
        be the thing that wipes it.
        """
        with self.pending_lock:
            gateway_online = self.gateway_online
            gateway_deaf   = self.gateway_deaf
        value = self._gateway_status(self.mqtt_connected, gateway_online, gateway_deaf)
        with self.zone_lock:
            dev_ids = list(self.zone_devices.values())
        for dev_id in dev_ids:
            if self._gw_status_written.get(dev_id) == value:
                continue
            try:
                dev = indigo.devices[dev_id]
            except KeyError:
                continue
            try:
                dev.updateStateOnServer("gatewayStatus", value, clearErrorState=False)
                self._gw_status_written[dev_id] = value
            except Exception as exc:
                self.logger.debug(f"Could not write gatewayStatus on '{dev.name}': {exc}")

    def _send_gateway_alert(self, status):
        """Send Pushover notification for gateway offline/restored. Called from main thread only.

        Plain sentences that say what is wrong, for how long, and what happens next
        (07-12-2026, findings 85 and 89). A restart is promised only when one is really
        due, timed from when the outage began."""
        now = time.time()
        gw  = f" {self.gateway_id}" if self.gateway_id else ""
        if status == "offline":
            with self.pending_lock:
                self._alerted_reason = self._deaf_reason if self.gateway_deaf else ""
                offline_since = self.gateway_offline_since
            self._alerted_since = offline_since if offline_since is not None else now
            dur     = duration_words(now - self._alerted_since)
            promise = self._restart_promise(now, offline_since)
            if self._alerted_reason == DEAF_CONTROLLER:
                title   = TITLE_CONTROLLER_LOST
                message = ("The heating gateway has stopped hearing the Evohome controller, "
                           "though it still hears the radiator valves. Changes to radiator "
                           "temperatures cannot reach the house until it is heard again.")
            elif self._alerted_reason == DEAF_RADIO:
                title   = TITLE_GATEWAY_DEAF
                message = (f"The heating gateway{gw} says it is online, but it has passed on no "
                           f"radio messages for {dur}, so radiator changes from Indigo cannot "
                           f"reach Evohome until it does.")
            elif offline_since is None:
                title   = TITLE_GATEWAY_LOST
                message = (f"The heating gateway{gw} has gone offline, so radiator changes from "
                           f"Indigo cannot reach Evohome until it is back.")
            else:
                title   = TITLE_GATEWAY_LOST
                message = (f"The heating gateway{gw} has been offline for {dur}, so radiator "
                           f"changes from Indigo cannot reach Evohome until it is back.")
            self._send_pushover("gateway", "Gateway", title, message + promise, "1",
                                kind=KIND_OFFLINE)
            return

        since = self._alerted_since
        after = f" after {duration_words(now - since)}" if since is not None else ""
        if self._alerted_reason == DEAF_CONTROLLER:
            title   = TITLE_CONTROLLER_BACK
            message = (f"The heating gateway is hearing the Evohome controller again{after}, so "
                       f"radiator temperatures can be set as normal.")
        elif self._alerted_reason == DEAF_RADIO:
            title   = TITLE_GATEWAY_BACK
            message = (f"The heating gateway{gw} is passing on radio messages again{after}, so "
                       f"radiator changes can reach Evohome as normal.")
        else:
            title   = TITLE_GATEWAY_BACK
            message = (f"The heating gateway{gw} is back online{after}, so radiator changes can "
                       f"reach Evohome as normal.")
        self._alerted_reason = ""
        self._alerted_since  = None
        self._send_pushover("gateway", "Gateway", title, message, "0", kind=KIND_RESTORED)

    def _restart_promise(self, now, offline_since):
        """What the watchdog will do about an outage, as a sentence for the offline alert,
        or "" when it is switched off. Reads the watchdog's state and changes nothing.

        Until 07-12-2026 the alert promised a restart "in about 15 minutes" whatever the
        watchdog would really do: counted from the alert rather than the outage, after the
        day's restarts were spent, or with its plug unreachable (finding 85)."""
        if not (self.wd_enabled and self.wd_plug_id):
            return ""
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        spent = self.wd_cycles_today if self.wd_cycle_day == today else 0
        if spent >= self.wd_max_cycles:
            times = {1: "once", 2: "twice"}.get(spent, f"{count_words(spent)} times")
            return (f" It has already been restarted {times} today, the most allowed, so it "
                    f"will not be restarted again automatically today.")
        dev = self._plug_device()
        if dev is None or self._plug_unreachable_reason(dev):
            return (" Its plug cannot be reached at the moment, so it may not be possible to "
                    "restart it automatically.")
        due = (max(offline_since if offline_since is not None else now, self.wd_last_cycle_ts)
               + self.wd_offline_minutes * 60)
        return (f" The gateway will be restarted in about {duration_words(max(60, due - now))} "
                f"to try to clear it.")

    # ------------------------------------------------------------------
    # Pushover sending, with a second chance (17-Nov-2026)
    # ------------------------------------------------------------------

    def _send_pushover(self, sender, tag, title, message, priority="0", kind=""):
        """Send a Pushover alert now, and keep it to try again if it does not go.

        One alert waits per sender; a newer one replaces it. Main thread only.
        """
        self.alert_outbox.queue(sender, title, message, priority, time.time(), kind=kind)
        self._attempt_pushover(sender, tag)

    def _attempt_pushover(self, sender, tag):
        """One try at the alert waiting for this sender. Logs only what the outbox says to."""
        waiting = self.alert_outbox.pending.get(sender)
        if waiting is None:
            return
        outcome, reason = self._pushover_try(waiting, sender, tag)
        if outcome in ("slow", "settled"):
            return          # still being handed over, or an earlier try's answer settled it
        if outcome == "absent":
            self.alert_outbox.discard(sender)
            self.logger.warning(
                f"[{tag}] Pushover not enabled - alert not sent: {waiting['title']}")
            return
        line = self.alert_outbox.record(sender, outcome == "sent", time.time(), reason)
        self._log_alert_line(tag, line)

    def _pushover_try(self, waiting, sender="", tag=""):
        """Hand one alert to the Pushover plugin.

        Returns ("sent" | "failed" | "absent" | "slow", why). Never raises. A Pushover
        plugin that is enabled but not running counts as a failure to try again; one that
        is not there or is switched off does not.

        The hand-over runs on a thread of its own (07-12-2026, finding 16). The Pushover
        plugin's send has no time limit, so a slow internet once held the whole main loop.
        This waits PUSHOVER_WAIT_SECONDS; a send still going after that is "slow", and
        _collect_pushover_job records its outcome on a later pass. One hand-over at a time,
        and none while PUSHOVER_STUCK_MAX earlier ones have never answered.

        A slow hand-over that has finished is collected first (audit of batch B1, N3), so an
        alert raised in the same pass is not refused as waiting behind it and sent a minute
        late. "settled" means that answer dealt with this very message.
        """
        self._collect_pushover_job(time.time())
        if sender and self.alert_outbox.pending.get(sender) is not waiting:
            return "settled", ""
        try:
            pushover = indigo.server.getPlugin(PUSHOVER_PLUGIN_ID)
            if not pushover or not pushover.isEnabled():
                return "absent", ""
            if not pushover.isRunning():
                return "failed", "the Pushover plugin is enabled but not running"
        except Exception as exc:
            return "failed", str(exc)
        if self._pushover_job is not None:
            return "failed", "an earlier alert is still being handed to the Pushover plugin"
        self._pushover_stuck = [t for t in self._pushover_stuck if t.is_alive()]
        if len(self._pushover_stuck) >= PUSHOVER_STUCK_MAX:
            return "failed", (f"the Pushover plugin has not answered the last "
                              f"{count_words(PUSHOVER_STUCK_MAX)} alerts")
        props = {
            "msgTitle":    waiting["title"],
            "msgBody":     waiting["body"],
            "msgPriority": waiting["priority"],
            "msgSound":    "vibrate",   # vibrate only, no sound
        }
        job = {"thread": None, "sender": sender, "tag": tag, "message": waiting,
               "started": time.time(), "result": None, "error": None, "done": False}

        def _hand_over():
            try:
                job["result"] = pushover.executeAction("send", props=props)
            except Exception as exc:
                job["error"] = exc
            finally:
                job["done"] = True

        thread = threading.Thread(target=_hand_over, name="RAMSES-Pushover", daemon=True)
        job["thread"] = thread
        try:
            thread.start()
        except Exception as exc:
            return "failed", f"no thread could be started to send it ({exc})"
        thread.join(PUSHOVER_WAIT_SECONDS)
        if not thread.is_alive():
            return self._pushover_outcome(job)
        self._pushover_job = job
        return "slow", ""

    @staticmethod
    def _pushover_outcome(job):
        """What a finished hand-over came to. Only an explicit False from the Pushover
        plugin is a refusal: it answers None when it has taken the alert."""
        if job.get("error") is not None:
            return "failed", str(job["error"])
        if job.get("result") is False:
            return "failed", "the Pushover plugin refused it"
        return "sent", ""

    def _collect_pushover_job(self, now):
        """Record a hand-over that was still going when _pushover_try stopped waiting.
        One with no answer after PUSHOVER_ABANDON_SECONDS counts as failed, so the outbox
        tries it again, and is watched in case it finishes after all. Main thread only."""
        self._collect_abandoned_pushovers(now)
        job = self._pushover_job
        if job is None:
            return
        if job["thread"].is_alive():
            if now - job["started"] < PUSHOVER_ABANDON_SECONDS:
                return
            self._pushover_stuck.append(job["thread"])
            self._pushover_abandoned.append(job)
            outcome, reason = "failed", (f"the Pushover plugin had not answered after "
                                         f"{duration_words(now - job['started'])}")
        else:
            outcome, reason = self._pushover_outcome(job)
        self._pushover_job = None
        sender, message = job["sender"], job["message"]
        tag = job["tag"] or self._ALERT_TAGS.get(sender, "Alerts")
        if self.alert_outbox.pending.get(sender) is message:
            line = self.alert_outbox.record(sender, outcome == "sent", now, reason)
            self._log_alert_line(tag, line)
            return
        # A newer message from the same sender replaced this one while it was being handed
        # over (audit of batch B1, N4). If it went through, nothing is lost. If it failed,
        # say so, and a waiting "back" message names the lost "offline" one.
        if outcome == "sent":
            if message.get("delivered"):
                self._say_pushover_twice(tag, message)
            return
        self.logger.warning(f"[{tag}] An alert could not be handed to the Pushover plugin, "
                            f"and a newer one has replaced it: {message['title']} - "
                            f"{explain_failure(reason)}")
        self.alert_outbox.note_lost(sender, message)

    def _collect_abandoned_pushovers(self, now):
        """A hand-over given up on after PUSHOVER_ABANDON_SECONDS can still finish (audit of
        batch B1, N4). If it went through before a later try did, the retries stop. If a
        later try went through as well, say the alert may have arrived twice. One that
        failed was counted as failed when it was given up on, so nothing more is said."""
        for job in [j for j in self._pushover_abandoned if not j["thread"].is_alive()]:
            self._pushover_abandoned.remove(job)
            outcome, _reason = self._pushover_outcome(job)
            if outcome != "sent":
                continue
            sender, message = job["sender"], job["message"]
            tag = job["tag"] or self._ALERT_TAGS.get(sender, "Alerts")
            if message.get("delivered"):
                self._say_pushover_twice(tag, message)
            elif self.alert_outbox.pending.get(sender) is message:
                line = self.alert_outbox.record(sender, True, now)
                self._log_alert_line(tag, line)
            else:
                message["delivered"] = True
                self.logger.info(f"[{tag}] An alert the Pushover plugin had not answered for "
                                 f"{duration_words(now - job['started'])} went through after "
                                 f"all: {message['title']}")

    def _say_pushover_twice(self, tag, message):
        self.logger.info(f"[{tag}] The Pushover plugin took an alert that had already been "
                         f"handed over again, so it may arrive twice: {message['title']}")

    def _log_alert_line(self, tag, line):
        if not line:
            return
        level, text = line
        log = self.logger.warning if level == "warning" else self.logger.info
        log(f"[{tag}] {text}")

    _ALERT_TAGS = {"gateway": "Gateway", "watchdog": "Watchdog", "watchdog-help": "Watchdog",
                   "broker": "Broker", "tempfeed": "Temperatures"}

    def _retry_alerts(self, now):
        """Main loop, every pass: record a slow hand-over, drop alerts that have waited too
        long, retry those due.

        The outbox decides both, so this cannot loop for ever: an alert is dropped 30 minutes
        after it was raised, and is tried at most once a minute until then.
        """
        try:
            self._collect_pushover_job(now)
            for sender_line in self.alert_outbox.give_up(now):
                self.logger.warning(f"[Alerts] {sender_line[1]}")
            for sender in self.alert_outbox.due(now):
                self._attempt_pushover(sender, self._ALERT_TAGS.get(sender, "Alerts"))
        except Exception as exc:
            self.logger.debug(f"[Alerts] Retry pass failed: {exc}")

    def _watchdog_tick(self, offline_since):
        """Gateway power-cycle watchdog. Main thread only — called every main-loop pass.

        ramses_esp firmware stops retrying WiFi after a failed reconnect (upstream issue #27,
        unfixed as of 0.6.6c) so a stuck gateway can only be recovered by cutting its power.
        If the gateway has been offline longer than the configured threshold, power-cycle the
        smart plug that feeds it. Repeat cycles are spaced a full threshold apart and capped
        per day so a genuinely dead stick is not bounced forever.

        The OFF/ON now happens inside ONE tick (see _power_cycle_plug), so the plug is never
        left off across loop iterations — a reload or crash can no longer strand it powered
        down. The decision logic lives in the pure _watchdog_decision() so it can be tested.
        """
        now = time.time()
        decision = self._watchdog_decision(now, offline_since)
        if decision == "idle":
            return

        dur = duration_words(now - offline_since)
        if decision == "giveup":
            if not self.wd_gave_up_alerted:
                self.wd_gave_up_alerted = True
                self.logger.warning(
                    f"[Watchdog] {self._outage_phrase(dur)}, and the most restarts allowed in "
                    f"a day ({self.wd_max_cycles}) have been used, so it needs looking at")
                self._send_watchdog_pushover(
                    TITLE_GIVING_UP, self._giving_up_text(dur, self.wd_cycles_today),
                    priority="1")
            return

        # decision == "cycle"
        dev = self._plug_device()
        if dev is None:
            self.logger.error(
                f"[Watchdog] Configured plug device {self.wd_plug_id} not found - "
                f"reselect it in Plugins -> RAMSES ESP -> Configure"
            )
            return

        # Spacing applies to every ATTEMPT, cycled or not, so a plug we cannot reach is
        # retried on the normal schedule instead of every main-loop pass.
        self.wd_last_cycle_ts = now

        # The plug and the gateway are almost always on the same network. If the plug is
        # unreachable too, cutting its power is both impossible and beside the point — and
        # firing the command anyway risks the owning plugin delivering it late, switching the
        # gateway off at a moment nobody chose. Skip, and do not spend a cycle on it.
        unreachable = self._plug_unreachable_reason(dev)
        if unreachable:
            self._note_no_cycle(
                now - offline_since,
                f"its plug cannot be reached ({unreachable}), which points to a network fault "
                f"rather than a stuck gateway",
            )
            self._persist_watchdog_state()
            return

        self._persist_watchdog_state()
        self.logger.warning(
            f"[Watchdog] {self._outage_phrase(dur)}, so it is being restarted by switching "
            f"its plug off for {self.wd_off_seconds} seconds (restart "
            f"{self.wd_cycles_today + 1} of {self.wd_max_cycles} allowed today)"
        )

        # Only now is there anything to announce, and only if the plug actually moves.
        cycled = self._power_cycle_plug()
        if cycled is False:
            self._note_no_cycle(now - offline_since, "its plug never reported switching off")
            self._persist_watchdog_state()
            return

        self.wd_cycles_today   += 1
        self.wd_no_cycle_streak = 0
        self._persist_watchdog_state()
        if self._wd_power_lost:
            # The power was cut and the plug has not reported coming back on, so the
            # "may have no power" alert has gone instead. Calling it a restart would be
            # the wrong news (07-12-2026, finding 15).
            return
        self._send_watchdog_pushover(
            TITLE_RESTARTED, self._restarted_text(dur, self.wd_cycles_today, cycled))

    def _outage_kind(self):
        """The outage the watchdog is acting on: DEAF_CONTROLLER, DEAF_RADIO, or "" for a
        gateway that is offline."""
        with self.pending_lock:
            return self._deaf_reason if self.gateway_deaf else ""

    def _outage_phrase(self, dur):
        """The outage as the start of a sentence, for the watchdog's alerts and log lines."""
        kind = self._outage_kind()
        if kind == DEAF_CONTROLLER:
            return f"The heating gateway has not heard the Evohome controller for {dur}"
        if kind == DEAF_RADIO:
            return f"The heating gateway has passed on no radio messages for {dur}"
        return f"The heating gateway has been offline for {dur}"

    def _restarted_text(self, dur, done, cycled):
        """The Pushover body for a restart: why, and which of the day's restarts it was."""
        kind = self._outage_kind()
        if kind == DEAF_CONTROLLER:
            text = (f"The heating gateway was restarted after not hearing the Evohome "
                    f"controller for {dur}.")
        elif kind == DEAF_RADIO:
            text = f"The heating gateway was restarted after passing on no radio messages for {dur}."
        else:
            text = f"The heating gateway was restarted after {dur} offline."
        most = self.wd_max_cycles
        if done > most:
            text += f" That makes {count_words(done)} restarts today."
        elif most == 1:
            text += " That is the only restart allowed today."
        elif done == most:
            text += f" That was the last of the {count_words(most)} restarts allowed today."
        else:
            text += (f" That is the {ordinal_words(done)} of {count_words(most)} restarts "
                     f"allowed today.")
        if cycled is None:
            text += (" Its plug does not report whether it is on, so the restart could not "
                     "be checked.")
        return text

    def _giving_up_text(self, dur, done):
        """The Pushover body once the day's restarts are spent."""
        if done <= 0:
            return (f"{self._outage_phrase(dur)}, and no restarts are allowed today. Please "
                    f"check the gateway and its plug.")
        restarts = "restart" if done == 1 else "restarts"
        have     = "has" if done == 1 else "have"
        return (f"{self._outage_phrase(dur)}, and {count_words(done)} {restarts} today {have} "
                f"not brought it back. No more are allowed today, so please check the gateway "
                f"and its plug.")

    def _note_no_cycle(self, secs, reason):
        """Record an attempt that did not cut power, and say so — once per outage.

        A cycle that never happened must not count against the daily cap: spending the budget
        on no-ops is what left the 19-Sep outage with three "cycles", none of them real, and a
        give-up alert asking for a human the gateway did not need. Warn on the first one so the
        reason is in the log, then stay quiet until the count reaches the cap, where ONE
        Pushover goes out naming the real problem.
        """
        self.wd_no_cycle_streak += 1
        phrase = self._outage_phrase(duration_words(secs))
        if self.wd_no_cycle_streak == 1:
            self.logger.warning(
                f"[Watchdog] {phrase}, but it is not being restarted because {reason}")
        else:
            self.logger.debug(
                f"[Watchdog] Still not restarting it (attempt {self.wd_no_cycle_streak}) "
                f"because {reason}")
        if self.wd_no_cycle_streak >= self.wd_max_cycles and not self.wd_no_cycle_alerted:
            self.wd_no_cycle_alerted = True
            self._send_watchdog_pushover(
                TITLE_CANNOT_RESTART,
                f"{phrase}, and the watchdog has not been able to restart it because "
                f"{reason}. No power has been cut.",
                priority="1",
            )

    def _watchdog_decision(self, now, offline_since):
        """Pure decision for the watchdog — returns 'idle' | 'cycle' | 'giveup'.

        Performs NO Indigo IO so it is unit-testable in isolation. It may roll the daily
        counter over to a new day and clears the give-up flag when the gateway is back online.
        """
        if not self.wd_enabled or not self.wd_plug_id:
            return "idle"
        if offline_since is None:
            # Gateway online — re-arm every per-outage latch for the next one.
            self.wd_gave_up_alerted  = False
            self.wd_no_cycle_alerted = False
            self.wd_no_cycle_streak  = 0
            return "idle"

        offline_secs = now - offline_since
        if offline_secs < self.wd_offline_minutes * 60:
            return "idle"
        # Space repeat cycles a full threshold apart (gives the gateway time to boot,
        # join WiFi and publish its LWT before we judge the cycle a failure).
        if now - self.wd_last_cycle_ts < self.wd_offline_minutes * 60:
            return "idle"

        today = time.strftime("%Y-%m-%d", time.localtime(now))
        if self.wd_cycle_day != today:
            self.wd_cycle_day    = today
            self.wd_cycles_today = 0
        if self.wd_cycles_today >= self.wd_max_cycles:
            return "giveup"
        return "cycle"

    def _plug_device(self):
        """The configured plug device, or None if it is not there. Main thread only."""
        try:
            return indigo.devices[self.wd_plug_id]
        except Exception:
            return None

    def _plug_unreachable_reason(self, dev):
        """Why the plug cannot be commanded right now, as a phrase — or "" if it can be.

        Deliberately generic: the plug could belong to any plugin, or to none, so nothing here
        keys on a plugin ID or a device name. It asks the three questions every Indigo device
        can answer, and treats only a definite NO as a reason. An absent state is not evidence
        of an offline plug, so the unknown case returns "" and the cycle goes ahead.
        """
        try:
            if getattr(dev, "enabled", None) is False:
                return "the device is disabled in Indigo"
            err = getattr(dev, "errorState", "")
            if isinstance(err, str) and err.strip():
                return f"Indigo reports '{err.strip()}'"
            # Most network-device plugins publish a reachability state. ShellyDirect and
            # several others call it deviceOnline; the v2 API can hand it back as the STRING
            # "False", which is truthy, so it goes through as_bool rather than bool().
            states = getattr(dev, "states", {}) or {}
            for key in ("deviceOnline", "online", "reachable"):
                if key in states:
                    if as_bool(states[key], default=True):
                        return ""
                    return f"its plugin's {key} state says it is offline"
        except Exception as exc:
            self.logger.debug(f"[Watchdog] Could not read plug reachability: {exc}")
        return ""

    def _plug_is_on(self, dev=None):
        """True / False for the plug's own reported power state, or None if it does not say."""
        if dev is None:
            dev = self._plug_device()
        if dev is None:
            return None
        try:
            states = getattr(dev, "states", {}) or {}
            if "onOffState" in states:
                return self._scalar_bool(states["onOffState"])
            return self._scalar_bool(getattr(dev, "onState", None))
        except Exception as exc:
            self.logger.debug(f"[Watchdog] Could not read plug on/off state: {exc}")
        return None

    @staticmethod
    def _scalar_bool(value):
        """True / False for a real on-off value, None for anything that is not one.

        Only bool, int and str are an answer. Anything else — an absent attribute, a proxy
        object, a device that simply does not model on/off — is "cannot tell", and the caller
        must not read that as OFF. Getting this wrong turns an unanswerable question into a
        confident wrong answer, which is the whole fault this version exists to fix.
        """
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, str)):
            return as_bool(value, default=False)
        return None

    def _await_plug_state(self, want, seconds):
        """Wait for the plug to REPORT `want`. True confirmed, False did not, None cannot tell.

        The device object is re-fetched on every pass — a cached one would report the value it
        held when the cycle started and confirm anything asked of it.

        StopThread is swallowed rather than raised. This runs inside the restore path of a
        shutting-down plugin, where the plug is already back on and the real StopThread is
        halfway up the stack; a second one from here would replace it.
        """
        if self._plug_is_on() is None:
            return None                       # the plug does not report a state to wait for
        deadline = time.time() + max(0.0, float(seconds))
        while True:
            if self._plug_is_on() is want:
                return True
            if time.time() >= deadline:
                return False
            try:
                self.sleep(WD_VERIFY_POLL)
            except self.StopThread:
                self.logger.debug("[Watchdog] Shutting down mid-verify, so the plug's state "
                                  "is not confirmed")
                return None
            except Exception:
                return None

    def _power_cycle_plug(self):
        """Switch the gateway plug OFF, wait wd_off_seconds, then back ON — all within this one
        tick. Returns True if the plug was SEEN to switch off, False if it demonstrably did not,
        and None if it publishes no on/off state to check.

        A try/finally guarantees the plug is switched back ON even if self.sleep() raises
        StopThread (plugin shutting down mid-cycle), so the gateway is never stranded without
        power. Main thread only.

        turnOff()/turnOn() return without error whether or not the command reaches the plug, so
        the return value above comes from the plug's own reported state, never from the calls
        completing. See the note by WD_VERIFY_SECONDS.
        """
        self._wd_power_lost = False
        if self._plug_is_on() is False:
            self.logger.warning(
                "[Watchdog] The plug is already off, so the gateway has no power. "
                "Switching it back on."
            )
        try:
            indigo.device.turnOff(self.wd_plug_id)
        except Exception as exc:
            self.logger.error(f"[Watchdog] Failed to switch gateway plug off: {exc}")
            return False

        # Waiting for the OFF to be reported is part of the off-window, not extra to it.
        went_off = self._await_plug_state(False, WD_VERIFY_SECONDS)
        if went_off is False:
            self.logger.error(
                f"[Watchdog] The plug did not report switching off within "
                f"{WD_VERIFY_SECONDS:.0f}s, so the command is treated as lost and is NOT "
                f"counted as a power cycle"
            )
        elif went_off is None:
            self.logger.info(
                f"[Watchdog] Gateway plug OFF for {self.wd_off_seconds}s "
                f"(it reports no on/off state, so this is unverified)"
            )
        else:
            self.logger.info(f"[Watchdog] Gateway plug OFF for {self.wd_off_seconds}s")

        if went_off is False:
            # The OFF never landed, so the plug still has power and there is nothing to wait
            # out or restore. Send one unverified ON anyway in case the command turns up late
            # at the owning plugin, and skip the alarm — power was never cut, so the gateway
            # is not stranded and this is not the emergency NEEDS HELP is for.
            try:
                indigo.device.turnOn(self.wd_plug_id)
            except Exception as exc:
                self.logger.debug(f"[Watchdog] Best-effort ON after a lost OFF failed: {exc}")
            return False

        try:
            self.sleep(self.wd_off_seconds)
        finally:
            # ALWAYS restore power, even if StopThread was raised during the sleep above.
            # Power IS cut at this point, so each attempt waits the full verification window:
            # a plug that will not come back on is exactly the emergency worth blocking the
            # main loop for.
            restored = False
            for attempt in range(1, 6):
                try:
                    indigo.device.turnOn(self.wd_plug_id)
                except Exception as exc:
                    self.logger.error(
                        f"[Watchdog] Failed to switch gateway plug back on "
                        f"(attempt {attempt}/5): {exc}"
                    )
                    continue
                if self._await_plug_state(True, WD_VERIFY_SECONDS) is False:
                    self.logger.error(
                        f"[Watchdog] The plug did not report switching back on "
                        f"(attempt {attempt}/5)"
                    )
                    continue
                self.logger.info("[Watchdog] Gateway plug back ON, the gateway is rebooting")
                restored = True
                break
            if not restored:
                self._wd_power_lost = True
                # Its own sender, so a later watchdog message cannot replace it while it
                # waits to be sent (07-12-2026, finding 15).
                self._send_watchdog_pushover(
                    TITLE_NEEDS_HELP,
                    "The watchdog switched the heating gateway's plug off to restart it, and "
                    "the plug has not reported coming back on after five tries. The gateway "
                    "may have no power, so please check the plug.",
                    priority="1",
                    sender="watchdog-help",
                )
        return went_off

    def _persist_watchdog_state(self):
        """Persist the daily cycle counters so a graceful reload during an outage doesn't reset
        the per-day cap (and re-cycle the plug) or lose the cycle-spacing timer. (Indigo only
        flushes pluginPrefs on a clean shutdown, so this covers reloads, not hard crashes.)"""
        try:
            prefs = self.pluginPrefs
            prefs["wd_cycle_day"]     = self.wd_cycle_day
            prefs["wd_cycles_today"]  = str(self.wd_cycles_today)
            prefs["wd_last_cycle_ts"] = str(self.wd_last_cycle_ts)
            self.pluginPrefs = prefs
        except Exception as exc:
            self.logger.debug(f"[Watchdog] Could not persist watchdog state: {exc}")

    def _send_watchdog_pushover(self, title, message, priority="0", sender="watchdog"):
        """Pushover for watchdog events. Main thread only."""
        self._send_pushover(sender, self._ALERT_TAGS.get(sender, "Watchdog"), title, message,
                            priority)

    def _apply_zone_name_update(self, zone_idx, name):
        """
        Store zone name in device state and rename the Indigo device if it still has
        the auto-generated name (e.g. 'RAMSES Zone 3'). Main thread only.

        Renaming only happens once: if the user has already renamed the device manually
        we leave it alone. We detect the auto-generated name by checking whether it
        matches the pattern 'RAMSES Zone <N>'.
        """
        self._cancel_name_ask(zone_idx)
        dev = self._find_zone_device(zone_idx)
        if dev is None:
            # Device may not exist yet (name arrived before first temp). Just log.
            if self.debug:
                self.logger.debug(
                    f"Zone {zone_idx} name '{name}' received but device not yet created - "
                    f"will apply when device is created"
                )
            return

        try:
            # Always store the zone name as a device state
            current_stored = dev.states.get("zoneName", "")
            if current_stored != name:
                self._write_states(dev, [{"key": "zoneName", "value": name}])
                self.logger.info(f"Zone {zone_idx} name state set to '{name}'")

            # Rename the Indigo device only if it still has the auto-generated name
            auto_name = f"RAMSES Zone {zone_idx}"
            if dev.name == auto_name:
                new_dev_name = f"RAMSES {name}"
                try:
                    dev.name = new_dev_name
                    dev.replaceOnServer()
                    self.logger.info(
                        f"Zone {zone_idx} device renamed: '{auto_name}' -> '{new_dev_name}'"
                    )
                except Exception as exc:
                    self.logger.warning(
                        f"Could not rename Zone {zone_idx} device to '{new_dev_name}': {exc}"
                    )
            elif self.debug:
                self.logger.debug(
                    f"Zone {zone_idx} device already named '{dev.name}' - not auto-renaming"
                )

        except Exception as exc:
            self.logger.error(f"Error applying zone name update for Zone {zone_idx}: {exc}")

    # --------------------------------------------------------------------------
    # TX / Command Publishing
    # --------------------------------------------------------------------------

    def _gateway_tx_topic(self):
        """Return the MQTT topic for sending commands to the RAMSES-ESP gateway."""
        return f"{RAMSES_ROOT}/{self.gateway_id}/tx"

    @staticmethod
    def _encode_2349_setpoint(zone_idx, setpoint_c, until=None):
        """Encode a W 2349 payload as a hex string.

        No until: the 7-byte permanent override - ZZ (zone) XXXX (setpoint*100, big-endian)
        02 (mode) FFFFFF (no countdown). Zone 1 @ 21.5 degC -> "01086602FFFFFF".

        With until (a local datetime): the 13-byte temporary override - the same with mode
        04, then the end time as minute, hour, day, month, year (big-endian 16-bit), the
        layout ramses_rf's ZoneMode13BPayload uses. Zone 7 @ 8.5 until 19:22 on
        28-09-2026 -> "07035204FFFFFF16131C0907EA", sent and honoured live.
        Pure + static so it can be unit-tested without a live gateway.
        """
        raw_setpoint = int(round(setpoint_c * TEMP_SCALE))
        raw_setpoint = max(0, min(raw_setpoint, TEMP_UNKNOWN_RAW - 1))
        if until is None:
            return f"{zone_idx:02X}{raw_setpoint:04X}{ZONE_MODE_PERMANENT:02X}FFFFFF"
        return (f"{zone_idx:02X}{raw_setpoint:04X}{ZONE_MODE_TEMPORARY:02X}FFFFFF"
                f"{until.minute:02X}{until.hour:02X}{until.day:02X}{until.month:02X}"
                f"{until.year:04X}")

    @staticmethod
    def _decode_2349_until(payload_hex):
        """The end time of a 13-byte 2349 as "YYYY-MM-DD HH:MM", or "" when the payload
        carries none (7 bytes, or an all-FF time)."""
        if not payload_hex or len(payload_hex) < 26:
            return ""
        dtm = payload_hex[14:26].upper()
        if dtm == "FFFFFFFFFFFF":
            return ""
        try:
            minute, hour = int(dtm[0:2], 16), int(dtm[2:4], 16) & 0x7F
            day, month, year = int(dtm[4:6], 16), int(dtm[6:8], 16), int(dtm[8:12], 16)
            return datetime(year, month, day, hour, minute).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return ""

    def _publish_setpoint(self, zone_idx, setpoint_c, until=None):
        """
        Publish a W 2349 override to the gateway tx topic: a temporary override ending at
        `until` (13 bytes, mode 0x04) when it is given, else a permanent one (7 bytes).

        RAMSES-II W 2349 permanent override format (7 bytes):
          W --- <gw_addr> <controller_id> --:------ 2349 007 ZZXXYYMMFFFFFF
        where:
          ZZ     = zone_idx as 2 hex chars
          XXYY   = setpoint * 100 as big-endian 16-bit hex (4 chars)
          MM     = mode byte: 0x02 = ZONE_MODE_PERMANENT
          FFFFFF = end datetime all-FF (indefinite, no expiry)

        Example: Zone 1, 21.5 degC -> setpoint * 100 = 2150 = 0x0866
          payload_hex = "010866 02FFFFFF"
          msg = "W --- 18:730 01:123456 --:------ 2349 007 01086602FFFFFF"

        Previously sent W 2309 (temporary override, 3 bytes) which allowed the
        Evohome schedule and EU cloud server to cancel setpoints at period
        boundaries. W 2349 permanent override prevents this (v1.2.0).
        """
        try:
            # Look up controller ID from the zone's device state
            dev = self._find_zone_device(zone_idx)
            if dev is None:
                self.logger.error(
                    f"Cannot publish setpoint - Zone {zone_idx} device not found"
                )
                return False

            controller_id = self.controller_id or dev.states.get("zoneControllerId", "")
            if not controller_id or not controller_id.startswith("01:"):
                self.logger.error(
                    f"Cannot publish setpoint for Zone {zone_idx} - "
                    f"no valid controller ID (got '{controller_id}'). "
                    f"Wait for a 30C9 or 2309 message to be received first."
                )
                return False

            # Encode the W 2349 payload: zone, setpoint, mode, and the end time or none
            payload_hex = self._encode_2349_setpoint(zone_idx, setpoint_c, until)
            length      = "013" if until is not None else "007"

            # Normalise gateway address format (wiki shows 18:730, but device may use 18-730)
            gw_addr = self.gateway_id.replace("-", ":")

            msg_str   = f"W --- {gw_addr} {controller_id} --:------ 2349 {length} {payload_hex}"
            tx_payload = json.dumps({"msg": msg_str})
            topic     = self._gateway_tx_topic()

            with self.mqtt_lock:
                if self.mqtt_client is None or not self.mqtt_connected:
                    self.logger.error(
                        f"Cannot publish setpoint for Zone {zone_idx} - MQTT not connected"
                    )
                    return False
                info = self.mqtt_client.publish(topic, tx_payload, qos=0)
            # paho returns MQTT_ERR_SUCCESS (0) once the message is queued; anything else
            # means it never left, which used to be ignored.
            rc = getattr(info, "rc", 0)
            if isinstance(rc, int) and rc != 0:
                self.logger.error(
                    f"Cannot publish setpoint for Zone {zone_idx} - the MQTT client "
                    f"refused it (code {rc})"
                )
                return False

            self.logger.debug(
                f"Zone {zone_idx}: W 2349 {setpoint_c:.1f}degC "
                f"{'until ' + until.strftime('%H:%M') if until else 'permanent override'} sent"
            )
            return True

        except Exception as exc:
            self.logger.error(
                f"Error publishing setpoint for Zone {zone_idx}: {exc}"
            )
            return False

    def _request_zone_names(self):
        """Queue an ask (RQ 0004) for the name of every zone the controller can have. The
        asks go out one at a time through the paced queue, behind any settings, and each
        stays queued until it is sent, so none is lost while the broker or gateway is away.

        Until 07-12-2026 (finding 97) all twelve went out back to back the moment the broker
        connected, and the plugin counted the job done once any one had been handed over.

        Whether the controller answers this ask has not been seen on a live system. Since
        1.19.11 it carries two bytes, the zone and 00, as ramses_rf asks (one byte before).
        A name the controller broadcasts by itself is taken either way, and until one arrives
        zoneName comes from the device name (deviceStartComm).
        """
        with self._setpoint_tx_lock:
            self._name_asks = list(range(MAX_ZONES))
        return True

    def _waiting_name_asks(self):
        """Zones whose name is still to be asked for, once there is a controller and a
        gateway to ask through; until then they wait. Caller holds _setpoint_tx_lock."""
        if not str(self.controller_id or "").startswith("01:") or not self.gateway_id:
            return []
        return list(self._name_asks)

    def _send_name_ask(self, zone_idx, now):
        """Send one ask for a zone's name. Caller holds _setpoint_tx_lock. An ask the broker
        did not take stays queued for a later pass."""
        gw = self.gateway_id.replace("-", ":")
        # Two payload bytes, the zone then 00: the form a Honeywell HR92 valve sends and
        # ramses_rf polls with (07-12-2026, heating review B9). Until 1.19.10 this sent one.
        if not self._publish_raw(f"RQ --- {gw} {self.controller_id} --:------ 0004 002 "
                                 f"{zone_idx:02X}00"):
            return
        self._last_setpoint_send = now
        if zone_idx in self._name_asks:
            self._name_asks.remove(zone_idx)
        if not self._name_asks:
            self.logger.debug("Asked the Evohome controller for the name of every zone")

    def _cancel_name_ask(self, zone_idx):
        """The zone's name has arrived, so an ask still waiting for it is not needed."""
        with self._setpoint_tx_lock:
            if zone_idx in self._name_asks:
                self._name_asks.remove(zone_idx)

    # --------------------------------------------------------------------------
    # Helpers
    # --------------------------------------------------------------------------

    def _get_or_create_folder(self, folder_name):
        """Return the Indigo device folder ID for folder_name, creating it if needed.
        Must be called from the main thread only."""
        for folder in indigo.devices.folders:
            if folder.name == folder_name:
                return folder.id
        self.logger.info(f"Creating device folder: '{folder_name}'")
        new_folder = indigo.devices.folder.create(folder_name)
        return new_folder.id

    @staticmethod
    def _sanitise_gateway_id(raw):
        """Return the first valid RAMSES gateway address (NN:NNNNNN) found in raw, or "".

        Handles the corruption where the id was typed several times with no separator, e.g.
        "18:20000218:200002" -> "18:200002" (the (?!\\d) keeps the segment NOT followed by a
        digit; ':' isn't a word char so \\b can't be used). Shared by _read_prefs and
        validatePrefsConfigUi so the two can never drift apart.
        """
        if not raw:
            return ""
        raw = raw.strip()
        if re.match(r'^\d{2}:\d{6}$', raw):
            return raw
        match = re.search(r'(\d{2}:\d{6})(?!\d)', raw)
        return match.group(1) if match else ""

    def _format_ts(self, ts_raw):
        """Convert an ISO 8601 gateway timestamp to a clean local datetime string.

        The RAMSES-ESP firmware timestamps the rx messages using its system clock.
        Until NTP synchronises successfully, the ESP32 defaults to Unix epoch (1970),
        so timestamps like "1970-01-01T05:42:17+00:00" are normal on first boot.
        Any timestamp before EPOCH_SENTINEL_YEAR is treated as invalid; a one-time
        warning is logged and the current local system time is substituted instead.

        Falls back to current local time if ts_raw cannot be parsed at all.
        """
        try:
            dt = datetime.fromisoformat(ts_raw)      # parse ISO 8601 (with tz offset)
            if dt.year < EPOCH_SENTINEL_YEAR:
                # Gateway NTP has not synced yet - ts is meaningless (epoch since boot)
                if not getattr(self, '_ntp_warn_logged', False):
                    self.logger.info(
                        f"Gateway timestamp is pre-NTP ({ts_raw[:19]}) - "
                        f"firmware NTP not synced. Using local time for lastSeen."
                    )
                    self._ntp_warn_logged = True
                return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            # Valid timestamp - reset the warning flag for next time
            self._ntp_warn_logged = False
            return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _ts_epoch(ts_raw):
        """The gateway timestamp as whole seconds since the epoch, for a reader that
        needs an age it can trust across a clock change. Falls back to now exactly where
        _format_ts does: a pre-NTP (1970) time, or one that will not parse."""
        try:
            dt = datetime.fromisoformat(ts_raw)
            if dt.year < EPOCH_SENTINEL_YEAR:
                return int(time.time())
            return int(dt.timestamp())
        except Exception:
            return int(time.time())

    # --------------------------------------------------------------------------
    # Per-valve liveness + battery
    # --------------------------------------------------------------------------

    def _trv_state_path(self):
        """Where the per-valve record is kept. A FILE, not pluginPrefs.

        pluginPrefs are only flushed on a graceful shutdown, and this record is the
        difference between knowing a valve's battery straight after a restart and
        waiting hours for it to speak again — precisely the thing a hard crash would
        otherwise cost.
        """
        base = _os.path.join(indigo.server.getInstallFolderPath(),
                            "Preferences", "Plugins", self.pluginId)
        _os.makedirs(base, exist_ok=True)
        return _os.path.join(base, TRV_STATE_FILENAME)

    def _load_trv_state(self):
        try:
            with open(self._trv_state_path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        try:
            with self.trv_lock:
                loaded = self.trv.load_dict(data)
            if loaded:
                self.logger.debug(f"  Restored {loaded} valve record(s)")
        except Exception as exc:
            self.logger.warning(f"Could not restore valve records: {exc}")

    def _save_trv_state(self):
        """Write the valve record atomically. A half-written file loses everything."""
        try:
            with self.trv_lock:
                data = self.trv.to_dict()
                self._trv_state_dirty = False
            _write_json_atomic(self._trv_state_path(), data)
        except Exception as exc:
            self.logger.debug(f"Could not save valve records: {exc}")

    # --------------------------------------------------------------------------
    # A zone's window state and heat demand (1.20.0)
    # --------------------------------------------------------------------------

    def _note_zone_heat_packet(self, fields, payload_hex, opcode):
        """Record what a 12B0, 3150 or 0008 packet says about a zone.

        MQTT thread: touches only the zone heat registry, under its lock, and makes no
        Indigo call. Wrapped whole and never raises, so a payload in a form this plugin does
        not know costs nothing but a log line: the zone decode that follows still runs. A
        layout that cannot be read is said once at INFO for each kind (so a new valve model
        is noticed), then at DEBUG, and skipped.
        """
        try:
            if opcode not in ZONE_HEAT_OPCODES:
                return
            cid = self.controller_id
            report = zone_report(fields, payload_hex, opcode, cid, MAX_ZONES)
            if report is None:
                problem = zone_report_problem(fields, payload_hex, opcode, cid)
                if not problem:
                    return
                src = fields[3].strip() if len(fields) > 3 else ""
                text = (f"A {opcode} report from {src} came in a form this plugin cannot read "
                        f"({problem}), so it was skipped")
                key = (opcode, src[:3], len(_clean_hex(payload_hex)))
                if key in self._zone_heat_odd_said or \
                        len(self._zone_heat_odd_said) >= ZONE_HEAT_ODD_MAX:
                    self.logger.debug(text)
                else:
                    self._zone_heat_odd_said.add(key)
                    self.logger.info(f"{text}. If it keeps happening, please report it on the "
                                     f"plugin's GitHub page with this line.")
                return
            src = report["src"]
            if not proven_here(opcode, src):
                key = (opcode, src[:3])
                if key not in self._zone_heat_new_said:
                    self._zone_heat_new_said.add(key)
                    self.logger.info(
                        f"Zone {report['zone']} is now reading {opcode} reports from {src}. "
                        f"This kind of report is built from the published protocol notes and "
                        f"has not yet been proven on a real system; please report on the "
                        f"plugin's GitHub page whether its window and heat demand look right.")
            with self.zone_heat_lock:
                self.zone_heat.record(report, time.time())
                self._zone_heat_dirty = True
            self.logger.debug(f"{opcode}: zone {report['zone']} {report['kind']} "
                              f"{report['value']} from {src}")
        except Exception as exc:
            self.logger.debug(f"Could not note a window or heat demand packet: {exc}")

    def _zone_demand_now(self, zone):
        """The zone's fresh heat demand, 0 to 100, or DEMAND_UNKNOWN. The registry is read
        under zone_heat_lock for the lookup alone; nothing else happens under it."""
        try:
            with self.zone_heat_lock:
                view = self.zone_heat.zone_view(zone, time.time())
            return int(view["demand"]) if view else DEMAND_UNKNOWN
        except Exception:
            return DEMAND_UNKNOWN

    def _publish_zone_heat_states(self):
        """Write each zone's windowState and heatDemand, only where they have changed, and
        the Heating indicator (hvacHeaterIsOn) with them when the demand moves it (1.20.1).

        Readings are restored from a file with their times, so a restart puts back the
        same values rather than flipping every zone to "not known" (which would fire any
        trigger on the window). A zone with no fresh reading reads "not known", never a
        default that looks like a measurement.
        """
        now = time.time()
        with self.zone_heat_lock:
            views = {z: self.zone_heat.zone_view(z, now) for z in self.zone_heat.zones()}
        for zone in sorted(dict(self.zone_devices)):
            view = views.get(zone) or {"window": WINDOW_UNKNOWN, "demand": DEMAND_UNKNOWN}
            value = (view["window"], int(view["demand"]))
            # Skipped while neither the window nor the demand has moved: the demand moving
            # (a new figure, or the last one going stale) is the only thing here that can
            # change the Heating indicator. A temperature report and the offline mark
            # settle it themselves, through the same rule.
            if self._zone_heat_published.get(zone) == value:
                continue
            dev = self._find_zone_device(zone)
            if dev is None:
                continue
            try:
                was_window = dev.states.get("windowState")
                # The first write in a run carries both, even unchanged: a state added to
                # Devices.xml stays hidden until it is first written, and an unchanged value
                # fires no trigger. After that, only what moved is written.
                first = zone not in self._zone_heat_published
                states = []
                if first or was_window != value[0]:
                    states.append({"key": "windowState", "value": value[0]})
                if first or dev.states.get("heatDemand") != value[1]:
                    states.append({"key": "heatDemand", "value": value[1],
                                   "uiValue": demand_words(value[1])})
                want_heater = self._wanted_heater(dev, value[1])
                if want_heater is not None and dev.states.get("hvacHeaterIsOn") != want_heater:
                    states.append({"key": "hvacHeaterIsOn", "value": want_heater})
                if states:
                    self._write_states(dev, states)
                self._zone_heat_published[zone] = value
                self._zone_heat_failed.pop(zone, None)
                if value[0] == WINDOW_OPEN and was_window != WINDOW_OPEN:
                    self.logger.info(f"{dev.name}: the radiator valve senses an open window")
                elif value[0] == WINDOW_CLOSED and was_window == WINDOW_OPEN:
                    self.logger.info(f"{dev.name}: the radiator valve no longer senses an "
                                     f"open window")
            except Exception as exc:
                # Once per distinct fault per zone: this runs every 5 seconds.
                text = f"Could not write the window and heat demand states for Zone {zone}: {exc}"
                if self._zone_heat_failed.get(zone) == text:
                    self.logger.debug(text)
                else:
                    self._zone_heat_failed[zone] = text
                    self.logger.warning(text)

    def _wanted_heater(self, dev, demand):
        """What hvacHeaterIsOn should read for this zone device, or None when the device has
        no such state and must not be written."""
        if "hvacHeaterIsOn" not in dev.states:
            return None
        try:
            temp = dev.states.get("temperatureInput1")
            setpoint = dev.states.get("setpointHeat", 0.0)
            offline = str(dev.states.get("online", "")).lower() == "false"
            return heater_is_on(demand, temp, setpoint, SETPOINT_MIN_C, offline=offline)
        except Exception:
            return None

    def _zone_heat_state_path(self):
        """Beside the valve record: <install>/Preferences/Plugins/<bundle id>/."""
        return _os.path.join(_os.path.dirname(self._trv_state_path()), ZONE_HEAT_FILENAME)

    def _load_zone_heat_state(self):
        """Read the readings back at startup. Missing is normal; damaged is ignored at DEBUG,
        because every reading is repeated by the valves within the hour."""
        try:
            with open(self._zone_heat_state_path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        try:
            with self.zone_heat_lock:
                loaded = self.zone_heat.load_dict(data, max_zones=MAX_ZONES)
            if loaded:
                self.logger.debug(f"  Restored {loaded} window and heat demand record(s)")
        except Exception as exc:
            self.logger.debug(f"Could not restore window and heat demand records: {exc}")

    def _save_zone_heat_state(self):
        """Write the readings atomically. Never raises."""
        try:
            with self.zone_heat_lock:
                data = self.zone_heat.to_dict()
                self._zone_heat_dirty = False
            _write_json_atomic(self._zone_heat_state_path(), data)
        except Exception as exc:
            self.logger.debug(f"Could not save window and heat demand records: {exc}")

    # --------------------------------------------------------------------------
    # The record of settings sent, kept across a restart (07-12-2026, findings 71, 78, 117)
    # --------------------------------------------------------------------------

    def _sent_history_path(self):
        """Beside the valve record: <install>/Preferences/Plugins/<bundle id>/."""
        return _os.path.join(_os.path.dirname(self._trv_state_path()), SENT_HISTORY_FILENAME)

    def _save_sent_history(self):
        """Write our settings of the last SOURCE_WINDOW_SECONDS to a file, at once and at
        shutdown. Held only in memory, they were lost on a restart, and the controller's
        report of a setting sent just before it was then called a change made by hand.
        Atomic, like the valve record; never raises. The snapshot and the write both hold
        the send lock, so a save at shutdown cannot cross one from a send; the lock is
        taken with a time limit, so shutdown cannot hang on it (each send saves at once,
        so a save skipped then loses nothing)."""
        try:
            if not self._setpoint_tx_lock.acquire(timeout=SAVE_LOCK_TIMEOUT_SECONDS):
                self.logger.debug("The record of settings sent was not saved: a send held "
                                  "it too long")
                return
            try:
                now   = time.time()
                zones = {
                    str(zone): [[float(sp), float(at),
                                 until.strftime("%Y-%m-%d %H:%M") if until is not None else None]
                                for sp, at, until in entries
                                if now - at <= SOURCE_WINDOW_SECONDS]
                    for zone, entries in self._sent_history.items()}
                zones = {zone: entries for zone, entries in zones.items() if entries}
                _write_json_atomic(self._sent_history_path(), {"zones": zones})
            finally:
                self._setpoint_tx_lock.release()
        except Exception as exc:
            self.logger.debug(f"Could not save the record of settings sent: {exc}")

    def _load_sent_history(self):
        """Read the record back at startup, dropping settings older than the window. A
        missing file is normal (nothing sent lately) and said nothing about; a damaged one
        is ignored with one line, and the plugin starts as it did before the record was kept."""
        try:
            with open(self._sent_history_path(), "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            self.logger.warning(f"The record of settings sent before the restart could not "
                                f"be read, so it was ignored: {exc}")
            return
        try:
            now     = time.time()
            history = {}
            for zone, entries in raw["zones"].items():
                kept = []
                for sp, at, until in entries:
                    sp, at = float(sp), float(at)
                    if until is not None:
                        until = datetime.strptime(until, "%Y-%m-%d %H:%M")
                    if now - at <= SOURCE_WINDOW_SECONDS:
                        kept.append((sp, at, until))
                if kept:
                    history[int(zone)] = kept[-SENT_HISTORY_MAX:]
        except Exception as exc:
            self.logger.warning(f"The record of settings sent before the restart was not "
                                f"in the expected form, so it was ignored: {exc}")
            return
        with self._setpoint_tx_lock:
            self._sent_history = history
            self._sent_log     = {zone: entries[-1] for zone, entries in history.items()}
        if history:
            self.logger.debug(f"  Restored the settings sent to {len(history)} zone(s) in the "
                              f"last {SOURCE_WINDOW_SECONDS // 60} minutes")

    def _publish_trv_states(self):
        """Push each zone's valve summary onto its device, only where it has changed.

        The zones covered are the UNION of what the registry has heard and what we hold
        a device for. Iterating known_zones() alone was a hole the exact shape of a dead
        valve: a valve that had already stopped transmitting before the plugin started
        listening never entered the registry, so its zone was never summarised, never
        written and could never set an error state. It kept the "unknown" that
        _seed_trv_states gives a new device, indefinitely, which reads as "no verdict
        yet" and is indistinguishable from a valve the gateway simply has not got round
        to hearing. Found 13-09-2026 on the Utility Room, 103 days after it died.

        zone_devices is copied rather than iterated: it is mutated from deviceStartComm
        on Indigo's dispatch thread and this runs on the worker.
        """
        now   = time.time()
        stale = self.trv_stale_hours * 3600.0
        # Silence counts only over time the plugin was really listening (07-12-2026,
        # finding 14): a gateway, broker or radio outage is not a valve's silence.
        listened = self._listening.listened
        with self.trv_lock:
            listened_long_enough = listened(self._trv_listening_since, now) > stale
            summaries = {z: self.trv.zone_summary(z, now, stale, self._trv_listening_since,
                                                  listened)
                         for z in sorted(self.trv.known_zones())}

        if self.trv_expect_every_zone:
            for zone in sorted(dict(self.zone_devices)):
                if summaries.get(zone) is None:
                    summaries[zone] = unheard_summary(listened_long_enough)

        for zone, summary in summaries.items():
            if summary is None:
                continue
            # The sentence is part of what is compared, so an age in it ("not heard for
            # 7 hours") moves on as the hours pass (finding 84). It changes at most hourly.
            said = describe(summary, now)
            if self._trv_published.get(zone) == (summary, said):
                continue
            dev = self._find_zone_device(zone)
            if dev is None:
                continue
            try:
                self._write_trv_states(dev, summary, now, said)
                self._trv_published[zone] = (dict(summary), said)
                self._trv_zones_written.add(zone)
                self._trv_write_failed.pop(zone, None)
            except Exception as exc:
                # Once per distinct fault per zone: this runs every 5 seconds (finding 90).
                text = f"Could not publish valve states for Zone {zone}: {exc}"
                if self._trv_write_failed.get(zone) == text:
                    self.logger.debug(text)
                else:
                    self._trv_write_failed[zone] = text
                    self.logger.warning(text)

        # A zone that had valve states written and now has no summary at all: its valves
        # were forgotten (Forget Silent Valves), and the zone is not expected to have one.
        # Its old verdict, and a "valve silent" error, would otherwise stay for ever
        # (finding 88).
        for zone in sorted(self._trv_zones_written - {z for z, v in summaries.items() if v}):
            self._trv_zones_written.discard(zone)
            self._trv_published.pop(zone, None)
            dev = self._find_zone_device(zone)
            if dev is not None:
                self._clear_trv_states(dev, now)

    def _clear_trv_states(self, dev, now):
        """Put a zone's valve states back to "unknown", and take away its valve error."""
        try:
            self._write_states(dev, [
                {"key": "trvCount",       "value": 0},
                {"key": "trvIds",         "value": ""},
                {"key": "trvSummary",     "value": describe(None, now)},
                {"key": "trvStatus",      "value": "unknown"},
                {"key": "trvBatteryWarn", "value": "unknown"},
                {"key": "trvBattery",     "value": TRV_BATTERY_UNKNOWN, "uiValue": "unknown"},
            ])
            if getattr(dev, "errorState", "") == "valve silent":
                dev.setErrorStateOnServer("")
        except Exception as exc:
            self.logger.warning(f"Could not clear the valve states of '{dev.name}': {exc}")
        self._trv_warned.discard(dev.id)

    def _write_trv_states(self, dev, summary, now, said=None):
        """Write one zone's valve states, then its error state.

        This is the ONLY code that sets or clears the zone's error. Every other state
        write goes through _write_states with clearErrorState=False (1.9.0), so the
        error now lasts until a valve verdict changes it. The error is still set last.
        _clear_trv_states takes a "valve silent" error away when the zone's valves are
        forgotten. `said` is the zone's sentence when the caller has already made it.
        """
        if said is None:
            said = describe(summary, now)
        states = [
            {"key": "trvCount",   "value": summary["count"]},
            {"key": "trvIds",     "value": summary["addresses"]},
            {"key": "trvSummary", "value": said},
        ]
        if summary["last_seen"]:
            states.append({"key": "trvLastSeen",
                           "value": datetime.fromtimestamp(summary["last_seen"])
                                            .strftime("%Y-%m-%d %H:%M:%S")})
        # Three-valued on purpose: "unknown" is a real answer and must not round to a
        # verdict either way. See the comment on these states in Devices.xml.
        states.append({"key": "trvStatus", "value": _liveness(summary["online"])})
        states.append({"key": "trvBatteryWarn", "value": _battery_warn(summary["battery_low"])})
        if summary["battery"] is None:
            states.append({"key": "trvBattery", "value": TRV_BATTERY_UNKNOWN,
                           "uiValue": "unknown"})
        else:
            states.append({"key": "trvBattery", "value": int(summary["battery"]),
                           "uiValue": f"{int(summary['battery'])}%"})
        self._write_states(dev, states)

        # Mirror into Indigo's OWN battery level so the device list, find_low_battery and
        # every notifier that reads it see the valve without knowing this plugin exists.
        # The CAPABILITY is claimed here rather than at device start, because declaring it
        # creates a native batteryLevel of 0 and a fleet of thermostats reporting a flat
        # battery is a worse fault than having no reading at all.
        if summary["battery"] is not None:
            try:
                props = dev.pluginProps
                if not props.get("SupportsBatteryLevel"):
                    props["SupportsBatteryLevel"] = True
                    dev.replacePluginPropsOnServer(props)
                    dev = indigo.devices[dev.id]
                dev.updateStateOnServer("batteryLevel", int(summary["battery"]),
                                        clearErrorState=False)
            except Exception as exc:
                self.logger.debug(f"Could not mirror batteryLevel for '{dev.name}': {exc}")

        if not self.trv_report_faults:
            # Routine writes no longer clear the error, so with reporting switched off
            # we must take back one we set earlier, or it would stay for ever.
            if getattr(dev, "errorState", "") == "valve silent":
                try:
                    dev.setErrorStateOnServer("")
                except Exception as exc:
                    self.logger.debug(f"Could not clear error state on '{dev.name}': {exc}")
            return
        if summary["online"] is False:
            try:
                dev.setErrorStateOnServer("valve silent")
            except Exception as exc:
                self.logger.debug(f"Could not set error state on '{dev.name}': {exc}")
            if dev.id not in self._trv_warned:
                self._trv_warned.add(dev.id)
                self.logger.warning(f"[TRV] {dev.name}: {said}")
        elif summary["online"] is True:
            if dev.id in self._trv_warned:
                self._trv_warned.discard(dev.id)
                self.logger.info(f"[TRV] {dev.name}: answering again.")
            try:
                dev.setErrorStateOnServer("")
            except Exception as exc:
                self.logger.debug(f"Could not clear error state on '{dev.name}': {exc}")

    # --------------------------------------------------------------------------
    # The boiler relay  (main thread only, except where noted)
    # --------------------------------------------------------------------------

    def _start_relay_device(self, dev):
        """deviceStartComm for a boiler relay: native on/off sensor props, honest seeds."""
        with self.relay_lock:
            self.relay_devices[dev.address] = dev.id
        try:
            props = dev.pluginProps
            wanted = {"SupportsOnState": True, "SupportsSensorValue": False,
                      "SupportsStatusRequest": False, "AllowOnStateChange": False}
            if any(props.get(k) != v for k, v in wanted.items()):
                props.update(wanted)
                dev.replacePluginPropsOnServer(props)
            dev.stateListOrDisplayStateIdChanged()
            dev = indigo.devices[dev.id]
        except Exception as exc:
            self.logger.warning(f"deviceStartComm: could not set relay props for '{dev.name}': {exc}")
        try:
            seed = []
            fresh = not dev.states.get("relayStatus")
            if fresh:
                seed.append({"key": "relayStatus", "value": "unknown"})
            if not dev.states.get("relayAnswering"):
                seed.append({"key": "relayAnswering", "value": "unknown"})
            if not dev.states.get("relaySummary"):
                seed.append({"key": "relaySummary",
                             "value": describe_relay(None, None, None, False, time.time())})
            if dev.states.get("relayAddress") != dev.address:
                seed.append({"key": "relayAddress", "value": dev.address})
            # Only on a brand-new device: Indigo creates an Integer as 0, and 0% is also a
            # real demand, so a later start cannot tell the two apart.
            for key in (("heatDemand", "relayDemand") if fresh else ()):
                seed.append({"key": key, "value": RELAY_DEMAND_UNKNOWN, "uiValue": "unknown"})
            if seed:
                self._write_states(dev, seed)
        except Exception as exc:
            self.logger.warning(f"deviceStartComm: could not seed relay states for '{dev.name}': {exc}")

    def _create_relay_device(self, addr, first, now=None):
        """Create the device for a relay of ours heard on the air. Main thread only.

        The first relay is the boiler's while it is the only one; any other is named by
        its address alone, because a system with two or more relays uses the others for
        hot water or zone valves, and nothing on the air says which fires the boiler
        (finding 140). A create that fails is tried again an hour later, and each distinct
        failure is said once (finding 99): retried every five-second pass, it put about
        720 ERROR lines an hour into the Event Log."""
        now = time.time() if now is None else now
        failed = self._relay_create_failed.get(addr)
        name = RELAY_DEVICE_NAME if first else f"Relay {addr}"
        if first:
            try:
                indigo.devices[name]
                name = f"{RELAY_DEVICE_NAME} {addr}"   # the plain name is already taken
            except KeyError:
                pass
        if failed is None:
            what = "boiler relay" if first else "relay"
            self.logger.info(f"Auto-creating {what} device '{name}' for {addr}")
        try:
            new_dev = indigo.device.create(
                protocol=indigo.kProtocol.Plugin,
                address=addr,
                name=name,
                deviceTypeId=RELAY_TYPE_ID,
                props={"SupportsOnState": True, "SupportsSensorValue": False,
                       "SupportsStatusRequest": False, "AllowOnStateChange": False},
                folder=self._get_or_create_folder(DEVICE_FOLDER_NAME),
            )
        except Exception as exc:
            failed = self._relay_create_failed.setdefault(addr, {"retry": 0.0, "said": set()})
            failed["retry"] = now + RELAY_CREATE_RETRY_SECONDS
            text = str(exc)
            if text in failed["said"]:
                self.logger.debug(f"Still could not create the device for relay {addr}: {text}")
            else:
                failed["said"].add(text)
                self.logger.error(f"Could not create the device for relay {addr}, so it is "
                                  f"tried again in an hour: {text}")
            return None
        if self._relay_create_failed.pop(addr, None) is not None:
            self.logger.info(f"The device for relay {addr} was created after all, as '{name}'.")
        with self.relay_lock:
            self.relay_devices[addr] = new_dev.id
        return new_dev

    @staticmethod
    def _parse_relay_ts(text):
        """A relayLastHeard / relayLastChanged state back into epoch seconds, or None."""
        try:
            return datetime.strptime(str(text), RELAY_TS_FORMAT).timestamp()
        except (TypeError, ValueError):
            return None

    @classmethod
    def _relay_decision(cls, prev, rec, demand, now, listening_since, listened=None,
                        boiler=True):
        """The states a relay device should hold. Pure: no Indigo call, no clock read.

        prev             the device's current states (dict-like)
        rec              what the relay has said since this plugin started, or None
        demand           {"heat": pct|None, "relay": pct|None}, or None when it cannot be
                         attributed to this relay (more than one relay on the system)
        listening_since  when this plugin started listening
        listened         listened(since, now): seconds of that stretch the plugin could
                         really hear the radio (07-12-2026). Without it the wall clock is
                         used, as before.
        boiler           False when the system has more than one relay (finding 140)

        Returns (states, silent). "When it last switched" is only ever claimed from a switch
        actually HEARD, both sides of it (finding 93): the first report after a restart, or
        after installation, or after a gap, sets the state without inventing a time for it.

        A state not reported for the window is "unknown" and onOffState is left alone, so
        nothing counts burner time from it (finding 91). The state stored before a restart
        stands for the window after it, as before, then goes the same way.
        """
        window = RELAY_SILENT_MINUTES * 60.0
        heard_live = rec.get("heard") if rec else None
        level      = rec.get("level") if rec else None
        level_ts   = rec.get("level_ts") if rec else None
        fresh      = level is not None and level_ts is not None and now - level_ts <= window
        closed     = relay_is_closed(level) if fresh else None

        prev_status = prev.get("relayStatus") or "unknown"
        if closed is not None:
            status = "on" if closed else "off"
        elif level is None and prev_status in ("on", "off") and now - listening_since <= window:
            status = prev_status      # nothing reported since our start, and not for long
        else:
            status = "unknown"

        changed_text = prev.get("relayLastChanged") or ""
        if closed is not None and status != prev_status:
            switched = rec.get("switch_ts")
            changed_text = (datetime.fromtimestamp(switched).strftime(RELAY_TS_FORMAT)
                            if switched is not None else "")

        if listened is None:
            def listened(since, until):
                return max(0.0, until - since)
        # Silent only after more than the window of real listening since the later of its
        # last report and our start: an outage is not the relay's silence (finding 14).
        start  = listening_since if heard_live is None else max(heard_live, listening_since)
        silent = listened(start, now) > window
        if silent:
            answering = "silent"
        elif heard_live is not None:
            answering = "answering"
        else:
            answering = prev.get("relayAnswering") or "unknown"

        heard_ts = heard_live if heard_live is not None else cls._parse_relay_ts(prev.get("relayLastHeard"))
        heard_text = (datetime.fromtimestamp(heard_ts).strftime(RELAY_TS_FORMAT)
                      if heard_ts is not None else (prev.get("relayLastHeard") or ""))

        known = {"on": True, "off": False}.get(status)
        # Worded as not heard once nothing at all has come for the window, whether the relay
        # or the gateway is to blame; the error state stays for the relay's own silence.
        quiet = silent or (known is None and heard_ts is not None and now - heard_ts > window)
        states = {
            "relayStatus":      status,
            "relayAnswering":   answering,
            "relayLastHeard":   heard_text,
            "relayLastChanged": changed_text,
            "relaySummary":     describe_relay(
                known, cls._parse_relay_ts(changed_text), heard_ts, quiet, now,
                boiler=boiler, reported_ts=level_ts if level is not None and not fresh else None),
        }
        if known is not None:
            states["onOffState"] = known
        if demand is not None:
            for key, src in (("heatDemand", "heat"), ("relayDemand", "relay")):
                if demand.get(src) is not None:
                    states[key] = demand[src]
        return states, silent

    @staticmethod
    def _demand_now(demand, demand_ts, now, listening_since):
        """The controller's boiler demand as it may be shown now (finding 94): a figure
        reported within the window stands; an older one is RELAY_DEMAND_UNKNOWN, as is
        one never reported once the window since our start has passed; None leaves what
        the device shows (nothing reported since our start, and not for long)."""
        window = RELAY_SILENT_MINUTES * 60.0
        out = {}
        for key in ("heat", "relay"):
            stamp = demand_ts.get(key)
            if stamp is None:
                out[key] = RELAY_DEMAND_UNKNOWN if now - listening_since > window else None
            elif now - stamp > window:
                out[key] = RELAY_DEMAND_UNKNOWN
            else:
                out[key] = demand.get(key)
        return out

    def _publish_relay_states(self):
        """Create relay devices as relays of ours are heard, and write their states on change.

        Only a relay our own controller has been heard addressing is made a device (finding
        92); a device that already exists is kept whatever it is, so nothing made before
        this rule, or by hand, goes. Another relay heard for the window is said once, by
        address, in case it is a neighbour's."""
        now = time.time()
        with self.relay_lock:
            heard     = {a: dict(r) for a, r in self.relay_heard.items()}
            demand    = dict(self.boiler_demand)
            demand_ts = dict(self.boiler_demand_ts)
            devices   = dict(self.relay_devices)
            owners    = {a: set(c) for a, c in self.relay_owners.items()}

        for addr in sorted(heard):
            if addr in self.ignored_relays or addr in devices:
                continue
            if not self.controller_id or self.controller_id not in owners.get(addr, ()):
                first = heard[addr].get("first") or now
                if addr not in self._relay_not_ours_said \
                        and now - first > RELAY_SILENT_MINUTES * 60:
                    self._relay_not_ours_said.add(addr)
                    self.logger.info(
                        f"A relay, {addr}, has been heard for an hour, but this system's "
                        f"Evohome controller has not been heard addressing it, so no device "
                        f"was made for it: it may be a neighbour's.")
                continue
            failed = self._relay_create_failed.get(addr)
            if failed is not None and now < failed["retry"]:
                continue
            new_dev = self._create_relay_device(addr, first=not devices, now=now)
            if new_dev is not None:
                devices[addr] = new_dev.id

        # Demand is the controller's, for the FC (heat source) domain. With one relay on
        # the system that relay IS the boiler; with more, nothing here says which one is,
        # so the demand is not written rather than put on the wrong device, and no relay
        # is said to call the boiler (finding 140).
        attribute = len(devices) == 1
        if not attribute and devices and not self._relay_demand_note:
            self._relay_demand_note = True
            self.logger.info(f"This system has {count_words(len(devices))} relays, so boiler "
                             f"demand is not shown on either, and neither is said to call the "
                             f"boiler: the radio traffic does not say which one fires it."
                             if len(devices) == 2 else
                             f"This system has {count_words(len(devices))} relays, so boiler "
                             f"demand is not shown on any of them, and none is said to call "
                             f"the boiler: the radio traffic does not say which one fires it.")
        shown = self._demand_now(demand, demand_ts, now, self._relay_listening_since)

        for addr, dev_id in devices.items():
            try:
                dev = indigo.devices[dev_id]
            except KeyError:
                with self.relay_lock:
                    if self.relay_devices.get(addr) == dev_id:
                        del self.relay_devices[addr]
                continue
            if not dev.enabled:
                continue
            states, silent = self._relay_decision(
                dev.states, heard.get(addr), shown if attribute else None,
                now, self._relay_listening_since, self._listening.listened,
                boiler=attribute)
            self._write_relay_states(dev, states, silent, now)
            self._account_relay_hour(dev, states, now, boiler=attribute)

    def _save_ignored_relays(self):
        try:
            prefs = self.pluginPrefs
            prefs["ignoredRelays"] = ",".join(sorted(self.ignored_relays))
            self.pluginPrefs = prefs
            self.savePluginPrefs()
        except Exception as exc:
            self.logger.debug(f"Could not save the deleted-relay list: {exc}")

    def menuRestoreDeletedRelays(self, valuesDict=None, typeId=None):
        """Forget which relays were deleted, so each is created again when next heard."""
        with self.relay_lock:
            gone = sorted(self.ignored_relays)
            self.ignored_relays.clear()
        self._save_ignored_relays()
        if len(gone) == 1:
            self.logger.info(f"The deleted relay {gone[0]} will be created again the next "
                             f"time it is heard.")
        elif gone:
            joined = ", ".join(gone[:-1]) + " and " + gone[-1]
            self.logger.info(f"The deleted relays {joined} will be created again the next "
                             f"time each is heard.")
        else:
            self.logger.info("No relay has been deleted, so there is nothing to bring back.")
        return True

    @staticmethod
    def _relay_hour_sentence(name, hour_start, on_secs, calls, boiler=True):
        """One plain sentence about an hour of a relay, or None for a quiet hour.

        hour_start is the local start of the hour, its fold telling the two 1am hours of
        the October change apart; the end is read from the real hour after it, so the hour
        the clocks go forward reads "between midnight and 2am" (finding 100). A relay that
        may not be the boiler's is worded as closed, not as calling the boiler (finding 140).
        """
        minutes = int(round(on_secs / 60.0))
        if minutes == 0 and calls == 0:
            return None
        start = timetable.clock(hour_start.hour * 60)
        repeated = (hour_start.replace(fold=0).timestamp()
                    != hour_start.replace(fold=1).timestamp())
        if repeated:
            end = timetable.clock(((hour_start.hour + 1) % 24) * 60)
            when = ", after the clocks went back" if hour_start.fold else \
                ", before the clocks went back"
        else:
            end = timetable.clock(datetime.fromtimestamp(hour_start.timestamp() + 3600).hour * 60)
            when = ""
        if minutes >= 60:
            span = "the whole hour"
        elif minutes == 0:
            span = "under a minute"
        else:
            span = f"{minutes} minute{'s' if minutes != 1 else ''}"
        word = "call" if boiler else "spell"
        if calls == 0:
            count = ", carrying on from the hour before"
        elif calls == 1:
            count = f", in one {word}"
        else:
            count = f", in {calls} separate {word}s"
        what = "the boiler was called for heat" if boiler else "the relay was closed"
        return f"{name}: {what} for {span} between {start} and {end}{when}{count}."

    def _account_relay_hour(self, dev, states, now, boiler=True):
        """Add this pass to the relay's hour, and log the hour just finished once a new one
        starts. Replaces the line per switch (about 12 an hour in winter) with one an hour.

        Only a state the plugin can vouch for counts: an unknown one writes no onOffState,
        so it adds no burner time (finding 91). Hours are told apart by the real moment
        they start, not their clock reading, so the two 1am hours of the October change
        are two hours, not one of up to 120 minutes (finding 100)."""
        is_on = states.get("onOffState") is True
        hour = datetime.fromtimestamp(now).replace(minute=0, second=0, microsecond=0)
        key = int(hour.timestamp())
        rec = self._relay_hours.get(dev.id)
        if rec is None:
            self._relay_hours[dev.id] = {"hour": hour, "key": key, "on_secs": 0.0,
                                         "calls": 1 if is_on else 0, "last": now, "on": is_on}
            return
        gap = max(0.0, min(now - rec["last"], 60.0))   # a stalled loop must not invent burner time
        if rec["on"]:
            rec["on_secs"] += gap
        if key != rec.get("key"):
            line = self._relay_hour_sentence(dev.name, rec["hour"], rec["on_secs"], rec["calls"],
                                             boiler=boiler)
            if line:
                self.logger.info(line)
            rec.update(hour=hour, key=key, on_secs=0.0, calls=0)
        if is_on and not rec["on"]:
            rec["calls"] += 1
        rec.update(last=now, on=is_on)

    def _write_relay_states(self, dev, states, silent, now):
        """Write what changed, then the error state. The only code that sets or clears
        the relay's error. lastHeard on its own is written at most every ten minutes, so
        a relay reporting every few minutes does not add an SQL Logger row each time."""
        batch = []
        heard_only = True
        for key, value in states.items():
            if dev.states.get(key) == value:
                continue
            if key != "relayLastHeard":
                heard_only = False
            item = {"key": key, "value": value}
            if key in ("heatDemand", "relayDemand"):
                item["uiValue"] = "unknown" if value == RELAY_DEMAND_UNKNOWN else f"{value}%"
            batch.append(item)
        if batch and heard_only and \
                now - self._relay_heard_written.get(dev.id, 0.0) < RELAY_HEARD_WRITE_EVERY:
            batch = []
        if batch:
            self._write_states(dev, batch)
            if any(i["key"] == "relayLastHeard" for i in batch):
                self._relay_heard_written[dev.id] = now
            if "onOffState" in states and any(i["key"] == "onOffState" for i in batch):
                # DEBUG from 1.14.0: the hourly summary carries it to the Event Log.
                self.logger.debug(f"{dev.name}: {states['relaySummary']}")

        if silent:
            if getattr(dev, "errorState", "") != RELAY_ERROR_TEXT:
                try:
                    dev.setErrorStateOnServer(RELAY_ERROR_TEXT)
                except Exception as exc:
                    self.logger.debug(f"Could not set error state on '{dev.name}': {exc}")
            if dev.id not in self._relay_warned:
                self._relay_warned.add(dev.id)
                self.logger.warning(f"{dev.name}: {states['relaySummary']}")
        else:
            if getattr(dev, "errorState", "") == RELAY_ERROR_TEXT:
                try:
                    dev.setErrorStateOnServer("")
                except Exception as exc:
                    self.logger.debug(f"Could not clear error state on '{dev.name}': {exc}")
            if dev.id in self._relay_warned:
                self._relay_warned.discard(dev.id)
                self.logger.info(f"{dev.name}: heard from again.")

    def actionControlSensor(self, action, dev):
        """A relay device is read-only: Evohome switches the relay, not Indigo."""
        if action.sensorAction == indigo.kSensorAction.RequestStatus:
            self.logger.info(f"{dev.name}: {dev.states.get('relaySummary', '')}. "
                             "The relay reports on its own every few minutes.")
        else:
            self.logger.warning(f"{dev.name} cannot be switched from Indigo - the Evohome "
                                "controller decides when the boiler runs.")

    def _read_prefs(self):
        """Load MQTT settings and gateway ID from plugin preferences.

        Resolution order for each credential: IndigoSecrets.py (master) -> PluginConfig.
        If neither source provides the broker host, log an ERROR — the plugin
        cannot connect without one.
        """
        prefs = self.pluginPrefs

        def _as_int(key, default, lo, hi):
            """Coerce a pref to int with guard — prefs become strings after a dialog save."""
            try:
                val = int(str(prefs.get(key, default)).strip())
            except (ValueError, TypeError):
                self.logger.warning(f"Invalid value for '{key}', so the default {default} is used")
                return default
            return max(lo, min(hi, val))

        self.broker_host     = MQTT_BROKER   or prefs.get("mqtt_broker_host", "").strip()
        # Same order as the host: IndigoSecrets.py first, the dialog as the fallback.
        secret_port = self._secret_broker_port()
        if MQTT_BROKER and secret_port is None and str(MQTT_PORT).strip() not in ("", "0"):
            self.logger.warning(
                f"MQTT_PORT in IndigoSecrets.py is not a port number ({MQTT_PORT!r}), "
                "so the Broker Port from Configure is used instead"
            )
        self.broker_port     = secret_port or _as_int("mqtt_broker_port", 1883, 1, 65535)
        self.broker_username = MQTT_USERNAME or prefs.get("mqtt_username",    "").strip()
        self.broker_password = MQTT_PASSWORD or prefs.get("mqtt_password",    "").strip()
        self.debug           = bool(prefs.get("debug_logging",   False))

        # Power-cycle watchdog settings
        self.wd_enabled         = bool(prefs.get("watchdog_enabled", False))
        try:
            self.wd_plug_id = int(str(prefs.get("watchdog_plug_device", "")).strip() or 0)
        except (ValueError, TypeError):
            self.wd_plug_id = 0
        self.wd_offline_minutes = _as_int("watchdog_offline_minutes", 15, 5, 1440)
        self.wd_off_seconds     = _as_int("watchdog_off_seconds",     10, 3, 120)
        self.wd_max_cycles      = _as_int("watchdog_max_cycles",       3, 1, 20)

        # Per-valve tracking
        self.trv_stale_hours = _as_int("trv_stale_hours", TRV_STALE_HOURS_DEFAULT,
                                       TRV_STALE_HOURS_MIN, TRV_STALE_HOURS_MAX)
        self.trv_report_faults = as_bool(prefs.get("trv_report_faults", True), True)
        # Default True: silence about a zone we hold a device for is the fault this
        # whole feature exists to raise. Untick it where a zone legitimately has no
        # radiator valve — underfloor heating, or a zone driven by a relay — otherwise
        # that zone reports a silent valve for ever and trains its owner to ignore the
        # warning, which costs more than the warning is worth.
        self.trv_expect_every_zone = as_bool(prefs.get("trv_expect_every_zone", True), True)
        # Restore the persisted daily cycle counters so a reload mid-outage can't reset the cap.
        self.wd_cycle_day = str(prefs.get("wd_cycle_day", "")).strip()
        try:
            self.wd_cycles_today = int(str(prefs.get("wd_cycles_today", "0")).strip() or 0)
        except (ValueError, TypeError):
            self.wd_cycles_today = 0
        try:
            self.wd_last_cycle_ts = float(str(prefs.get("wd_last_cycle_ts", "0")).strip() or 0)
        except (ValueError, TypeError):
            self.wd_last_cycle_ts = 0.0
        if self.wd_enabled and not self.wd_plug_id:
            self.logger.warning(
                "Power-cycle watchdog is enabled but no plug device is selected, so "
                "the watchdog does nothing until one is chosen in Configure"
            )

        if not self.broker_host:
            self.logger.error(
                "No MQTT broker host configured. Set MQTT_BROKER in IndigoSecrets.py "
                "or fill in 'Broker Host' under Plugins -> RAMSES ESP -> Configure. "
                "Plugin cannot connect to the gateway until this is set."
            )

        # Extract gateway ID. The shared sanitiser handles corruption where the id was typed
        # multiple times so Indigo stored "18:20000218:20000218:..." with no whitespace.
        ctrl = str(prefs.get("controller_id", "")).strip()
        if re.match(r"^01:\d{6}$", ctrl):
            self.controller_id = ctrl

        self.ignored_relays = {a.strip() for a in str(prefs.get("ignoredRelays", "") or "").split(",")
                               if a.strip()}

        raw_gw_id = prefs.get("discovered_gateway_id", "")
        clean = self._sanitise_gateway_id(raw_gw_id)
        self.gateway_id = clean if clean else raw_gw_id.strip()   # empty or already valid

        # If the stored value was corrupted, rewrite it with the clean version
        if self.gateway_id != raw_gw_id:
            try:
                prefs["discovered_gateway_id"] = self.gateway_id
                self.pluginPrefs = prefs
                self.logger.info(
                    f"Gateway ID sanitised: was {repr(raw_gw_id)}, "
                    f"now {repr(self.gateway_id)}"
                )
            except Exception as exc:
                self.logger.warning(f"Could not save sanitised gateway ID: {exc}")

    @staticmethod
    def _port_from_secret(raw):
        """IndigoSecrets.MQTT_PORT as a usable port, or None when it is unset or unusable.

        The template ships it as the int 1883, but a hand-edited file may hold a string,
        so both are accepted. Blank, 0 and anything outside 1-65535 mean "not supplied"
        and the caller falls back to the dialog.
        """
        if isinstance(raw, bool):
            return None
        try:
            port = int(str(raw).strip())
        except (ValueError, TypeError):
            return None
        return port if 1 <= port <= 65535 else None

    @classmethod
    def _secret_broker_port(cls):
        """The port IndigoSecrets.py supplies, or None to use the dialog's.

        Read only when the file also names the broker. The shared template ships
        MQTT_PORT = 1883 with MQTT_BROKER blank, and a blank broker means "configure me
        in the dialog" — letting the template's port win there would override the port
        a user typed for their own broker.
        """
        if not MQTT_BROKER:
            return None
        return cls._port_from_secret(MQTT_PORT)

    # --------------------------------------------------------------------------
    # Menu callbacks
    # --------------------------------------------------------------------------

    def showPluginInfo(self, valuesDict=None, typeId=None):
        """Re-run the startup banner on demand from the Plugins menu."""
        extras = [("Timestamps in Log:", "ON" if self.timestamp_enabled else "OFF")]
        if log_startup_banner:
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion, extras=extras)
        else:
            indigo.server.log(f"{self.pluginDisplayName} v{self.pluginVersion}")
            for label, value in extras:
                indigo.server.log(f"  {label} {value}")

    def menuShowTrvStatus(self, valuesDict=None, typeId=None):
        """Log what is known about every valve, worst first."""
        now   = time.time()
        stale = self.trv_stale_hours * 3600.0
        listened = self._listening.listened
        with self.trv_lock:
            addrs = self.trv.addresses()
            zones = sorted(self.trv.known_zones())
            summaries = {z: self.trv.zone_summary(z, now, stale, self._trv_listening_since,
                                                  listened)
                         for z in zones}
            silent = self.trv.silent_since(now, stale)
        indigo.server.log("=== RAMSES valve battery and liveness ===")
        indigo.server.log(f"  Valves heard: {len(addrs)} across {len(zones)} zone(s)")
        indigo.server.log(f"  Silent after: {self.trv_stale_hours} hours"
                          f"{'' if self.trv_report_faults else ' (device errors switched off)'}")
        # Time the radio could really be heard, not the time since start-up: an outage in
        # between does not count towards calling a valve silent.
        listening = listened(self._trv_listening_since, now)
        indigo.server.log(f"  Listening for: {int(listening // 60)} minutes")
        if not addrs:
            indigo.server.log("  Nothing heard yet: valves transmit only when they have "
                              "something to say, so give it a while.")
            return True
        for zone in zones:
            dev  = self._find_zone_device(zone)
            name = dev.name if dev else f"Zone {zone}"
            indigo.server.log(f"  {name}: {describe(summaries[zone], now)}")
        unplaced = [a for a in addrs
                    if all(a not in (summaries[z]["addresses"] or "") for z in zones)]
        if unplaced:
            indigo.server.log(f"  Heard but not yet placed in a zone: {', '.join(unplaced)}")
        if silent:
            # By the wall clock, so it names the time since each was heard. Whether that is
            # a fault is in the zone lines above, which count only time spent listening.
            indigo.server.log(f"  Not heard for over {self.trv_stale_hours} hours: " + ", ".join(
                f"{a} ({int(age // 3600)}h)" for a, age in silent))
        return True

    def menuForgetSilentTrvs(self, valuesDict=None, typeId=None):
        """Drop valves not heard for a week, so a replaced one stops flagging its zone.

        Deliberately a MENU ITEM and not a timer. A valve that has genuinely died is
        exactly the one that goes quiet, so forgetting it automatically would delete
        the warning rather than raise it; dropping one is a decision for a person.
        """
        now = time.time()
        with self.trv_lock:
            gone = [a for a, _ in self.trv.silent_since(now, 7 * 24 * 3600.0)]
            for addr in gone:
                self.trv.forget(addr)
        if not gone:
            indigo.server.log("[TRV] Nothing to forget: no valve has been silent for a week.")
            return True
        # Recompute from scratch: a forgotten valve changes its zone's summary.
        self._trv_published.clear()
        self._trv_warned.clear()
        self._save_trv_state()
        indigo.server.log(f"[TRV] Forgot {len(gone)} valve(s): {', '.join(gone)}. "
                          f"Each will be picked up again if it starts transmitting.")
        return True

    def menuToggleTimestamps(self):
        self.timestamp_enabled = not self.timestamp_enabled
        # Use the reassignment pattern (not bare item-assignment) so the value is staged in
        # the prefs dict Indigo flushes on shutdown.
        prefs = self.pluginPrefs
        prefs["timestampEnabled"] = self.timestamp_enabled
        self.pluginPrefs = prefs
        # Saved at once, as the deleted-relay list is (07-12-2026, heating review B9): left for
        # the flush at shutdown, the switch was lost if the plugin host stopped any other way.
        try:
            self.savePluginPrefs()
        except Exception as exc:
            self.logger.debug(f"Could not save the timestamp setting: {exc}")
        if self._ts_filter:
            self._ts_filter.enabled = self.timestamp_enabled
        state = "ON" if self.timestamp_enabled else "OFF"
        indigo.server.log(f"[{self.pluginDisplayName}] Timestamps in Log -> {state}")
