---
title: Version history
nav_order: 12
---

# Version history

The newest version is at the top.

## 1.21.1 — 28 December 2026

- **A temperature that is not a real number is refused.** A script or another plugin that sent `nan` or `inf` as a setting had it turned into 8 or 35 degrees and sent to the radiator. Now nothing is sent, the log says why, and a good setting already on its way is kept.

## 1.21.0 — 10 December 2026

When the **Room temperatures have stopped arriving** alert is open, the plugin now finds out whether the Evohome controller still answers.

- It asks the controller for a room temperature at once, then every 30 minutes, four times at most until the temperatures come back. The Event Log says whether each ask was answered within a minute.
- An answer means the controller still hears the gateway and only its own broadcast is missing. No answer points at the controller itself or the radio path to it.
- After a plugin start it listens for four minutes before any ask, so a restart cannot send one before the controller has had a chance to broadcast, and asks stay at least 30 minutes apart even if the saved count cannot be written.
- Each ask is one short radio message. It waits at least five seconds after a radiator setting and while the nightly timetable read is running, and is not sent while the gateway is offline or not hearing the controller. The count and the time of the last ask survive a restart.
- The answer covers one room only and does not count as the temperatures coming back. The gateway is never restarted for any of this.
- Each zone has a new **Room Temperatures** state: **Arriving**, **Stopped** (while the alert is open) or **Not known**. Use Indigo's **Device State Changed** trigger on it to act when the controller's temperatures stop.
- Built here, not yet proven in a real outage: the controller is known to answer the ask while its broadcast is working (seen 7 December), but not while it is missing.

## 1.20.3 — 10 December 2026

The **Request Zone Update** action and the guide now say what it does: the controller answers with zone 00 only, and broadcasts all its zones by itself every three minutes. The same is true of **Send Status Request** on any zone. The example radio addresses in the plugin are now made-up ones.

## 1.20.2 — 9 December 2026

While room temperatures were missing, the controller's one-room reply to **Request Zone Update** or **Send Status Request** counted as their return, so the plugin could say they were arriving again when they were not. Only the controller's own broadcast counts now. The reply still updates that room's temperature.

## 1.20.1 — 7 December 2026

The **Heating indicator** on each zone (the state HomeKit shows as "Heating") now follows the valves.

- While a valve in the zone has reported its heat demand in the last hour, the indicator is on when the **Heat Demand (%)** is above 0 and off when it is 0, whatever the room temperature is. Before, it came on whenever the room was more than 0.3 degrees below its setpoint, even with every valve shut.
- When no valve has reported in the last hour, the indicator falls back to the old rule, so it still works for a zone whose valves are silent.
- A zone marked offline still reads off.
- A temperature report no longer overwrites a demand-based reading with the temperature rule. The indicator is also brought into line when the demand changes, without waiting for the next temperature report.
- The indicator is written only when it changes, and only on a zone device that has it.

## 1.20.0 — 7 December 2026

Each zone now shows two more things its radiator valves were already telling the Evohome controller. RAMSES ESP heard both before, but used them only to tell that a valve was alive.

- **Window**: **Open** when a valve in the zone senses an open window, **Closed** when its valves say the window is shut, and **Not known** until a valve has reported, or once the last report is three hours old. A valve repeats it about once an hour and whenever it changes. The valve's window function has to be switched on for this to mean anything. The Event Log says when a valve senses an open window and when it stops.
- **Heat Demand (%)**: how hard the zone is asking for heat, from 0 to 100, taken from the hungriest valve in the zone. It reads unknown until a valve has reported and once no figure has come for an hour.
- Use Indigo's **Device State Changed** trigger on **Window** to do something when a window is opened or shut.
- The readings are kept in a file beside the valve record, so a restart puts back what was known rather than turning every zone to Not known.
- Nothing new is sent to the radio. A report in a form the plugin cannot read is skipped and said once in the Event Log.
- Built from the documents, not yet proven: both states. Demand reports from this house's valves were heard in a listen, but no open window has been heard and the states have not been seen in a running plugin. The "about every twenty minutes" figure comes from the protocol notes and that one short listen. The Event Log says so the first time a valve's report is read.
- Also built from the documents, not yet proven: a zone's demand from an underfloor heating controller, or, for a zone with no valve reporting, from the controller's own message to the zone's relay, and a window report sent by the controller itself. The Event Log says so the first time one is read.

