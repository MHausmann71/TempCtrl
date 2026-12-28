# TempCtrl – Config und Sensor-Setup

## Zwei Dateien für das Gerät

| Datei | Inhalt | Bei einem Programmupdate |
|---|---|---|
| `config/hardware.yaml` im Projekt | Relais, GPIOs, Drehschalter, Taste, Zeiten und I²C-Bus | Wird mit dem Programm verteilt |
| `~/.config/TempCtrl/tempctrl_app_setup.yaml` | Raum, Zugangscode, Sensoren und Ausgangsreservierungen | Bleibt im Home-Verzeichnis des Benutzers |

### Erster Start auf dem Pi

Mit dem Benutzer `pi` liegt die Gerätedatei unter
`/home/pi/.config/TempCtrl/tempctrl_app_setup.yaml`. Der Pfad richtet sich nach dem
Benutzer, der TempCtrl startet. Auch nach einem Wechsel des Arbeitsverzeichnisses
oder einem Backup des Programmordners bleibt er gleich.

```bash
cd /home/pi/python/TempCtrl
/home/pi/.venv/bin/python -B start_setup_rpi.py --device-setup
```

Dieser Setup-Start nutzt das OLED, den Drehschalter und die DS18B20 am DS2482.
Die App protokolliert die berechneten Ausgänge nur auf der Konsole. Sie steuert
keine Relais oder GPIO-Ausgänge an. Ohne `--device-setup` startet wie bisher die
isolierte S.Config-Demo mit simulierten IDs und Messwerten.

Fehlt die Gerätedatei, startet TempCtrl ohne vorgegebene Sensoren mit aktiver
Codeabfrage (Standard `1234`). Bei fehlendem Raumnamen führt der Weg über Warnung,
Code und Raumeingabe zur Sensorliste. Beim ersten Speichern entsteht die Datei.
Die App schreibt über eine temporäre Datei im selben Verzeichnis und ersetzt
die bisherige YAML erst nach erfolgreichem Schreiben. Die App vor manuellen
Änderungen anhalten und danach neu starten.

### Beispiel einer Gerätedatei

```yaml
room_name: Wohnzimmer
setup_code_enabled: true
setup_code: "0042"
sensors:
  "2800000000000128":
    name: Fenster
    output_id: OUT1
    mode: Heating
    protection: Protected
    threshold: 21.0
    hysteresis: 1.0
    setpoint_min: 16.0
    setpoint_max: 25.0
    hysteresis_min: 0.5
    hysteresis_max: 3.0
    setpoint_confirmed: true
ignored_sensor_outputs:
  "2800000000000228": OUT3
```

Die IDs sind Beispiele. Sensor-IDs als Zeichenketten mit Anführungszeichen
speichern (16 Hexziffern der ROM-ID, Großbuchstaben). Für `mode` stehen
`Heating` und `Cooling` zur Verfügung, für `protection` `Public` und `Protected`.
`threshold` ist der Sollwert in °C. `setpoint_confirmed: false` hält den Sensor
bis zur ausdrücklichen Bestätigung im Setup. `ignored_sensor_outputs` reserviert
Ausgänge auch für ignorierte Sensoren. Bei fehlenden Sensoren bleibt der
gespeicherte Eintrag mit seiner Zuordnung erhalten.

### Kopieren und Sicherung

`copy_to_rpi.cmd` überträgt die gemeinsame Hardwaredatei. Das Skript schließt
`sim_config` und Dateien namens `tempctrl_app_setup.yaml` aus. Bei `-b` wird
der vorhandene Programmordner vorher umbenannt. Die Gerätedatei liegt außerhalb
dieses Backups. Für einen Gerätetausch diese Datei separat sichern und beim
neuen Gerät unter demselben Benutzerpfad wiederherstellen.

