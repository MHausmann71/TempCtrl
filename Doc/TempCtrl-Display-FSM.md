# TempCtrl – Display Modes

```mermaid
stateDiagram-v2
    direction LR
    state "Default Screen" as HomeScreen
    state "Editor" as Edit {
        state "Setpoint" as Sollwert
        state "Hysteresis" as Hysterese
        [*] --> Sollwert
        Sollwert --> Sollwert: ↻ / ↺ / •
        Hysterese --> Hysterese: ↻ / ↺ / •
        Sollwert --> Hysterese: ••
        Hysterese --> Sollwert: ••
    }
    state "Basic Settings" as BasicSettings {
        state "Main area" as Options
        state "Footer" as CodeInput
        Options --> CodeInput: ••
        CodeInput --> Options: ••
    }
    state "Setup Menu" as SetupMenu
    state "Setup Sensors (S.Config)" as SetupSensors
    state "Limits Editor" as LimitsEditor
    [*] --> HomeScreen
    HomeScreen --> HomeScreen: ↻ / ↺
    HomeScreen --> Edit: •─•
    Edit --> HomeScreen: •─•
    HomeScreen --> BasicSettings: •─╱─•
    CodeInput --> SetupMenu: ✓
    SetupMenu --> SetupSensors: ✓
    SetupSensors --> LimitsEditor: • (action = Limits) / • (NEW->Setpoint prerequisites)
    LimitsEditor --> LimitsEditor: ↻ / ↺ / • / ••
    LimitsEditor --> SetupSensors: •─•
    SetupSensors --> HomeScreen: •─• (Browse, no action selected, validation OK)
    SetupSensors --> SetupSensors: •─• (action selector open -> close selector only)
    Edit --> SetupSensors: •─• (when opened from Setup)
```

| Symbol | Aktion |
|---|---|
| `↻` / `↺` | On Default Screen: cycle sensors. In editor: step the active value by 0.5 °C per detent. |
| `•` | Save the active value and stay in the editor. |
| `••` | Toggle between setpoint and hysteresis in Setup editor; in Basic Settings toggle focus between main area and footer. |
| `•─•` | Open setpoint editor from Default Screen when sensor is Public. Long click in editor exits without saving unsaved drafts. |
| `•─•` (S.Config) | In browse mode: request Setup completion. With action selector open: close selector only. In editor: return to S.Config browse. |
| `•─╱─•` | Open Basic Settings with an extra-long click. |
| `✓` | Der in der Fußzeile eingegebene vierstellige Code ist korrekt. |

## Anzeige

Im Default Screen zeigt der Header Datum und Uhrzeit, die Mitte den Sensornamen und den Messwert. In der Fußzeile stehen der Raumname und das Schaltquadrat des angezeigten Sensors: ■ für `GPIO = 1`, □ für `GPIO = 0`. In den übrigen Modi zeigt der Header den aktuellen Modus.

Beim Bearbeiten steht der Sollwert in der Mitte und die Hysterese in der Fußzeile. Die aktive Region ist invertiert. Beim Einstieg werden die gespeicherten Werte des gewählten Sensors geladen.

Rechts neben jedem Editierwert ist ein fester Platz für ein Sternchen reserviert. Es erscheint, solange der jeweilige Entwurf vom gespeicherten Wert abweicht. Beide Sternchen können gleichzeitig sichtbar sein. Die Ziffern behalten ihre Position.

In Basic Settings lassen sich im Hauptbereich Optionen wie **Frostschutz** markieren. Die Fußzeile nimmt den Setup-Code auf. Anfangsfokus, Optionsauswahl, Codeeingabe und Rückweg werden später spezifiziert.
