# TempCtrl – Startup

Der Gerätestart lädt die Hardware aus `config/hardware.yaml` und die
individuellen Einstellungen aus `~/.config/TempCtrl/tempctrl_app_setup.yaml`.
Fehlt die zweite Datei, startet die Ersteinrichtung ohne Beispielsensoren.
[Dateiformat, Kopieren und Pi-Start](TempCtrl-Config-und-Setup.md).
Im Pi-Setup mit `--device-setup` werden die Ausgangspegel nur protokolliert.

```mermaid
stateDiagram-v2
    state "Load sensors + config" as Check
    state "Load hardware" as Hw
    state "Startup warning (OK)" as WarnStart
    state "Code warning (OK)" as WarnCode
    state "Code entry" as Code
    state "Room name" as Name
    state "No sensors" as NoSensors
    state "Setup Sensors" as Setup
    state "Sensorwerte lesen" as Read
    state "GPIO/Relais setzen" as Apply
    state "Default Screen" as Home
    state "Display Error" as Fault

    [*] --> Check
    Check --> Fault: !
    Check --> Hw: ✓
    Hw --> Fault: h!
    Hw --> WarnStart: ? / ∅ / i∅ / ≠ / u
    Hw --> Read: ✓

    WarnStart --> Code: • (code an)
    WarnStart --> Name: • (code aus, Name fehlt)
    WarnStart --> NoSensors: • (code aus, Name ok, ∅)
    WarnStart --> Setup: • (code aus, Name ok, IDs da)

    Code --> Code: ↻ / ↺ / • / ••
    Code --> WarnCode: ⌂x
    Code --> Name: ⌂✓ (Name fehlt)
    Code --> NoSensors: ⌂✓ (Name ok, ∅)
    Code --> Setup: ⌂✓ (Name ok, IDs da)
    WarnCode --> Code: •

    Name --> Name: ↻ / ↺ / • / ••
    Name --> NoSensors: ⌂✓ (∅)
    Name --> Setup: ⌂✓ (IDs da)

    NoSensors --> NoSensors: •r (weiter ∅)
    NoSensors --> Setup: •r✓ (IDs gefunden)
    NoSensors --> Fault: •r!

    Read --> Apply: ✓
    Read --> Fault: !
    Apply --> Home: ✓
    Apply --> Fault: !
```

| Symbol | Bedeutung |
|---|---|
| `✓` | Schritt erfolgreich |
| `!` | Fehler -> Display Error |
| `h!` | Fehler in `config/hardware.yaml` oder ungültige Ausgangszuordnung |
| `?` | Room name missing/empty |
| `∅` | No sensors found |
| `i∅` | Only ignored sensor IDs detected (no active control sensor available) |
| `≠` | Sensor-ID sets differ |
| `u` | Setpoint confirmation required for at least one active sensor |
| `•` | Single Click (OK bestaetigen) |
| `••` | Double Click (Backspace im Footer-Editor) |
| `↻` / `↺` | Rotary +1 / -1 |
| `⌂` | Long Click (Editor-Submit) |
| `x` | Wrong code -> code warning -> empty retry |
| `•r` | Click on "Retry scan" (retry discovery) |

Der Default Screen zeigt Datum und Uhrzeit im Header und Sensorname und Messwert in der Mitte. In der Fußzeile stehen der Raumname und das Schaltquadrat des angezeigten Sensors: ■ für `GPIO = 1`, □ für `GPIO = 0`.

Die Schaltgrenzen, die Hardware-Datei und die Ausgangszuordnung stehen in [Config und Sensor-Setup](TempCtrl-Config-und-Setup.md).

Ignorierte Sensor-IDs (`ignored_sensor_outputs`) werden beim aktiven Startup-Abgleich, beim initialen Messen und bei der ersten Ausgangsberechnung ausgefiltert. Die vollstaendige Discovery-Liste bleibt trotzdem fuer den Setup-Bereich erhalten.

Wenn nur ignorierte IDs erkannt werden (`i∅`), bleibt der Start im Setup-Pfad, da kein aktiver Regelsensor verfuegbar ist. Das ist getrennt von `∅` (leerer Bus mit Neu-suchen-Schleife).

Nach erfolgreicher Bearbeitung in S.Config kann die laufende App-Instanz ohne Neustart in den Default Screen wechseln (Browse-Modus in S.Config, Long Click, erneute Validierung erfolgreich).
