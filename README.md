# AC Infinity BLE for Home Assistant

Local Bluetooth control of **AC Infinity UIS controllers** (starting with the **Controller AI+ / CTR89Q**) from Home Assistant, without the AC Infinity cloud.

> **Status: early research, no integration code yet.**
> The protocol notes in [`docs/PROTOCOL.de.md`](docs/PROTOCOL.de.md) (German) come from analysing the official Android app for interoperability purposes. Parts of them are confirmed on a real device. Nothing has been written to a controller yet.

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
