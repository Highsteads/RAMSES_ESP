---
title: When something goes wrong
nav_order: 11
---

# When something goes wrong

Each section starts with what you see, then what it means and what to do.

## The log says "No MQTT broker host configured"

The plugin has no address for the MQTT broker, so it cannot connect. Fill in **Broker Host** in **Plugins → RAMSES ESP → Configure**, or add `MQTT_BROKER` to your `IndigoSecrets.py` file, as the [Settings](settings.md) page explains.

## The log says "MQTT connection refused", "MQTT connection failed" or "Cannot reach the MQTT broker"

The plugin reached for the broker and could not get in.

- **"Not authorized"** or **"Bad user name or password"** — check **Username (optional)** and **Password (optional)** in the settings, or the matching lines in `IndigoSecrets.py`, which win over the settings.
- **"connection failed"** or **"Cannot reach the MQTT broker"** — check the broker's address and port, and that the broker is running.

The plugin keeps trying by itself and says so once rather than on every try, so once the fault is put right it connects by itself. If it cannot reach the broker for five minutes, it also sends an alert.

## The log says "The paho-mqtt library is missing"

The plugin talks to the broker through a library called paho-mqtt, which Indigo installs the first time the plugin starts. If the internet was down at the time, that install did not finish. Reload the plugin with the internet up. If the line comes back, delete the file it names inside the plugin bundle, and reload the plugin again.

## No zone devices appear

The plugin is not hearing the gateway.

- Check the Event Log for a line saying the plugin connected to the broker. If there is none, see the sections above.
- Check that **Discovered Gateway ID** in the settings has been filled in. If it is still empty, the gateway is not reaching the broker — check it has power, that it is on your Wi-Fi, and that its broker settings are right, as [Getting started](getting-started.md) describes.
- Tick **Enable Debug Logging** for a few minutes. If you see nothing arriving, the gateway is not sending. If messages arrive but no zones appear, the gateway may be out of radio range of the Evohome controller.

## The log says "Second gateway seen"

Two RAMSES-ESP gateways are sending to the same broker. The plugin uses the first one it found and ignores the other.

## Setting a temperature does nothing

The Event Log says why:

- **"not connected to its MQTT broker"** — the plugin has lost the broker. See the sections above. The log says this once, not for every setting refused.
- **"the gateway has not been found yet"** — the plugin has not heard the gateway yet. This too is said once.
- **"no valid controller ID"** — the plugin has not yet heard a reading from the Evohome controller. Wait for the zone's first reading, then try again.
- **"the gateway is offline"**, **"not hearing the Evohome controller"** or **"passing on no radio messages"** — the gateway cannot carry a setting just now. See [Keeping the gateway running](gateway-watchdog.md).

A setting from Indigo's own thermostat actions that cannot be sent is a warning naming the room, the temperature and the reason, written once for each room until a setting gets through.

## The log says Evohome will not set a room above or below a temperature

Each Evohome zone can have its own lowest and highest temperature, set on the controller. Evohome holds a setting outside them at the limit, and the plugin counts that as its own setting. The line is written once for each room and limit. To use a temperature outside it, change the zone's limits on the Evohome controller.

## The log says a setting was never sent, or that Evohome did not confirm it

The line names the room and the reason. *Never sent* means the gateway or the broker was down for the two minutes the setting waited, or until its end time passed. *Did not confirm* means the setting went out but the controller never reported it back. Whatever sent the setting can send it again.

## The log says the record of settings sent before the restart could not be read

The file was damaged, so the plugin started without it. Nothing needs doing, as it writes a new one with the next setting. Until then, the controller's report of a setting sent just before the restart may show as *manual*.

## A zone will not go back to its schedule

A temperature set with Indigo's own thermostat actions, such as **Set Heat Setpoint**, is a permanent override, which the zone keeps until something changes it. For a temperature that should lapse by itself, use the plugin's **Set Temperature for a While** action instead: when its time runs out, Evohome puts the zone back on its timetable, as [Actions and triggers](actions-and-triggers.md) explains. The plugin has no action to end an override straight away, so do that on the Evohome controller.

## A radiator valve ignores the temperature I set

The plugin sets a zone's temperature on the Evohome controller, not on a valve, and the controller passes it on to the valves in that zone. The zone's **Heat Setpoint** in Indigo shows the temperature the controller reports for the zone, so check that first. If it is right and a valve still heats to something else, check the valve's batteries, and that it is still paired to your controller and to the right zone. How a valve behaves after someone turns its wheel by hand has not been tested with this plugin. If the controller reports the change, the zone's **Changed By** shows *manual*.

## Turning a zone off in HomeKit does nothing

Evohome zones only heat, so the plugin keeps every zone in Heat. To stop a room heating, set a low temperature instead — the lowest the plugin sends is 8 °C.

## A zone shows "valve silent"

A radiator valve in that zone has not been heard for longer than the silence time in the settings.

- Check the valve's batteries.
- Check the valve is still paired to your Evohome controller, and to the right zone.
- If you have replaced the valve, choose **Plugins → RAMSES ESP → Forget Valves Not Heard For 7 Days** once the old one has been quiet for a week.
- If the zone has no radiator valve at all, untick **Warn when a zone's valve has never been heard at all** in the settings.

When the valve is heard again, the error clears by itself.

## Valve Status stays "Not known yet"

