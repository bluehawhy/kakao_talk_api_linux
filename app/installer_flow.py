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
    transition_timeout: float = 15.0,
    fallback_position: tuple[float, float] | None = None,
    fallback_button_name: str | None = None,
    button_min_y_ratio: float | None = None,
    keyboard_fallback_if_click_fails: bool = False,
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
            minimum_y_ratio=button_min_y_ratio if button_min_y_ratio is not None else 0.58,
        )
    except DesktopError as exc:
        normalized_before_text = re.sub(r"[^0-9a-z가-힣]", "", before_text.casefold())
        recognized_button_text = any(
            re.sub(r"[^0-9a-z가-힣]", "", name.casefold()) in normalized_before_text
            for name in button_names
        )
        _step_log(step, "button_not_found_or_click_failed", window_title=before_title, error=str(exc))
        if not keyboard_fallback_if_click_fails or not recognized_button_text:
            raise
        desktop.press("Return")
        clicked = {
            "window_title": before_title,
            "button_name": fallback_button_name or f"{button_names[0]} (Enter fallback)",
            "confidence": 0.0,
            "x": None,
            "y": None,
        }
        _step_log(
            step,
            "keyboard_fallback_dispatched",
            key="Return",
            recognized_button_text=True,
            source_error=str(exc),
        )

    _step_log(
        step, "button_clicked",
        window_title=clicked["window_title"],
        button_name=clicked["button_name"],
        confidence=clicked["confidence"],
    )
    deadline = time.monotonic() + transition_timeout
    while time.monotonic() < deadline:
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
        try:
            after_window = desktop.active_window()
            after_title = str(after_window.get("title", ""))
            after_fingerprint = _page_fingerprint(_screen_text(desktop))
        except (DesktopError, InstallerFlowError):
            continue
        if after_title != before_title or after_fingerprint != before_fingerprint:
            _step_log(
                step, "next_dialog_observed",
                previous_title=before_title,
                next_title=after_title,
                previous_fingerprint=before_fingerprint,
                next_fingerprint=after_fingerprint,
            )
            return {
                **clicked,
                "next_window_title": after_title,
                "next_screen_changed": True,
                "next_screen_fingerprint": after_fingerprint,
            }

    _step_log(
        step, "next_dialog_not_observed",
        window_title=before_title,
        screen_fingerprint=before_fingerprint,
        timeout_seconds=transition_timeout,
    )
    raise InstallerFlowError("button click was issued but the next installer screen was not observed")


