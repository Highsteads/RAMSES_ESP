#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    ramses_alerts.py
# Description: Keeps a Pushover alert that could not be sent and says when to try it again.
#              Pure logic with no indigo import, so tests can drive it without a server.
# Author:      CliveS & Claude Fable 5.2, Claude Opus 5.5
# Date:        17-11-2026 20:30, revised 07-12-2026
# Version:     1.1
#
# Why it exists (measured 17-11-2026): the router was swapped, the internet was down for some
# minutes, and the "gateway offline" alert was tried once, failed and was lost. The plugin
# logged "unable to convert python exception", which is what Indigo raises in the caller when
# another plugin's action raises.
#
# One message is kept per sender ("gateway", "watchdog", "watchdog-help", "broker",
# "tempfeed"). A newer message from the same sender replaces an older one still waiting. A
# waiting message is tried again no more often than RETRY_SECONDS and is dropped
# GIVE_UP_SECONDS after it was raised, so the retrying always ends.
#
# 1.1 (07-12-2026): "delivered" means handed to the Pushover plugin, which is all this plugin
# can see, so the log says that and no more. The words helpers below turn numbers into the
# words a person says, for the Pushover texts. Later the same day: a message notes when it was
# delivered, and note_lost() covers an "offline" message that failed after it was replaced.

from datetime import datetime

RETRY_SECONDS   = 60      # never try a waiting alert more often than this
GIVE_UP_SECONDS = 1800    # drop an alert this long after it was raised

KIND_OFFLINE  = "offline"
KIND_RESTORED = "restored"

_INDIGO_WRAPPED_ERROR = "unable to convert python exception"


def explain_failure(reason):
    """Why a send failed, in plain words.

    "unable to convert python exception" is Indigo's own wording for "the other plugin's
    action raised", and it tells a reader nothing. The usual cause is no internet.
    """
    text = str(reason or "").strip()
    if not text:
        return "the Pushover plugin gave no reason"
    if _INDIGO_WRAPPED_ERROR in text.lower():
        return "the Pushover plugin could not send it (most often because there is no internet)"
    return text


def clock_words(when):
    """A time of day as a person says it: 7:32pm, 7pm, 12:05am."""
    if not isinstance(when, datetime):
        when = datetime.fromtimestamp(float(when))
    hour   = when.hour % 12 or 12
    suffix = "am" if when.hour < 12 else "pm"
    if when.minute == 0:
        return f"{hour}{suffix}"
    return f"{hour}:{when.minute:02d}{suffix}"


def _minutes_words(seconds):
    minutes = max(1, int(round(seconds / 60.0)))
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


_SMALL_NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight",
                  "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
                  "sixteen", "seventeen", "eighteen", "nineteen", "twenty")

_ORDINALS = ("", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
             "ninth", "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth",
             "sixteenth", "seventeenth", "eighteenth", "nineteenth", "twentieth")


def count_words(n):
    """A count as a person writes it: "no", "one" ... "twenty", then figures."""
    n = int(n)
    return _SMALL_NUMBERS[n] if 0 <= n < len(_SMALL_NUMBERS) else str(n)


def ordinal_words(n):
    """First, second ... twentieth, then 21st, 22nd, 23rd, 24th."""
    n = int(n)
    if 0 < n < len(_ORDINALS):
        return _ORDINALS[n]
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _unit(n, one, many):
    return one if n == 1 else f"{n} {many}"


def duration_words(seconds):
    """How long something lasted, as a person says it.

    Minutes under an hour, hours and minutes under six hours, whole hours under two days,
    then whole days: "a minute", "an hour and 5 minutes", "7 hours", "3 days". Rounded
    to the nearest, halves up, and never less than a minute.
    """
    seconds = max(0.0, float(seconds or 0.0))
    minutes = max(1, int(seconds / 60.0 + 0.5))
    if minutes < 60:
        return _unit(minutes, "a minute", "minutes")
    if minutes < 6 * 60:
        hours, rest = divmod(minutes, 60)
        words = _unit(hours, "an hour", "hours")
        return words if rest == 0 else f"{words} and {_unit(rest, 'a minute', 'minutes')}"
    hours = int(seconds / 3600.0 + 0.5)
    if hours < 48:
        return _unit(hours, "an hour", "hours")
    return _unit(int(seconds / 86400.0 + 0.5), "a day", "days")


