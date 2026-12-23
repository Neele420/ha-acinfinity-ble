# AC Infinity BLE for Home Assistant

[![Release](https://img.shields.io/github/v/release/Neele420/ha-acinfinity-ble?label=release)](https://github.com/Neele420/ha-acinfinity-ble/releases)
[![Tests](https://github.com/Neele420/ha-acinfinity-ble/actions/workflows/tests.yml/badge.svg)](https://github.com/Neele420/ha-acinfinity-ble/actions/workflows/tests.yml)
[![Hassfest](https://github.com/Neele420/ha-acinfinity-ble/actions/workflows/hassfest.yml/badge.svg)](https://github.com/Neele420/ha-acinfinity-ble/actions/workflows/hassfest.yml)
[![HACS](https://github.com/Neele420/ha-acinfinity-ble/actions/workflows/hacs.yml/badge.svg)](https://github.com/Neele420/ha-acinfinity-ble/actions/workflows/hacs.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![License: HL3](https://img.shields.io/badge/license-Hippocratic%203.0-blue)](LICENSE.md)

Local Bluetooth control of **AC Infinity UIS controllers** (starting with the **Controller AI+ / CTR89Q**) from Home Assistant, without the AC Infinity cloud.

> **Status: v0.3.8. Two controller writes only: the fan speed of a port's On setting (`set_fan_speed`) and switching a port to Off, On or Schedule (`set_port_mode`).** Nothing else is ever written (no schedule times, WiFi, reset or firmware commands).
> Passive sensors from BLE advertisements and a `read_port` action that sends a single **read** request.
> This version contains no write commands, so it cannot change controller settings.
> The protocol notes in [`docs/PROTOCOL.de.md`](docs/PROTOCOL.de.md) (German) come from analysing the official Android app for interoperability purposes.

## Installation

1. In Home Assistant, open **Settings → Marketplace**, open the three-dot menu, choose **Custom repositories** and add `https://github.com/Neele420/ha-acinfinity-ble` as an **Integration**.
2. Install **AC Infinity BLE** and restart Home Assistant.
3. The controller must be in **Bluetooth mode**. Pairing mode on the controller switches it from WiFi to BLE, and it then stops using the AC Infinity cloud.
4. A Bluetooth adapter or an **active** ESPHome Bluetooth proxy within range finds the controller automatically. Confirm the discovery.

## What v0.1 provides

| Entity / action | Source |
|---|---|
| Temperature (BLE), Humidity (BLE) | advertisement bytes 14–17 (**unverified** decoding) |
| Advertisement raw data, flags, protocol version, port count | advertisement (diagnostic); the raw data sensor is **disabled by default** |
| **Port N speed** (number, slider 0–10) | one per port, **disabled by default**: enable the ports that drive a fan, and rename them in Home Assistant (the controller does not store the port names set in the app). Read every minute while *Keep connected* is on, written via `set_fan_speed` logic |
| `acinfinity_ble.set_fan_speed` | one of two writes: reads the On byte of a port, changes only the speed (0–10), writes it back and reads it again to verify. Fails with an error if the read-back does not match |
| `acinfinity_ble.set_port_mode` | the second write: switches a port to **Off, On or Schedule** only. The stored settings of every mode (speed, schedule times) are not written. Reads the mode before and after and fails if it did not change |
| `acinfinity_ble.read_port` | GATT read request, returns decoded blocks and fires `acinfinity_ble_response` |
| **Keep connected** switch | keeps the GATT connection open (default on). Switch it off if the AC Infinity app needs to connect via Bluetooth |
| Controller / probe temperature, humidity, VPD | status packets pushed about once a second while connected |
| CO2, light level, status raw data | status packets of an attached CO2/light sensor. The status raw data sensor is diagnostic and **disabled by default**: it contains a counter that changes every second and would fill the recorder database |
| Diagnostics download | *Settings → Devices & services → AC Infinity BLE → ⋮ → Download diagnostics*: last advertisement and status raw data (without the MAC address), decoded status values, connection state |

## Goals

1. Read sensor values passively from the controller's BLE advertisements (manufacturer ID `0x0902`).
2. Read port modes and settings over a GATT connection, including via ESPHome Bluetooth proxies.
3. Set port mode and fan speed locally.

## Known so far

- The CTR89Q is device type `20` (byte 12 of the manufacturer data) and supports both WiFi and BLE.
- GATT service `70D51000-2C7F-4E75-AE8A-D758951CE4E0`, write `…1001`, notify `…1002`. This is the same service family as the Controller 67/69 Pro.
- Frames start with `A5 00` and carry two CRC-16/CCITT-FALSE checksums.
- **Never write** to the `0xFFFF` (WiFi provisioning) or `0x8018` (firmware OTA) services.

## Climate regulation (v0.3)

Add it via **Settings → Devices & services → Add integration → AC Infinity BLE → Climate regulation**, once per controlled space. It works with any Home Assistant entities: inside temperature/humidity (plus an optional fallback), outside air temperature/humidity, optional CO2 inside/outside, an optional light entity (on/off or brightness), the exhaust speed (any `number` entity, e.g. *Port N speed*) and an optional dehumidifier `switch`.

| Entity | Purpose |
|---|---|
| **Climate regulation** switch | off by default. While off, *Regulation reason* shows a preview of what it would do |
| **Phase** | Seedling, Cutting, Vegetative, Flower week 1–4 (stretch), Flower week 5–7 (bulk), Ripening (week 8+). Selecting one loads its default limits |
| Target VPD, maximum humidity, maximum temperature, minimum temperature day/night | limits, editable per space |
| Exhaust minimum / maximum, exhaust minimum at night, CO2 minimum, leaf temperature offset | editable per space |
| **Energy saving** switch | on by default: the exhaust goes first, see below |
| **Dew point protection** switch, Dew point sensor | on by default, see below |
| Leaf VPD, Regulation reason | current leaf VPD and a plain-text reason (details in the attributes) |

How it decides, once a minute:

- The exhaust only rises above its minimum for a reason: **CO2 below the minimum** (only while the light is on), **too warm**, **too humid**, or **too dry while the outside air holds more water**. It only counts a reason if the outside air actually helps: cooler, drier in absolute humidity (g/m³), or richer in CO2.
- **Too cold** or **too dry** pulls the exhaust back towards the minimum. Only too hot, or humidity above the maximum while the outside air is drier, overrides that.
- The exhaust moves one step at a time, at most every 2 minutes, with a hold band around each limit.
- The dehumidifier runs while it is too humid, with hysteresis. **Compressor protection:** once started it runs at least 15 minutes, once stopped it pauses at least 10 minutes, emergencies included. A compressor restarted too soon starts against pressure and draws a large inrush current. If the outside air is not drier, the exhaust stays low so it does not pull in moist air.
- **Exhaust minimum at night** (default 0): without light the exhaust never goes below this value, so the air in the dark space keeps moving.
- **Energy saving** (default on): a fan uses far less power than a dehumidifier, so the exhaust goes first. The dehumidifier only starts when humidity is above the maximum **and** the outside air is not drier or the exhaust has run at its maximum for 10 minutes, or in an emergency (5 % above the maximum). A low VPD alone never starts it, and it stops 3 % below the maximum.
- **Dew point protection** (default on): without light the space cools towards the outside air temperature. If the inside dew point gets within 2 °C of it, water could condense on cool surfaces, so this counts like humidity above the maximum, ahead of time and without knowing the light schedule. Within 0.5 °C it is an emergency for the dehumidifier.
- **Emergency mode:** if neither the inside sensors nor their fallbacks deliver values for 10 minutes, the exhaust goes to its maximum and the dehumidifier cycles 20 minutes on, 20 minutes off. The reason sensor shows "Notbetrieb", and the log gets a warning. As soon as values return, normal regulation takes over. Before those 10 minutes nothing is changed.

## License

[Hippocratic License 3.0 (HL3-ECO-EXTR-FFD-LAW-MIL-SV)](https://firstdonoharm.dev/version/3/0/eco-extr-ffd-law-mil-sv.html), see [`LICENSE.md`](LICENSE.md).
This is an ethical-source license, **not** an OSI-approved open-source license. Besides the human-rights baseline, it excludes use for ecocide, by extractive industries and companies on the Carbon Underground 200 list (fossil fuels), for mass surveillance, military activities and law enforcement.

## Disclaimer

This is an unofficial project, not affiliated with or endorsed by AC Infinity. Use at your own risk. Wrong commands can change controller settings.

---

**Deutsch:** Lokale Bluetooth-Steuerung für AC Infinity-Controller in Home Assistant, ohne Cloud. Noch in der Forschungsphase, bisher gibt es nur die Protokoll-Notizen in `docs/`.