def click_wine_mono_install(
    desktop: DesktopControl | None = None,
    *,
    screen: dict[str, object] | None = None,
) -> dict[str, object]:
    """OCR the visible Wine Mono dialog and click only a recognized Install label."""
    desktop = desktop or DesktopControl()
    step = "wine_mono_install"
    with desktop_transaction(timeout=45.0):
        screen = screen or desktop.recognize_screen()
        window = screen.get("active_window", {})
        title = str(window.get("title", ""))
        if "wine mono" not in title.casefold():
            _step_log(step, "wrong_dialog", actual=title)
            raise InstallerFlowError("active window is not the Wine Mono installer")

        pages = screen.get("ocr", [])
        selected_psm = (screen.get("ocr_selection") or {}).get("psm")
        selected_page = next((page for page in pages if page.get("psm") == selected_psm), None)
        screen_text = str((selected_page or {}).get("text", ""))
        words = [
            word
            for page in pages
            for word in page.get("words", [])
            if isinstance(word, dict)
        ]
        geometry = screen.get("window_geometry") or {}
        normalized_title = title.casefold()
        _step_log(
            step,
            "ocr_scan_completed",
            window_title=title,
            selected_psm=selected_psm,
            language=screen.get("language"),
            page_count=len(pages),
            word_count=len(words),
            window_geometry=geometry,
            screen_text=screen_text[:1200],
        )

        normalize = lambda value: re.sub(r"[^0-9a-z]", "", str(value).casefold())
        accepted = {"install", "installi", "install1"}
        candidates = []
        for word in words:
            label = normalize(word.get("text", ""))
            box = word.get("box") or {}
            try:
                x = int(box["x"]) + int(box["width"]) // 2
                y = int(box["y"]) + int(box["height"]) // 2
                confidence = float(word["confidence"])
                left, top = int(geometry["x"]), int(geometry["y"])
                width, height = int(geometry["width"]), int(geometry["height"])
            except (KeyError, TypeError, ValueError):
                continue
            if (
                label in accepted
                and confidence >= 20
                and x >= left + width * 0.45
                and y >= top + height * 0.58
                and x < left + width
                and y < top + height
            ):
                candidates.append({
                    "text": word.get("text"),
                    "confidence": round(confidence, 1),
                    "x": x,
                    "y": y,
                    "box": box,
                    "psm": next(
                        (page.get("psm") for page in pages if word in page.get("words", [])),
                        None,
                    ),
                })

        _step_log(step, "install_button_candidates", candidates=candidates)
        if not candidates:
            _step_log(step, "click_skipped", reason="OCR did not identify the Install button")
            raise InstallerFlowError("OCR did not identify the Wine Mono Install button; click skipped")

        button = max(candidates, key=lambda item: item["confidence"])
        desktop.click(button["x"], button["y"])
        _step_log(
            step,
            "install_click_dispatched",
            button_name=button["text"],
            confidence=button["confidence"],
            x=button["x"],
            y=button["y"],
            click_source="fresh_window_cropped_ocr",
        )
        return {
            "window_title": title,
            "button_name": str(button["text"]),
            "confidence": button["confidence"],
            "x": button["x"],
            "y": button["y"],
            "ocr_text_found": bool(screen_text),
            "wine_mono_body_found": "wine-mono" in screen_text.casefold() or "wine mono" in screen_text.casefold(),
            "click_dispatched": True,
            "transition_verified": False,
            "ocr_text": screen_text[:1200],
            "ocr_selection": screen.get("ocr_selection"),
        }


def confirm_kakao_setup_warning(
    desktop: DesktopControl | None = None,
    *,
    screen: dict[str, object] | None = None,
) -> dict[str, object]:
    """Click OCR-matched OK only on KakaoTalk's current-user warning dialog."""
    desktop = desktop or DesktopControl()
    step = "kakao_setup_warning"
    with desktop_transaction(timeout=45.0):
        screen = screen or desktop.recognize_screen()
        window = screen.get("active_window", {})
        title = str(window.get("title", ""))
        if "kakaotalk setup" not in title.casefold() and "카카오톡 설치" not in title:
            _step_log(step, "wrong_dialog", actual=title)
            raise InstallerFlowError("active window is not the KakaoTalk setup warning")

        pages = screen.get("ocr", [])
        selected_psm = (screen.get("ocr_selection") or {}).get("psm")
        selected_page = next((page for page in pages if page.get("psm") == selected_psm), None)
        screen_text = str((selected_page or {}).get("text", ""))
        normalized_text = re.sub(r"[^a-z0-9]+", "", screen_text.casefold())
        has_current_user_warning = (
            (
                "currentuseronly" in normalized_text
                and (
                    "clickoktocontinue" in normalized_text
                    or ("continue" in normalized_text and "installation" in normalized_text)
                )
            )
            or (
                "runningtheinstallerasadministrator" in normalized_text
                and "differentuser" in normalized_text
                and "continue" in normalized_text
                and "installation" in normalized_text
            )
        )
        words = [
            word for page in pages for word in page.get("words", [])
            if isinstance(word, dict)
        ]
        geometry = screen.get("window_geometry") or {}
        candidates: list[dict[str, object]] = []
        for word in words:
            label = re.sub(r"[^a-z0-9]+", "", str(word.get("text", "")).casefold())
            if label not in {"ok", "0k"}:
                continue
            box = word.get("box") or {}
            try:
                left, top = int(geometry["x"]), int(geometry["y"])
                width, height = int(geometry["width"]), int(geometry["height"])
                x = int(box["x"]) + int(box["width"]) // 2
                y = int(box["y"]) + int(box["height"]) // 2
                confidence = float(word["confidence"])
            except (KeyError, TypeError, ValueError):
                continue
            if (
                confidence >= 20
                and left + width * 0.25 <= x <= left + width * 0.75
                and top + height * 0.65 <= y <= top + height * 0.98
            ):
                candidates.append({
                    "text": str(word.get("text", "")),
                    "confidence": round(confidence, 1),
                    "x": x,
                    "y": y,
                    "box": box,
                })

        _step_log(
            step,
            "ocr_scan_completed",
            window_title=title,
            selected_psm=selected_psm,
            language=screen.get("language"),
            window_geometry=geometry,
            warning_text_detected=has_current_user_warning,
            screen_text=screen_text[:1400],
            ok_button_candidates=candidates,
        )
        if not has_current_user_warning:
            raise InstallerFlowError("the KakaoTalk current-user warning text was not recognized")
        if not candidates:
            raise InstallerFlowError("OCR did not find the warning dialog's OK button")

        button = max(candidates, key=lambda item: float(item["confidence"]))
        desktop.click(int(button["x"]), int(button["y"]))
        _step_log(
            step,
            "ok_click_dispatched",
            button_name=button["text"],
            confidence=button["confidence"],
            x=button["x"],
            y=button["y"],
            click_source="current_user_warning_cropped_ocr",
        )
        return {
            "action": "button_clicked",
            "step": step,
            "window_title": title,
            "button_name": button["text"],
            "ocr_confidence": button["confidence"],
            "x": button["x"],
            "y": button["y"],
            "ocr_text": screen_text[:1400],
            "ocr_selection": screen.get("ocr_selection"),
            "click_dispatched": True,
        }


