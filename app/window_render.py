"""Observe only the visual structure of one already verified foreground window."""
from io import BytesIO

from PIL import Image

from app.desktop_control import DesktopError
from app.internal_room_target import RoomTargetError
from app.named_chat import NamedChatError


def chat_surface_edge(image):
    """Locate the standard history/composer boundary without reading any text."""
    w,h=image.size
    if w<260 or h<360:
        return None
    columns=(w//5,w*2//5,w*3//5,w*4//5)
    pixels=image.load()
    def composer(x,y):
        pixel=pixels[x,y]
        return min(pixel)>=232 and max(pixel)-min(pixel)<=22
    def history(x,y):
        r,g,b=pixels[x,y]
        # Standard Kakao history is a wide muted-blue panel, not the white
        # startup surface, system frame, dark backdrop, or animated Wallet.
        return 130<=r<=225 and r+7<=g<=240 and g+5<=b<=255
    for y in range(int(h*.72),h-33):
        if (all(composer(x,y+d) for x in columns for d in (3,12,24,32)) and
                all(sum(history(x,y-d) for x in columns)>=3 for d in (3,8,15))):
            return y
    return None


def chat_surface_visible(image):
    """The normal empty conversation still has a visible history/composer edge."""
    return chat_surface_edge(image) is not None


def room_render_evidence(hybrid,focus,authorize):
    """Bind fresh pixels to the exact room before accepting visible chrome."""
    try:
        hybrid._guard_room(focus,authorize)
        png,bounds,context=hybrid.desktop.capture_foreground_png(expected_window_id=focus.window)
        xid,_,x,y,w,h=context
        hybrid._guard_room(focus,authorize)
        if xid!=focus.window or bounds!=(x,y,x+w,y+h):
            return "window_unverified"
        with Image.open(BytesIO(png)) as source:
            if not (0<=x<x+w<=source.width and 0<=y<y+h<=source.height):
                return "window_unverified"
            image=source.crop(bounds).convert("RGB")
        return "rendered" if chat_surface_visible(image) else "content_unverified"
    except (DesktopError,RoomTargetError,NamedChatError,OSError,ValueError,TypeError):
        return "window_unverified"