Either no valve in that zone has been heard yet, or the plugin has not been listening for long enough. After a restart the plugin waits until it has been listening for longer than the silence time before calling any valve silent, and time when the gateway was offline or the plugin had lost its broker does not count. Choose **Plugins → RAMSES ESP → Show Valve Battery and Liveness** to see what it has heard so far.

## Valve Battery (%) shows "unknown"

No valve in that zone has sent a battery report yet. Valves send one only now and then, so give it time.

## Online (broker link) shows "false"

The plugin lost its connection to the MQTT broker. It reconnects by itself, and **Online (broker link)** goes back to **true** with the next reading. If the broker stays away for five minutes, you get an alert.

## Gateway Status shows "Offline"

The broker has reported that the gateway dropped off the network. **Online (broker link)** can still read **true** at the same time, because the plugin's own connection to the broker is fine. Check the gateway's power and your Wi-Fi, or let the [power-cycle watchdog](gateway-watchdog.md) deal with it.

## The log says the gateway has passed on no radio messages

The gateway is still connected to the broker and says it is online, but nothing from the radio has come through it for 15 minutes. The plugin treats that as offline: **Gateway Status** shows **Offline**, a **The heating gateway is hearing nothing** alert follows after five more minutes, and the [power-cycle watchdog](gateway-watchdog.md) can switch it off and on. It says so again when messages arrive. The gateway rejoining the broker does not end this, only a message from the radio does.

## The log says the gateway has heard nothing from the Evohome controller

The gateway is online and still hears other heating devices, such as the radiator valves, but no message from your controller has come through it for 15 minutes. A controller normally broadcasts every three minutes. While this lasts, nothing Indigo sends is taken up, so the plugin treats the gateway as offline: **Gateway Status** shows **Offline**, a new temperature is refused with the reason, an **Evohome controller not heard** alert follows after five more minutes, and the [power-cycle watchdog](gateway-watchdog.md) can switch the gateway off and on.

There are two causes. The gateway's receiver can lose sensitivity, so that it hears nearby devices and misses the controller, and switching the gateway off and on cleared this on mine. Or the controller itself is off the air: look at its screen, its power and its batteries. The log says so when the controller is heard again.

## The log says Evohome has not confirmed a setpoint

The plugin sent a new temperature five times and the controller has not reported it back in five minutes. From 1.17.0 the controller has to report back the whole setting, the temperature, whether it is timed or permanent, and when it ends, before the plugin counts it as taken, so a timed setting renewed at the same temperature is resent if the new end time does not arrive. The controller may be out of range of the gateway, or the radio may be busy. The zone keeps showing the temperature the controller last reported, which is the one it is really using.

## I got a "The heating gateway is offline" alert

The gateway has been off the network for five minutes. Check its power and your Wi-Fi. If it does not come back by itself, switching its power off and on usually brings it back, which the [power-cycle watchdog](gateway-watchdog.md) can do for you. With the watchdog on, the alert says when that will happen, or why it may not.

## I got a "Room temperatures have stopped arriving" alert

The Evohome controller is still being heard, but it has sent no room temperatures for 20 minutes, when it normally sends them about every three minutes. The 20 minutes count only time the plugin could hear the radio, and one room missing from the controller's broadcast does not count. The rooms in Indigo keep their last temperatures until new ones arrive. Settings still reach the controller, so the plugin refuses nothing and the watchdog leaves the gateway alone. While the alert is open the plugin asks the controller for a room temperature up to four times, 30 minutes apart, and the Event Log says whether it answered. If it answers, the controller hears the gateway and only its broadcast has stopped. If it does not, look at the controller first, then at where the gateway sits. The plugin never restarts the gateway for this. A **Room temperatures are arriving again** alert follows when they do come back.

## I got a "The heating plugin has lost its MQTT broker" alert

The plugin has not been able to reach its MQTT broker for five minutes, so no radiator changes can reach Evohome. Check that the broker is running, and see the sections above. The plugin reconnects by itself once the broker is back, and sends **The heating plugin has its MQTT broker back**.

## The watchdog says the gateway is not being restarted because its plug cannot be reached

The gateway's smart plug is disabled, in error, or offline in Indigo, so the watchdog did not try to switch it. As the plug and the gateway usually share a network, this normally means the Wi-Fi itself is down rather than the gateway being stuck. When the network comes back, the gateway usually comes back with it.

## The log says the watchdog's plug device is "not found"

The plug chosen in **Gateway Power Plug** no longer exists in Indigo. Choose it again in **Plugins → RAMSES ESP → Configure**.

## The log says the gateway timestamp is "pre-NTP"

The gateway has not yet set its own clock, so the plugin uses the Mac's time for **Last Seen**. There is nothing to do.

## The log says it could not read the Evohome timetable

The controller did not answer every request for the rooms named, usually because the radio was busy or a room was out of range for a moment. The plugin tries again an hour later, up to three times a day, and the line says when: *in 1 hour*, or *tomorrow* after the third try. Before 1.18.0 it started the whole read again straight away, all day. A restart in between does not lose the retry: the plugin reads again the same day. To try at once, use **Read Evohome Timetables Now** in the plugin menu.

## Still stuck?

Choose **Plugins → RAMSES ESP → Show Plugin Info**, copy the lines it writes to the Event Log, and post them on the [Indigo forum](https://forums.indigodomo.com) with a description of what you see. You can also [raise an issue on GitHub](https://github.com/Highsteads/RAMSES_ESP/issues).