## 1.19.13 — 7 December 2026

Heating deep review batch B11: wording, from the audit of 1.19.12.

- The relay device type is now called **RAMSES Relay**, and the menu item **Bring Back Deleted Relays**, since a hot-water relay is handled the same way as the boiler's. The Event Log lines about deleting a relay and bringing it back say relay too, and read properly for one relay or several.

## 1.19.12 — 7 December 2026

Heating deep review batch B10: labels and tests, from the audit of 1.19.11.

- The relay device no longer assumes it is the boiler relay. A house with more than one Evohome relay, such as one for hot water, gets a device of this kind for each, so its state now reads **Call For Heat**, its trigger **Call for heat changed**, and the note in its settings says it can be any Evohome relay.
- New tests check that the Timestamps in Log switch is saved with its new value, and that this page opens with the plugin's own version.
- The 1.19.11 entry below now says only what is known about the longer asks.

## 1.19.11 — 7 December 2026

Heating deep review batch B9. When RAMSES ESP asks the Evohome controller for a zone's name (0004) or its mode (2349), the ask now carries two bytes, the zone number followed by 00. That is how ramses_rf asks for both when it polls a controller, and for the zone name it is the only form ramses_rf's message rules list, the one a Honeywell HR92 valve uses. Until now RAMSES ESP sent the zone number alone. Whether the controller answered that shorter form has not been checked. The Timestamps in Log menu switch is also saved straight away, rather than waiting for the plugin to shut down cleanly.

## 1.19.10 — 7 December 2026

The seventh batch from the deep review of the heating plugins: the wording of one warning and two test checks, from the audit of the sixth batch.

- If the record of an open room-temperature alert cannot be read and cannot be moved aside, the warning now gives the read error and the move error separately.

## 1.19.9 — 7 December 2026

The sixth batch from the deep review of the heating plugins: the wording of one warning and a test, from the audit of the fifth batch.

- A damaged room-temperature alert record is now reported as set aside only once it has really been moved to temp_feed.json.bad. If it cannot be moved, the warning says so.
- A new test checks that a zone whose address is mended and then broken again is warned about again on Indigo's own thermostat controls.

## 1.19.8 — 7 December 2026

The fifth batch of fixes from the deep review of the heating plugins: two small items and a test from the audit of the fourth batch.

- A thermostat whose address is not a zone number is now warned about once on Indigo's own thermostat controls as well, even when other rooms are set in between, and again only after that zone has been accepted.
- A damaged room-temperature alert record no longer stops the plugin starting if its folder cannot be found when the record is set aside.
- A new test checks that a refusal its caller reports is not marked as already reported.

## 1.19.7 — 7 December 2026

The fourth batch of fixes from the deep review of the heating plugins: three small items from the audit of the third batch, and two new tests.

- A zone whose address is not an Evohome zone number now gives one warning, then stays quiet until that zone is accepted, instead of warning on every call.
- The check of the oldest timetable read after a restart now asks the zone devices once, not every 5 seconds, while a zone has never been read.
- A damaged record of an open room-temperature alert is now set aside as `temp_feed.json.bad`, so its warning appears at one start only.
- Two new tests: one proves the Configure dialog's internal values are put back into the saved settings, and one proves the boiler relay's stored state is used only for the first hour after a start.

## 1.19.6 — 7 December 2026

The third batch of fixes from the deep review of the heating plugins: the boiler relay, the timetable and zone name reads, the Configure dialog, the alerts and the notes, and the items from the audits of the first two batches.