Die frühere Datei `config/tempctrl_app_setup.yaml` enthielt nur Tasteneinstellungen.
Für eigene Abweichungen den Abschnitt `button` in `config/hardware.yaml` anpassen.
Die alte Datei im Programmordner wird nicht mehr gelesen. Die Simulation nutzt
weiterhin ihre eigenen App-Daten in `sim_config/`. Die Beispielmatrix der
Betriebsarten gehört ebenfalls zur Simulation.

## Taste des Drehschalters

TempCtrl, die Pi-Demo und der Button-Test lesen beim Start den Abschnitt
`button` aus `config/hardware.yaml`. Änderungen gelten ab dem nächsten Start.
`active_high: false` bedeutet LOW beim Drücken am Pi. `--active-high` überschreibt
die Polarität für einen Start. Die Simulation nutzt `button.active_high` aus `sim_config/input.yaml`.

Alle Zeiten sind positive ganze Millisekunden. Die Schaltzeiten müssen Vielfache
von `scan_rate_ms` sein. Es gilt `debounce_ms < doubleclick_ms < longclick_ms < extralongclick_ms`.
Bei einer Änderung von `gpio` auch die GPIO-Zuordnung in den Simulationsdateien anpassen.

## Feste Hardware-Zuordnung

TempCtrl lädt beim Start **vor jeder Ausgangsberechnung** die feste Datei `config/hardware.yaml` (Pfad relativ zum Projekt, nicht zum aktuellen Arbeitsverzeichnis). Fehlerhafte oder fehlende Hardware-Dateien führen direkt zu **Display Error**.

```yaml
outputs:
  OUT1: {type: relay, relay_number: 1, gpio: 17}
  OUT2: {type: relay, relay_number: 2, gpio: 4}
  OUT3: {type: gpio, gpio: 12}
  OUT4: {type: gpio, gpio: 16}
  OUT5: {type: gpio, gpio: 20}
  OUT6: {type: gpio, gpio: 21}

rotary:
  a: GPIO13
  b: GPIO19

button:
  gpio: GPIO26
  active_high: false
  scan_rate_ms: 5
  debounce_ms: 30
  doubleclick_ms: 500
  longclick_ms: 1000
  extralongclick_ms: 3000

display:
  i2c_bus: /dev/i2c-1
```

Validierung beim Laden:

- genau 6 Ausgänge
- 6 unterschiedliche physische GPIOs
- genau 2 Relays mit eindeutigen Relay-Nummern `1` und `2`
- genau 4 direkte `gpio`-Ausgänge
- `OUT1 = Relay 1`, `OUT2 = Relay 2`

Unterschied der Begriffe:

- **Logische Ausgangs-ID**: `OUT1` … `OUT6` (wird in Sensorzuordnungen gespeichert)
- **Relay-Nummer**: `1` oder `2` (Benutzeranzeige: `Relay 1`, `Relay 2`)
- **Physischer GPIO**: BCM-Nummer aus der Hardware-Datei (intern, später fürs Treiben der Pins)

## Änderbare Sensor-Konfiguration

Die Sensor-ID identifiziert den Konfigurationseintrag. Pro Sensor werden genau ein Ausgang, die Regelart (`Heating` oder `Cooling`), der Temperatursollwert und die Hysterese gespeichert. Diese Werte sind im Setup abrufbar und änderbar. Ein fehlender Raumname erfordert ebenfalls das Sensor-Setup.

### Ausgangsauswahl und Reservierungsregeln

Die verfügbaren Setup-Ausgänge werden immer aus `config/hardware.yaml` in Dateireihenfolge aufgebaut:

1. `Relay 1`
2. `Relay 2`
3. `GPIO 12`
4. `GPIO 16`
5. `GPIO 20`
6. `GPIO 21`

Regeln für die Zuordnung:

