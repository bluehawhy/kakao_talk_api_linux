"""Installer diagnostics. Log only fixed categories and numeric/boolean metrics."""

from app.runtime.operation_log import _write, correlation


def installer_log(step: str, event: str, **metrics: str | int | float | bool | None) -> None:
    # Callers must classify window titles and OCR data before logging them.
    # Never pass raw titles, OCR text/coordinates, paths, or exception messages.
    _write("KAKAO_INSTALLER_UI", {"step": step, "event": event, **metrics, **correlation()})
