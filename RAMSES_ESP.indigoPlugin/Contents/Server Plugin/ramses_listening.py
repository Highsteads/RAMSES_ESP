#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    ramses_listening.py
# Description: How long the plugin has really been able to hear the radio, so a valve or
#              the boiler relay is called silent only over time something could be heard.
#              Pure logic with no indigo import, so tests can drive it without a server.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0
#
# Why it exists (heating deep review, 07-12-2026, finding 14): silence used to be measured
# by the wall clock from start-up. A gateway, broker or radio outage longer than the six-hour
# valve limit made every valve "silent" at once, because nothing could be heard while the
# gateway was away. Only time spent listening is evidence that a device has stopped.
#
# The main loop notes once a pass (every 5 s) whether the plugin is listening. A spell is
# open while it is, and the clock adds up the spells that overlap the time asked about.

import threading

# Spells that ended longer ago than this are dropped. The valve limit can be set as high as
# 168 hours, so ten days keeps every spell that could change a verdict.
KEEP_SECONDS = 10 * 24 * 3600


class ListeningClock:
    """The spells of time the plugin was listening, and how much of a stretch they cover."""

    def __init__(self, keep_seconds=KEEP_SECONDS):
        self.keep_seconds = keep_seconds
        self._spells = []                 # [start, end]; end is None while the spell is open
        self._lock   = threading.Lock()   # the menu reads from Indigo's thread

    @property
    def listening(self):
        """True while a spell is open."""
        with self._lock:
            return bool(self._spells) and self._spells[-1][1] is None

    def note(self, now, listening):
        """Say whether the plugin is listening at `now`. Saying the same thing twice
        changes nothing, so the main loop can call this on every pass."""
        now = float(now)
        with self._lock:
            is_open = bool(self._spells) and self._spells[-1][1] is None
            if listening and not is_open:
                self._spells.append([now, None])
            elif not listening and is_open:
                self._spells[-1][1] = max(now, self._spells[-1][0])
            cutoff = now - self.keep_seconds
            while (len(self._spells) > 1 and self._spells[0][1] is not None
                   and self._spells[0][1] < cutoff):
                self._spells.pop(0)

    def listened(self, since, now):
        """Seconds spent listening between `since` and `now`. An open spell counts up to
        `now`."""
        total = 0.0
        with self._lock:
            spells = [list(s) for s in self._spells]
        for start, end in spells:
            end = now if end is None else end
            low, high = max(start, since), min(end, now)
            if high > low:
                total += high - low
        return total
