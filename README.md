# RAMSES ESP for Indigo

**See and control your Honeywell Evohome heating from Indigo, locally over radio, with no Honeywell account or cloud.**

**Version:** 1.21.1 | **Author:** CliveS & Claude | **Needs:** Indigo 2025.2 or later, a RAMSES-ESP gateway and an MQTT broker

**[Read the full guide](https://highsteads.github.io/RAMSES_ESP/)** — setting up, what everything means, and what to do when something goes wrong.

---

## What it does

This plugin lets [Indigo](https://www.indigodomo.com) work with a **Honeywell Evohome** heating system without going through Honeywell's servers. It listens to the radio messages your Evohome controller and radiator valves already send to each other, and sends its own when you change a temperature, so it keeps working when the internet or Honeywell's servers are down.

- **Creates a thermostat in Indigo for each Evohome zone** by itself, as soon as it hears the zone on the radio, and names it after the zone once the controller sends the name.
- **Shows each room's temperature and target temperature,** kept up to date from the Evohome controller's own regular broadcasts.
- **Sets a room's target temperature** from Indigo, a control page, a schedule, a trigger or HomeKit, the same as any other Indigo thermostat. The zone keeps that temperature until something changes it.
- **Reports on the radiator valves themselves** — the lowest battery in each zone, when a valve was last heard, and whether any has stopped answering — so a dead valve shows up in Indigo rather than as a cold room.
- **Shows when a valve senses an open window, and how hard each zone is asking for heat,** from what the valves already tell the controller, so an Indigo trigger can act on a window opening and you can see which room is keeping the boiler busy.
- **Shows when the boiler is being called for heat,** from the Evohome boiler relay (BDR91), as an on/off device with the controller's heat demand alongside.
- **Tells you when the gateway goes offline,** when room temperatures stop arriving, or when the plugin loses its MQTT broker, through the Pushover plugin if you have it. When the temperatures stop, it asks the controller whether it still answers and says so in the Event Log.
- **Can switch the gateway off and on again** through a smart plug when it stays offline, and checks that the plug really switched.

## What it works with

| You need | What it is |
|---|---|
| **Honeywell Evohome** | The controller and its radiator valves. The plugin handles heating zones, not hot water. |
| **[RAMSES-ESP gateway](https://github.com/IndaloTech/ramses_esp)** | A small USB stick with a radio receiver tuned to the frequency Evohome uses, and a Wi-Fi chip that passes on everything it hears. It plugs into any USB power supply within radio range of your heating. |
| **An MQTT broker** | A small program, such as Mosquitto, that passes messages between devices on your network. The gateway posts what it hears there, and the plugin collects it. It can run on the Mac that runs Indigo. |

## What has been proven

| Part | Status |
|---|---|
| Zone temperatures, setpoints, modes, names and timetables from an Evohome controller | Proven here |
| Radiator valves (HR92): battery and liveness | Proven here |
| Radiator valves (HR92): window state and heat demand | Built from the documents, not yet proven |
| Boiler relay (BDR91) | Proven here |
| Heat demand from an underfloor heating controller (HCE80 or HCC80) | Built from the documents, not yet proven |
| A zone's demand from the controller's own message to the zone's relay (0008), for zones with no valve reporting | Built from the documents, not yet proven |
| A window report sent by the controller itself | Built from the documents, not yet proven |
| Asking the controller for a temperature while its broadcast is missing (Room Temperatures state) | Built here, not yet proven in a real outage |

If your system has one of the parts not yet proven, the plugin says so in the Event Log the first time it reads one. A note on the [Issues page](https://github.com/Highsteads/RAMSES_ESP/issues) saying whether it looked right would be very welcome.

## Installing

1. Go to the [Releases page](https://github.com/Highsteads/RAMSES_ESP/releases/latest) and download `RAMSES_ESP.indigoPlugin.zip`
2. Unzip the downloaded file — you will get `RAMSES_ESP.indigoPlugin`
3. Double-click `RAMSES_ESP.indigoPlugin` — Indigo will install it automatically

## Setting it up

1. Set the gateway up to send to your MQTT broker, as the [guide](https://highsteads.github.io/RAMSES_ESP/getting-started.html) describes.
2. Open **Plugins → RAMSES ESP → Configure**, fill in **Broker Host** with the broker's network address — the four numbers, such as `192.168.1.10` — and its username and password if it has them, then click **Save**.
3. Leave **Discovered Gateway ID** empty. The plugin finds the gateway by itself, and a thermostat for each zone appears in a device folder called **RAMSES** as the Evohome controller sends out its readings.

The [full guide](https://highsteads.github.io/RAMSES_ESP/) goes through each step, explains every setting, and covers what to do if something does not work.

## What's new

**v1.21.1** — A temperature that is not a real number, such as `nan` or `inf`, is now refused with a line in the log. Before, it was sent to Evohome as 8 or 35 degrees.

**v1.21.0** — While the **Room temperatures have stopped arriving** alert is open, the plugin asks the Evohome controller for a room temperature, at once and then every 30 minutes, four times at most, and the Event Log says whether it answered, so you can tell a controller that has stopped broadcasting from one the gateway can no longer reach. Each zone has a new **Room Temperatures** state (Arriving, Stopped or Not known) for triggers. The gateway is never restarted for it. Not yet proven in a real outage.

**v1.20.3** — The **Request Zone Update** action and the guide now say what it does: the controller answers with zone 00 only, and broadcasts all its zones by itself every three minutes. The same is true of **Send Status Request** on any zone. The example radio addresses in the plugin are now made-up ones.

**v1.20.2** — While room temperatures were missing, the controller's one-room reply to **Request Zone Update** or **Send Status Request** counted as their return, so the plugin could say they were arriving again when they were not. Only the controller's own broadcast counts now. The reply still updates that room's temperature.

**v1.20.1** — The **Heating indicator** on each zone, which HomeKit shows as "Heating", now follows the radiator valves' heat demand: on while any valve in the zone is asking for heat, off when none is. When no valve has reported in the last hour, it falls back to the old rule, on when the room is more than 0.3 degrees below its setpoint.

**v1.20.0** — Each zone now shows **Window** (Open, Closed or Not known, from the radiator valve's own window detection) and **Heat Demand (%)** (how hard the zone's valves are asking for heat). Use Indigo's Device State Changed trigger on Window to act when a window is opened or shut. Both come from radio messages the plugin already heard and used to throw away; it sends nothing new. Both are built from the documents and not yet proven: demand reports from this house's valves were heard in a listen, but no open window has been heard and the states have not yet been seen in a running plugin.

**v1.19.13** — The relay device type is now called RAMSES Relay and the menu item Bring Back Deleted Relays, since a hot-water relay is handled the same way as the boiler's.

**v1.19.12** — The relay device's labels no longer assume it is the boiler relay, as a hot-water relay gets a device of the same kind, so its state now reads Call For Heat. New tests check that the Timestamps in Log switch is saved with its new value.

**v1.19.11** — Asks to the Evohome controller for a zone's name or mode now carry two bytes, the zone number followed by 00, as ramses_rf asks for them when it polls a controller, and the Timestamps in Log switch is saved straight away.

**v1.19.10** — The seventh batch from a deep review of the heating plugins, wording only. When a damaged room-temperature alert record cannot be moved aside, the warning now gives the read error and the move error separately.

**v1.19.9** — The sixth batch from a deep review of the heating plugins, wording only. The warning about a damaged room-temperature alert record now says it was set aside only when it really was.

**v1.19.8** — The fifth batch of fixes from a deep review of the heating plugins. A zone with an address that is not an Evohome zone number now warns once on Indigo's own thermostat controls too, and a damaged room-temperature alert record can no longer stop the plugin starting.

**v1.19.7** — The fourth batch of fixes from a deep review of the heating plugins, all small. A zone with an address that is not an Evohome zone number now warns once instead of on every call, the timetable check after a restart no longer asks every zone device every 5 seconds, and a damaged room-temperature alert record is set aside so its warning shows once.

**v1.19.6** — The third batch of fixes from a deep review of the heating plugins. A newer setting is no longer dropped when the report of an earlier one arrives late, the boiler relay's state and demand now read unknown once they are an hour old instead of showing an old figure, a neighbour's relay no longer becomes a device, Saving Configure keeps the watchdog's count and your deleted relays, and the room temperature alert now survives a restart.

**v1.19.5** — The second batch of fixes from a deep review of the heating plugins, about sending settings and reading what the controller reports. The plugin now remembers the settings it has sent across a restart, so its own settings are no longer called changes by hand, asks the controller for a zone's mode when it missed the report of a change, steps Increase and Decrease from a setting still on its way, and no longer takes missing readings or impossible figures as real. A setting that cannot be sent now says which room it was for and why.

**v1.19.4** — The first batch of fixes from a deep review of the heating plugins. The plugin now rides out a lost MQTT broker without stopping, tells you when the broker or the room temperatures have gone missing for a while and again when they come back, and counts valve and boiler relay silence only while it could actually hear the radio, so one outage no longer makes every valve look dead. Every alert has been rewritten as a plain sentence.

**v1.19.3** — A radiator setting sent straight after the plugin starts is now really kept. 1.19.1 was meant to fix this, but its wait only began once the broker connection had started, two seconds after the plugin says it is ready, and EvoHome Heating Controller sends its first settings within a tenth of a second of that. So after each restart those settings were still refused with "MQTT not connected" and arrived only on the heating plugin's next five-minute pass. The wait now starts when the plugin says it is ready and lasts up to six seconds.

**v1.19.2** — Housekeeping only: nothing changes in how the plugin works. The long version history at the top of plugin.py now lives only in the changelog.

**v1.19.1** — A radiator setting sent in the first instant after the plugin starts is no longer lost. It used to be refused with "MQTT not connected" because the broker connection was still being made; the plugin now waits up to three seconds for that connection.

**v1.19.0** — A gateway that goes on hearing the radiator valves but stops hearing the Evohome controller is now noticed. After 15 minutes without a message from the controller, **Gateway Status** shows **Offline**, new temperatures are refused with the reason, an **Evohome controller not heard** alert goes to your phone, and the power-cycle watchdog restarts the gateway if you have it switched on.

**v1.18.2** — A phone alert that cannot be sent, because the internet is down for instance, is now tried again once a minute for up to half an hour instead of being lost. If the gateway comes back before the offline alert got through, the restored alert says so.

**v1.18.1** — Temperatures for several zones at once now go out a few seconds apart instead of in one burst, so the controller takes them all. A setting the controller has not confirmed is sent again every 15 seconds, five times in all, instead of every minute.

**v1.18.0** — A change made by hand while one of Indigo's settings is still waiting now cancels it, so Indigo never sends its own setting back over a person's. **Changed By** is right even when the controller reports the temperature first, **Set Temperature for a While** tells a script whether it sent, times survive the clocks going back, and a failed timetable read waits an hour before trying again.

**v1.17.0** — A renewed timed setting counts as taken only when the controller reports back the same temperature, kind of setting and end time, so a lost renewal is resent. A change by hand at the temperature Indigo just set is no longer taken for Indigo's. A new **Temperature Last Reported (seconds)** state gives a reading's time in a form the October clock change cannot confuse.

**v1.16.0** — Each zone has a new **Temperature Last Reported** state, which moves only when the controller sends that zone's temperature, so a temperature that has stopped updating can be told from a current one.

**v1.15.0** — Each zone now says who last changed its temperature: Indigo, the Evohome timetable, or somebody by hand at the controller, a valve or the app. **Set Temperature for a While** can also run until a date and time, up to a year ahead.

**v1.14.0** — The boiler relay writes one line an hour to the Event Log instead of one per switch, a deleted relay device stays deleted, and a rare freeze on a new install is fixed.

**v1.13.0** — Each zone's weekly timetable is read from the Evohome controller every night, over the radio, and shown on the zone as **Timetable**. A new action reads them on demand.

**v1.12.0** — A new **Set Temperature for a While** action sets a zone for a number of minutes, after which Evohome puts it back on its own timetable by itself, so a stopped Indigo hands the house back to Evohome. A new **Override Ends** state shows when that will be.

**v1.11.0** — A gateway that stays connected but passes on no radio messages is now treated as offline, so the alert and the watchdog act on it. A new setpoint shows only once Evohome reports it back, and is sent again until it does. Only your own controller's messages count, so the valves' own reports no longer flick a setpoint back.

**v1.10.0** — A new **Boiler Relay** device shows when Evohome is calling the boiler for heat, by listening to the boiler relay (BDR91). It is an on/off sensor, so triggers and graphs can follow it, and it carries the controller's heat demand alongside. It says so if the relay goes quiet for an hour.

**v1.9.0** — Each zone has a new **Gateway Status** that says whether the gateway itself is alive, which the old **Online** never could. A silent valve's error now stays on the zone until the valve is heard again, instead of being wiped by the next temperature reading. The settings also save with the broker's address left blank when `IndigoSecrets.py` gives it, and the port can come from that file too.

**v1.8.0** — The power-cycle watchdog checks that the gateway's plug really switched before counting a cycle or sending an alert. If the plug is unreachable too, it does not try, and says the trouble looks like the network rather than a stuck gateway.

**v1.7.0** — A radiator valve that was already dead when the plugin started is now reported as silent, instead of reading "Not known yet" for ever. A new setting turns this off for a zone with no radiator valve.

Every version is listed in the [version history](https://highsteads.github.io/RAMSES_ESP/changelog.html).

## Acknowledgements

- The radio protocol details come from the [ramses_rf](https://github.com/zxdavb/ramses_rf) project.
- The gateway firmware is the [ramses_esp](https://github.com/IndaloTech/ramses_esp) project.
- The plugin talks to the MQTT broker with the Eclipse Paho library (EPL-2.0 / EDL-1.0).

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
