# AC Infinity Controller AI+ (CTR89Q) – Bluetooth-Protokoll

Quelle: AC Infinity Android-App 2.1.4 (`com.eternal.acinfinity`), zurückübersetzt mit jadx 1.5.7.

> **Wichtig:** Alles hier stammt aus dem Code der App. **Am echten Gerät ist noch nichts davon geprüft.** Unklare Stellen sind mit ⚠️ markiert. Bevor wir etwas an den Controller senden, gleichen wir das mit einem Mitschnitt (HCI Snoop Log) ab.

---

## 1. Geräteerkennung (Bluetooth-Werbedaten)

| Feld | Wert |
|---|---|
| Hersteller-ID (Manufacturer Data) | **2306** (`0x0902`) |
| Länge der Herstellerdaten | 27 Bytes bei älteren Geräten. ⚠️ Beim AI+ nicht bestätigt |
| Bytes 0–5 | MAC-Adresse des Geräts |
| Bytes 6–10 | Typname, 5 Zeichen ASCII |
| Byte 11 | Protokollversion |
| **Byte 12** | **Gerätetyp → CTR89Q = 20** (Werte ≥ 100 werden als `10000 + (Wert % 100)` gelesen) |
| Byte 13, Bit 0 | Wird geprüft, bevor die App das Gerät in der Kopplungsliste zeigt. Vermutlich „bereit zum Koppeln“ ⚠️ |
| Byte 23 | Anzahl der Ports |

Laut App ist Typ 20 ein Gerät mit **WLAN + Bluetooth** (`isSupportWiFiAndBle`). Er gehört zur **„H-Familie“** (`isHDevice`), die Befehle baut `H4FamilialResolution`. Typ 20 läuft nicht auf einem Telink-Chip. Die Integration kennt ihn als `UIS_89_AI_PLUS = 20`.

## 2. GATT-Dienst

| Rolle | UUID |
|---|---|
| Service | `70D51000-2C7F-4E75-AE8A-D758951CE4E0` |
| Schreiben (App → Controller) | `70D51001-2C7F-4E75-AE8A-D758951CE4E0` |
| Benachrichtigung (Controller → App) | `70D51002-2C7F-4E75-AE8A-D758951CE4E0` |

Das sind dieselben UUIDs wie bei den Controllern 67 und 69 Pro, die die Community schon entschlüsselt hat.

Im Code, der die Pakete baut, habe ich **keine Verschlüsselung und keinen Kopplungsschlüssel** gefunden. ⚠️ Die Verbindungslogik selbst liegt in einer verschleierten Bibliothek (FastBle). Ob der Controller eine Kopplung verlangt, muss der Mitschnitt zeigen.

### 2a. Am echten Gerät bestätigt (GATT-Liste, aufgenommen im Kopplungsmodus)

| Dienst | Kennzeichen | Bedeutung | Für uns |
|---|---|---|---|
| `70d51000-…` | `…1001` read/write, `…1002` read/notify | **AC Infinity-Protokoll** (Abschnitte 3–7) | ✅ der Kanal, den wir nutzen |
| `0000ffff` | `ff01` write, `ff02` notify | sehr wahrscheinlich **Espressif BluFi**, WLAN-Einrichtung | ⛔ nie beschreiben |
| `00008018` | `8020`–`8023` write/indicate | sehr wahrscheinlich **Espressif BLE-OTA**, Firmware-Update | ⛔ nie beschreiben |
| Device Information | Model „AC Infinity“, HW 1.1, SW 12.8.26 | – | – |
| Generic Access | Gerätename **`ACI_V3.5_CTRLER`** | | – |

- Chip: Espressif (ESP32)
- Die Dienste ließen sich **ohne Kopplung lesen**. ⚠️ Ob Schreiben eine Kopplung verlangt, ist noch offen.
- Für die Verbindung musste der Controller im **Kopplungsmodus** sein. ⚠️ Ob er auch außerhalb davon Verbindungen annimmt, ist noch offen.

Werbedaten, wie sie ankommen (Hersteller `0x0902`, 27 Bytes):

```
xx xx xx xx xx xx | 4c 4e 48 55 4c | 0d | 14 | 40 | 07 e4 | 19 d2 | 00 01 00 00 34 | 08 | 00 00 00
MAC               | "LNHUL"        | V13| T20| ?  | 20,20?| 66,10?| ?              | 8 Ports
```