- A newer setting of the plugin's is no longer dropped when the radio report of an earlier one lands late, and no false warning about the room's limit is given for it.
- Set Temperature for a While refuses a disabled zone or a device that is not a zone, and gives the reason. An error inside it is now always answered with the same words, with the detail in the Event Log once per room.
- Once the boiler relay's state or the demand figures are an hour old, they read Not known yet or unknown instead of an old value.
- A new relay device is made only for a relay your own controller talks to. Any other relay heard for an hour is named once in the Event Log as possibly a neighbour's.
- With two or more relays, none is said to call the boiler, new ones are named "Relay 13:...", and on the October clock-change night each 1am hour gets its own line.
- Read Evohome Timetables Now with the gateway away says why and reads when it can, and a read that partly failed is repeated the same day after a restart.
- Zone name requests go out one at a time, five seconds apart, behind temperature settings.
- Saving Configure no longer resets the watchdog's daily count or brings back deleted relays.
- The room temperature alert survives a restart, and a gateway that keeps rejoining the broker no longer hides it.
- A Pushover that answers late stops the retries, and a hand change that ends on another day names the day.
- Read Evohome Timetables Now and Request Zone Update now sit in the plugin's own action submenu.
- Log text is plain ASCII, and the comments, docstrings and help pages match what the code does.

## 1.19.5 — 7 December 2026

The second batch of fixes from the deep review of the heating plugins: how settings are sent and confirmed, how the controller's reports are read, and who is said to have made a change.

- When the plugin hears a zone's temperature setting change but misses the controller's report of its mode, it now asks the controller for that zone's mode before saying who made the change, at most once every ten minutes per zone.
- Increase and Decrease Heat Setpoint step from a setting still on its way, so three quick presses make three steps.
- A setting from Indigo's own thermostat actions that cannot be sent is a warning naming the room, the temperature and the reason, once per room.
- An error inside Set Temperature for a While is answered as a refusal, with an error in the Event Log, instead of reaching the caller.
- A dropped setting is logged with the room's name and the real reason, and a renewed setting always goes out at least once before it can be given up.
- Settings sent in the last 15 minutes are remembered across a restart, so the plugin's own setting is not called a change by hand.
- Putting the Mac's clock back no longer stalls settings, and end times on the night the clocks go back are compared as real moments.
- Missing readings, figures no room can have, and zone names made only of padding are no longer taken as real.
- A new zone shows no temperature or setpoint until it is heard, its mode reads "unknown", and its first mode report is not called a change.
- A setting Evohome holds at a room's own limit counts as the plugin's, with one warning naming the limit.
- Temperature Last Reported uses the Mac's clock, and a setpoint report and a mode report heard together are each applied as what they are.
- The tests no longer read the real IndigoSecrets.py, so they give the same answer on GitHub as on the Mac.

## 1.19.4 — 7 December 2026

The first batch of fixes from a deep review of the heating plugins: the link to the MQTT broker, the watch on the gateway and the alerts.

- The plugin no longer stops for a minute when it loses its broker. It reconnects by itself, and makes a fresh connection only after ten minutes down.
- Losing the MQTT broker for five minutes sends an alert, and its return sends another.
- If room temperatures stop arriving for 20 minutes while the controller is still heard, the Event Log and an alert say so once, and again when they return.
- A gateway that passes on no radio messages stays offline until it passes one on, not until it rejoins the broker.
- Valve and boiler relay silence counts only time the plugin could hear the radio, so an outage no longer makes every valve silent.
- A valve last heard before a restart is no longer called answering, and the valve summary's age moves on as the hours pass.
- Every alert is now a plain sentence under a title that gives the news. The offline alert says when, or whether, the gateway will be restarted.
- Alerts reach the Pushover plugin without holding up the heating, and "may have no power" is no longer replaced by "restarted".
- Clearing or changing the gateway ID, or the broker user name or password, takes effect on Save with no restart.
- Settings refused while the broker is down or the gateway is not yet found are logged once as a warning. A setting lost to a broker outage blames the broker, not Evohome.
- Forgetting a zone's only valve clears its valve silent error. Readings that arrive just after a broker drop are kept. A missing paho library gives the right advice.
- After the gateway is restarted because it had stopped passing on radio messages, radiator settings are refused until it passes one on again, usually within a minute or two. Before, they were accepted and could be lost.

