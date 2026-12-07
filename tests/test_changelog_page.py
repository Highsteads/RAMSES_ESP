#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_changelog_page.py
# Description: The guide's version history (docs/changelog.md) must open with the bundle's
#              version. test_version_consistency.py checks the README, not this page, so a
#              release could ship with its entry missing (heating review B10, B9 audit M13).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026 15:50 UK
# Version:     1.0

import os
import plistlib
import re

ROOT      = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
PLIST     = os.path.join(ROOT, "RAMSES_ESP.indigoPlugin", "Contents", "Info.plist")
CHANGELOG = os.path.join(ROOT, "docs", "changelog.md")


def _headings():
    with open(CHANGELOG, encoding="utf-8") as fh:
        return re.findall(r"^## +(\d+(?:\.\d+)+)(?=\s)", fh.read(), re.M)


def test_the_version_history_opens_with_the_bundle_version():
    with open(PLIST, "rb") as fh:
        version = plistlib.load(fh)["PluginVersion"]
    headings = _headings()
    assert headings, "docs/changelog.md has no version headings"
    assert headings[0] == version, (
        f"docs/changelog.md opens with {headings[0]}, Info.plist says {version}")


def test_no_version_is_written_up_twice():
    headings = _headings()
    assert len(headings) == len(set(headings))
