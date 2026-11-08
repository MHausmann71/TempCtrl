# main script for the temperature controller
from Tools import fsm
from Tools.check_platform.check_platform import is_raspberry_pi
from dataclasses import dataclass
from pathlib import Path
import logging

logger = logging.getLogger(__name__)

from DisplayLibrary.graphicsLib import Display, DrawMode
from DisplayLibrary.graphicsLib import Font
from DisplayLibrary.graphicsLib import RegionSpec

if not is_raspberry_pi():
    # on Windows or other platforms, use the periphery_sim module to simulate GPIO with RotarySwitchSim.txt config
    # set the environment variable PERIPHERY_SIM_CONFIG to the path of the simulation config file if not already set
    # import os
    # os.environ.setdefault("PERIPHERY_SIM_CONFIG", "E:/python_local/TempCtrl/sim_config/tempctrl.txt")
    # from PeripherySim.periphery_sim import GPIO
    from DisplayLibrary.tools.window_display_backend import WindowDisplayBackend
    logger.debug(f"WindowDisplayBackend module loaded.")
else:
    from DisplayLibrary.graphicsLib.display_backend import DisplayBackend


@dataclass(frozen=False)
class TempSense:
    # holds the temperature sensor configuration settings and state
    id: int | None = None  # oneWire device id
    name: str | None = None  # sensor name
    temperature: float | None = None  # current temperature reading
    error: str | None = None  # error message if any
    th_normal: float | None = None  # normal-mode temperature threshold
    th_reduced: float | None = None  # reduced-mode temperature threshold
    th_freeze: float | None = None  # freeze-mode temperature threshold
    thyst: float = 1.0  # hysteresis value for temperature control


if __name__ == '__main__':
    t = TempSense(id=1, name="Sensor1", temperature=25.0, th_normal=30.0, th_reduced=20.0, th_freeze=10.0)
    repo_root = Path(__file__).resolve().parents[1]
    fontdir = repo_root.parent / "DisplayLibrary" / "fonts"
    font_8 = Font.from_file(fontdir / "font8x8_basic_graphicsLib.json")
    font_12 = Font.from_file(fontdir / "arial_12.json")
    font_24 = Font.from_file(fontdir / "arial_24.json")
    font_36 = Font.from_file(fontdir / "arial_36.json")

    backend = WindowDisplayBackend(width=128, height=64, zoom=8)
    display = Display(
        backend=backend,
        regions=[
            RegionSpec("header", 8, font_8),
            RegionSpec("main", 48, font_24),
            RegionSpec("footer", 8, font_8)
        ],
    )
    display.region("header").draw_text(1, 0, "17.10.26", align="left", invert=False)
    display.region("header").draw_text(127, 0, "16:37", align="right", invert=False)
    display.region("main").draw_line(0, 0, 127, 0, value=True)
    display.region("main").draw_line(0, 47, 127, 47, value=True)
    display.region("main").draw_text(125, 16, "+23°", font=font_36, align="right", invert=False)
    display.region("main").draw_text(1, 2, "Raumtemp:", font=font_8, align="left", invert=False)
    display.region("footer").draw_text(1, 0, "MODE:", align="left", invert=False)
    display.region("footer").draw_text(127, 0, "Normal", align="right", invert=False)
    display.update()

    print(t)