## 1.19.3 — 3 December 2026

A radiator setting sent straight after the plugin starts is now really kept. 1.19.1 was meant to fix this, but its wait only began once the broker connection had started, two seconds after the plugin says it is ready, and EvoHome Heating Controller sends its first settings within a tenth of a second of that. So after each restart those settings were still refused with "MQTT not connected" and arrived only on the heating plugin's next five-minute pass. The wait now starts when the plugin says it is ready and lasts up to six seconds.

## 1.19.2 — 30 November 2026

Housekeeping only: nothing changes in how the plugin works. The long version history at the top of plugin.py now lives only in the changelog.

## 1.19.1 — 24 November 2026

A radiator setting sent in the first instant after the plugin starts is no longer lost. EvoHome Heating Controller sends its first settings within a tenth of a second of this plugin saying it is ready, and until now those were refused with "MQTT not connected" because the connection to the broker was still being made. The plugin now waits for that first connection, for at most three seconds from when it was started. A broker that really is down still refuses the setting, with the same message.

## 1.19.0 — 24 November 2026

- **A gateway that stops hearing the controller is noticed.** On 23 November my gateway's receiver lost sensitivity. It went on hearing every radiator valve and the boiler relay, but lost the Evohome controller for anything from 20 minutes to two hours at a time, so no temperature I set was taken up, and nothing warned me, because the plugin only checked that *some* radio message was arriving. The plugin now times the last message from your own controller. After 15 minutes without one, while the gateway is online and other devices are still heard, it treats the gateway as offline.
- **What you see.** **Gateway Status** shows **Offline** on every zone. A new temperature is refused at once, and the Event Log says the gateway is not hearing the Evohome controller, instead of the setting being sent five times and given up on. After five more minutes an **Evohome controller not heard** alert goes to your phone, and an **Evohome controller heard again** alert follows when it returns.
- **The watchdog acts on it.** With the power-cycle watchdog switched on, the gateway is restarted through its plug, with the same timings and daily limit as for any other outage. Switching mine off and on cleared the fault at once. If the controller itself is off, restarting the gateway will not help, and the watchdog stops at its daily limit and says so.
- **Only the controller ends it.** A message from a valve, from a neighbour's controller, or the gateway rejoining the broker does not count. The outage ends when your own controller is heard.

## 1.18.2 — 17 November 2026

- **A phone alert that cannot be sent is tried again.** On 17 November the internet was down for some minutes while a router was swapped, the gateway dropped out, and the alert saying so was tried once and lost. An alert that does not go is now kept and tried again once a minute for up to half an hour. After that the plugin gives up on it and says so in the Event Log. Only the newest alert of each kind is kept, so a stale one is never sent after a newer one.
- **The restored alert owns up.** If the gateway comes back before the offline alert got through, the restored alert adds a line such as *The alert that it had gone offline, raised at 7:33pm, could not be sent.*
- **A plainer log line.** The Event Log used to say *Pushover send failed: unable to convert python exception*. It now says the Pushover plugin could not send the alert, most often because there is no internet, and that the plugin will keep trying. It is a warning, not an error, and it appears once, not once a try.
- **A Pushover plugin that is enabled but not running** now counts as an alert that did not go, and is tried again in the same way.

## 1.18.1 — 9 November 2026

