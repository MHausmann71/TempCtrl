# TempCtrl – Display-Modi

```mermaid
stateDiagram-v2
    direction LR
    state "Default Screen" as HomeScreen
    state "Editiermodus" as Edit {
        state "Sollwert" as Sollwert
        state "Hysterese" as Hysterese
        [*] --> Sollwert
        Sollwert --> Sollwert: ↻ / ↺ / •
        Hysterese --> Hysterese: ↻ / ↺ / •
        Sollwert --> Hysterese: ••
        Hysterese --> Sollwert: ••
    }
    state "Basic Settings" as BasicSettings {
        state "Hauptbereich" as Options
        state "Fußzeile" as CodeInput
        Options --> CodeInput: ••
        CodeInput --> Options: ••
    }
    state "Setup-Menü" as SetupMenu
    [*] --> HomeScreen
    HomeScreen --> HomeScreen: ↻ / ↺
    HomeScreen --> Edit: •─•
    Edit --> HomeScreen: •─•
    HomeScreen --> BasicSettings: •─╱─•
    CodeInput --> SetupMenu: ✓
```

| Symbol | Aktion |
|---|---|
| `↻` / `↺` | Im Default Screen den Sensor wechseln. Beim Bearbeiten den aktiven Wert je Rastschritt um 0,5 °C erhöhen oder senken. |
| `•` | Den aktiven Wert speichern und im Editiermodus bleiben. |
| `••` | Zwischen Sollwert und Hysterese wechseln und beide Entwürfe behalten. In Basic Settings zwischen Hauptbereich und Fußzeile wechseln. |
| `•─•` | Vom Default Screen aus den angezeigten Sensor bearbeiten. Aus beiden Editiermodi ohne Warnung zum Default Screen zurückkehren und ungespeicherte Änderungen verwerfen. |
| `•─╱─•` | Mit einem extra langen Klick Basic Settings öffnen. |
| `✓` | Der in der Fußzeile eingegebene vierstellige Code ist korrekt. |

## Anzeige

Im Default Screen zeigt der Header Datum und Uhrzeit. In den übrigen Modi zeigt er den aktuellen Modus und bei ungespeicherten Entwürfen den Speicherstatus per Sternchen. Die Position der Ziffern bleibt gleich. Die Anordnung der Sternchen bei zwei gleichzeitig ungespeicherten Werten ist offen.

Beim Bearbeiten steht der Sollwert in der Mitte und die Hysterese in der Fußzeile. Die aktive Region ist invertiert. Beim Einstieg werden die gespeicherten Werte des gewählten Sensors geladen.

In Basic Settings lassen sich im Hauptbereich Optionen wie **Frostschutz** markieren. Die Fußzeile nimmt den Setup-Code auf. Anfangsfokus, Optionsauswahl, Codeeingabe und Rückweg werden später spezifiziert.