def select_kakao_installer_language(
    desktop: DesktopControl | None = None,
    *,
    screen: dict[str, object] | None = None,
    max_down_steps: int = 40,
) -> dict[str, object]:
    """Select Korean in the KakaoTalk language dialog and verify before OK."""
    from io import BytesIO
    from PIL import Image

    desktop = desktop or DesktopControl()
    step = "installer_language"
    if type(max_down_steps) is not int or not 1 <= max_down_steps <= 60:
        raise ValueError("invalid language navigation limit")

    with desktop_transaction(timeout=120.0):
        screen = screen or desktop.recognize_screen()

        def verify_dialog(current: dict[str, object]) -> tuple[str, str]:
            active = current.get("active_window", {})
            title = str(active.get("title", ""))
            if "installer language" not in title.casefold():
                raise InstallerFlowError("active window is not the KakaoTalk installer language dialog")
            pages = current.get("ocr", [])
            selected_psm = (current.get("ocr_selection") or {}).get("psm")
            page = next((item for item in pages if item.get("psm") == selected_psm), None)
            return title, str((page or {}).get("text", ""))

        title, dialog_text = verify_dialog(screen)
        geometry = screen.get("window_geometry") or {}
        try:
            left, top = int(geometry["x"]), int(geometry["y"])
            width, height = int(geometry["width"]), int(geometry["height"])
        except (KeyError, TypeError, ValueError) as exc:
            raise InstallerFlowError("language dialog geometry is unavailable") from exc

        def korean_seen(value: str) -> bool:
            return bool(re.search(r"한국|korean", value, re.IGNORECASE))

        def read_language_region() -> str:
            """OCR the dialog and its expanded combo popup, which can extend outside its window."""
            png = desktop.screenshot_png()
            screen_width, screen_height = desktop.screen_size()
            # Include the complete dialog, the space below it, and a wide
            # horizontal margin: native combo popups may be separate X11
            # windows whose bounds exceed the parent dialog.
            crop_left = max(0, left - 180)
            crop_top = max(0, top - 12)
            crop_right = min(screen_width, left + width + 180)
            crop_bottom = min(screen_height, top + height + 360)
            with Image.open(BytesIO(png)) as image:
                crop = image.crop((crop_left, crop_top, crop_right, crop_bottom)).convert("RGB")
                crop = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS)
                output = BytesIO()
                crop.save(output, format="PNG")
                crop_png = output.getvalue()

            texts: list[str] = []
            for page_mode in ("6", "11"):
                try:
                    result = subprocess.run(
                        ["tesseract", "stdin", "stdout", "-l", "kor+eng", "--psm", page_mode],
                        input=crop_png,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        timeout=12.0,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if result.returncode == 0:
                    value = result.stdout.decode("utf-8", errors="replace").strip()
                    if value:
                        texts.append(value)
            return "\n".join(texts)

        _step_log(
            step,
            "language_dialog_detected",
            window_title=title,
            selected_psm=(screen.get("ocr_selection") or {}).get("psm"),
            language=screen.get("language"),
            window_geometry=geometry,
            screen_text=dialog_text[:1000],
        )

        # Click the dropdown arrow itself. The option popup can extend beyond
        # the dialog's X11 bounds, so OCR the expanded screen region directly.
        dropdown_x = left + int(width * 0.88)
        dropdown_y = top + int(height * 0.50)
        desktop.click(dropdown_x, dropdown_y)
        time.sleep(0.2)
        # Explicitly open native Windows combo boxes when a click only gives
        # them keyboard focus but does not expand the option list.
        desktop.press("alt+Down")
        time.sleep(0.3)
        desktop.press("Home")
        time.sleep(0.2)

        popup_text = read_language_region()
        _step_log(step, "language_candidate_checked", down_steps=0,
                  korean_visible=korean_seen(popup_text), screen_text=popup_text[:700])
        down_steps = 0
        while not korean_seen(popup_text) and down_steps < max_down_steps:
            desktop.press("Down")
            down_steps += 1
            time.sleep(0.25)
            popup_text = read_language_region()
            _step_log(step, "language_candidate_checked", down_steps=down_steps,
                      korean_visible=korean_seen(popup_text), screen_text=popup_text[:700])

        if not korean_seen(popup_text):
            raise InstallerFlowError(
                f"Korean language was not visible in the expanded language list after {down_steps} Down-key steps"
            )

        # OCR shows the popup order as English followed by 한국어. Home
        # selects English; one Down selects the Korean option. Commit with
        # Enter, then use OCR-detected button text for the dialog confirmation.
        selected_from_visible_order = (
            korean_seen(popup_text)
            and popup_text.casefold().find("english") < popup_text.find("한국")
        )
        if not selected_from_visible_order:
            raise InstallerFlowError("Korean option order could not be confirmed from the expanded list")
        desktop.press("Down")
        down_steps += 1
        time.sleep(0.2)
        desktop.press("Return")
        time.sleep(0.3)
        collapsed_text = read_language_region()
        screen = desktop.recognize_screen()
        title, _ = verify_dialog(screen)
        _step_log(step, "language_selection_committed",
                  down_steps=down_steps,
                  korean_selected_by_visible_option_order=True,
                  collapsed_selector_ocr=collapsed_text[:700])

        buttons = []
        for page in screen.get("ocr", []):
            for word in page.get("words", []):
                if not isinstance(word, dict):
                    continue
                label = re.sub(r"[^a-z0-9]", "", str(word.get("text", "")).casefold())
                if label not in {"ok", "0k"}:
                    continue
                box = word.get("box") or {}
                try:
                    x = int(box["x"]) + int(box["width"]) // 2
                    y = int(box["y"]) + int(box["height"]) // 2
                    confidence = float(word["confidence"])
                except (KeyError, TypeError, ValueError):
                    continue
                if confidence >= 20 and left + width * 0.40 <= x < left + width and top + height * 0.62 <= y < top + height:
                    buttons.append({"text": str(word.get("text", "")), "confidence": round(confidence, 1),
                                    "x": x, "y": y, "box": box, "psm": page.get("psm")})

        _step_log(step, "ok_button_candidates", candidates=buttons)
        if not buttons:
            raise InstallerFlowError("Korean is selected, but OCR did not find the language dialog OK button")

        button = max(buttons, key=lambda item: float(item["confidence"]))
        desktop.click(int(button["x"]), int(button["y"]))
        _step_log(step, "language_ok_click_dispatched", selected_language="Korean",
                  down_steps=down_steps, button_name=button["text"],
                  confidence=button["confidence"], x=button["x"], y=button["y"],
                  click_source="expanded_dropdown_ocr_and_collapsed_language_confirmation")
        return {
            "action": "language_selected",
            "window_title": title,
            "selected_language": "Korean",
            "down_steps": down_steps,
            "button_name": button["text"],
            "ocr_confidence": button["confidence"],
            "x": button["x"],
            "y": button["y"],
            "ocr_text": collapsed_text[:1000],
            "ocr_selection": screen.get("ocr_selection"),
            "click_dispatched": True,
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
        screen_fingerprint = _page_fingerprint(screen_text)
        _step_log("kakao_installer", "dialog_detected", window_title=title,
                  screen_fingerprint=screen_fingerprint, screen_text=screen_text[:1600])
        normalized_screen = screen_text.casefold()
        compact_screen = re.sub(r"[^0-9a-z가-힣]", "", normalized_screen)
        consent_screen = (
            "사용권" in screen_text
            or "사용자 계약" in screen_text
            or "license agreement" in normalized_screen
            or "terms of use" in normalized_screen
        )
        if consent_screen:
            if "동의함" not in screen_text:
                geometry = desktop.window_geometry(int(window["id"]))
                # Focus the license text and move to its end so the consent
                # control is enabled and visible before attempting OCR again.
                desktop.click(
                    geometry["x"] + geometry["width"] // 2,
                    geometry["y"] + int(geometry["height"] * 0.62),
                )
                desktop.press("End")
                for page_down in range(12):
                    screen_text = _screen_text(desktop)
                    _step_log(
                        "license_consent",
                        "scrolled_to_find_consent_button",
                        page_down=page_down,
                        consent_button_visible="동의함" in screen_text,
                        screen_text=screen_text[:1000],
                    )
                    if "동의함" in screen_text:
                        break
                    desktop.press("Page_Down")
                    time.sleep(0.15)
                if "동의함" not in screen_text:
                    _step_log("license_consent", "button_not_recognized_after_scroll", window_title=title)
                    raise InstallerFlowError("license consent button was not recognized after scrolling")
            result = click_and_confirm(
                desktop,
                window_title=title,
                button_names=("동의함",),
                step="license_consent",
                fallback_position=(0.74, 0.92),
                fallback_button_name="동의함 (약관 화면 하단 버튼)",
                button_min_y_ratio=0.84,
            )
            return {
                "action": "button_clicked",
                "step": "license_consent",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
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
            }

        finish_screen = setup_window and any(
            marker in compact_screen
            for marker in (
                "카카오톡설치완료",
                "설치가완료되었습니다",
                "installationcomplete",
                "installationhasbeencompleted",
            )
        )
        if finish_screen:
            result = click_and_confirm(
                desktop,
                window_title=title,
                button_names=("마침", "Finish"),
                step="kakao_installer_finish",
                transition_timeout=30.0,
                fallback_position=(0.74, 0.92),
                fallback_button_name="마침 (완료 화면 하단 버튼)",
                button_min_y_ratio=0.84,
                keyboard_fallback_if_click_fails=True,
            )
            return {
                "action": "installer_finished",
                "step": "kakao_installer_finish",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
            }

        welcome_screen = setup_window and (
            "카카오톡설치를시작합니다" in compact_screen
            or "계속하시려면다음버튼을눌러주세요" in compact_screen
            or "pressnexttocontinue" in compact_screen
        )
        if welcome_screen:
            result = click_and_confirm(
                desktop,
                window_title=title,
                button_names=("다음 >", "다음", "Next"),
                step="kakao_installer_welcome",
                transition_timeout=30.0,
                fallback_position=(0.74, 0.92),
                fallback_button_name="다음 (시작 화면 하단 버튼)",
                button_min_y_ratio=0.84,
            )
            return {
                "action": "button_clicked",
                "step": "kakao_installer_welcome",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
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
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "selected_language": "한국어",
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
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
                    button_min_y_ratio=0.82,
                )
            except DesktopError:
                continue
            return {
                "action": "button_clicked",
                "window_title": result["window_title"],
                "button_name": result["button_name"],
                "ocr_confidence": result["confidence"],
                "next_window_title": result["next_window_title"],
                "next_screen_changed": result["next_screen_changed"],
            }

        raise InstallerFlowError("no supported installer button was found")