- jeder gespeicherte Sensor reserviert genau eine logische Ausgangs-ID
- jede Ausgangs-ID darf höchstens einmal reserviert sein
- reservierte, aber aktuell nicht erkannte Sensoren bleiben in der Kollisionserkennung aktiv
- explizit ignorierte Sensoren reservieren ebenfalls einen Ausgang und blockieren ihn
- beim Bearbeiten eines Sensors bleiben sein aktueller Ausgang plus alle freien Alternativen wählbar
- bei Reassign wird die neue Gesamtkonfiguration zuerst validiert; erst dann gilt die Änderung
- beim Löschen einer Zuordnung wird die Reservierung freigegeben
- wenn kein Ausgang frei ist, erhält die Setup-UI den Status `No output available`

Wichtig für die kommende `S.Config`-Anzeige:

- `No output available` ist **kein auswählbarer Ausgang**, sondern nur ein Statushinweis.
- Der Text ist im 8x8-Font breiter als die Fußzeile und soll daher im Hauptbereich auf **zwei Zeilen** gerendert werden.
- Die auswählbaren Optionen bleiben weiterhin nur die aus `setup_available_outputs_for_sensor(...)` gelieferten `output_id`-Einträge.

### Wirkung ignorierter Sensor-IDs

- IDs in `ignored_sensor_outputs` bleiben für Setup-Browsing und Reservierungsprüfungen erhalten.
- Für den aktiven Startabgleich und die erste Regelung werden diese IDs ausgeschlossen.
- Eine ignorierte ID kann ihren reservierten Ausgang behalten oder auf einen freien Ausgang umgestellt werden, ohne den Ignorierstatus zu verlieren.

## S.Config Browser

Die Sensorliste kombiniert:

1. letzte Discovery-Reihenfolge,
2. danach fehlende gespeicherte IDs in Konfigurationsreihenfolge,
3. plus explizit ignorierte IDs (falls noch nicht enthalten).

Statusregeln:

- `NEU`: erkannt, weder gespeichert noch ignoriert
- `OK`: gespeichert, erkannt, aktiv geregelt
- `N/A`: gespeichert, aber aktuell nicht erkannt
- `IGN`: explizit ignoriert (verbunden oder nicht)

Für `IGN` wird der reservierte Ausgang angezeigt. Wenn ein ignorierter Sensor verbunden ist, wird er weiterhin gemessen (nur zur Identifikation), aber nicht für die Regelung verwendet.

Bedienung:

- Browse-Modus: Rotary wechselt Sensoren, Footer ist leer.
- Erster Click: Aktion für den aktuellen Sensor aktivieren.
- Aktions-Modus: Rotary wechselt Aktionen, Footer zeigt genau eine invertierte Aktion.
- `Keep`: zurück in den Browse-Modus auf derselben ID.

Sichtbare/implementierte Aktionen:

- `OK`: `Keep`, `Rename`, `Protection`, `Limits`, `Setpoint`
- `NEW`: `Name`, `Setpoint`
- `N/A`: `Keep`
- `IGN`: `Keep`

Zur späteren Umsetzung zurückgestellt:

- `Ignorieren`, `Ausgang`, `Loeschen`, `Aktivieren`

Name-Editor in `S.Config`:

- Header bleibt `S.Config`.
- Hauptbereich zeigt Prompt + vollständige Sensor-ID (16-stellig über 2 Zeilen).
- Footer nutzt den bestehenden 15-Zeichen-Editor.
- Leere/Whitespace-Namen werden mit Inline-Hinweis abgewiesen; der Editor bleibt offen.
- Gültige Namen werden als Setup-Draft pro Sensor-ID gehalten und sofort im Browser angezeigt.

`NEW -> Setpoint` führt jetzt über einen geführten, pro Sensor-ID wiederaufnehmbaren Ablauf:

1. Name (falls noch nicht gesetzt)
2. explizite Ausgangswahl aus den freien Hardware-Ausgängen in Datei-Reihenfolge
3. explizite Wahl `Heating`/`Cooling`
4. explizite Wahl `Protected`/`Public`
5. danach Setpoint-Editor mit Pflichtbestätigung (`*` bis erfolgreich gespeichert)

