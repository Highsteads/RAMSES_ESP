#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_relay_labels.py
# Description: Heating deep review batch B10 (07-12-2026): the relay device's labels name
#              no boiler, because since finding 140 a hot-water or zone-valve relay gets a
#              device of the same type, and every XML file in the bundle is plain ASCII.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026 UK
# Version:     1.0

import glob
import os
import xml.etree.ElementTree as ET

SERVER_PLUGIN = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..",
    "RAMSES_ESP.indigoPlugin", "Contents", "Server Plugin"))


def _relay():
    root = ET.parse(os.path.join(SERVER_PLUGIN, "Devices.xml")).getroot()
    device = root.find(".//Device[@id='ramsesBoilerRelay']")
    assert device is not None
    return device


def test_the_relay_state_labels_name_no_boiler():
    state = _relay().find(".//State[@id='relayStatus']")
    assert state.find("TriggerLabel").text == "Call for heat changed"
    assert state.find("ControlPageLabel").text == "Call For Heat"
    options = {o.get("value"): o.text for o in state.findall(".//Option")}
    assert options == {"unknown": "Not known yet", "on": "Calling for heat",
                       "off": "Not calling for heat"}


def test_the_relay_dialog_says_it_may_not_be_the_boilers():
    label = _relay().find(".//Field[@id='relayInfo']/Label").text
    assert "the boiler relay, or another" in label


def test_the_relay_type_and_its_menu_name_no_boiler():
    """Heating review B11 (B10 audit N2): the device type and the Bring Back menu item fit a
    hot-water relay as well as the boiler's."""
    assert _relay().find("Name").text == "RAMSES Relay"
    menu = ET.parse(os.path.join(SERVER_PLUGIN, "MenuItems.xml")).getroot()
    item = menu.find(".//MenuItem[@id='menuRestoreDeletedRelays']")
    assert item.find("Name").text == "Bring Back Deleted Relays"


def test_every_xml_file_in_the_bundle_is_ascii():
    files = sorted(glob.glob(os.path.join(SERVER_PLUGIN, "*.xml")))
    assert files
    for path in files:
        with open(path, encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                assert line.isascii(), f"{os.path.basename(path)}:{number} is not ASCII"
