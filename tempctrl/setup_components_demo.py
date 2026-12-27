"""Windows display demo for setup footer editor and modal dialog components."""

from __future__ import annotations

import argparse
import time

from tempctrl.tctrlmain import AppEvent
from tempctrl.tctrlmain import DialogAction
from tempctrl.tctrlmain import FooterTextEditor
from tempctrl.tctrlmain import ModalMessageDialog
from tempctrl.tctrlmain import _layout_dialog_action_slots
from tempctrl.tctrlmain import build_display
from tempctrl.tctrlmain import wrap_text_lines_with_breaks


def _render_base(display, header_text: str, main_text: str) -> None:
    header = display.region("header")
    main = display.region("main")
    footer = display.region("footer")
    header.clear()
    main.clear()
    footer.clear()
    header.draw_text(1, 0, header_text, align="left")
    lines = wrap_text_lines_with_breaks(
        header.default_font,
        main_text,
        max_width=main.width - 2,
        max_lines=6,
    )
    for line_index, line in enumerate(lines):
        main.draw_text(1, line_index * 8, line, font=header.default_font, align="left")


def run_demo(*, zoom: int, step_seconds: float) -> None:
    display = build_display(zoom=zoom)
    try:
        font_8 = display.region("header").default_font
        label_choices = ("Retry", "Skip", "Stop")
        label_widths = {label: font_8.text_width(label) for label in label_choices}
        if any(width <= 0 for width in label_widths.values()):
            raise ValueError(f"Invalid demo label widths: {label_widths}")
        _layout_dialog_action_slots(font=font_8, footer_width=128, labels=label_choices)
        editor = FooterTextEditor(
            initial_text="Kuche",
            allowed_characters=list(" ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_/"),
        )
        editor_steps = [
            None,
            AppEvent("click"),
            AppEvent("click"),
            AppEvent("rotate", 1),
            AppEvent("double_click"),
            AppEvent("click"),
            AppEvent("long_click"),
        ]
        accepted_text: str | None = None
        for event in editor_steps:
            if event is not None:
                result = editor.handle_event(event)
                if result is not None:
                    accepted_text = result
            main_text = (
                "Gestures:\n"
                "click: accept\n"
                "rotate: choose\n"
                "double: delete\n"
                "long: finish"
            )
            if accepted_text is not None:
                main_text = f"Accepted: {accepted_text}"
            _render_base(
                display,
                "Footer Edit",
                main_text,
            )
            editor.render(display.region("footer"))
            display.update()
            time.sleep(step_seconds)

        dialogs = [
            ModalMessageDialog.ok(
                category="Info",
                message="Info dialog\nwith line break.",
            ),
            ModalMessageDialog.ok_cancel(
                category="Warning",
                message="Warning dialog with two actions and a longer text.",
                initial_action_id="cancel",
            ),
            ModalMessageDialog(
                category="Error",
                message="Error dialog with three selectable actions.",
                actions=[
                    DialogAction("retry", "Retry operation", "Retry"),
                    DialogAction("skip", "Skip current step", "Skip"),
                    DialogAction("stop", "Stop now", "Stop"),
                ],
                initial_action_id="skip",
            ),
        ]
        for dialog in dialogs:
            dialog.render(display)
            display.update()
            time.sleep(step_seconds)
    finally:
        backend = display._backend  # noqa: SLF001
        if hasattr(backend, "close"):
            backend.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zoom", type=int, default=8, help="window zoom for simulated display")
    parser.add_argument(
        "--step-seconds",
        type=float,
        default=3.0,
        help="seconds per demo frame for visual inspection",
    )
    args = parser.parse_args()
    run_demo(zoom=args.zoom, step_seconds=args.step_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