Nach `Protection` folgen vier Limit-Schritte (0,1 °C je Rastung):

1. `Setpoint min`
2. `Setpoint max`
3. `Hyst. min`
4. `Hyst. max`

Die Hysterese beträgt mindestens **0,5 °C**. Unter `Limits` gilt diese Untergrenze
für beide Hysteresegrenzen. Beim Laden älterer Konfigurationen hebt TempCtrl
kleinere Grenzen auf 0,5 °C an und begrenzt die Hysterese auf den gültigen Sensorbereich.

`•` bestätigt den aktuellen Schritt, `••` geht einen Schritt zurück (am ersten Schritt ohne Effekt), `•─•` kehrt ins S.Config-Browsing zurück und behält den Draft pro Sensor-ID.

Wichtig:

- Neue Sensoren übernehmen **nicht** mehr stillschweigend Mode/Grenzen vom ersten gespeicherten Sensor.
- Ein freier Ausgang wird **nicht** mehr automatisch zugewiesen; die Auswahl ist immer explizit.
- Wenn kein Ausgang frei ist, zeigt S.Config eine englische Meldung und bleibt im Setup-Fluss mit erhaltenem Draft.

Zeilenformat im Hauptbereich (8x8-Font):

- Name-Zeile zeigt nur den Namen ohne Präfix, sonst `-`.
- Temperatur-Zeile: `Temp: +20.6`, `Temp: -5.2`, oder `Temp: --.-` (ohne Gradzeichen/Einheit).
- Ausgangs-Zeile zeigt nur das Hardware-Label (`Relay 1`, `GPIO 16`, …) ohne Präfix, sonst `-`.

Für **Sollwert und Hysterese** werden jeweils eine Unter- und eine Obergrenze **pro Sensor** in der Sensor-Konfiguration gespeichert. Alle vier Grenzen sind im **über den vierstelligen Code zugänglichen Setup-Menü** einstellbar, damit Sensoren unterschiedliche Wertebereiche abdecken können. Beim Bearbeiten gelten die Grenzen des jeweiligen Werts für den gewählten Sensor.

Die Unter- und Obergrenzen lassen sich nur innerhalb der jeweiligen Einstell-Limits ändern. Die Untergrenze darf die Obergrenze nicht überschreiten. Beim Speichern einer geänderten Grenze wird ein bereits gespeicherter Wert außerhalb des neuen Bereichs sofort auf die nächstgelegene Grenze gesetzt und zusammen mit der neuen Grenze gespeichert. Ein Wert innerhalb des Bereichs bleibt unverändert. Das gilt für Sollwert und Hysterese:

```text
Wert = min(Obergrenze, max(Untergrenze, Wert))
```

Für den **Sollwert** gilt zusätzlich immer ein 0,5-°C-Raster:

- Neu bestätigte oder geänderte Sollwerte sind immer Vielfache von 0,5 °C.
- Die wählbare Untergrenze ist `ceil(Untergrenze / 0,5) * 0,5`, die wählbare Obergrenze ist `floor(Obergrenze / 0,5) * 0,5`.
- Liegt keine gültige Rasterposition im Bereich, muss Setup mit einer verständlichen Fehlermeldung abbrechen, bis die Grenzen korrigiert sind.
- Der Startvorschlag für neue Sensoren wird aus dem exakten Mittelpunkt von Min/Max berechnet und auf das 0,5-°C-Raster gerundet; exakte Gleichstände werden zur höheren Temperatur aufgelöst.

### Schaltverhalten

| Regelart | OFF | ON | Bisherigen GPIO-Zustand halten |
|---|---|---|---|
| `Heating` | `T ≥ Sollwert` | `T < Sollwert − Hysterese` | `Sollwert − Hysterese ≤ T < Sollwert` |
| `Cooling` | `T ≤ Sollwert` | `T > Sollwert + Hysterese` | `Sollwert < T ≤ Sollwert + Hysterese` |

