"""A transient image of only the visible conversation area in the foreground."""
from io import BytesIO

from app.handler.closed_room_target import Shell
from app.handler.auto_self_room import _geometry
from app.desktop.desktop_control import DesktopError, desktop_transaction
from app.handler.internal_draft import current_focus
from app.history.message_history import history_region


def capture(hybrid, authorize):
    # The caller supplies no window ID or coordinates. Neither focus, scroll,
    # clipboard, OCR, nor history storage is involved in the preview.
    with desktop_transaction(timeout=5):
        authorize()
        focus=current_focus()
        data, composer, _ = hybrid._snapshot_room(focus,authorize,allow_equivalent=True)
        rect=history_region(data,composer)
        geometry=data["native_geometry"]
        x,y,w,h=geometry
        window=Shell(focus.window,focus.pid,focus.process_start,focus.title,w,h)
        if (rect[2]-rect[0])*(rect[3]-rect[1])>4096*2160:
            raise DesktopError("bubble_preview_too_large")
        hybrid._guard_room(focus,authorize)
        if _geometry(window)!=geometry:
            raise DesktopError("bubble_preview_window_changed")
        crop,_=hybrid.desktop.capture_foreground_region(rect,expected_window_id=focus.window)
        hybrid._guard_room(focus,authorize)
        if _geometry(window)!=geometry:
            raise DesktopError("bubble_preview_window_changed")
        if crop.size!=(rect[2]-rect[0],rect[3]-rect[1]):
            raise DesktopError("bubble_preview_window_changed")
        result=BytesIO()
        crop.save(result,format="PNG")
        authorize()
        return result.getvalue()
