"""Read-only, viewer-authenticated UIA geometry compared to a stable X11 frame.

No user text or native handles are returned. The numbered rows are diagnostic
and must never become click targets. Existing send ownership guards are unchanged.
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import os
import re

from PIL import Image, ImageChops

from app.auto_self_room import _geometry
from app.closed_room_target import NativeSearch, shell_identity
from app.desktop_control import DesktopError, DesktopControl, _run, desktop_transaction


TITLE_SCOPE_REASONS=frozenset({
    "verified","focus_unverified","caret_unverified","native_chat_view_unverified",
    "search_edit_ambiguous","search_edit_missing","search_edit_owner_or_safety_unverified",
    "search_edit_enabled_unverified","search_edit_nonpassword_unverified","search_edit_win32_hit_unverified",
})
TITLE_CHAT_PROVEN=frozenset({"uia_header","msaa_header","msaa_selected_tab"})
TITLE_CHAT_UNPROVEN=frozenset({"msaa_ambiguous","msaa_tab_not_selected","no_native_chats_proof","msaa_unavailable",
                              "uia_visibility_unavailable","uia_visibility_and_msaa_unavailable"})


def parse(raw, *, room=False, result_titles=False):
    if len(raw) > 65536:
        raise ValueError("oversized")
    data = json.loads(raw)
    optional={"name_evidence","client_bounds","search_caret"}
    if result_titles and not room:
        optional.update(("result_title_evidence","result_title_scope",
                         "result_title_scope_reason","result_title_chat_view_proof"))
    if (not isinstance(data,dict) or not {"bounds","total","rows"}<=data.keys()<=
            {"bounds","total","rows"}|optional or
            result_titles!=("result_title_evidence" in data)):
        raise ValueError("invalid schema")
    bounds, total, rows = data["bounds"], data["total"], data["rows"]
    if (not isinstance(bounds, list) or len(bounds) != 4 or
            not all(type(x) is int for x in bounds) or
            not (-64 <= bounds[0] <= 10000 and -64 <= bounds[1] <= 10000 and
                 1 <= bounds[2] <= 4096 and 1 <= bounds[3] <= 4096) or
            type(total) is not int or not 0 <= total <= 256 or
            not isinstance(rows, list) or len(rows) > total):
        raise ValueError("invalid bounds")
    if "client_bounds" in data:
        client = data["client_bounds"]
        if (not isinstance(client,list) or len(client)!=4 or
                any(type(v) is not int for v in client) or
                not (-64<=client[0]<=10000 and -64<=client[1]<=10000 and
                     1<=client[2]<=4096 and 1<=client[3]<=4096)):
            raise ValueError("invalid client bounds")
    ids = set()
    for row in rows:
        if (not isinstance(row, list) or len(row) != 11 or
                not all(type(x) is int and x >= 0 for x in row)):
            raise ValueError("invalid row")
        idx,x,y,w,h,role,visible,nav,label,actions,flags = row
        if (idx in ids or not 1 <= idx <= total or w < 1 or h < 1 or
                x+w > bounds[2] or y+h > bounds[3] or role > 100000 or
                visible > 1 or nav > 1 or label > 5 or actions > 7 or flags > 1048575 or
                (flags & 524288 and (room or not nav or label not in {4,5} or role not in {50007,50029})) or
                (flags & 262144 and (not room or visible != 1 or not nav or role != 50004 or
                                     (flags & 55) != 55 or not flags & 1536)) or
                (flags & 131072 and (not room or not nav or role != 50004 or not flags & 1024)) or
                (not nav and (label or actions or flags & 130800)) or
                (label==4)!=(bool(flags&2048)) or (label==5)!=(bool(flags&8192)) or
                (flags&8192 and role not in {50007,50029}) or
                (flags&6144 and (role not in {50007,50029} or label!=4)) or
                (flags&65536 and (not flags&2048 or role not in {50007,50029} or label!=4)) or
                (flags & 1536 and (role != 50004 or flags & 1536 == 1536))):
            raise ValueError("invalid row values")
        ids.add(idx)
    if "search_caret" in data:
        caret=data["search_caret"]
        if room or not isinstance(caret,list) or len(caret)!=5 or any(type(v) is not int for v in caret):
            raise ValueError("invalid search caret")
        row_id,x,y,w,h=caret
        candidates=[r for r in rows if r[0]==row_id and r[5]==50004 and r[7]
                    and (not r[10]&1 or (r[10]&6)==6)
                    and r[1]<=x<x+w<=r[1]+r[3] and r[2]<=y<y+h<=r[2]+r[4]]
        if not (1<=w<=3 and 6<=h<=32 and len(candidates)==1):
            raise ValueError("invalid search caret")
    evidence=data.get("name_evidence",[])
    candidates={r[0] for r in rows if r[10]&2048 and r[10]&48==48}
    seen=set()
    if not isinstance(evidence,list) or len(evidence)>len(candidates):
        raise ValueError("invalid name evidence")
    for ev in evidence:
        if (not isinstance(ev,list) or len(ev)!=7 or not all(type(v) is int for v in ev)):
            raise ValueError("invalid name evidence")
        idx,direct,msaa,children,title,badge,legacy_badge=ev
        if (idx not in candidates or idx in seen or not 0<=direct<=12 or not 0<=msaa<=12 or
                not -1<=children<=256 or any(v not in (0,1) for v in (title,badge,legacy_badge))):
            raise ValueError("invalid name evidence")
        seen.add(idx)
    if result_titles:
        titles=data["result_title_evidence"]
        scope=data.get("result_title_scope")
        if type(scope) is not bool or not scope and titles:
            raise ValueError("invalid result title scope")
        reason_present="result_title_scope_reason" in data
        view_present="result_title_chat_view_proof" in data
        if reason_present!=view_present:
            raise ValueError("incomplete result title scope diagnostic")
        if reason_present:
            reason=data["result_title_scope_reason"]
            view=data["result_title_chat_view_proof"]
            if type(reason) is not str or reason not in TITLE_SCOPE_REASONS or (reason=="verified")!=scope:
                raise ValueError("invalid result title scope diagnostic")
            allowed_view=({"not_sampled"} if reason in {"focus_unverified","caret_unverified"}
                          else TITLE_CHAT_UNPROVEN if reason=="native_chat_view_unverified"
                          else TITLE_CHAT_PROVEN)
            if type(view) is not str or view not in allowed_view:
                raise ValueError("invalid result title scope chat proof")
        eligible={r[0]:r for r in rows if r[5] in {50007,50029} and r[7] and r[8] in {4,5}
                  and r[10]&524288 and (not r[10]&1 or r[10]&6==6)}
        if not isinstance(titles,list) or len(titles)>min(len(eligible),12):
            raise ValueError("invalid result title metadata")
        seen=set()
        for row in titles:
            if (not isinstance(row,list) or len(row)!=9 or any(type(v) is not int for v in row[:7])
                    or not isinstance(row[7],list) or len(row[7])!=4 or
                    any(type(v) is not int for v in row[7]) or not isinstance(row[8],str)):
                raise ValueError("invalid result title row")
            idx,*states,source,exact,rect,digest=row
            if (idx not in eligible or idx in seen or any(not 0<=v<=5 for v in states)
                    or not -1<=source<=4 or exact not in (0,1)):
                raise ValueError("invalid result title provenance")
            x,y,w,h=rect
            _,rx,ry,rw,rh,*_=eligible[idx]
            if source>0:
                if (states[source-1]!=4 or not re.fullmatch("[0-9a-f]{64}",digest) or
                        not (rx<=x<x+w<=rx+rw and ry<=y<y+h<=ry+rh*58/100 and 6<=h<=32)):
                    raise ValueError("invalid exact result title evidence")
            elif exact or digest or any(rect):
                raise ValueError("unproven result title receipt")
            seen.add(idx)
    return data


def align_snapshot(data, geometry):
    """Intersect agreeing Win32/X11 rectangles without rescaling UIA points."""
    x,y,w,h=data["bounds"]
    gx,gy,gw,gh=geometry
    bounds=(x,y,x+w,y+h)
    native=(gx,gy,gx+gw,gy+gh)
    delta=max(abs(a-b) for a,b in zip(bounds,native))
    client=data.get("client_bounds")
    client_agrees=(client is not None and
                   all(abs(a-b)<=16 for a,b in zip(client,geometry)))
    if delta>48 and not (client_agrees and delta<=96):
        print("KAKAO_UIA bounds_mismatch",tuple(data["bounds"]),tuple(geometry),
              tuple(client) if client else None,flush=True)
        raise DesktopError("accessibility_geometry_mismatch")
    left,top=max(0,x,gx),max(0,y,gy)
    right,bottom=min(x+w,gx+gw),min(y+h,gy+gh)
    if left>=right or top>=bottom:
        raise DesktopError("accessibility_geometry_mismatch")
    result={k:v for k,v in data.items() if k!="client_bounds"}
    result["bounds"]=[left,top,right-left,bottom-top]
    rows=[]
    for row in data["rows"]:
        ax,ay=x+row[1],y+row[2]
        if ax>=left and ay>=top and ax+row[3]<=right and ay+row[4]<=bottom:
            rows.append([row[0],ax-left,ay-top,*row[3:]])
    result["rows"]=rows
    caret=result.pop("search_caret",None)
    if caret is not None and any(r[0]==caret[0] for r in rows):
        ax,ay=x+caret[1],y+caret[2]
        if ax>=left and ay>=top and ax+caret[3]<=right and ay+caret[4]<=bottom:
            result["search_caret"]=[caret[0],ax-left,ay-top,*caret[3:]]
    retained={row[0] for row in rows}
    if "name_evidence" in result:
        result["name_evidence"]=[ev for ev in result["name_evidence"] if ev[0] in retained]
    if "result_title_evidence" in result:
        title_rows=[]
        for ev in result["result_title_evidence"]:
            if ev[0] not in retained:
                continue
            ax,ay,w1,h1=ev[7]
            title_rows.append([*ev[:7],[x+ax-left,y+ay-top,w1,h1] if ev[5]>0 else ev[7],ev[8]])
        result["result_title_evidence"]=title_rows
    return result


def _crop(png, rect):
    x,y,w,h = rect
    with Image.open(BytesIO(png)) as image:
        if not (0 <= x < x+w <= image.width and 0 <= y < y+h <= image.height):
            raise ValueError("out of screen")
        return image.crop((x,y,x+w,y+h)).convert("RGB")


def same_frame(first, second, data):
    """Allow only a cursor-sized change within a verified top Edit rectangle.

    Never ignore a general layout change, unread count, list row, or dialog.
    A blinking caret can otherwise prevent every search-field observation.
    """
    if first.size!=second.size:
        return False
    delta=ImageChops.difference(first,second).getbbox()
    if delta is None:
        return True
    left,top,right,bottom=delta
    if right-left>3 or bottom-top>32 or bottom-top<6:
        return False
    search_top=max(108,min(156,data["bounds"][3]*.18))
    edits=[r for r in data["rows"] if r[5]==50004 and r[7]
           and (r[10]&48)==48 and (not r[10]&1 or (r[10]&6)==6) and 25<=r[2]<=search_top
           and r[1]<=left<right<=r[1]+r[3] and r[2]<=top<bottom<=r[2]+r[4]]
    if len(edits)==1:
        return True
    caret=data.get("_native_search_caret",data.get("search_caret"))
    if len(edits)>1 or caret is None:
        return False
    row_id,cx,cy,cw,ch=caret
    # The GUI-thread caret must match the observed ink difference, not
    # merely be somewhere in a relative Edit box from a weak UIA provider.
    candidates=[r for r in data["rows"] if r[0]==row_id and r[5]==50004 and r[7]
                and (not r[10]&1 or (r[10]&6)==6)
                and r[1]<=left<right<=r[1]+r[3] and r[2]<=top<bottom<=r[2]+r[4]]
    return (len(candidates)==1 and abs(left-cx)<=1 and abs(right-(cx+cw))<=1 and
            abs(top-cy)<=2 and abs(bottom-(cy+ch))<=2)


def inspect(authorize, control=None, *, target_name=None, native_context=False, result_title_key=None,
            native_timeout=16):
    control = control or DesktopControl()
    # Never activate any window; the owner chooses the visible Kakao main screen.
    # Two screenshots and independent Win32/X11 geometry prevent stale overlays.
    with desktop_transaction(timeout=2):
        authorize()
        xid = int(_run("xdotool", "getactivewindow", timeout=1))
        shell = shell_identity(xid, focused=True)
        g1 = _geometry(shell)
        before = control.screenshot_png()
        owner=os.environ.get("KAKAO_WEB_AUTO_SELF_CHAT_NAME","")
        args=(("inspect_target",target_name) if target_name is not None else
              ("inspect_owner",owner) if NativeSearch.unicode_keys(owner) else ("inspect","가"))
        if result_title_key is not None:
            if not native_context or target_name is None or not re.fullmatch("[0-9a-f]{32}",result_title_key):
                raise ValueError("invalid result title probe")
            args=("inspect_result_titles",target_name,result_title_key)
        data=parse(_run("wine","/opt/kakao/kakao-accessibility.exe",*args,timeout=native_timeout),
                   result_titles=result_title_key is not None)
        g2 = _geometry(shell)
        if shell_identity(xid, focused=True) != shell or g1 != g2:
            raise DesktopError("accessibility_window_changed")
        data = align_snapshot(data,g1)
        rect = data["bounds"]
        first = _crop(before, rect)
        second = _crop(control.screenshot_png(), rect)
        if (shell_identity(xid, focused=True) != shell or _geometry(shell) != g1 or
                not same_frame(first,second,data)):
            delta=ImageChops.difference(first,second).getbbox() if first.size==second.size else None
            print("KAKAO_UIA_OVERLAY frame_changed", {"delta": delta, "edit_candidates":sum(r[5]==50004 for r in data["rows"]),
                   "native_search_caret": "search_caret" in data}, flush=True)
            raise DesktopError("accessibility_frame_changed")
        authorize()
        stream = BytesIO()
        second.save(stream, format="PNG")
        data["png"] = base64.b64encode(stream.getvalue()).decode("ascii")
        caret=data.pop("search_caret",None)
        titles=data.pop("result_title_evidence",None)
        title_scope=data.pop("result_title_scope",None)
        title_reason=data.pop("result_title_scope_reason",None)
        title_chat_view=data.pop("result_title_chat_view_proof",None)
        if titles is not None:
            data["_result_title_evidence"]=titles
            data["_result_title_scope"]=title_scope
            data["_result_title_scope_reason"]=title_reason
            data["_result_title_chat_view_proof"]=title_chat_view
        if caret is not None and not same_frame(first,second,data):
            print("KAKAO_UIA_OVERLAY native_caret_frame_verified",flush=True)
        if native_context:
            if caret is not None:
                data["_native_search_caret"]=caret
            # Internal action proof only. The public diagnostic never receives
            # native window handles, process identifiers or internal geometry.
            data["_native_shell"]=shell
            data["_native_geometry"]=g1
        return data


def inspect_login(authorize):
    """Metadata only; never capture or return a screenshot or issue action tickets."""
    with desktop_transaction(timeout=2):
        authorize()
        xid = int(_run("xdotool", "getactivewindow", timeout=1))
        shell = shell_identity(xid, focused=True)
        geometry = _geometry(shell)
        raw = _run("wine", "/opt/kakao/kakao-accessibility.exe", "inspect_login", "가", timeout=16)
        if len(raw) > 16384:
            raise ValueError("oversized login metadata")
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"bounds", "edits"}:
            raise ValueError("invalid login metadata")
        bounds, edits = data["bounds"], data["edits"]
        if (not isinstance(bounds, list) or len(bounds) != 4 or
                any(type(v) is not int for v in bounds) or
                not (0 <= bounds[0] <= 10000 and 0 <= bounds[1] <= 10000 and
                     1 <= bounds[2] <= 4096 and 1 <= bounds[3] <= 4096) or
                not isinstance(edits, list) or len(edits) > 256):
            raise ValueError("invalid login geometry")
        for row in edits:
            if (not isinstance(row, list) or len(row) != 8 or
                    any(type(v) is not int for v in row)):
                raise ValueError("invalid login field")
            x, y, w, h, password, enabled, focusable, focused = row
            if (not (x >= 0 and y >= 0 and w > 0 and h > 0 and
                     x + w <= bounds[2] and y + h <= bounds[3]) or
                    password not in (-1, 0, 1) or
                    any(v not in (0, 1) for v in (enabled, focusable, focused))):
                raise ValueError("invalid login field")
        if shell_identity(xid, focused=True) != shell or _geometry(shell) != geometry:
            raise DesktopError("accessibility_window_changed")
        if any(abs(a - b) > 16 for a, b in zip(bounds, geometry)):
            raise DesktopError("accessibility_geometry_mismatch")
        authorize()
        eligible = [r for r in edits if r[5] and r[6]]
        verified = False
        if len(eligible) == 2 and sorted(r[4] for r in eligible) == [0, 1]:
            first, second = sorted(eligible, key=lambda r: r[1])
            # Duplicate or overlapping provider rectangles are not distinct fields.
            verified = first[1] + first[3] <= second[1]
        return {"bounds": bounds, "fields_verified": verified, "edits": [
            {"bounds": r[:4], "is_password": None if r[4] < 0 else bool(r[4]),
             "enabled": bool(r[5]), "focusable": bool(r[6]), "focused": bool(r[7])}
            for r in edits
        ]}
