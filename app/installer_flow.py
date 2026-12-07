"""Guarded helpers for advancing known KakaoTalk installer dialogs.

Only the recognized installer window and button labels are automated; unknown
screens fail closed.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import time

from app.desktop_control import DesktopControl, DesktopError, desktop_transaction


class InstallerFlowError(RuntimeError):
    """The visible installer state could not be safely advanced."""

    def __init__(self, message: str, *, click_dispatched: bool = False):
        super().__init__(message)
        self.click_dispatched = click_dispatched


def _screen_text(desktop: DesktopControl, *, language: str = "kor+eng") -> str:
    png = desktop.screenshot_png()
    errors = False
    succeeded = False
    for page_mode in ("6", "11", "12"):
        try:
            result = subprocess.run(
                ["tesseract", "stdin", "stdout", "-l", language, "--psm", page_mode],
                input=png,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=20.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors = True
            continue
        if result.returncode:
            errors = True
            continue
        succeeded = True
        text = result.stdout.decode("utf-8", errors="replace").strip()
        if text:
            return text
    if errors and not succeeded:
        raise InstallerFlowError("installer screen could not be read")
    return ""


def _page_fingerprint(text: str) -> str:
    normalized = re.sub(r"\s+", "", text.casefold())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def _step_log(step: str, event: str, **details: object) -> None:
    fields = " ".join(f"{key}={value!r}" for key, value in details.items())
    print(f"Installer UI: step={step} event={event} {fields}".rstrip(), flush=True)


def click_and_confirm(
    desktop: DesktopControl,
    *,
    window_title: str,
    button_names: tuple[str, ...],
    step: str,
    transition_timeout: float = 25.0,
    fallback_position: tuple[float, float] | None = None,
    fallback_button_name: str | None = None,
) -> dict[str, object]:
    """Click one recognized button and confirm that the visible page changes."""
    before_window = desktop.active_window()
    before_title = str(before_window.get("title", ""))
    before_text = _screen_text(desktop)
    before_fingerprint = _page_fingerprint(before_text)
    _step_log(step, "dialog_detected", window_title=before_title, screen_fingerprint=before_fingerprint)
    if window_title.casefold() not in before_title.casefold():
        _step_log(step, "wrong_dialog", expected=window_title, actual=before_title)
        raise InstallerFlowError("active window is not the expected installer dialog")

    _step_log(step, "button_search_started", accepted_names=button_names)
    try:
        clicked = desktop.click_named_button(
            window_title=window_title,
            button_names=button_names,
            fallback_ratio=fallback_position,
            fallback_button_name=fallback_button_name,
        )
    except DesktopError as exc:
        _step_log(step, "button_not_found_or_click_failed", window_title=before_title, error=str(exc))
        raise

    _step_log(
        step, "button_clicked",
        window_title=clicked["window_title"],
        button_name=clicked["button_name"],
        confidence=clicked["confidence"],
    )
    deadline = time.monotonic() + transition_timeout
    stable_state = None
    stable_observations = 0
    last_title = before_title
    last_fingerprint = before_fingerprint
    while time.monotonic() < deadline:
        time.sleep(min(0.75, max(0.0, deadline - time.monotonic())))
        try:
            after_window = desktop.active_window()
            after_title = str(after_window.get("title", ""))
            after_text = _screen_text(desktop)
        except (DesktopError, InstallerFlowError):
            stable_state = None
            stable_observations = 0
            continue
        # A blank/failed OCR frame during a window transition is not proof that
        # the next installer page appeared. Require readable, changed content
        # to remain visible across two consecutive observations.
        if not after_text:
            stable_state = None
            stable_observations = 0
            continue
        after_fingerprint = _page_fingerprint(after_text)
        last_title = after_title
        last_fingerprint = after_fingerprint
        changed = after_title != before_title or after_fingerprint != before_fingerprint
        state = (after_title, after_fingerprint)
        if changed and state == stable_state:
            stable_observations += 1
        elif changed:
            stable_state = state
            stable_observations = 1
        else:
            stable_state = None
            stable_observations = 0
        if stable_observations >= 2:
            _step_log(
                step, "next_dialog_observed",
                previous_title=before_title,
                next_title=after_title,
                previous_fingerprint=before_fingerprint,
                next_fingerprint=after_fingerprint,
                stable_observations=stable_observations,
            )
            return {
                **clicked,
                "next_window_title": after_title,
                "next_screen_changed": True,
                "next_screen_fingerprint": after_fingerprint,
                "transition_verified": True,
            }

    _step_log(
        step, "next_dialog_not_observed",
        window_title=last_title,
        screen_fingerprint=last_fingerprint,
        timeout_seconds=transition_timeout,
        click_dispatched=True,
    )
    raise InstallerFlowError(
        "button click was sent, but a readable next installer screen was not confirmed; inspect the current screen before retrying",
        click_dispatched=True,
    )


def click_wine_mono_install(desktop: DesktopControl | None = None) -> dict[str, object]:
    """Click Wine Mono's Install button once using OCR, then a dialog-specific mouse fallback.

    Wine Mono can keep the same window visible while downloading, so a page
    fingerprint is not a reliable success condition. The Wine bootstrap state
    is the authoritative completion signal; this function reports the click
    dispatch separately and never retries the click itself.
    """
    desktop = desktop or DesktopControl()
    step = "wine_mono_install"
    with desktop_transaction(timeout=45.0):
        window = desktop.active_window()
        title = str(window.get("title", ""))
        if "wine mono" not in title.casefold():
            raise InstallerFlowError("active window is not the Wine Mono installer")

        screen_text = _screen_text(desktop, language="eng")
        normalized = re.sub(r"[^0-9a-z가-힣]", "", screen_text.casefold())
        body_recognized = (
            "winecouldnotfind" in normalized
            or "winenotfind" in normalized
            or "wine-mono" in screen_text.casefold()
            or "neededfornet" in normalized
        )
        _step_log(
            step,
            "dialog_recognized",
            window_title=title,
            ocr_text_found=bool(screen_text),
            wine_mono_body_found=body_recognized,
        )

        result = desktop.click_named_button(
            window_title="Wine Mono",
            button_names=("설치(I)", "설치", "설치(1)", "Install(I)", "Install(1)", "Install"),
            ocr_language="eng",
            fallback_ratio=(0.86, 0.88),
            fallback_button_name="Install (Wine Mono dialog mouse fallback)",
        )
        _step_log(
            step,
            "install_click_dispatched",
            button_name=result["button_name"],
            ocr_confidence=result["confidence"],
            x=result["x"],
            y=result["y"],
            used_position_fallback="fallback" in str(result["button_name"]).casefold(),
        )
        return {
            **result,
            "ocr_text_found": bool(screen_text),
            "wine_mono_body_found": body_recognized,
            "click_dispatched": True,
            "transition_verified": False,
        }


def confirm_kakao_setup_warning(desktop: DesktopControl | None = None) -> dict[str, object]:
    """Dismiss only KakaoTalk's current-user warning; do not advance other pages."""
    desktop = desktop or DesktopControl()
    step = "kakao_setup_warning"
    with desktop_transaction(timeout=45.0):
        window = desktop.active_window()
        title = str(window.get("title", ""))
        normalized_title = title.casefold()
        if "kakaotalk setup" not in normalized_title and "카카오톡 설치" not in title:
            raise InstallerFlowError("active window is not the KakaoTalk setup warning")

        screen_text = _screen_text(desktop)
        normalized_screen = screen_text.casefold()
        if "current user only" not in normalized_screen or "click ok to continue" not in normalized_screen:
            raise InstallerFlowError("the KakaoTalk current-user warning is not visible")

        _step_log(step, "recognized", window_title=title, screen_fingerprint=_page_fingerprint(screen_text))
        result = click_and_confirm(
            desktop,
            window_title=title,
            button_names=("OK",),
            step=step,
            fallback_position=(0.51, 0.86),
            fallback_button_name="OK (KakaoTalk warning position fallback)",
        )
        return {
            "action": "button_clicked",
            "step": step,
            "window_title": result["window_title"],
            "button_name": result["button_name"],
            "ocr_confidence": result["confidence"],
            "next_window_title": result["next_window_title"],
            "next_screen_changed": result["next_screen_changed"],
            "next_screen_fingerprint": result["next_screen_fingerprint"],
            "transition_verified": result["transition_verified"],
        }