**ON** bedeutet `GPIO = 1`, **OFF** bedeutet `GPIO = 0`. Liegt die erste gültige Messung nach dem Einschalten im jeweiligen Hystereseband, wird der GPIO bei beiden Regelarten auf **ON** gesetzt.

## Einstieg in Setup Sensors

Beim Start prüft TempCtrl die angeschlossenen Sensoren und vergleicht die erkannten IDs mit den gespeicherten IDs als Mengen. Die Reihenfolge spielt dabei keine Rolle.
Treffen einer oder mehrere der Bedingungen `∅`, `≠`, `?` zu, erscheint zuerst eine **Warning mit nur OK**.
Die Warnung bleibt sichtbar, bis sie bestätigt wird.

| Symbol | Ergebnis der Prüfung | Weiter zu |
|---|---|---|
| `∅` | Suche erfolgreich, keine Sensoren gefunden | Startup-Warnung |
| `≠` | Erkannte ID-Menge weicht von der gespeicherten ab, etwa durch neue oder fehlende Sensoren | Startup-Warnung |
| `?` | Kein Raumname vergeben | Startup-Warnung |
| `!` | Fehler bei der Sensorprüfung | Display Error |
| `✓` | Sensoren gefunden, ID-Mengen stimmen überein und ein Raumname ist vergeben | Sensorwerte lesen, Ausgänge setzen, Default Screen |

Fehler beim Lesen der Sensorwerte oder beim Setzen der Ausgänge führen ebenfalls zu **Display Error**.

## Setup abschließen aus S.Config

- **Long Click im Browse-Modus** (kein Action-Selector offen) fordert den Setup-Abschluss an.
- **Long Click bei offenem Action-Selector** schließt nur den Selector und beendet Setup nicht.
- Vor dem Abschluss wird erneut validiert (Raumname, ID-Mengen, Reservierungen, Pflichtbestätigungen, Messwerte).
- Bei offenen Punkten bleibt die App in Setup und zeigt einen kurzen englischen Hinweis; der betroffene Sensor wird nach Möglichkeit vorselektiert.
- Bei erfolgreicher Validierung wechselt dieselbe App-Instanz in den Default Screen und schreibt die initialen Ausgänge genau einmal.

## Save-Fehler im Editor

Bei fehlgeschlagenem Speichern (Setpoint, Hysterese oder Limits) zeigt die UI einen Error-Dialog mit `Retry` und `Cancel`.

- `Retry` versucht exakt einen erneuten Schreibversuch mit dem gehaltenen Draft.
- `Cancel` schließt den Dialog und lässt den Draft unverändert im aktuellen Schritt.

## Setup-Zugangscode im Startup

Zusätzliche App-Settings:

| Key | Typ | Default | Bedeutung |
|---|---|---|---|
| `setup_code_enabled` | bool | `true` | Aktiviert die vierstellige Codeabfrage vor Setup |
| `setup_code` | string | `"1234"` | Genau vier ASCII-Ziffern, z. B. `"0042"` |

Wenn `setup_code_enabled` fehlt, gilt `true`. Wenn `setup_code` fehlt, gilt `"1234"`.
Bei aktiviertem Code führt ein ungültiges Format (nicht exakt vier ASCII-Ziffern) zu **Display Error**.
Wenn `setup_code_enabled` auf `false` steht, werden alle Codeeingabe-Schritte übersprungen.

Die Windows-Simulation verwendet dafür standardmäßig:
`sim_config/tempctrl_app.yaml`

## Basic Settings und Zugang zu Setup

Ein **extra langer Klick** öffnet vom **Default Screen** aus das Menü **Basic Settings**. Im Hauptbereich können Optionen wie **Frostschutz** markiert werden. Die Fußzeile dient zur Eingabe eines vierstelligen Codes.

