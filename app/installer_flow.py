"""Guarded helpers for advancing known KakaoTalk installer dialogs.

Only the recognized installer window and button labels are automated; unknown
screens fail closed.
"""
from __future__ import annotations

import subprocess

from app.desktop_control import DesktopControl, DesktopError, desktop_transaction


class InstallerFlowError(RuntimeError):
    """The visible installer state could not be safely advanced."""


def _screen_text(desktop: DesktopControl) -> str:
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "kor+eng", "--psm", "11"],
            input=desktop.screenshot_png(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallerFlowError("installer screen could not be read") from exc
    if result.returncode:
        raise InstallerFlowError("installer screen could not be read")
    return result.stdout.decode("utf-8", errors="replace")


def advance_installer(desktop: DesktopControl | None = None) -> dict[str, object]:
    """Advance one known installer page, failing closed on unknown windows.

    The license button is clicked only when the recognized terms text and the
    exact Korean consent button are both visible.
    """
    desktop = desktop or DesktopControl()
    with desktop_transaction(timeout=20.0):
        window = desktop.active_window()
        title = str(window.get("title", ""))
        normalized_title = title.casefold()
        language_window = "installer language" in normalized_title
        setup_window = "kakaotalk setup" in normalized_title or "카카오톡 설치" in title
        if not language_window and not setup_window:
            raise InstallerFlowError("active window is not a recognized KakaoTalk installer")

        screen_text = _screen_text(desktop)
        normalized_screen = screen_text.casefold()
        consent_screen = (
            "사용권" in screen_text
            or "사용자 계약" in screen_text
            or "license agreement" in normalized_screen
            or "terms of use" in normalized_screen
        )
        if consent_screen:
            if "동의함" not in screen_text:
                raise InstallerFlowError("license consent button was not recognized")
            result = desktop.click_named_button(
                window_title=title,
                button_names=("동의함",),
            )
            return {
                "action": "button_clicked",
                "step": "license_consent",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
            }

        if language_window:
            if "한국어" not in screen_text:
                geometry = desktop.window_geometry(int(window["id"]))
                # The observed language dialog places its combo box near the
                # center, slightly below the vertical midpoint.
                desktop.click(
                    geometry["x"] + geometry["width"] // 2,
                    geometry["y"] + int(geometry["height"] * 0.62),
                )
                desktop.press("Home")
                desktop.press("Down")
                desktop.press("Return")
                if "한국어" not in _screen_text(desktop):
                    raise InstallerFlowError("Korean language selection could not be confirmed")
            result = desktop.click_named_button(
                window_title=title,
                button_names=("OK",),
            )
            return {
                "action": "button_clicked",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "selected_language": "한국어",
                "ocr_confidence": result["confidence"],
            }

        # Click only the currently visible, named button; one action per call.
        # The consent button is handled only by the exact terms-screen branch above.
        for names in (
            ("OK",),
            ("다음 >", "다음", "Next"),
            ("설치(I)", "설치", "Install(I)", "Install"),
        ):
            try:
                result = desktop.click_named_button(window_title=title, button_names=names)
            except DesktopError:
                continue
            return {
                "action": "button_clicked",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
            }

        raise InstallerFlowError("no supported installer button was found")
