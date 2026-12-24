"""Observe only the visual structure of one already verified foreground window."""
from io import BytesIO
import time

from PIL import Image

from app.desktop import window_maximize
from app.desktop.desktop_control import DesktopError
from app.handler.internal_room_target import RoomTargetError
from app.handler.named_chat import NamedChatError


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


def room_surface_state(image):
    if chat_surface_visible(image):
        return "rendered"
    w,h=image.size
    if w>=260 and h>=360:
        # Mixed/unknown themes are not positive evidence of the white failure.
        sample=image.crop((w//12,h//7,w-w//12,int(h*.70))).resize((40,40)).convert("RGB")
        white=sum(min(p)>=235 and max(p)-min(p)<=17 for p in sample.getdata())
        if white>=sample.width*sample.height*.98:
            return "white_blank"
    return "content_unverified"


def recover_room(hybrid,focus,authorize,*,evidence=None,inspect=None):
    """Only observed white pixels authorize a single bounded shortcut cycle."""
    observe=inspect or room_render_evidence
    evidence=observe(hybrid,focus,authorize) if evidence is None else evidence
    if evidence!="white_blank":
        return evidence,False
    expected=window_maximize.Window(focus.window,focus.pid,focus.process_start,focus.title)
    window_maximize.repaint_shortcut(authorize,expected)
    time.sleep(.30)
    evidence=observe(hybrid,focus,authorize)
    print("KAKAO_RENDER room_rechecked shortcut",evidence,flush=True)
    return (evidence,True) if evidence=="rendered" else ("white_blank",False)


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
        return room_surface_state(image)
    except (DesktopError,RoomTargetError,NamedChatError,OSError,ValueError,TypeError):
        return "window_unverified"


def retry_white_login_form(desktop,window,authorize):
    """Allow a fresh read of the failed login form, never repeat an input."""
    xid=window.get("id")
    if type(xid) is not int or window.get("title") not in {"카카오톡","KakaoTalk"}:
        return False
    try:
        expected=window_maximize.foreground_kakao()
        if expected.xid!=xid or expected.title!=window["title"]:
            return False
        payload,bounds,context=desktop.capture_foreground_png(expected_window_id=xid)
        if context[0]!=xid or window_maximize.foreground_kakao()!=expected:
            return False
        with Image.open(BytesIO(payload)) as source:
            image=source.crop(bounds).convert("RGB")
        # Login can be mostly white; require an essentially empty whole body,
        # not merely a white rectangle near the account/password controls.
        w,h=image.size
        if w<260 or h<360:
            return False
        core=image.crop((w//10,h//7,w-w//10,int(h*.9))).resize((60,60))
        if any(min(p)<238 or max(p)-min(p)>12 for p in core.getdata()):
            return False
        window_maximize.repaint_shortcut(authorize,expected)
        time.sleep(.30)
        return desktop.active_window()==window and window_maximize.foreground_kakao()==expected
    except (DesktopError,NamedChatError,TypeError,ValueError,OSError):
        return False
