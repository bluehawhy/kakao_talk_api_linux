"""Installer diagnostics. Log only fixed categories and numeric/boolean metrics."""

import json


def installer_log(step: str, event: str, **metrics: str | int | float | bool | None) -> None:
    # Callers must classify window titles and OCR data before logging them.
    # Never pass raw titles, OCR text/coordinates, paths, or exception messages.
    print("KAKAO_INSTALLER_UI " + json.dumps({"step": step, "event": event, **metrics}), flush=True)