Byte 12 = 20 bestätigt den CTR89Q. Die Bytes 14–17 sind vermutlich Temperatur und Luftfeuchte in Hundertsteln. ⚠️ Noch nicht mit einem Referenzsensor abgeglichen. Byte 13 = `0x40`: Bit 0 ist **nicht** gesetzt, obwohl der Controller im Kopplungsmodus war.

## 3. Paketaufbau

Jedes Paket hat einen Kopf mit 8 Bytes, dann Befehl und Nutzdaten, am Ende eine Prüfsumme:

```
Byte  0     0xA5                 feste Kennung
Byte  1     0x00
Byte  2–3   Länge der Nutzdaten  (Big Endian)
Byte  4–5   Sequenznummer        (Big Endian, die Antwort trägt dieselbe Nummer)
Byte  6–7   CRC16 über Byte 0–5
Byte  8     0x00
Byte  9     Befehl               1 = lesen, 3 = schreiben, 8 = Systembefehl
Byte 10…    Nutzdaten
letzte 2    CRC16 über Byte 8 bis Ende der Nutzdaten
```

**CRC16:** CRC-16/CCITT-FALSE (Startwert `0xFFFF`, Polynom `0x1021`), höherwertiges Byte zuerst. Geprüft: `"123456789"` ergibt `0x29B1`, wie es sein muss.

**Antwort auswerten:** Die Nutzdaten beginnen ab Byte 10, die letzten 2 Bytes sind die Prüfsumme. Bei Schreibbefehlen ist an jeder zweiten Stelle ein Ergebnis-Byte: `1` bedeutet Fehler (`checkResult`).

## 4. Aufbau der Nutzdaten

**Lesen (Befehl 1):** eine Liste von Parameter-IDs, dann `FF <Port>`.

```
<ID> <ID> … FF <Port>
```

**Schreiben (Befehl 3):** Blöcke aus ID, Länge und Daten, dann `FF <Port>`.

```
<ID> <Länge Hi> <Länge Lo> <Daten…>  [weitere Blöcke]  FF <Port>
```

Port `0` steht für den Controller selbst, z. B. für die Uhrzeit. ⚠️ Ob die Geräte-Ports bei 1 beginnen, muss der Mitschnitt zeigen.

## 5. Port-Modi (`workType`)

| Wert | Modus | Parameter-ID des Modus-Blocks |
|---|---|---|
| 1 | Off | `0x11` (17) |
| 2 | On | `0x12` (18) |
| 3 | Auto | `0x61` (97), Sensorblock |
| 4 | Timer to On | `0x14` (20) |
| 5 | Timer to Off | `0x15` (21) |
| 6 | Cycle | `0x16` (22) |
| 7 | Schedule | `0x17` (23) |
| 8 | VPD | `0x61` (97), Sensorblock |
| 9 / 10 | CO2 / CO2 Fan | `0x61` |
| 11 | Moisture | `0x61` |
| 12 | Water Temp | `0x61` |
| 13 | pH | `0x61` |
| 14 | EC / TDS | `0x61` |
| 15 | Water Detect | `0x61` |
| 18–21 | **AI-Modi** | `0x6A` (106) |

Die Parameter-ID `0x10` (16) ist der **aktive Modus** selbst.

## 6. Die wichtigsten Befehle

### Modus eines Ports setzen (`setModelData`)

```
Befehl 3, Nutzdaten:  10 00 01 <Modus> FF <Port>
```

### Lüfterstufe im Modus „On“ (Block `0x12`)

```
Befehl 3, Nutzdaten:  12 00 01 <Byte> FF <Port>
```

⚠️ **Widerspruch im App-Code:** Beim **Schreiben** packt die App den Typ ins untere und die Stufe ins obere Halbbyte: `(typeOn & 0x0F) | (Stufe << 4)`. Beim **Lesen** wertet sie es umgekehrt aus: oben `typeOn`, unten Stufe. Welche Lesart stimmt, **muss der Mitschnitt zeigen, bevor wir das je senden.**

### VPD-Modus einstellen (Block `0x61`, Sensorblock Typ 3)

```
61 <Länge Hi> <Länge Lo> <innerer Port> <äußerer Port> <(innerer Typ << 4) | äußerer Typ> <Anzahl Blöcke>
   dann je Block 8 Bytes:
   <Sensortyp> <Flags | Format> <Hoch Hi> <Hoch Lo> <Tief Hi> <Tief Lo> <Ziel Hi> <Ziel Lo>
```

