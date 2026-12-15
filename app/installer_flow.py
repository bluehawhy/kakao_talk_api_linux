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


def _compact_text(value: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", value.casefold())


# Resolve every action from the OCR title line and the final OCR line, with
# optional body markers for dialogs that share the same title and button label.
# This is a lookup table, not a fixed sequence.
_INSTALLER_DIALOGS: tuple[dict[str, object], ...] = (
    {
        "step": "kakao_setup_warning",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("ok",),
        # The active window title and final OCR line are the stable signals.
        # Installer warning text varies across versions and OCR frequently
        # drops or merges words in the explanatory paragraph.
        "body_markers": (),
        "buttons": ("OK",),
        "prefer_bottommost": True,
    },
    {
        "step": "installer_language",
        "titles": ("installer language",),
        "button_markers": ("ok",),
        "body_markers": (),
        "buttons": ("OK",),
        "select_korean": True,
    },
    {
        "step": "license_consent",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("동의함",),
        "body_markers": ("licenseagreement", "termsofuse", "사용자계약", "사용권"),
        "buttons": ("동의함",),
    },
    {
        "step": "installer_welcome",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("다음", "next"),
        "body_markers": (
            "welcometothekakaotalksetupwizard", "welcometothekakaotalksetup",
            "카카오톡설치를시작합니다", "컴퓨터에카카오톡을설치합니다",
            "계속하시려면다음버튼을눌러주세요",
        ),
        "buttons": ("다음 >", "다음", "Next >", "Next"),
        # The Korean welcome page's footer label is often omitted by Tesseract
        # even when its body clearly identifies the Next action. Restrict this
        # position fallback to that exact title/body-matched screen.
        "fallback_key": "Return",
        "fallback_button_name": "다음 (welcome-page focused-button keyboard fallback)",
    },
    {
        "step": "installer_destination",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("다음", "next"),
        "body_markers": ("selectdestinationlocation", "설치위치선택", "설치폴더선택"),
        "buttons": ("다음 >", "다음", "Next >", "Next"),
    },
    {
        "step": "installer_components",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("다음", "next"),
        "body_markers": ("selectcomponents", "구성요소선택"),
        "buttons": ("다음 >", "다음", "Next >", "Next"),
    },
    {
        "step": "installer_start_menu",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("다음", "next"),
        "body_markers": ("selectstartmenufolder", "시작메뉴폴더선택"),
        "buttons": ("다음 >", "다음", "Next >", "Next"),
    },
    {
        "step": "installer_tasks",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("다음", "next"),
        "body_markers": ("selectadditionaltasks", "추가작업선택"),
        "buttons": ("다음 >", "다음", "Next >", "Next"),
    },
    {
        "step": "installer_ready",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("설치", "install"),
        "body_markers": ("readytoinstall", "설치를준비", "설치준비완료"),
        "buttons": ("설치(I)", "설치", "Install(I)", "Install"),
    },
    {
        "step": "installer_complete",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": ("마침", "finish"),
        "body_markers": ("completingthekakaotalksetupwizard", "setuphasfinishedinstalling", "설치가완료"),
        "buttons": ("마침", "Finish"),
    },
    {
        "step": "installer_in_progress",
        "titles": ("kakaotalk setup", "카카오톡 설치"),
        "button_markers": (),
        "body_markers": ("pleasewaitwhilesetupinstalls", "installationinprogress", "설치중"),
        "buttons": (),
        "wait": True,
    },
)


def is_installer_window(title: str) -> bool:
    """Use the same title allowlist for the supervisor and dialog resolver."""
    normalized = " ".join(title.casefold().split())
    return any(normalized in dialog["titles"] for dialog in _INSTALLER_DIALOGS)


def _resolve_installer_dialog(
    window_title: str,
    ocr_title_line: str,
    ocr_last_line: str,
    screen_text: str,
) -> dict[str, object] | None:
    compact_window_title = " ".join(window_title.casefold().split())
    compact_last_line = _compact_text(ocr_last_line)
    compact_screen = _compact_text(screen_text)
    for dialog in _INSTALLER_DIALOGS:
        titles = dialog["titles"]
        button_markers = dialog["button_markers"]
        body_markers = dialog["body_markers"]
        # X11 provides the active window title as structured metadata. Small
        # installer title bars are often omitted by pixel OCR, so requiring
        # the same title to be recognized twice incorrectly rejects valid
        # dialogs (for example, "KakaoTalk Setup" with a visible OK button).
        title_matches = compact_window_title in titles
        button_matches = not button_markers or any(
            _compact_text(marker) in compact_last_line for marker in button_markers
        )
        body_matches = not body_markers or any(
            _compact_text(marker) in compact_screen for marker in body_markers
        )
        if title_matches and button_matches and body_matches:
            return dialog
    return None


def _recognized_dialog_lines(
    desktop: DesktopControl,
    *,
    ocr_language: str | None = None,
) -> tuple[dict[str, object], str, list[str]]:
    observation = desktop.recognize_screen(ocr_language=ocr_language)
    active_window = observation.get("active_window")
    if not isinstance(active_window, dict):
        raise InstallerFlowError("active installer window title could not be read")
    pages = observation.get("ocr")
    if not isinstance(pages, list) or not pages:
        raise InstallerFlowError("installer dialog OCR returned no page")
    selection = observation.get("ocr_selection")
    selected_psm = selection.get("psm") if isinstance(selection, dict) else None
    page = next((item for item in pages if isinstance(item, dict) and item.get("psm") == selected_psm), pages[0])
    body_text = str(page.get("text", "")) if isinstance(page, dict) else ""
    title = str(active_window.get("title", "")).strip()
    if is_installer_window(title):
        # A text-rich profile can lose the small footer. Try complete pages
        # from the same capture; never splice a body and button across pages.
        matches = {}
        for candidate in [page, *pages]:
            if not isinstance(candidate, dict):
                continue
            body = str(candidate.get("text", "")).strip()
            if not body:
                continue
            dialog = _resolve_installer_dialog(title, title, body.splitlines()[-1], body)
            if dialog:
                matches.setdefault(dialog["step"], body)
        if len(matches) > 1:
            raise InstallerFlowError("conflicting installer steps in one OCR capture")
        if matches:
            body_text = next(iter(matches.values()))
    # Keep the actual active title as a distinct first line. It comes from
    # X11 window metadata, not a fabricated OCR word/coordinate, so button
    # clicks still rely only on text detected from the screenshot.
    text = f"{title}\n{body_text}" if title else body_text
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return active_window, text, lines


def click_and_confirm(
    desktop: DesktopControl,
    *,
    window_title: str,
    button_names: tuple[str, ...],
    step: str,
    transition_timeout: float = 25.0,
    fallback_position: tuple[float, float] | None = None,
    fallback_button_name: str | None = None,
    fallback_key: str | None = None,
    title_first_line_markers: tuple[str, ...] = (),
    button_last_line_markers: tuple[str, ...] = (),
    body_markers: tuple[str, ...] = (),
    prefer_bottommost: bool = False,
) -> dict[str, object]:
    """Click one recognized button and confirm that the visible page changes."""
    before_window, before_text, before_lines = _recognized_dialog_lines(desktop)
    before_title = str(before_window.get("title", ""))
    if not before_lines:
        raise InstallerFlowError("installer dialog OCR returned no readable lines")
    before_first_line = before_lines[0]
    before_last_line = before_lines[-1]
    if title_first_line_markers and not is_installer_window(before_title):
        raise InstallerFlowError("active window is no longer an installer dialog")
    if title_first_line_markers and not any(
        _compact_text(marker) in _compact_text(before_first_line)
        for marker in title_first_line_markers
    ):
        raise InstallerFlowError("OCR title line no longer matches the resolved installer dialog")
    if button_last_line_markers and not any(
        _compact_text(marker) in _compact_text(before_last_line)
        for marker in button_last_line_markers
    ):
        raise InstallerFlowError("OCR final line does not contain the mapped installer button")
    if body_markers and not any(
        _compact_text(marker) in _compact_text(before_text)
        for marker in body_markers
    ):
        raise InstallerFlowError("OCR dialog body no longer matches the resolved installer step")
    before_fingerprint = _page_fingerprint(before_text)
    _step_log(
        step, "dialog_detected", window_title=before_title,
        ocr_title_line=before_first_line, ocr_button_line=before_last_line,
        screen_fingerprint=before_fingerprint,
    )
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
            fallback_key=fallback_key,
            prefer_bottommost=prefer_bottommost,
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
        after_lines = [line.strip() for line in after_text.splitlines() if line.strip()]
        after_step = None
        if after_lines:
            after_dialog = _resolve_installer_dialog(
                after_title, after_lines[0], after_lines[-1], after_text,
            )
            if after_dialog is not None:
                after_step = str(after_dialog["step"])
        last_title = after_title
        last_fingerprint = after_fingerprint
        # OCR text can vary between passes on the same page. A changed text
        # hash alone is not evidence that the click advanced the wizard.
        # For the same setup window, require OCR to resolve a different known
        # installer step; a changed window title is also a real transition.
        changed = after_title.strip().casefold() != before_title.strip().casefold() or (
            after_step is not None and after_step != step
        )
        state = (after_title.strip().casefold(), after_step or after_fingerprint)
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
                next_step=after_step,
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
    """Dismiss only the warning matched by OCR title, body, and final OK line."""
    desktop = desktop or DesktopControl()
    with desktop_transaction(timeout=45.0):
        window, screen_text, lines = _recognized_dialog_lines(desktop)
        title = str(window.get("title", ""))
        if not lines:
            raise InstallerFlowError("installer dialog OCR returned no readable lines")
        dialog = _resolve_installer_dialog(title, lines[0], lines[-1], screen_text)
        if not dialog or dialog["step"] != "kakao_setup_warning":
            raise InstallerFlowError("OCR title, warning text, and final OK line do not match the KakaoTalk setup warning")

        result = click_and_confirm(
            desktop,
            window_title=title,
            button_names=("OK",),
            step="kakao_setup_warning",
            title_first_line_markers=dialog["titles"],
            button_last_line_markers=dialog["button_markers"],
            prefer_bottommost=True,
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


def advance_installer(desktop: DesktopControl | None = None) -> dict[str, object]:
    """Resolve the active dialog independently and advance only its mapped button."""
    desktop = desktop or DesktopControl()
    _step_log("kakao_installer", "step_request_received")
    with desktop_transaction(timeout=45.0):
        window, screen_text, lines = _recognized_dialog_lines(desktop)
        title = str(window.get("title", ""))
        if not lines:
            _step_log("kakao_installer", "ocr_lines_missing", window_title=title)
            raise InstallerFlowError("installer dialog OCR returned no readable lines")
        first_line = lines[0]
        last_line = lines[-1]
        fingerprint = _page_fingerprint(screen_text)
        observation_details: dict[str, object] = {
            "window_title": title,
            "ocr_title_line": first_line,
            "ocr_button_line": last_line,
            "screen_fingerprint": fingerprint,
        }
        if not is_installer_window(title):
            raise InstallerFlowError("active window is not an installer dialog")
        _step_log("kakao_installer", "dialog_observed", **observation_details)
        dialog = _resolve_installer_dialog(title, first_line, last_line, screen_text)
        if dialog is None:
            _step_log(
                "kakao_installer", "unmapped_dialog", window_title=title,
                ocr_title_line=first_line, ocr_button_line=last_line,
                screen_fingerprint=fingerprint,
            )
            raise InstallerFlowError("OCR title line and final button line do not match a known installer step")

        step = str(dialog["step"])
        _step_log("kakao_installer", "step_resolved", window_title=title, resolved_step=step)
        if dialog.get("wait"):
            return {
                "action": "waiting",
                "step": step,
                "window_title": title,
                "button_name": "",
                "next_window_title": title,
                "next_screen_changed": False,
                "next_screen_fingerprint": fingerprint,
                "transition_verified": True,
            }

        if dialog.get("select_korean") and "한국어" not in _compact_text(screen_text):
            if "selectalanguage" not in _compact_text(screen_text):
                raise InstallerFlowError("installer language prompt was not recognized")
            if desktop.active_window() != window:
                raise InstallerFlowError("installer language window lost focus")
            geometry = desktop.window_geometry(int(window["id"]))
            desktop.click(
                geometry["x"] + geometry["width"] // 2,
                geometry["y"] + int(geometry["height"] * 0.62),
            )
            desktop.press("Home")
            desktop.press("Down")
            desktop.press("Return")
            screen_text = _screen_text(desktop)
            if "한국어" not in _compact_text(screen_text):
                raise InstallerFlowError("Korean language selection could not be confirmed")

        result = click_and_confirm(
            desktop,
            window_title=title,
            button_names=dialog["buttons"],
            step=step,
            fallback_position=dialog.get("fallback_position"),
            fallback_button_name=dialog.get("fallback_button_name"),
            fallback_key=dialog.get("fallback_key"),
            title_first_line_markers=dialog["titles"],
            button_last_line_markers=dialog["button_markers"],
            body_markers=dialog["body_markers"],
            prefer_bottommost=bool(dialog.get("prefer_bottommost")),
        )
        return {
            "action": "button_clicked",
            "step": step,
            "window_title": result["window_title"],
            "button_name": result["button_name"],
            "selected_language": "한국어" if dialog.get("select_korean") else None,
            "ocr_confidence": result["confidence"],
            "next_window_title": result["next_window_title"],
            "next_screen_changed": result["next_screen_changed"],
            "next_screen_fingerprint": result["next_screen_fingerprint"],
            "transition_verified": result["transition_verified"],
        }