- **Several zones at once all arrive.** When EvoHome Heating Controller set five rooms at once, for a boost, the plugin sent all five commands within a tenth of a second. The controller confirmed some at once and others only after several minutes. The plugin now sends one command every five seconds, and new settings go before repeats, so five rooms take about 20 seconds.
- **Quicker repeats.** A setting the controller has not confirmed is sent again every 15 seconds, five times in all, instead of every minute three times. The warning still comes after five minutes, and a renewal at the same temperature does not restart that clock.
- **Set Temperature for a While from a script** now answers *accepted* once the setting is queued to go, rather than once it has left.

## 1.18.0 — 24 October 2026

Fixes from a review of this plugin and EvoHome Heating Controller together.

- **A change made by hand is never undone by a retry.** If someone changed a zone at the controller, on a valve or in the app while one of Indigo's settings was still waiting to be confirmed, the plugin used to send its own setting again a minute later, over theirs. Now the change by hand cancels it. One of Indigo's own earlier settings arriving late is still recognised as Indigo's.
- **Changed By is right when the temperature is reported first.** The controller sometimes reports a new temperature before its full report of the zone's setting. The plugin then missed the change and kept the old **Changed By** and **Changed At**.
- **Set Temperature for a While tells a script whether it sent.** Called from a script, it now answers whether the setting left for the gateway, and why not if it did not. EvoHome Heating Controller 1.25.0 uses this.
- **Times survive the clocks going back.** A new zone state, **Changed At (seconds)**, gives the moment of a change as a count of seconds, which the repeated hour cannot confuse. A setting for a number of minutes now lasts that many real minutes on the night the clocks change.
- **A failed timetable read waits an hour.** It used to start again at once, all day. It now tries again an hour later, up to three times a day, and the log says when.

## 1.17.0 — 5 October 2026

- **A renewed timed setting is checked properly.** EvoHome Heating Controller renews a room's timed setting every so often at the same temperature with a later end time. The plugin used to count it as taken as soon as the controller's regular temperature broadcast showed the same temperature, which it would have shown anyway, so a renewal lost on the radio was never resent and the room could drop back to its timetable early. Now the controller has to report the whole setting back, the temperature, whether it is timed or permanent, and when it ends, and the plugin keeps resending until it does.
- **A change made by hand at the same temperature is no longer taken for Indigo's.** If somebody held a room for good at the temperature Indigo had set a few minutes earlier, the plugin called the change Indigo's, and EvoHome Heating Controller then overwrote it. A change now counts as Indigo's only when the kind of setting and its end time match what Indigo sent as well.
- **A new zone state, Temperature Last Reported (seconds),** gives the time of the last temperature as a count of seconds. The existing date and time follow the wall clock, which repeats an hour when the clocks go back on 25 October, so a reading could look minutes old when it was an hour old. EvoHome Heating Controller 1.18.1 uses the new state to work out how old a temperature is.

## 1.16.0 — 2 October 2026

- **Each zone says when its temperature was last reported.** The new **Temperature Last Reported** state moves only when the controller sends the zone's temperature. **Last Seen** also moves when the controller sends its setpoints, which it does whether or not the temperature arrives, so a temperature that had stopped updating could still look current. EvoHome Heating Controller 1.18.0 uses the new state to leave a room alone when its temperature is out of date.
- A new zone's state stays blank until its first temperature arrives, so its starting 0.00 cannot be taken for a real reading.

## 1.15.0 — 29 September 2026

- **Each zone says who last changed its temperature.** The new **Changed By** state reads *indigo* when Indigo sent it, *timetable* when the zone went back to its Evohome timetable, and *manual* when somebody changed it at the controller, on a valve's wheel or in the app. **Changed At** says when. A change made by hand also gets one line in the Event Log, such as *Bedroom 3 Radiator was set to 21 degrees until 10pm from outside Indigo.* EvoHome Heating Controller 1.16.0 uses this to leave a room alone after somebody changes it by hand.
- **Set Temperature for a While can run until a date and time**, up to a year ahead, instead of for a number of minutes. Tested on a real controller, which took an end date eight months away without complaint. EvoHome Heating Controller 1.16.0 uses it so its summer hold ends by itself on the day heating is due back.