class AlertOutbox:
    """The alerts still waiting to be sent, one per sender.

    The caller does the sending. For each message it calls queue(), tries the send, and
    reports the outcome with record(). From its main loop it calls give_up() and then due().
    record() and give_up() hand back (level, text) log lines; the outbox itself logs nothing.
    """

    def __init__(self, retry_seconds=RETRY_SECONDS, give_up_seconds=GIVE_UP_SECONDS):
        self.retry_seconds   = retry_seconds
        self.give_up_seconds = give_up_seconds
        self.pending         = {}    # sender -> message dict
        self.lost_offline    = {}    # sender -> time an "offline" alert was raised and never sent

    def queue(self, sender, title, body, priority, now, kind=""):
        """Take a new message, replacing any older one still waiting from this sender.

        A "restored" message says so when the "offline" one before it never got through.
        """
        old = self.pending.pop(sender, None)
        if old is not None and old["kind"] == KIND_OFFLINE and old["failures"] > 0:
            self.lost_offline[sender] = old["raised"]
        if kind == KIND_RESTORED:
            lost_at = self.lost_offline.pop(sender, None)
            if lost_at is not None:
                body = (f"{body.rstrip().rstrip('.')}. The earlier alert about this, raised at "
                        f"{clock_words(lost_at)}, could not be sent.")
        else:
            self.lost_offline.pop(sender, None)
        message = {
            "title":      title,
            "body":       body,
            "priority":   priority,
            "kind":       kind,
            "raised":     now,
            "last_try":   None,
            "failures":   0,
        }
        self.pending[sender] = message
        return message

    def discard(self, sender):
        """Forget a waiting message without any log line (Pushover is not there at all)."""
        self.pending.pop(sender, None)

    def record(self, sender, delivered, now, reason=""):
        """Note the outcome of a send. Returns one (level, text) log line, or None.

        Only the first failure and the final delivery are worth a line; the failed tries in
        between return None so the log is not filled with them. "Delivered" means the
        Pushover plugin took the alert without saying it failed. Whether Pushover's own
        servers accepted it is the Pushover plugin's business, so the line says no more.
        """
        message = self.pending.get(sender)
        if message is None:
            return None
        if delivered:
            del self.pending[sender]
            message["delivered"] = True       # a late answer from an earlier try reads this
            if message["failures"] == 0:
                return ("info", f"Alert handed to the Pushover plugin: {message['title']}")
            waited = _minutes_words(now - message["raised"])
            return ("info", f"Alert handed to the Pushover plugin after {waited} of trying: "
                            f"{message['title']}")
        message["last_try"]  = now
        message["failures"] += 1
        if message["failures"] > 1:
            return None
        return (
            "warning",
            f"Pushover alert not sent yet: {message['title']} - {explain_failure(reason)}. "
            f"Trying again every {_minutes_words(self.retry_seconds)} "
            f"for up to {_minutes_words(self.give_up_seconds)}",
        )

    def note_lost(self, sender, message):
        """An "offline" message that a newer one replaced while it was still being handed
        over turned out not to be sent (07-12-2026, audit of batch B1, N4). queue() only knew
        of tries that had failed before the replacement. A "restored" message still waiting
        says so, as queue() would have made it say; one already sent cannot be changed, and
        the caller's log line is then the record."""
        if message.get("kind") != KIND_OFFLINE or message.get("delivered"):
            return
        waiting = self.pending.get(sender)
        if waiting is None or waiting["kind"] != KIND_RESTORED:
            return
        if "could not be sent" not in waiting["body"]:
            waiting["body"] = (f"{waiting['body'].rstrip().rstrip('.')}. The earlier alert "
                               f"about this, raised at {clock_words(message['raised'])}, "
                               f"could not be sent.")

    def give_up(self, now):
        """Drop every message that has waited too long. Returns one log line for each."""
        lines = []
        for sender in list(self.pending):
            message = self.pending[sender]
            if now - message["raised"] < self.give_up_seconds:
                continue
            del self.pending[sender]
            if message["kind"] == KIND_OFFLINE:
                self.lost_offline[sender] = message["raised"]
            lines.append((
                "warning",
                f"Pushover alert given up on after {_minutes_words(now - message['raised'])}: "
                f"{message['title']} - it was never delivered",
            ))
        return lines

    def due(self, now):
        """The senders whose waiting message should be tried again now."""
        ready = []
        for sender, message in self.pending.items():
            if message["failures"] == 0 or message["last_try"] is None:
                continue                      # not yet tried: the caller is about to
            if now - message["last_try"] >= self.retry_seconds:
                ready.append(sender)
        return ready
