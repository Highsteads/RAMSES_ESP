---
title: How it works
nav_order: 4
---

# How it works

You do not need to know any of this to use the plugin. It is here for anyone who likes to know what is going on.

## The path a reading takes

1. Your Evohome controller and radiator valves talk to each other by radio.
2. The RAMSES-ESP gateway hears that radio and turns each message into text.
3. The gateway sends the text over your Wi-Fi to the MQTT broker.
4. The plugin collects it from the broker and updates the zone's device in Indigo.

A change you make in Indigo goes the other way: the plugin hands a message to the broker, the gateway transmits it, and the controller acts on it as it would on a change made at the controller itself.

Nothing on this path uses the internet or Honeywell's servers, so it carries on working when they are down.

## Finding the gateway

When the plugin connects to the broker, it listens for the gateway announcing itself. The first gateway it hears is the one it uses, and it saves the gateway's ID in the plugin's settings. If it hears a second gateway, it ignores it and says so in the Event Log.

If the plugin loses its connection to the broker, it tries again by itself, after a second at first and then at longer gaps of up to a minute, until the broker answers. If it has still not got back after ten minutes, it starts a fresh connection. A broker lost for five minutes sends an alert, as [Keeping the gateway running](gateway-watchdog.md) explains.

If you clear **Discovered Gateway ID** in the settings, or change it, the plugin stops listening to the old gateway and looks for the new one as soon as you click Save.

## What it reads

The Evohome controller broadcasts the temperature and the setpoint of every zone about every three minutes, and the plugin reads four kinds of message from it:

- **the temperature of each zone,**
- **the setpoint of each zone,**
- **each zone's mode** — following its schedule, or overridden,
- **each zone's name.**

The plugin takes a zone's temperature, setpoint, mode and name only from messages the controller itself sends. The valves also send their own setpoint to the controller, and just after a change that is still the old one, so it is not used. Each radiator valve also sends out its own reading, but where a zone has two valves — one in the sun and one on a cold wall, say — the two can differ by a good deal, and taking both would make the zone's temperature jump about. The controller's figure is the one Evohome itself heats to.

Figures no room can have are not taken as readings: a temperature below -20 °C or above 60 °C, a setpoint below 5 °C or above 35 °C, and the values RAMSES uses to mean *no reading*.

The controller reports a zone's setpoint every few minutes, but its mode only when it changes. If the plugin hears a zone's new setpoint without the report of the mode that goes with it, it asks the controller for that zone's mode, at most once every ten minutes for each zone, in turn with any settings being sent.

Every message a radiator valve sends, whatever it is about, tells the plugin that valve is still alive. That is what the [valve health](valve-health.md) states are built from.

The plugin also listens to the boiler relay, which reports whether it is closed, and to the controller's two figures for how much heat it wants. Those make up the [Boiler Relay](boiler-relay.md) device.

Each radiator valve tells the controller, about every twenty minutes (the protocol notes say so, and one short listen agreed), how hard it wants heat for its zone, and about once an hour, and whenever it changes, whether its window detection senses an open window. The plugin reads both from the valves talking to your own controller, never a neighbour's, and shows them on the zone as **Heat Demand (%)** and **Window**. It keeps the latest of each, with the time it arrived, in a file beside the valve record, so a restart does not lose them. A zone reads unknown if no valve has reported in the last hour (the last three hours for a window).

**Only your own controller counts.** The plugin remembers the first Evohome controller it hears and ignores any other, so a neighbour's Evohome in radio range cannot change your zones. It says once in the Event Log when it hears another controller.

## Setting a temperature

When you set a zone's temperature from Indigo, the plugin sends it as a **permanent override**. The zone keeps that temperature until something changes it, and the Evohome schedule does not change it back at the next schedule change. The plugin has no action to put a zone back on its schedule, so do that on the Evohome controller. For a temperature that should lapse by itself, use **Set Temperature for a While**: it sends a **temporary override** with an end time, and when that passes Evohome puts the zone back on its timetable. I tested that on my own controller, and its clock ran about a minute fast, so an override may end a minute early.

A temperature is always kept between 8 °C and 35 °C. The Evohome controller will not go below about 8 °C, so the plugin does not either, which keeps Indigo showing the same figure the controller uses. Each zone can also have its own lowest and highest temperature on the controller. Evohome holds a setting outside them at the limit, the plugin counts that as its own setting, and the Event Log says so once for that zone.

The device shows the new setpoint once the controller reports it back, usually within a few minutes. Settings for several zones go out one every five seconds, so the controller is not sent a burst it can miss. Until the controller reports a setting back the plugin sends it again every 15 seconds, five times in all, and if the controller has still not reported it after five minutes the Event Log says so. Nothing is sent while the gateway is offline, because it could never arrive: the Event Log says so once for each zone. Nothing is sent while the plugin has lost its broker either, and the Event Log says so once. A setting that was waiting when the broker went is reported as never sent, or given up, because of the broker, so the log does not blame Evohome for it. Any setting that is dropped is named in the Event Log with its room and the reason. A setting sent again before the controller has reported the last one keeps the old five minutes, but always goes out at least once. The gaps and waits are timed so that the Mac's clock being put back cannot hold the settings up.

The plugin keeps a record of what it sent in the last 15 minutes in a file beside its valve record, so after a restart it still knows its own settings when the controller reports them back.

## The time on readings

The gateway puts a time on every message. Until the gateway has set its own clock from the internet, those times read as 1970, so the plugin uses the Mac's time instead and says so once in the Event Log. **Temperature Last Reported** always uses the Mac's time, taken as the message arrives, whatever the gateway's clock says.

## What goes in the log

The Event Log shows the plugin connecting, the gateway being found, each new zone device being created or renamed, a valve going silent and answering again, and anything the watchdog does. Temperature changes you make are not logged, to keep the log quiet. Tick **Enable Debug Logging** in the settings to see every message the plugin receives, which is only worth doing when chasing a problem.