- Sensortyp `3` = VPD (`0` = °F, `1` = °C, `2` = Luftfeuchte)
- Flags: Bit 2 = Ziel-Modus statt Grenzwerte, Bit 3 = Obergrenze an, Bit 4 = Untergrenze an, Bit 5 = Ziel an
- Format: bei VPD `2`, sonst `1`. ⚠️ Die Einheit der VPD-Werte (wahrscheinlich 0,1 kPa) ist noch offen.

Interessant: Die Werte `innerer Port` und `äußerer Port` zeigen, dass der Controller selbst zwischen **Innen- und Außensensor** unterscheiden kann.

### Modus-Daten lesen (`getModelDataH`)

```
Befehl 1, Nutzdaten:  10 20 04 FF <Port>
```

Die Antwort wird blockweise zerlegt (`parseDeviceModel`): `0x10` aktiver Modus, `0x11` Off, `0x12` On mit Stufe, `0x13` Auto-Grenzwerte, `0x14`–`0x17` Timer, Cycle und Schedule.

### Uhrzeit setzen (`setTimeData`)

```
Befehl 3, Nutzdaten:  01 00 0B <JJ> <MM> <TT> <Wochentag 1–7> <hh> <mm> <ss> <Unix-Zeit 4 Bytes> FF 00
```

## 7. Beispielpakete

Berechnet mit dem Aufbau aus Abschnitt 3. ⚠️ **Nicht senden, bevor der Mitschnitt den Aufbau bestätigt hat.**

| Zweck | Paket (hex) |
|---|---|
| Port 1 auf On (Seq 1) | `A5 00 00 06 00 01 0E B8 00 03 10 00 01 02 FF 01 F8 32` |
| Port 1 auf VPD (Seq 2) | `A5 00 00 06 00 02 3E DB 00 03 10 00 01 08 FF 01 3F F3` |
| Modus-Daten Port 1 lesen (Seq 3) | `A5 00 00 05 00 03 77 AA 00 01 10 20 04 FF 01 48 64` |

## 8. Gefährliche Befehle, die wir nie senden

| Befehl | Nutzdaten |
|---|---|
| **Werksreset** | Befehl 8: `02 00 00` |
| WLAN-Zugangsdaten ändern | Befehl 3: `0C …` / `0D …` |
| Firmware-Update | Block `0xF0` |

## 9. Noch offen

1. ~~Sendet der Controller per Bluetooth?~~ Ja: Nach dem Kopplungsmodus sendet er dauerhaft und nimmt Verbindungen an. Der WLAN-Betrieb scheint dann aus zu sein.
2. **Verlangt der Controller eine Kopplung?** Und lässt er eine zweite Verbindung zu, während die App verbunden ist?
3. **Wie kommen die aktuellen Messwerte an?** Also Temperatur, Luftfeuchte und VPD von Sonde und Controller. Wahrscheinlich als Benachrichtigung oder über weitere Parameter-IDs (`0x18`, `0x60`, `0x62` …). Das ist noch nicht ausgewertet.
4. **Halbbyte-Reihenfolge der Lüfterstufe** (siehe Abschnitt 6).
5. **Port-Nummerierung** und **Einheit der VPD-Werte**.

Die Fragen 2–5 klärt am besten ein **HCI Snoop Log**: in den Android-Entwickleroptionen einschalten, in der App per Bluetooth mit dem Controller verbinden, Lüfterstufe 3 → 5 und Modus On → VPD umstellen, dann das Log ziehen.

## Quellen im App-Code

| Inhalt | Klasse |
|---|---|
| Paketaufbau, CRC, Werbedaten | `defpackage/s10.java` (BaseProtocol), `com/eternal/base/utils/CRCUtil.java` |
| Befehle der H4-Familie (AI+) | `defpackage/ez2.java` (H4FamilialResolution) |
| Befehle der H-Familie | `defpackage/lz2.java` (HFamilialResolution) |
| Gerätetyp-Prüfungen | `com/eternal/base/protocol/a.java` |
| GATT-UUIDs | `com/eternal/base/data/ble/v.java`, `w.java`, `y.java` |
| Typnummern in der Integration | `dalinicus/homeassistant-acinfinity`, `const.py` → `ControllerType` |


## 10. Am echten Gerät bestätigt: Antworten und Statuspakete (CTR89Q, Firmware 12.8.26)

**Antwort auf eine Leseanfrage** (Modus-Daten von Port 1):

```
a5 1d | 00 0f | 61 40 | d5 f7 | 00 01 | 10 01 07 | 20 01 01 | 04 05 01 00 00 00 00 | ff 01 | 36 69
```