## 1.14.0 — 29 September 2026

- **The boiler relay writes one line an hour instead of one per switch.** In winter the relay switches about six times an hour, which put twelve lines an hour into the Event Log. Now each hour in which the boiler ran gets one line, such as *Boiler Relay: the boiler was called for heat for 20 minutes between 7am and 8am, in 5 separate calls.* A quiet hour writes nothing.
- **A relay device you delete stays deleted.** It used to come straight back from the relay's next message. A new menu item, **Bring Back Deleted Boiler Relays**, undoes it.
- **A rare freeze is fixed.** When the plugin found its gateway for the first time during a reconnect, which only happens on a new install, it could stop responding.

## 1.13.0 — 29 September 2026

- **The plugin reads each zone's timetable from the Evohome controller every night** at 3:15am, over the radio and without the cloud, and shows it on the zone as **Timetable**, for example *Every day: 5am 17, 9am 18, noon 20, 7pm 21, 9pm 20, 10pm 16.* That timetable is what the zone follows when nothing overrides it, including when Indigo is not running.
- The Event Log says when a zone's timetable has changed since the night before, and names any zone that did not answer.
- New action and menu item: **Read Evohome Timetables Now**.
- Two more states, **Timetable Data** and **Timetable Read**, so other plugins can check the timetable. EvoHome Heating Controller 1.15.0 uses them to check it against its own plans.

## 1.12.0 — 28 September 2026

- **New action: Set Temperature for a While.** It sets a zone for a number of minutes, and when the time runs out Evohome puts the zone back on its own timetable by itself. For an automation that means a stopped Indigo hands the house back to Evohome instead of holding the last temperature indefinitely. Tested on a real controller: it took the setting at once and went back to the timetable when the time was up.
- **New state: Override Ends,** the time a temporary override runs out.
- **Zone Mode names every Evohome mode:** schedule, permanent override, temporary override, advanced override and countdown override.

## 1.11.0 — 28 September 2026

Fixes made before the heating comes back on for the winter.

- **A gateway that stops passing on radio messages is noticed.** It can stay connected, and say it is online, while nothing comes through it. After 15 minutes with no message the plugin now treats it as offline: **Gateway Status** shows **Offline**, the alert is sent and the power-cycle watchdog can act. Before, only the valves going silent six hours later gave it away, and they were blamed.
- **A setpoint shows only once Evohome has it.** The plugin used to show a new temperature the moment it sent it, even when the gateway was offline and it could never arrive. It now shows it once the controller reports it back, sends it again every minute (three times in all) until then, and says so if the controller has not taken it after five minutes. Nothing is sent while the gateway is offline.
- **Only your own controller counts.** Zone temperatures, setpoints, modes and names come only from messages the controller itself sends. The valves' own setpoint reports, which just after a change still carry the old value, no longer flick the setpoint back. A neighbour's Evohome in radio range is ignored.
- The valve summary reads properly: *The valve is answering*, not *The valve answering*.
- A garbled radio message is no longer logged as an error.
- Starting up writes one line to the Event Log instead of about twenty.

## 1.10.0 — 27 September 2026

**Indigo can now see when the boiler is being called for heat.** Evohome fires the boiler through a wireless relay, usually a BDR91, and the plugin now listens to it. See [Your boiler](boiler-relay.md).

- A new **Boiler Relay** device appears in the **RAMSES** folder the first time the relay is heard. It is an on/off sensor: **on** while the relay is closed and the controller is calling for heat.
- It shows how much heat the controller wants, when the relay last switched, and a one-line summary such as *Calling the boiler for heat since 7:05am*.
- If the relay is not heard for an hour, the device says **Silent**, takes the error **relay silent**, and the Event Log says so once.
- The device is read-only. Evohome decides when the boiler runs.

## 1.9.0 — 27 September 2026

