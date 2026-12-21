# AC Infinity BLE for Home Assistant

Local Bluetooth control of **AC Infinity UIS controllers** (starting with the **Controller AI+ / CTR89Q**) from Home Assistant, without the AC Infinity cloud.

> **Status: v0.2.2. One kind of write: the fan speed of a port's On setting.** Nothing else is ever written (no mode, schedule, WiFi, reset or firmware commands).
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
| Advertisement raw data, flags, protocol version, port count | advertisement (diagnostic) |
| **Port N speed** (number, slider 0–10) | one per port, **disabled by default**: enable the ports that drive a fan, and rename them in Home Assistant (the controller does not store the port names set in the app). Read every minute while *Keep connected* is on, written via `set_fan_speed` logic |
| `acinfinity_ble.set_fan_speed` | **the only write**: reads the On byte of a port, changes only the speed (0–10), writes it back and reads it again to verify. Fails with an error if the read-back does not match |
| `acinfinity_ble.read_port` | GATT read request, returns decoded blocks and fires `acinfinity_ble_response` |
| **Keep connected** switch | keeps the GATT connection open (default on). Switch it off if the AC Infinity app needs to connect via Bluetooth |
| Controller / probe temperature, humidity, VPD | status packets pushed about once a second while connected |
| Sensor 11, Sensor 12, status raw data | status packets, not identified yet (diagnostic) |

## Goals

1. Read sensor values passively from the controller's BLE advertisements (manufacturer ID `0x0902`).
2. Read port modes and settings over a GATT connection, including via ESPHome Bluetooth proxies.
3. Set port mode and fan speed locally.

## Known so far

- The CTR89Q is device type `20` (byte 12 of the manufacturer data) and supports both WiFi and BLE.
- GATT service `70D51000-2C7F-4E75-AE8A-D758951CE4E0`, write `…1001`, notify `…1002`. This is the same service family as the Controller 67/69 Pro.
- Frames start with `A5 00` and carry two CRC-16/CCITT-FALSE checksums.
- **Never write** to the `0xFFFF` (WiFi provisioning) or `0x8018` (firmware OTA) services.

## License

[Hippocratic License 3.0 (HL3-ECO-EXTR-FFD-LAW-MIL-SV)](https://firstdonoharm.dev/version/3/0/eco-extr-ffd-law-mil-sv.html), see [`LICENSE.md`](LICENSE.md).
This is an ethical-source license, **not** an OSI-approved open-source license. Besides the human-rights baseline, it excludes use for ecocide, by extractive industries and companies on the Carbon Underground 200 list (fossil fuels), for mass surveillance, military activities and law enforcement.

## Disclaimer

This is an unofficial project, not affiliated with or endorsed by AC Infinity. Use at your own risk. Wrong commands can change controller settings.

---

**Deutsch:** Lokale Bluetooth-Steuerung für AC Infinity-Controller in Home Assistant, ohne Cloud. Noch in der Forschungsphase, bisher gibt es nur die Protokoll-Notizen in `docs/`.
