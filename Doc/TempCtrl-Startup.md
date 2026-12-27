# TempCtrl – Startup

```mermaid
stateDiagram-v2
    state "Sensoren prüfen" as CheckSensors
    state "Setup Sensors" as SensorSetup
    state "Sensorwerte lesen" as ReadSensors
    state "GPIOs und Relais setzen" as ApplyOutputs
    state "Display Error" as ShowFault
    state "Default Screen" as HomeScreen

    [*] --> CheckSensors
    %% Sensor-IDs werden als Mengen verglichen. Auch ein fehlender Raumname führt ins Setup.
    CheckSensors --> SensorSetup: ∅ / ≠ / ?
    CheckSensors --> ReadSensors: ✓
    CheckSensors --> ShowFault: !
    ReadSensors --> ApplyOutputs: ✓
    ReadSensors --> ShowFault: !
    %% Heating und Cooling haben unterschiedliche Schaltgrenzen.
    %% Erste gültige Messung im jeweiligen Hystereseband: GPIO = 1.
    ApplyOutputs --> HomeScreen: ✓
    ApplyOutputs --> ShowFault: !
    %% Rückwege aus Setup Sensors und Display Error werden später spezifiziert.
```

| Symbol | Bedeutung |
|---|---|
| `∅` | Erfolgreiche Suche ohne Sensoren |
| `≠` | Erkannte und gespeicherte Sensor-ID-Mengen weichen ab |
| `?` | Kein Raumname vergeben |
| `✓` | Schritt erfolgreich abgeschlossen |
| `!` | Fehler im aktuellen Schritt |

Der Default Screen zeigt Datum und Uhrzeit im Header, Sensorname und Messwert in der Mitte sowie Raumname und Schaltquadrat des angezeigten Sensors in der Fußzeile.

Die Schaltgrenzen und die Ausgangszuordnung stehen in [Config und Sensor-Setup](TempCtrl-Config-und-Setup.md).