- Beide Prüfsummen stimmen, die Sequenznummer ist die der Anfrage.
- **Byte 1 ist `1d`, nicht `00`.** Es ist vermutlich ein Flag. Empfänger sollten nur auf `a5` prüfen.
- **Die Blöcke in Antworten haben eine 1 Byte lange Längenangabe**: `<ID> <Länge> <Daten>`. Beispiel: `10 01 07` bedeutet Modus 7 = Schedule.

**Statuspakete:** Solange eine Verbindung besteht, sendet der Controller etwa jede Sekunde über `…1002` ein Paket, das mit `1e ff 02 09` beginnt (147 Bytes bei 8 Ports):

```
35 Bytes Kopf | 10 Bytes je Port | je Sensor 4 Bytes: <ID> <Flags> <Wert Hi> <Wert Lo>
```

| Sensor-ID | Bedeutung | Teiler |
|---|---|---|
| 1 / 2 / 3 | Sonde (extern): Temperatur °C / Luftfeuchte % / VPD kPa | 100 |
| 5 / 6 / 7 | Controller (eingebaut): Temperatur °C / Luftfeuchte % / VPD kPa | 100 |
| 11, 12 | unbekannt (11 vielleicht CO2 in ppm) | – |

Im Port-Block von Port 1 (Schedule) zählt ein 16-Bit-Wert sekündlich herunter. Vermutlich ist das die Restzeit bis zum nächsten Schaltpunkt. ⚠️ Noch nicht bestätigt.

Hinweis: In v0.1.1–v0.2.2 waren Sonde und Controller vertauscht. Die Temperatur in der Werbung (Bytes 14–15) entspricht ID 1, also der Sonde.


## Zeitplan schreiben (Block `0x17`, ab v0.4.0)

Aus `s12.setModelData` der App (Arbeitsmodus 7): `17 04 <an hh> <an mm> <aus hh> <aus mm>`, dann `FF <Port>`, Befehl 3. `FF FF` bedeutet „keine Ein-“ bzw. „keine Ausschaltzeit“. Gelesen wird derselbe Block, zum Beispiel `0d 00 01 00` = 13:00–01:00. Die Integration schreibt nur diesen Block und prüft das Ergebnis durch Zurücklesen; der aktive Modus bleibt unverändert.

Die Helligkeit im App-Code (`addBrightness`, Block `0x21`) ist die **Display-Helligkeit des Controllers**, nicht die LED-Stufe. Die Sonnenaufgangs-Rampe steht im Einstellungsblock `0x28` (Bit 4 = an, 12 Bit Dauer); beides wird nicht geschrieben.

## LED-Stufe (Block `0x12`, ab v0.4.1)

Das Byte von Block `0x12` enthält zwei Stufen: Das **obere Halbbyte** ist die Stufe im Modus **On**, das **untere** die Stufe der **automatischen Modi** (Zeitplan, vermutlich auch Timer und Cycle). Am LED-Port eines CTR89Q bestätigt: Im Zeitplan zeigte das Display Stufe 10 bei `5a`. Nach dem Ändern der Stufe in der App von 10 auf 9 stand `59` da, und sonst hatte sich in den Blöcken nichts geändert. Die Lüfterstufe (`set_fan_speed`) schreibt nur das obere Halbbyte. Der Regler „LED-Höchststufe“ (ab v0.4.2) setzt beide Halbbytes auf denselben Wert, z. B. `aa` für Stufe 10, und prüft das per Zurücklesen.

Die Antwort auf einen Schreibbefehl besteht aus Paaren `<Block> <Status>`, gefolgt von `FF <Port>`. Bis v0.4.0 wurde die Portnummer 1 fälschlich als Fehlerstatus gelesen.

## Aktuelle Stufe eines Ports (Block `0x03`, ab v0.4.3)

Lesend: `<Typ hi> <Typ lo> <Stufe jetzt> 00 00 00`. Die Stufe ist das, was der Port in diesem Moment ausgibt: 0 bei aus, während eines Sonnenaufgangs steigend. Am CTR89Q bestätigt: LED-Port `01 90 09 …` bei Stufe 9, Lüfter-Port `13 ec 06 …` bei laufender Stufe 6. Block `0x07` enthält dieselben Angaben für alle Ports (je 7 Bytes: `<Port> <Typ hi> <Typ lo> <Stufe> 00 00 00`, `ff ff` = leer); ab v0.4.4 liest die Integration nur noch diesen Block, einmal pro Minute. Bekannte Typen: `01 90` LED, `13 ec` Lüfter. Die App liest den Wert als `fan` (`x12.parseF_TFP`). In den Statuspaketen steht er nicht.