**Each zone now says whether the gateway itself is alive.** The old **Online** state only ever followed the plugin's own connection to the broker, so it went on saying **true** when the gateway died, as long as the broker was still running.

- New state on each zone, **Gateway Status**, which reads **Online**, **Offline** or **Not known**, and follows the gateway rather than the broker.
- **Online** works as it always has, and is now labelled **Online (broker link)** so nobody takes it for the gateway.
- The settings save with **Broker Host** left blank when your `IndigoSecrets.py` file gives the broker's address. Before, the dialog would not save at all.
- The broker's port can now come from `IndigoSecrets.py` too, as `MQTT_PORT`, whenever the file also gives the address.
- A silent valve's **valve silent** error now stays on the zone until the valve is heard again. Before, the next temperature reading from the controller wiped it, usually within a minute, so Device Health Monitor could easily miss it.

## 1.8.0 — 19 September 2026

**The watchdog checks that the plug really switched.** Indigo does not report an error when a command to a plug goes nowhere, so the watchdog used to count a command as a power cycle whether or not the plug moved. When my Wi-Fi dropped for about an hour and a half, taking the gateway and its plug down together, the watchdog sent six commands that never reached the plug, reported two cycles that never happened, used up the day's three, and asked for a human — and the gateway came back by itself when the Wi-Fi did.

- A cycle now only counts, and the alert saying the gateway was cycled is only sent, once the plug has been seen to switch.
- If Indigo shows the plug as disabled, in error or offline, the watchdog does not try, and says the trouble looks like the network rather than a stuck gateway.
- Attempts that cut no power no longer use up the day's cycles, and a separate alert says when the plug could not be switched.
- A plug that does not report whether it is on or off is still cycled as before.

## 1.7.0 — 13 September 2026

**A valve that was already dead when the plugin started is now reported.** Before, a zone was only judged if a valve had been heard in it at least once, so a valve that had stopped before the plugin started listening stayed at "Not known yet" for ever. My Utility Room valve did exactly that for 103 days, until someone noticed a cold radiator.

- Every zone with a device is now judged, and a zone from which no valve has ever been heard is reported as silent once the plugin has been listening long enough.
- New setting, **Warn when a zone's valve has never been heard at all**, to untick for a zone with no radiator valve.

## 1.6.0 — 12 September 2026

**Each zone reports the battery and health of its own radiator valves.** Before, a dead valve went unseen until the room went cold, and there was no valve battery reading anywhere in Indigo.

- New states on each zone: **Valve Status**, **Valve Battery**, **Valve Battery (%)**, **Valve Last Heard**, **Valves In This Zone**, **Valve Addresses** and **Valve Summary**.
- The battery reading also goes into Indigo's own battery level for the device.
- Where a zone has more than one valve, each state reports the worse of them.
- A valve not heard yet shows as "Not known yet", never as silent or flat, and a restart cannot make a valve look silent.
- New settings for how long counts as silent, and whether a silent valve marks the zone in error.
- New menu items, **Show Valve Battery and Liveness** and **Forget Valves Not Heard For 7 Days**.

## 1.5.2 — 11 September 2026

The plugin carries a note of where its code lives on GitHub, the same way other Indigo plugins do. Nothing else changed.

## 1.5.1 — 8 August 2026

The **About** item in the Plugins menu opens this project's page. It went nowhere before.

## 1.5.0 — 27 July 2026

The plugin uses version 2.1 of the library it talks to the MQTT broker with, and a refused connection now gives the broker's own reason, such as "Not authorized", instead of a number.

## 1.4.1 — 21 July 2026

A refresh of the helper file the plugin shares with my other plugins. Log lines can no longer come out with the time printed twice. Nothing else changed.

## 1.4.0 — 26 June 2026

Fixes from a thorough review of the whole plugin.

