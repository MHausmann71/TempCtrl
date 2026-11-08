# Raspberry-Pi-Hardwaretest

Das Skript verwendet die vorhandenen Nachbarprojekte `DisplayLibrary`, `OneWire`
und `Tools`, ein SSD1306-Display (128 x 64, Adresse `0x3c`) und einen
DS18B20 über DS2482-100 (Adresse `0x18`). Der Sensor muss extern versorgt
werden; parasitäre Versorgung unterstützt der verwendete Treiber nicht.
I2C muss aktiviert sein, Verdrahtung und Spannungspegel müssen zu den Geräten
passen und der ausführende Benutzer Zugriff auf `/dev/i2c-1` haben.
`python-periphery` muss bereits in der verwendeten Python-Umgebung vorhanden sein.

Die Projekte müssen als Geschwisterverzeichnisse liegen, einschließlich der
Schriften in `DisplayLibrary/fonts`. Vom Verzeichnis **oberhalb** der Projekte:

```sh
export PYTHONPATH="$PWD"
python TempCtrl/tempctrl/rpi_display_sensor_test.py
```

Bei mehreren DS18B20 beendet sich der Test nach dem Suchlauf und protokolliert
alle gefundenen ROMs. Anschließend den gewünschten 64-Bit-Integer aus dem Log
verwenden, zum Beispiel:

```sh
python TempCtrl/tempctrl/rpi_display_sensor_test.py --rom 0x123456789ABC0128
```

Optional wählt `--bus /dev/i2c-2` einen anderen I2C-Bus für beide Geräte.
Die ROM-Darstellung entspricht `OneWireDeviceId.raw_id` (nicht einer eventuell
anders angeordneten Bytefolge). Das Beispiel ist keine gültige Sensor-ROM.
Die Anzeige zeigt gerundete ganze Grad; das Log enthält zwei Nachkommastellen.
Alle fünf Sekunden wird derselbe Sensor erneut konvertiert. Während der
Konvertierung und bei Fehlern steht `--` statt eines alten Messwerts. Fehler
werden im Footer und im Log angezeigt; weitere Messversuche laufen weiter.
Das Display bleibt während des Tests eingeschaltet. Mit Ctrl+C beenden; dabei
werden Display und I2C-Verbindungen geschlossen. Kein Simulationsmodus.
