---
title: Keeping the gateway running
nav_order: 7
---

# Keeping the gateway running

While the gateway is connected, it tells the broker it is online. If it drops off the network, the broker passes on that it has gone offline. A gateway can also stay connected and still pass on nothing from the radio: when no message has arrived for 15 minutes, the plugin treats it as offline too, and only a message from the radio ends that. The gateway rejoining the broker does not, because it says nothing about the radio. Every zone device shows this in its **Gateway Status**, which you can use in your own triggers, and the plugin can act on it in two ways.

A third case is a gateway that hears the radiator valves but not the Evohome controller. The controller broadcasts every three minutes, so when 15 minutes pass without a message from it, while other devices are still heard, the plugin treats the gateway as offline in the same way. The alert for this case is called **Evohome controller not heard**, with **Evohome controller heard again** when it returns, and the watchdog below acts on it too. Only a message from your own controller ends it.

The controller can also go on sending other messages while its room temperatures stop, which happened on mine for an hour, and Indigo then keeps showing each room's last temperature. When the controller is still heard but has sent no room temperatures for 20 minutes, the plugin writes a warning in the Event Log and sends a **Room temperatures have stopped arriving** alert, then **Room temperatures are arriving again** when they return. The 20 minutes run from the last room temperature that arrived, and count only time the plugin could hear the radio, so a gateway that keeps rejoining the broker does not start them again. One room dropping out of the controller's broadcast while the others still arrive does not count. Nor does the controller's one-room reply to **Request Zone Update** or **Send Status Request**: only its own broadcast shows the temperatures are back. While the alert is open, the plugin asks the controller for a room temperature, at once and then every 30 minutes, four times at most until the temperatures come back, and says in the Event Log whether it answered. An answer means the controller still hears the gateway and only its own broadcast is missing; no answer points at the controller itself or the radio path to it. Each ask is one short radio message, sent no closer than five seconds to a radiator setting, and the count and the time of the last ask are kept across a restart. Every zone's **Room Temperatures** state shows **Stopped** while the alert is open and **Arriving** once the broadcast is back. If the plugin restarts while the alert is open, it remembers the alert, and the one that follows says when the temperatures stopped instead of how long they were away. The gateway is not treated as offline for this. Radiator changes still reach the controller, so nothing is refused and the watchdog does not restart the gateway for it.

The plugin's own link to the broker matters too. If the plugin cannot reach the broker for five minutes, it sends **The heating plugin has lost its MQTT broker**, and **The heating plugin has its MQTT broker back** when it reconnects. The watchdog leaves the gateway alone for this, because restarting the gateway cannot mend the plugin's own connection.

## Alerts on your phone

If you have the Pushover plugin installed and enabled, the plugin sends an alert titled **The heating gateway is offline** once the gateway has been offline for five minutes, and one titled **The heating gateway is back** when it returns. For a gateway that is connected but passing on nothing, the first alert is titled **The heating gateway is hearing nothing**. A gateway that drops out and returns within five minutes sends nothing. With the watchdog below switched on, the offline alert also says when the gateway will be restarted, or why it may not be: its plug cannot be reached, or the day's restarts are used up. There is no setting for this — it is always on when the Pushover plugin is there, and the log says so when it is not.

An alert that cannot be sent, because the internet is down or the Pushover plugin has stopped, is not lost. The plugin tries it again once a minute for up to half an hour, and writes one line in the Event Log when it first fails and one when it is handed over or given up on. The same goes for the watchdog's alerts below. If the gateway comes back before the offline alert got through, the alert saying it is back also says that the earlier one could not be sent, and when it was raised. Alerts still waiting are forgotten if the plugin is restarted.

The plugin waits up to ten seconds for the Pushover plugin to take each alert, so a slow internet connection never holds up the heating. With no answer by then, it carries on and checks again a few seconds later. An alert still unanswered after five minutes counts as not sent and is tried again. If the Pushover plugin then takes the first try after all, the tries stop, and if it took a later try too, the Event Log says the alert may arrive twice. If an offline alert that was slow to hand over fails once the gateway is already back, the Event Log says so, and so does the alert saying the gateway is back, if it has not gone already. The Event Log says an alert was **handed to the Pushover plugin** rather than sent, because the Pushover plugin does not report whether Pushover itself accepted it. If it ever reports a refusal, the alert counts as not sent.

## The power-cycle watchdog

The gateway's firmware sometimes stops trying to rejoin the Wi-Fi after a failed attempt, and then it stays offline until its power is switched off and on. I found this out when a Wi-Fi change knocked mine off the network and my heating readings stopped for ten days.

If the gateway is plugged into a smart plug that Indigo can switch, the watchdog does that for you. To use it, open **Plugins → RAMSES ESP → Configure**, tick **Enable Power-Cycle Watchdog**, and choose the plug in **Gateway Power Plug**. The [Settings](settings.md) page explains the timings.

### What it does

1. When the gateway has been offline for the time you set — 15 minutes to start with — the watchdog first checks the plug. If Indigo shows the plug as disabled, in error, or offline, it does not try, because the plug and the gateway are nearly always on the same network, so the trouble is the network rather than a stuck gateway. It says so in the Event Log.
2. Otherwise it switches the plug off, waits for the plug to report that it is off, waits the number of seconds you set, and switches it back on. It tries up to five times to get the plug back on, checking each time that the plug reports it.
3. If the gateway is still offline, it tries again once the same length of time has passed, up to the number of times a day you set — three to start with.

A restart only counts, and the alert saying the gateway was restarted is only sent, once the plug has been seen to switch. If your plug does not report whether it is on or off, the watchdog cannot check, so it goes ahead without checking and the alert says so. If the plug does not come back on, the alert is **The heating gateway may have no power** instead, and nothing claims the gateway was restarted.

### The alerts it sends

These go through the Pushover plugin, if you have it.

| Alert | What it means |
|---|---|
| **The heating gateway was restarted** | The plug was switched off and on again. It says how many restarts there have been today, and how many a day are allowed. |
| **The heating gateway needs looking at** | The gateway is still offline after the most restarts a day allows. It needs looking at by hand. |
| **The heating gateway could not be restarted** | The watchdog has tried as many times as a day's restarts allow without managing to switch the plug, usually because the plug is off the network too. No power has been cut. |
| **The heating gateway may have no power** | The plug did not come back on after being switched off, so the gateway may be without power. Check the plug straight away. |

The daily count starts again each day, and is kept if the plugin restarts.