| Eingabe | Aktion |
|---|---|
| Extra langer Klick im Default Screen | Basic Settings öffnen |
| `••` in Basic Settings | Fokus zwischen Hauptbereich und Fußzeile wechseln, in beide Richtungen |
| Richtiger vierstelliger Code | Aus Basic Settings ins Setup-Menü wechseln |

Der Code gehört zum Zugang über Basic Settings **und** wird im Startup über dieselbe zentrale Entscheidung (`setup_code_enabled`) berücksichtigt.

## Sollwert und Hysterese bearbeiten

Dieser Ablauf beginnt im Default Screen für den gerade angezeigten Sensor.

| Symbol | Aktion |
|---|---|
| `•─•` | Im Default Screen die Sollwertbearbeitung öffnen. Im Editiermodus ohne Warnung zum Default Screen zurückkehren und ungespeicherte Änderungen verwerfen. |
| `↻` / `↺` | Im Default Screen den Sensor wechseln. Im Editiermodus den aktiven Wert je Rastschritt um 0,5 °C erhöhen oder senken. |
| `••` | Zwischen Sollwert und Hysterese wechseln. Beide Entwürfe bleiben erhalten. |
| `•` | Nur den aktiven Wert speichern und im Editiermodus bleiben. |

Der Sollwert steht in der mittleren Displayregion, die Hysterese in der Fußzeile. Die Region des aktiven Werts wird invertiert.

## Header und Speicherstatus

Im **Default Screen** zeigt der Header Datum und Uhrzeit. In allen anderen Modi zeigt er den jeweiligen Modus, etwa **Sollwert** oder **Hysterese**. In der Fußzeile des Default Screen stehen der Raumname und das Schaltquadrat des angezeigten Sensors: ■ für `GPIO = 1`, □ für `GPIO = 0`.

Im Editiermodus hat jeder Wert rechts ein fest reserviertes Sternchenfeld: der Sollwert in der Mitte, die Hysterese in der Fußzeile. Ein Sternchen erscheint, solange der jeweilige Entwurf vom gespeicherten Wert abweicht. Beide Sternchen können gleichzeitig sichtbar sein. Die Ziffern behalten ihre Position.

## Wiederverwendbare Setup-Bausteine

Für kommende Setup-Menüs stehen zwei unabhängige UI-Bausteine bereit:

- **FooterTextEditor** (15 Zeichen + Endzelle): Neue, leere Positionen starten immer mit dem **ersten Zeichen** der übergebenen Zeichenauswahl. Nicht unterstützte Zeichen aus dem Initialtext bleiben erhalten, bis sie an ihrer Position explizit überschrieben werden. Für den Raumnamen im Startup wird der Zeichensatz ` ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_/` verwendet (8x8-Font-kompatibel).
- **ModalMessageDialog** (Info/Warning/Error): Der Hauptbereich (128 × 48) ist invertiert, links wird ein gezeichnetes Kategorie-Icon angezeigt, rechts wird der Text auf 104 px umbrochen (inklusive `\n`) und bei Überlauf mit `...` gekürzt. In der Fußzeile sind 1 bis 3 Aktionen möglich; die ausgewählte Aktion wird invertiert und liefert beim Klick ihre stabile `action_id`. Falls lange Aktionsnamen zusammen nicht lesbar sind, kann pro Aktion ein kurzer `display_label` gesetzt werden, ohne die `action_id` zu ändern.

## Offene Entscheidungen

- Bedienablauf, Speichern und Rückweg aus **Setup Sensors**.
- Optionen und Auswahlverhalten in **Basic Settings**, Bedienung und Bestätigung der Codeeingabe, Verhalten bei falschem Code und Rückweg zum Default Screen.
- Bedienablauf und Rückweg aus **Display Error**.
