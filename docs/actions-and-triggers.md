---
title: Actions and triggers
nav_order: 8
---

# Actions and triggers

## Changing a zone's temperature

A zone answers Indigo's standard thermostat actions, wherever you use them — the device list, a control page, a schedule, a trigger, an action group or HomeKit:

- **Set Heat Setpoint** sets the zone to the temperature you give.
- **Increase Heat Setpoint** and **Decrease Heat Setpoint** move it up or down by the amount you give. They step from a setting still on its way to Evohome, so three quick presses make three steps, not one.

Each one sends the zone a permanent override, which it keeps until something changes it. The temperature is kept between 8 °C and 35 °C. The [How it works](how-it-works.md) page says more.

These actions have no way to hand a refusal back to whatever asked. So when a setting cannot be sent, because the gateway is offline say, the Event Log says so as a warning that names the room, the temperature and the reason, once for each room until a setting gets through.

## Setting a temperature for a while

The plugin's **Set Temperature for a While** action, on a zone, sets it to the temperature you give for the number of minutes you give, from 10 minutes to 24 hours. When the time runs out, Evohome puts the zone back on its own timetable by itself, with nothing needed from Indigo. That makes it the safer choice for an automation: if Indigo stops, the house goes back to the timetable instead of holding the last temperature it was sent. My EvoHome Heating Controller plugin uses it and renews it each hour.

Instead of a number of minutes you can give an end date and time, as `YYYY-MM-DD HH:MM`, up to a year ahead. If both are filled in, the end date wins. An end in the past or more than a year away is refused with a line in the Event Log, and nothing is sent. From a script the property is `until`, alongside `setpoint`. A length in minutes is counted in real time, so a two-hour setting started on the night the clocks change still lasts two hours. On the night the clocks go back, an end time between 1am and 2am means the next time the clock shows it.

Called from a script with `executeAction`, the action answers `{"accepted": True or False, "reason": "..."}` (1.18.0). *Accepted* means the command is queued to go to the gateway, within a few seconds (1.18.1). *Refused* gives the reason, such as *the gateway is offline*, and nothing was sent. EvoHome Heating Controller uses this to know a refused setting was never sent. An error inside the action is answered as a refusal too, with the reason *RAMSES ESP hit an error, see its log*, and the Event Log names the room and gives the error, once for each room and error until a setting for that room gets through.

The action checks the device it is given, as Indigo's own thermostat actions are checked. A device that is not one of the plugin's zones, a zone that is disabled in Indigo, and a device whose address is not a zone number are each refused, with the reason *the device is not a RAMSES ESP zone*, *the zone is disabled* or *the device has no zone number*, and nothing is sent.

A new temperature can only be sent once the plugin has found the gateway, is connected to the broker, and has heard at least one reading from the Evohome controller. If any of those is missing, the Event Log says which, and nothing is sent.

Actions for cooling, fans and changing the mode do nothing, because Evohome zones only heat. A request to switch a zone off, from HomeKit say, is ignored and the zone stays in Heat.

## Reading the timetables

The plugin reads every zone's weekly timetable from the Evohome controller at 3:15am each day, over the radio, and puts it on the zone's **Timetable** state. The **Read Evohome Timetables Now** action, or the menu item of the same name, reads them straight away. Reading changes nothing on the controller. If the timetable of a zone has changed since the last read, the Event Log says so. If a zone does not answer, the Event Log names it and the plugin tries again an hour later, up to three times a day. If the plugin restarts after a read that missed a zone, it reads again the same day rather than waiting for the next night.

If the plugin cannot reach the gateway when you ask for a read, because the gateway is offline for example, the Event Log says why, and the plugin reads the timetables as soon as it can, with a line in the Event Log when it starts. Asking again while a read is running starts no second read: the results of the one running arrive when it finishes.

## Asking for fresh temperatures

Indigo's **Send Status Request** on a zone, and the plugin's own **Request Zone Update** action, both ask the Evohome controller for a temperature now. The controller answers with zone 00 only, whichever zone you picked. It broadcasts the temperatures of all its zones by itself every three minutes, so to see the other zones you wait for the next broadcast. **Request Zone Update** is not tied to a zone, so you do not choose a device for it. The Event Log says *Zone update requested* once the request has gone out. If it cannot go out, because the gateway is offline for example, the Event Log says why instead.

## Triggers

The plugin has no triggers of its own. Instead, use Indigo's **Device State Changed** trigger on any zone device, with any of its states. Some useful ones:

- **Valve Status** becomes **Silent** — a radiator valve has stopped answering.
- **Valve Battery** becomes **Battery low** — a valve is warning about its battery.
- **Zone Mode** changes — a zone has gone on to, or come off, an override.
- **Override Ends** changes — a timed override has been set or renewed, or has run out.
- **Changed By** becomes **manual** — somebody has changed the zone by hand, at the controller, on a valve or in the app.
- **Window opened or closed** becomes **Open** — a radiator valve in the zone senses an open window. Becomes **Closed** when it no longer does.
- **Heat demand changed** — how hard the zone is asking for heat has moved.
- **Room temperatures stopped or started arriving** becomes **Stopped** — the Evohome controller has sent no room temperatures for 20 minutes. Becomes **Arriving** when they come back.

On the **Boiler Relay** device, Indigo's own **Sensor turns on** and **Sensor turns off** triggers follow the boiler being called for heat, **Relay Status** becoming **Silent** means the relay has not been heard for an hour, and **Call For Heat** becoming **Not known yet** means it has not reported whether it is closed for an hour.

## From a script

A zone is an ordinary Indigo thermostat, so a Python script sets its temperature in the usual way. Put your own zone device's ID in place of `123456789`:

```python
dev = indigo.devices[123456789]
indigo.thermostat.setHeatSetpoint(dev, value=21.0)
```

And to ask the controller for fresh temperatures:

```python
plugin = indigo.server.getPlugin("uk.co.clives.ramses.esp")
plugin.executeAction("requestZoneUpdate")
```