- **The watchdog cannot leave the gateway without power.** It switches the plug off and back on in one go, and always switches it back on, even if the plugin is restarting at the time.
- A gateway that was already offline when the plugin started is now seen as offline, so the watchdog can act on it.
- Stray codes in the radio messages no longer create zone devices that do not exist.
- An unknown setpoint no longer resets a zone's setpoint to zero.
- A zone that has lost its connection no longer shows as heating in HomeKit.
- The lowest temperature the plugin sends is 8 °C instead of 5 °C, matching what the Evohome controller actually uses.

## 1.3.0 — 12 June 2026

**New power-cycle watchdog.** If the gateway stays offline for longer than you choose, the plugin switches off the smart plug that powers it, waits a few seconds and switches it on again, up to a set number of times a day, with an alert each time. I added it after a Wi-Fi change knocked my gateway off the network and it never rejoined, leaving my heating readings missing for ten days.

## 1.2.11 — 10 June 2026

Tidying of the code, with no change in how the plugin works.

## 1.2.10 — 25 May 2026

The plugin no longer restarts a zone device each time it saves that device's own settings. No change in how it works.

## 1.2.9 — 23 May 2026

Every log line starts with the time to the thousandth of a second, with a menu item to turn that off.

## 1.2.8 — 13 May 2026

**Zone Mode**, **Controller ID**, **Zone Name** and **Last Seen** were given new names inside Indigo, so any trigger, control page or script that used them needed setting up again, and their stored history was lost.

## 1.2.7 — 10 May 2026

- New **Show Plugin Info** menu item.
- The plugin no longer has a built-in broker address, and says so in the log if none is set.
- The broker details can come from the shared `IndigoSecrets.py` file, with the Configure dialog as the fallback.

## 1.2.6 — 5 May 2026

The gateway offline alert waits five minutes, so a short drop-out no longer sends one, and the restored alert is only sent if the offline alert was.

## 1.2.5 — 8 April 2026

New alerts through the Pushover plugin when the gateway goes offline and when it comes back.

## 1.2.4 — 4 April 2026

The broker address can come from the shared credentials file, as my own broker moved to the Mac that runs Indigo.

## 1.2.0

Setting a temperature from Indigo sends a permanent override, so the Evohome schedule no longer changes it back at the next schedule change.

Versions 1.2.1 to 1.2.3 are not recorded.

## 1.1.8 — 24 February 2026

Temperature changes made from Indigo are no longer written to the Event Log.

## 1.1.7 — 24 February 2026

HomeKit shows the zones as heating rather than off, and a request to switch a zone off keeps it in Heat.

## 1.1.6 — 24 February 2026

The zones show whether they are heating, and their mode, for HomeKit.

## 1.1.5 — 24 February 2026

**Zone Name** is filled in from the device's name until the controller sends the real one.

## 1.1.4 — 24 February 2026

The plugin asks the controller for the zone names when it starts.

## 1.1.3 — 23 February 2026

A message from a radiator valve no longer wipes a zone's controller ID, and a temperature change that failed to send is no longer logged as sent.

## 1.1.2 — 23 February 2026

The note that the gateway's clock has not been set is an ordinary log line rather than a warning.

## 1.1.1 — 23 February 2026

Creating a new zone device no longer causes an error.

## 1.1.0 — 23 February 2026

Zones became standard Indigo thermostats, so Indigo's own **Set Heat Setpoint** action works on them, and the plugin's own setpoint action was removed.

## 1.0.5 — 22 February 2026

**Last Seen** shows the right time when the gateway's clock has not been set, and **Zone Mode** no longer starts as "unknown".

## 1.0.4 — 22 February 2026

Zones take their names from the Evohome controller.

## 1.0.3 — 22 February 2026

Zone devices are created in a **RAMSES** folder, and **Last Seen** shows local time.

## 1.0.2 — 22 February 2026

A gateway ID stored several times over is read correctly.

## 1.0.1 — 21 February 2026

The plugin reconnects properly to the broker, and the settings are checked when you save them.

## 1.0.0 — 21 February 2026

The first release.
