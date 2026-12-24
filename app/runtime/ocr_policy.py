"""UIA-only execution boundary; legacy OCR remains for isolated offline tests."""
from contextlib import contextmanager
from contextvars import ContextVar
import os

_automated = ContextVar("kakao_uia_only", default=False)


class OcrDisabled(RuntimeError):
    code = "uia_only_ocr_disabled"

    def __init__(self):
        super().__init__(self.code)


@contextmanager
def automated_uia_only():
    """Propagate through async tasks and asyncio.to_thread; enter at raw threads."""
    token = _automated.set(True)
    try:
        yield
    finally:
        _automated.reset(token)


def ocr_disabled():
    return _automated.get() or os.environ.get("KAKAO_CONTAINER_MANAGED") == "1"


def require_legacy_ocr():
    if ocr_disabled():
        raise OcrDisabled()