def advance_installer(desktop: DesktopControl | None = None) -> dict[str, object]:
    """Advance one known installer page, failing closed on unknown windows.

    The license button is clicked only when the recognized terms text and the
    exact Korean consent button are both visible.
    """
    desktop = desktop or DesktopControl()
    _step_log("kakao_installer", "step_request_received")
    with desktop_transaction(timeout=45.0):
        window = desktop.active_window()
        title = str(window.get("title", ""))
        normalized_title = title.casefold()
        language_window = "installer language" in normalized_title
        setup_window = "kakaotalk setup" in normalized_title or "카카오톡 설치" in title
        if not language_window and not setup_window:
            _step_log("kakao_installer", "unexpected_dialog", window_title=title)
            raise InstallerFlowError("active window is not a recognized KakaoTalk installer")

        screen_text = _screen_text(desktop)
        _step_log("kakao_installer", "dialog_detected", window_title=title, screen_fingerprint=_page_fingerprint(screen_text))
        normalized_screen = screen_text.casefold()
        consent_screen = (
            "사용권" in screen_text
            or "사용자 계약" in screen_text
            or "license agreement" in normalized_screen
            or "terms of use" in normalized_screen
        )
        if consent_screen:
            if "동의함" not in screen_text:
                _step_log("license_consent", "button_not_recognized", window_title=title)
                raise InstallerFlowError("license consent button was not recognized")
            result = click_and_confirm(
                desktop,
                window_title=title,
                button_names=("동의함",),
                step="license_consent",
            )
            return {
                "action": "button_clicked",
                "step": "license_consent",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
                "next_screen_fingerprint": result["next_screen_fingerprint"],
                "transition_verified": result["transition_verified"],
            }

        setup_warning = (
            setup_window
            and "current user only" in normalized_screen
            and "click ok to continue" in normalized_screen
        )
        if setup_warning:
            result = click_and_confirm(
                desktop,
                window_title=title,
                button_names=("OK",),
                step="kakao_setup_warning",
                fallback_position=(0.51, 0.86),
                fallback_button_name="OK (KakaoTalk warning position fallback)",
            )
            return {
                "action": "button_clicked",
                "step": "kakao_setup_warning",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
                "next_screen_fingerprint": result["next_screen_fingerprint"],
                "transition_verified": result["transition_verified"],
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
            result = click_and_confirm(
                desktop,
                window_title=title,
                button_names=("OK",),
                step="installer_language",
            )
            return {
                "action": "button_clicked",
                "step": "installer_language",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "selected_language": "한국어",
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
                "next_screen_fingerprint": result["next_screen_fingerprint"],
                "transition_verified": result["transition_verified"],
            }

        # Click only the currently visible, named button; one action per call.
        # The consent button is handled only by the exact terms-screen branch above.
        for names in (
            ("OK",),
            ("다음 >", "다음", "Next"),
            ("설치(I)", "설치", "Install(I)", "Install"),
        ):
            try:
                result = click_and_confirm(
                    desktop,
                    window_title=title,
                    button_names=names,
                    step="installer_continue",
                )
            except DesktopError:
                continue
            return {
                "action": "button_clicked",
                "step": "installer_continue",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
                "next_screen_fingerprint": result["next_screen_fingerprint"],
                "transition_verified": result["transition_verified"],
            }

        raise InstallerFlowError("no supported installer button was found")
