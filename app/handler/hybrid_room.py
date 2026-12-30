"""One recipient-independent send workflow: UIA geometry, OCR text, existing input.

All interactions remain in the authenticated desktop transaction. OCR never
chooses coordinates; an exact title, stable UIA row, and exact draft are required.
No enrollment coordinates, fuzzy name matching, or repeat send keys.
"""
from __future__ import annotations

import base64
import json
import subprocess
import time
from io import BytesIO
import unicodedata
import os

from PIL import Image, ImageChops, ImageOps

from app.uia import accessibility_navigation as nav, snapshot_geometry
from app.desktop import window_maximize
from app.uia import tab_retry
from app.uia.accessibility_overlay import inspect, parse, _crop, same_frame, align_snapshot
from app.uia.search_row_names import result_name_states
from app.handler.auto_self_room import AutoSelfError, AutoSelfRoom, Frame, _geometry, _main_shell, _pointer_path, confirm_pointer, settle_pointer
from app.handler.closed_room_target import ClosedRoomError, NativeSearch, Shell, copy_guarded_search, shell_identity, verified_new_foreground
from app.desktop.desktop_control import DesktopCommandError, DesktopError, DesktopControl, _run
from app.handler.internal_draft import DraftRejected, composer_rect, current_focus, paste_draft, read_native_draft, temporary_clipboard
from app.handler.internal_room_target import RoomTargetError, _unique_candidate, assert_unique_room
from app.selftest.internal_self_test import SendUnconfirmed, verify_test_draft
from app.handler.named_chat import NamedChatError
from app.runtime.operation_log import Phase, phase
from app.ocr.screen_ocr import _read as _read_title_words
from app.history.wine_list_previews import _ocr
from app.desktop.window_render import recover_room, room_surface_state


def _reject(code):
    raise NamedChatError(code, 409)


class ComposerProofError(NamedChatError):
    """Private failure detail for the same backward-compatible composer guard."""
    def __init__(self,reason):
        super().__init__("hybrid_composer_unverified")
        self.reason=reason


def _footer_edits(data):
    rect=data["bounds"]
    return [r for r in data["rows"] if r[5]==50004 and r[7]
            and (r[2]>=rect[3]*.65 or (r[10]&262144 and r[2]>=rect[3]*.60-1
                                       and r[2]+r[4]/2>=rect[3]*.72-1))
            and r[3]>=rect[2]/3]


def _edge_clipped_footer(raw,projected):
    """Only diagnose a unique native footer lost at an aligned viewport edge.

    The raw rectangle never becomes actionable. Fresh full containment is
    required after the one same-window fit operation.
    """
    if not raw or "bounds" not in raw or "bounds" not in projected:
        return False
    candidates=_footer_edits(raw)
    if len(candidates)!=1 or _footer_edits(projected):
        return False
    x,y=raw["bounds"][:2]
    _,rx,ry,w,h,*_=candidates[0]
    native=[x+rx,y+ry,w,h]
    visible=snapshot_geometry.intersection(native,projected["bounds"])
    if visible is None or visible==native:
        return False
    vx,vy,vw,vh=visible
    return (0<=vx-native[0]<=16 and 0<=vy-native[1]<=16 and
            0<=native[0]+w-vx-vw<=16 and 0<=native[1]+h-vy-vh<=16 and
            vw*100>=w*95 and vh*100>=h*75)


def _norm(value):
    return unicodedata.normalize("NFC", value)


def _ocr_names(image, rect):
    reads=set()
    for mode,lang in ((7,"kor+eng"),(7,"kor"),(6,"kor+eng")):
        rows=[r for r in _ocr(image,rect,psm=mode,language=lang,seconds=3.0) if r]
        if len(rows)==1 and min(w.confidence for w in rows[0])>=55:
            reads.add(_norm(" ".join(w.text for w in sorted(rows[0],key=lambda w:w.x))))
    return reads

def _name_match(observed, expected, *, self_badge=False):
    expected=_norm(expected)
    candidates={observed}
    # OCR splits Hangul/punctuation into artificial words. For a name with
    # no spaces, tolerate only spacing, never letter or punctuation changes.
    if not any(c.isspace() for c in expected):
        candidates.add("".join(observed.split()))
    if self_badge and observed.startswith("나 "):
        candidates.add(observed[2:])
        if not any(c.isspace() for c in expected):
            candidates.add("".join(observed[2:].split()))
    return expected in candidates

def _exact_ocr(image, rect, expected, *, self_badge=False):
    """Read only this accessible element. Never use OCR coordinates for input."""
    expected = _norm(expected)
    for mode,lang in ((7,"kor+eng"),(7,"kor"),(6,"kor+eng"),(11,"kor+eng")):
        rows = [row for row in _ocr(image, rect, psm=mode, language=lang, seconds=3.0) if row]
        if not rows or min(word.confidence for row in rows for word in row) < 55:
            continue
        lines = [" ".join(w.text for w in sorted(row, key=lambda w: w.x)) for row in rows]
        actual = _norm(" ".join(lines))
        if actual == expected or (self_badge and actual == "나 " + expected):
            return True
    return False


def _image(data):
    return _crop(base64.b64decode(data["png"]), [0, 0, *data["bounds"][2:]])


def _rect(row):
    x,y,w,h = row[1:5]
    return x,y,x+w,y+h


def _same_pixels(first, second):
    if first.size != second.size:
        return False
    delta = ImageChops.difference(first, second).getbbox()
    return delta is None or (delta[2]-delta[0]<=3 and 6<=delta[3]-delta[1]<=32)


def candidate_result_rows(data):
    width,height,rail,top,_=nav._layout(data)
    edits=nav._search_edits(data)
    # Search results must be below the currently observed search field.
    # A fixed list row height is inappropriate on scaled displays.
    result_top=max(100,edits[0][2]+edits[0][4]) if len(edits)==1 else 110
    if "_favorite_search_edit" in data:
        # Not a general search geometry exception: the server-issued exact
        # favorite query receipt must bind the unique compact nonempty Edit.
        from app.uia.automatic_navigation import ActiveMain
        edit=ActiveMain._structural_search_edit(data,recent=True)
        if (data.get("name_scope")!="signed_in_main" or data.get("_native_view")!="chats" or
                edit is None or tuple(edit[1:6])!=data["_favorite_search_edit"] or edit[10]&1536!=1024):
            _reject("hybrid_result_unverified")
        if edit[2]<58:
            result_top=edit[2]+edit[4]
    rows=[r for r in data["rows"] if r[5] in {50007,50029}
          and r[1]>=rail and r[2]>=result_top and r[3]>=width/3
          and r[4]<=max(110,min(160,height*.18))]
    # The main list can expose a sliver of the next item below its viewport.
    # Name scope excludes it. Use identical geometry during click revalidation
    # (when private Names have already been removed). Never skip an unread
    # full row, an overlapping row, or a row in an ambiguous container.
    if (data.get("name_scope")=="signed_in_main" and data.get("_native_view")=="chats"
            and any(r[5]==50004 and r[10]&1536==512 for r in data["rows"])):
        panes=[r for r in data["rows"] if r[5] in {50008,50028} and r[1]>=rail
               and r[2]>=75 and r[3]>=width/3]
        if len(panes)==1 and len(rows)>1:
            x,y,w,h=panes[0][1:5]
            tail=max(rows,key=lambda r:r[2])
            if (x<=tail[1] and tail[1]+tail[3]<=x+w and y<=tail[2]<y+h
                    and 2*(y+h-tail[2])<tail[4]
                    and all(r is tail or r[2]+r[4]<=tail[2] for r in rows)):
                rows.remove(tail)
    return rows


_RESULT_TITLE_OWNED=524288


def _result_title_owned(row):
    flags=row[10]
    return bool(flags&_RESULT_TITLE_OWNED and (not flags&1 or flags&6==6))


def _result_hit(row):
    return nav._hit(row) or _result_title_owned(row)


def _uia_result_choice(data):
    """One exact title; only a standalone Open receipt may tolerate provider-unread rows."""
    rows=candidate_result_rows(data)
    proof=data.get("_query_list_proof")
    from app.uia.automatic_navigation import FilteredListProof, RECENT_CANDIDATE_LIMIT
    recent=(isinstance(proof,FilteredListProof) and proof.recent_panel and proof.existing
            and not proof.unread_candidates)
    if len(rows)>(RECENT_CANDIDATE_LIMIT if recent else 12):
        _reject("room_ambiguous")
    if not rows:
        return None
    geometries=[tuple(row[1:6]) for row in rows]
    if len(set(geometries))!=len(rows):
        _reject("room_ambiguous")
    names=data.get("_open_result_names",{})
    favorite=isinstance(proof,FilteredListProof) and proof.favorite_filtered
    if (recent or favorite) and (dict(proof.entries)!=names or set(names)!=set(geometries) or
                   sum(value=="exact" for value in names.values())!=1 or
                   any(value not in {"exact","different"} for value in names.values())):
        _reject("room_ambiguous")
    choices=[]
    unknown=[]
    # Only the explicit non-ticketed Open route can issue such a receipt.
    open_only_keys=tuple(entry[0] for entry in getattr(proof,"unread_candidates",())) if getattr(proof,"existing",False) else ()
    for row,key in zip(rows,geometries):
        state=names.get(key,"unknown")
        if key in open_only_keys and row[10]&1 and row[10]&6!=6:
            _reject("hybrid_control_unverified")
        if row[10]&65536:
            if state=="different":
                _reject("hybrid_result_unverified")
            # A separate exact flag on an unresolved row may indicate a
            # duplicate target. Never waive this conflict for Open.
            if open_only_keys and key in open_only_keys:
                _reject("room_ambiguous")
            state="exact"
        if state=="exact":
            choices.append(row)
        elif state=="unknown":
            unknown.append(key)
    if len(choices)>1:
        _reject("room_ambiguous")
    if unknown and tuple(sorted(unknown))!=open_only_keys:
        return None
    if len(choices)!=1:
        _reject("hybrid_result_unverified")  # Explicit different values, not a retry.
    chosen=choices[0]
    # No point-hit requirement for reading. A concrete foreign HWND is still
    # contradictory; actual Win32 target hit and X11 pointer must be proved
    # separately immediately before the one dispatch.
    if chosen[10]&1 and chosen[10]&6!=6:
        _reject("hybrid_control_unverified")
    return chosen


def result_rows(data):
    rows=candidate_result_rows(data)
    if "_uia_exact_result" in data:
        chosen=_uia_result_choice(data)
        if chosen is None or tuple(chosen[1:6])!=data["_uia_exact_result"]:
            _reject("hybrid_result_unverified")
        return rows
    if not rows or len(rows)>12 or any(not _result_hit(r) or r[8] not in {4,5} for r in rows):
        # Only the anonymous role, geometry and boolean match/ownership flags
        # are needed to distinguish the result detector from name rejection.
        print("KAKAO_HYBRID result_geometry_unverified",len(rows),[
            {"row":r[0],"rect":r[1:5],"role":r[5],"label_code":r[8],
             "owned_hit":nav._hit(r),"title_owned":_result_title_owned(r),"exact":bool(r[10]&65536)}
            for r in rows[:12]],flush=True)
        _reject("hybrid_result_unverified")
    return rows


def title_rect(row):
    x,y,right,bottom=_rect(row)
    # Exclude avatar, message preview and right-aligned time/unread badge.
    return (x+min(45,(right-x)//5), y+4,
            right-min(55,(right-x)//6), min(bottom,y+max(30,(bottom-y)//2)))


def _title_left_after_avatar(image,row,legacy,top,bottom):
    """Find a quiet separator; never discard ink that might be a title prefix."""
    x,y,w,h=row[1:5]
    stop=min(image.width,x+w,x+int(h*.94)+3)
    if stop<=legacy+4 or y<0 or y+h>image.height:
        return None
    local=ImageOps.grayscale(image.crop((x,y,stop,y+h)))
    px=local.load()
    width=local.width
    # The first row margin samples the actual surrounding panel. A softer
    # cutoff ties photo/portrait colors to the avatar and catches title ink
    # before the separator; it is never used to decide the OCR spelling.
    sample=sorted(px[i,1] for i in range(max(0,legacy-x),width))
    threshold=min(233,sample[len(sample)//2]-13)
    if threshold<175:
        return None
    top-=y
    bottom-=y
    ink={
        (i,j) for j in range(h) for i in range(width) if px[i,j]<threshold
    }
    anchored=set()
    # An avatar component must reach into the dedicated left avatar slot
    # and occupy more vertical space than a title glyph. An isolated dark
    # mark on the left of a proposed gap would otherwise be silently lost.
    pending=set(ink)
    anchor=min(legacy-x-6,int(h*.51))
    while pending:
        root=pending.pop()
        stack=[root]
        component={root}
        while stack:
            a,b=stack.pop()
            for di,dj in ((-1,-1),(-1,0),(-1,1),(0,-1),(0,1),(1,-1),(1,0),(1,1)):
                p=(a+di,b+dj)
                if p in pending:
                    pending.remove(p)
                    stack.append(p)
                    component.add(p)
        first_x=min(a for a,_ in component)
        rows=[j for _,j in component]
        if first_x<=anchor and max(rows)-min(rows)+1>=max(15,int(h*.42)):
            anchored.update(component)
    floor=legacy-x
    last=min(width-3,int(h*.89))
    for cut in range(floor,last+1):
        if any(j>=cut and top<=k<bottom for j,k in anchored):
            continue  # a gap inside the avatar is not a separator
        if any((j,k) in ink for j in range(max(0,cut-1),cut+2)
               for k in range(top,bottom)):
            continue
        if any((j,k) not in anchored for j,k in ink
               if floor<=j<cut and top<=k<bottom):
            # A later gap would remove this same unverified stroke too.
            return None
        return x+cut
    return None


def _isolated_title_line(image,row):
    """Keep the complete left-aligned first line, not an expected-name prefix."""
    legacy,top,right,_=title_rect(row)
    _,y,w,h=row[1:5]
    bottom=y+int(h*.58)
    if not (0<=legacy<right<=image.width and 0<=top<bottom<=image.height):
        return None,"bounds"
    left=_title_left_after_avatar(image,row,legacy,top,bottom)
    if left is None:
        return None,"avatar_separator"
    # Probe the beginning of the line, not the whole width of a maximized
    # result. A right-aligned timestamp or a lighter second-line preview
    # cannot determine the title band. The native row sets relative scale.
    gray=ImageOps.grayscale(image.crop((left,top,right,bottom)))
    seed_width=min(gray.width,max(90,int(h*1.8)))
    px=gray.load()
    lines=[j for j in range(gray.height) if sum(px[i,j]<125 for i in range(seed_width))>=2]
    if not lines:
        return None,"no_dark_band"
    first=last=lines[0]
    for j in lines[1:]:
        if j-last>2:
            break
        last=j
    if not (6<=last-first+1<=max(9,int(h*.36)) and top+first<=y+int(h*.44)):
        return None,"band_shape"
    # Preserve punctuation and the low-contrast end of the same line.
    upper=max(0,first-3)
    lower=min(gray.height,last+4)
    strip=gray.crop((0,upper,gray.width,lower))
    # Preserve pale suffixes/emoji as well as dark title glyphs. A pale
    # participant counter is not distinguishable from literal title text
    # from colour alone, so never silently truncate it at the old 185 cut.
    # A bright panel is required for this wider ink boundary.
    hist=strip.histogram()
    background=max(range(205,256),key=lambda i:hist[i])
    if sum(hist[max(205,background-5):])<strip.width*strip.height*.50:
        return None,"title_background"
    ink_limit=min(225,background-12)
    ink=strip.point(lambda v:255 if v<ink_limit else 0).getbbox()
    if ink is None:
        return None,"empty_title"
    ink_left,ink_top,ink_right,ink_bottom=ink
    if not (2<=ink_left<=min(w//4,max(30,int(h*.84)))):
        return None,"title_left_boundary"
    if ink_right>strip.width-2:
        return None,"title_right_boundary"
    if ink_top<=0:
        return None,"title_top_boundary"
    if ink_bottom>=strip.height:
        return None,"title_bottom_boundary"
    return strip.crop((max(0,ink_left-4),0,min(strip.width,ink_right+4),strip.height)),None


def _plain_title_line(gray,language,*,threshold=None,profile=None):
    cleaned=ImageOps.autocontrast(gray)
    if profile is not None:
        # Two confidence-bearing, independently preprocessed full-line
        # views. Unlike a hard threshold, a monotonic tonal curve retains
        # low-contrast participant digits, punctuation and emoji ink.
        if profile=="soft":
            cleaned=cleaned.point(lambda v:round(255*(v/255)**1.35))
        elif profile!="natural":
            raise ValueError("unknown title profile")
        scale=5 if profile=="natural" else 4
        enlarged=cleaned.resize((cleaned.width*scale,cleaned.height*scale),
                                 Image.Resampling.LANCZOS if profile=="natural" else Image.Resampling.BICUBIC)
        try:
            rows=_read_title_words(enlarged,language=language,psm=7,origin=(0,0),
                                   scale=(scale,scale),border=20,deadline=time.monotonic()+2,
                                   join_hangul=False)
        except (DesktopError,OSError,ValueError):
            return None
        rows=[r for r in rows or [] if r]
        if len(rows)!=1 or any(not 65<=w.confidence<=100 for w in rows[0]):
            return None
        # Reuse only the narrow, source-pixel-backed Hangul seam logic;
        # no dictionary, suffix deletion or expected-name-driven spacing.
        from app.history.visible_bubbles import _tight_hangul_seam
        words=sorted(rows[0],key=lambda w:w.x)
        parts=[words[0].text]
        for left,right in zip(words,words[1:]):
            parts.append(("" if _tight_hangul_seam(left,right,gray) else " ")+right.text)
        text="".join(parts)
        if not text or len(text)>120 or not text.isprintable() or "…" in text or "..." in text:
            return None
        return _norm(text)
    enlarged=cleaned.resize((cleaned.width*5,cleaned.height*5),Image.Resampling.LANCZOS)
    if threshold is not None:
        enlarged=enlarged.point(lambda v:0 if v<threshold else 255)
    out=BytesIO()
    ImageOps.expand(enlarged,border=20,fill=255).save(out,format="PNG")
    try:
        from app.runtime.ocr_policy import require_legacy_ocr
        require_legacy_ocr()
        proc=subprocess.run(["tesseract","stdin","stdout","-l",language,"--psm","7","--dpi","300"],
            input=out.getvalue(),capture_output=True,check=False,timeout=2,
            env={**os.environ,"OMP_THREAD_LIMIT":"1"})
        text=proc.stdout.decode("utf-8").strip() if proc.returncode==0 else ""
    except (subprocess.TimeoutExpired,OSError,UnicodeError):
        return None
    if not text or len(text)>120 or not text.isprintable() or "…" in text or "..." in text:
        return None
    return _norm(text)


def _result_ocr_line(image,row):
    """Return a verified line or an anonymous reason; do not log room text."""
    crop,reason=_isolated_title_line(image,row)
    if crop is None:
        return None,reason
    # Korean-only and hard-threshold OCR can lose mixed names or pale
    # glyphs. Both profiles retain the complete line and use bilingual
    # recognition with the existing title diagnostic confidence floor.
    standard=_plain_title_line(crop,"kor+eng",profile="natural")
    contrast=_plain_title_line(crop,"kor+eng",profile="soft")
    if standard is None or contrast is None:
        return None,"unread"
    if standard!=contrast:
        return None,"profiles_disagree"
    return standard,"consistent"


def _self_badge_free_title(image,row):
    """Find only the decorative dark-blue disk before a rendered self title."""
    left,top,right,bottom=title_rect(row)
    height=row[4]
    # Restrict the icon detector to the small slot after the avatar. Do not
    # crop a title letter just because OCR misread it as an icon.
    scan_r=min(right,row[1]+int(height*1.30))
    if scan_r<=left:
        return None
    candidates=set()
    for y in range(top,bottom):
        for x in range(left,scan_r):
            r,g,b=image.getpixel((x,y))
            if 57<=r<=125 and 2<=g-r<=21 and 6<=b-r<=30:
                candidates.add((x,y))
    disks=[]
    while candidates:
        first=candidates.pop()
        pixels={first}; pending=[first]
        while pending:
            x,y=pending.pop()
            for dx,dy in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1)):
                q=(x+dx,y+dy)
                if q in candidates:
                    candidates.remove(q);pixels.add(q);pending.append(q)
        x1=min(x for x,_ in pixels);x2=max(x for x,_ in pixels)+1
        y1=min(y for _,y in pixels);y2=max(y for _,y in pixels)+1
        w,h=x2-x1,y2-y1
        if not (max(9,height*.13)<=w<=height*.30 and max(9,height*.13)<=h<=height*.30 and
                abs(w-h)<=3 and .42<=len(pixels)/(w*h)<=.85 and x1>left and x2<scan_r):
            continue
        # Rounded corners plus a small light glyph *inside* a filled disk;
        # a square marker, outlined letter, or isolated glyph is not a badge.
        if any(q in pixels for q in ((x1,y1),(x2-1,y1),(x1,y2-1),(x2-1,y2-1))):
            continue
        core=[image.getpixel((x,y)) for y in range(y1+h//4,y2-h//4)
              for x in range(x1+w//4,x2-w//4)]
        if 0<sum(min(v)>=165 for v in core)<len(core)*.70:
            disks.append(x2)
    if len(disks)!=1:
        return None
    x=disks[0]+1  # leave the disk's one-pixel antialiased edge outside the crop
    if (x>=right or sum(max(image.getpixel((x,y)))<150 for y in range(top,bottom))>1 or
            not any(max(image.getpixel((xx,y)))<150 for xx in range(x,min(x+14,right)) for y in range(top,bottom))):
        return None
    return (x,top,right,bottom)


def _plain_korean_title(image,area):
    # The TSV renderer splits compatibility Jamo words; plain Korean output
    # keeps the real spacing. Preserve the entire title, not a prefix crop.
    gray=ImageOps.autocontrast(ImageOps.grayscale(image.crop(area)))
    ink=gray.point(lambda p:255 if p<145 else 0).getbbox()
    if not ink:
        return None
    _,_,edge,_=ink
    trimmed=gray.crop((0,0,min(gray.width,edge+max(12,gray.height)),gray.height))
    scaled=trimmed.resize((trimmed.width*5,trimmed.height*5))
    out=BytesIO();ImageOps.expand(scaled,border=15,fill=255).save(out,format="PNG")
    try:
        from app.runtime.ocr_policy import require_legacy_ocr
        require_legacy_ocr()
        result=subprocess.run(["tesseract","stdin","stdout","-l","kor","--psm","7"],
            input=out.getvalue(),capture_output=True,check=False,timeout=3,
            env={**os.environ,"OMP_THREAD_LIMIT":"1"})
        text=result.stdout.decode("utf-8").strip() if result.returncode==0 else ""
    except (subprocess.TimeoutExpired,OSError,UnicodeError):
        return None
    return _norm(text) if text and "\n" not in text else None


def _row(data, name):
    names=data.get("_open_result_names")
    # Read-only evidence can cover rows whose point ownership is unknown.
    # Choosing a name and permission to dispatch are separate checks.
    rows=candidate_result_rows(data) if names is not None else result_rows(data)
    if not rows or len(rows)>12:
        _reject("hybrid_result_unverified")
    img=_image(data)
    matched=[]
    unresolved=False
    print("KAKAO_HYBRID result_rows",len(rows),"uia_exact",sum(bool(r[10]&65536) for r in rows),flush=True)
    for row in rows:
        exact=bool(row[10]&65536)
        name_state=names.get(tuple(row[1:6]),"unknown") if names is not None else "unknown"
        if exact and name_state=="different":
            _reject("hybrid_result_unverified")
        if exact or name_state=="exact":
            matched.append(row)
            continue
        if name_state=="different":
            continue
        expected=_norm(name)
        jamo=expected and all(0x3131<=ord(ch)<=0x318e for ch in expected)
        # Preserve the separately verified decorative self badge behavior;
        # only the ordinary title path uses the two-profile tight crop.
        isolated,probe=(None,"jamo") if jamo else _result_ocr_line(img,row)
        if probe not in {"no_dark_band","jamo"}:
            ordinary=isolated is not None and (
                isolated==expected or (bool(row[10]&4096) and isolated=="나 "+expected))
            # A pale participant count separated by space can be UI chrome,
            # not proof of a distinct room name. Mark it ambiguous instead.
            count_suffix=bool(isolated and isolated.startswith(expected+" ")
                              and isolated[len(expected)+1:].isdigit())
            print("KAKAO_HYBRID result_title_line","row",row[0],"status",probe,
                  "exact",ordinary,"possible_count",count_suffix,flush=True)
            if ordinary:
                matched.append(row)
            elif isolated is None or count_suffix:
                unresolved=True
            continue
        reads=_ocr_names(img,title_rect(row))
        ordinary=any(read==expected or (bool(row[10]&4096) and read=="나 "+expected) for read in reads)
        if not ordinary and jamo:
            badge_free=_self_badge_free_title(img,row)
            narrowed=_plain_korean_title(img,badge_free) if badge_free else None
            print("KAKAO_HYBRID result_title_probe","badge",badge_free is not None,
                  "read",narrowed is not None,"exact",narrowed==expected,flush=True)
            if narrowed:
                reads.add(narrowed)
                ordinary=narrowed==expected
        if ordinary:
            matched.append(row)
        elif not reads:
            unresolved=True
        print("KAKAO_HYBRID result_title_line","row",row[0],"status",probe,
              "exact",ordinary,"read",bool(reads),flush=True)
    if len(matched)>1:
        _reject("room_ambiguous")
    if len(matched)!=1 or unresolved:
        _reject("hybrid_result_unverified")
    # Do not turn a successful read into a new action capability. The existing
    # result geometry, concrete owner checks and native title proof still apply.
    if names is not None and matched[0] not in result_rows(data):
        _reject("hybrid_result_unverified")
    return matched[0]


class HybridRoom:
    def __init__(self, *, desktop=None, native=None):
        self.desktop=desktop or DesktopControl()
        self.native=native or NativeSearch()

    @staticmethod
    def _same_client(a,b):
        return (a.id,a.pid,a.process_start,a.title)==(b.id,b.pid,b.process_start,b.title)

    def _guard_shell(self,shell,data=None):
        try:
            self.native.guard(shell)
            geom=_geometry(shell)
        except (ClosedRoomError,AutoSelfError):
            # Resize and focus loss have different consequences. Retry only
            # when independent ownership and current keyboard focus agree.
            fresh=shell_identity(shell.id,focused=True)
            if self._same_client(fresh,shell) and (fresh.width,fresh.height)!=(shell.width,shell.height):
                print("KAKAO_HYBRID geometry_rejected client_resized",
                      (shell.width,shell.height),(fresh.width,fresh.height),flush=True)
                _reject("hybrid_window_geometry_changed")
            raise
        if data is not None:
            if data.get("_native_shell")!=shell:
                observed=data.get("_native_shell")
                if isinstance(observed,Shell) and self._same_client(observed,shell):
                    print("KAKAO_HYBRID geometry_rejected snapshot_resized",flush=True)
                    _reject("hybrid_window_geometry_changed")
                _reject("hybrid_window_unverified")
            if tuple(data["_native_geometry"])!=geom:
                print("KAKAO_HYBRID geometry_rejected snapshot_moved",data["_native_geometry"],geom,flush=True)
                _reject("hybrid_window_geometry_changed")
        return geom

    def _observe(self,authorize,name):
        for attempt in range(2):
            try:
                return inspect(authorize,self.desktop,target_name=name,native_context=True)
            except DesktopError as exc:
                if str(exc) not in {"accessibility_frame_changed","accessibility_window_changed","accessibility_geometry_mismatch"} or attempt:
                    raise
                print("KAKAO_HYBRID geometry_read_retry",str(exc),flush=True)
                time.sleep(.25)

    def _read_open_result_names(self,shell,data,name,authorize,*,required=False,native_only=False):
        """Use the same scoped Name reader as the developer's original tree.

        The names are transient, used here only to classify candidate titles.
        Never copy names, previews, or diagnostic action tickets into the
        opening snapshot. An unbound/different frame cannot authorize a click.
        """
        def unavailable(reason):
            print("KAKAO_RESULT_NAMES",reason,flush=True)
            if required:
                _reject("hybrid_result_unverified")
            return data
        self._guard_shell(shell,data)
        authorize()
        if native_only:
            # ActiveMain's exact HWND/PID-bound Name capture contains both
            # role/geometry and raw Names. Do not compare a second UIA tree
            # or any screenshot to reconstruct the currently visible list.
            from app.uia.automatic_navigation import ActiveMain
            active=ActiveMain(shell,authorize,self.desktop)
            active._check_identity(data.get("_native_identity"))
            observed=active._named_search(name)
            if observed is None or observed[2] is None:
                return unavailable("native_names_unavailable")
            current,_,entries=observed
            self._guard_shell(shell,current)
            return {**current,"_open_result_names":dict(entries)}
        try:
            current=inspect(authorize,self.desktop,include_names=True,native_context=True,
                            scope="main",native_timeout=8)
            self._guard_shell(shell,current)
            binding=current.get("context_binding",{})
            if (current.get("name_scope")!="signed_in_main" or binding.get("scope")!="main" or
                    binding.get("x11_window")!=shell.id or binding.get("foreground") is not True or
                    not binding.get("hwnd") or not binding.get("win32_pid") or
                    (native_only and data.get("_native_identity") is not None and
                     data["_native_identity"]!=(binding["hwnd"],binding["win32_pid"])) or
                    data["bounds"]!=current["bounds"] or
                    (not native_only and not same_frame(_image(data),_image(current),data))):
                if native_only:
                    _reject("hybrid_window_unverified")
                return unavailable("scope_or_frame_unverified")
            before=candidate_result_rows(data)
            after=candidate_result_rows(current)
            states=result_name_states(before,after,current["names"],name)
        except NamedChatError:
            if native_only:
                raise
            return unavailable("read_unavailable")
        except DesktopError as exc:
            if native_only and str(exc) in {"accessibility_window_changed","accessibility_main_not_active",
                                            "accessibility_main_context_unverified","accessibility_context_binding_unverified",
                                            "accessibility_geometry_mismatch","search_client_changed"}:
                raise
            return unavailable("read_unavailable")
        except (KeyError,TypeError,ValueError,OSError):
            return unavailable("read_unavailable")
        if states is None:
            if native_only:
                _reject("hybrid_result_unverified")
            return unavailable("row_geometry_changed")
        count={state:sum(value==state for value in states.values())
               for state in ("exact","different","unknown")}
        print("KAKAO_RESULT_NAMES read",len(states),"exact",count["exact"],
              "different",count["different"],"unknown",count["unknown"],flush=True)
        if not count["exact"] and not count["different"]:
            return unavailable("all_names_unavailable")
        return {**data,"_open_result_names":states}

    def _recheck_open_result_names(self,shell,original,fresh,row,name,authorize):
        previous=original.get("_open_result_names")
        if previous is None:
            return fresh
        fresh=self._read_open_result_names(shell,fresh,name,authorize,required=True)
        if (fresh.get("_open_result_names")!=previous or
                _row(fresh,name)[1:6]!=row[1:6]):
            _reject("hybrid_result_unverified")
        return fresh

    def _main_target(self,shell,data,row,authorize,*,result=False,recovery=None):
        authorize()
        geom=self._guard_shell(shell,data)
        x,y,view_w,view_h=data["bounds"]
        a,b,w,h=row[1:5]
        gx,gy,gw,gh=geom
        title_hit=result and _result_title_owned(row)
        if (row not in data["rows"] or not (nav._hit(row) or title_hit) or
                not (0<=a<a+w<=view_w and 0<=b<b+h<=view_h) or
                not (gx<=x+a<x+a+w<=gx+gw and gy<=y+b<y+b+h<=gy+gh)):
            _reject("hybrid_control_unverified")
        if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
            _reject("hybrid_frame_changed")
        # The UIA rectangle is relative to the aligned capture, which can
        # be clipped inside the native window. Add the capture origin once.
        dx,dy=(min(w//4,81),min(h//3,22)) if title_hit else (w//2,h//2)
        point=(x+a+dx,y+b+dy)
        # An absolute point can become stale between the screenshot and input.
        # Recheck geometry and actual pointer ancestry before any click.
        from app.uia.ownership_probe import ClipRecovery
        def idle_pointer():
            return _pointer_path(require_idle=True)
        def guarded_move(*args,**kwargs):
            self._guard_click_frame(shell,data,authorize)
            idle_pointer()
            _run(*args,**kwargs)
        reason=settle_pointer(point,shell.id,move=guarded_move,observe=idle_pointer)
        if reason=="owner":
            clip=recovery if recovery is not None else ClipRecovery()
            clip.attempt(shell.id,point,lambda:self._guard_click_frame(shell,data,authorize))
        self._guard_click_frame(shell,data,authorize,point)
        return point

    def _guard_click_frame(self,shell,data,authorize,point=None):
        authorize()
        self._guard_shell(shell,data)
        if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
            _reject("hybrid_frame_changed")
        self._guard_shell(shell,data)
        if point is not None:
            reason=confirm_pointer(point,shell.id,observe=lambda:_pointer_path(require_idle=True))
            if reason is not None:
                print("KAKAO_HYBRID geometry_rejected pointer_owner",
                      "expected_point",point,"reason",reason,flush=True)
                _reject("hybrid_control_unverified")

    def _click_main(self,shell,data,row,authorize,*,on_dispatch=None,observe=None):
        # Only an explicit same-window preparation may park a prior hover.
        # Re-enumerate the requested public control before any input; callers
        # without the fresh observation callback keep the old strict path.
        from app.uia.ownership_probe import ClipRecovery
        clip=ClipRecovery()
        if observe is not None:
            from app.desktop.pointer_neutral import park_from_rail
            geom=self._guard_shell(shell,data)
            x,y,_,_=data["bounds"]
            point=(x+row[1]+row[3]//2,y+row[2]+row[4]//2)
            def guard():
                authorize()
                if self._guard_shell(shell,data)!=geom:
                    _reject("hybrid_window_geometry_changed")
            def idle_pointer():
                return _pointer_path(require_idle=True)
            parked=park_from_rail(data,shell.id,point,guard=guard,observe=idle_pointer,
                                  move=_run,capture=self.desktop.screenshot_png,
                                  exact_rail=row[5]==50019 and row[8]==1,recovery=clip,
                                  observe_rail=lambda:inspect(authorize,self.desktop,include_names=True,
                                                            native_context=True,native_timeout=6))
            if parked is not None:
                fresh=observe()
                self._guard_shell(shell,fresh)
                action={50019:"chat_tab",50000:"search_button",50004:"query_self"}.get(row[5])
                if action is None:
                    _reject("hybrid_control_unverified")
                try:
                    selected=nav.target(fresh,action)
                except nav.NavigationError:
                    _reject("hybrid_control_unverified")
                if (selected[1:6]!=row[1:6] or selected[8]!=row[8] or
                        tuple(fresh["bounds"])!=tuple(data["bounds"]) or
                        confirm_pointer(parked,shell.id,observe=idle_pointer) is not None):
                    _reject("hybrid_control_unverified")
                data,row=fresh,selected
        point=self._main_target(shell,data,row,authorize,recovery=clip)
        dispatched=False
        def before_dispatch():
            nonlocal dispatched
            self._guard_click_frame(shell,data,authorize,point)
            dispatched=True
            if on_dispatch is not None:
                on_dispatch()
        try:
            self.desktop.click_positioned(guard=before_dispatch)
            self._guard_shell(shell,data)
        except (NamedChatError,DesktopError):
            # The outer search retries some geometry errors, but not after
            # the click may already have been delivered.
            if dispatched:
                _reject("hybrid_click_unconfirmed")
            raise
        return point

    def prepare_search_uia(self,name,*,authorize,before_search=None,expected_shell=None,
                           allow_existing_result=False,open_only=False,observe_render=False):
        """Automated search, using only active-window accessibility/Win32 proof."""
        from app.uia.automatic_navigation import ActiveMain
        authorize()
        shell=_main_shell(adaptive=True) if expected_shell is None else expected_shell
        self.native.activate(shell,authorize=authorize)
        if before_search is not None:
            before_search(shell)
            fresh=shell_identity(shell.id,focused=True)
            if not self._same_client(shell,fresh):
                _reject("task_window_changed")
            shell=fresh
        active=ActiveMain(shell,authorize,self.desktop)
        active.ensure_tab("chats")
        data=active.query(self,name,allow_existing_result=allow_existing_result,
                          **({"open_only":True} if open_only else {}),
                          **({"observe_render":True} if observe_render else {}))
        return active.shell,data,True

    def observe_search_uia(self,name,*,authorize):
        """Inspect the currently visible result list once; never activate, resize or type."""
        from app.uia.automatic_navigation import ActiveMain
        authorize()
        active=ActiveMain(_main_shell(adaptive=True),authorize,self.desktop)
        observed=active._named_search(name)
        if observed is None or observed[2] is None:
            _reject("search_result_observation_unavailable")
        data,_,entries=observed
        active.guard()
        return {**data,"_open_result_names":dict(entries)}

    def verify_search_uia(self,shell,name,*,authorize,recover=False,list_proof=None):
        """Fresh read-only exact search evidence; no typing or OCR."""
        from app.uia.automatic_navigation import ActiveMain
        return ActiveMain(shell,authorize,self.desktop).verify_query(self,name,recover=recover,list_proof=list_proof)

    def prepare_search(self,name,*,authorize,strict=False,before_search=None,require_exact_query=False,
                       recover_query_paint=False):
        # The search filter is replaceable. Recover once after a verified
        # move/resize of the same main window, never after opening a room or
        # pasting/sending a message.
        authorize()
        shell=_main_shell(adaptive=True)
        if before_search is not None:
            with phase(Phase.ACTIVATE_CLIENT):
                self.native.activate(shell,authorize=authorize)
                before_search(shell)
                verified=shell_identity(shell.id,focused=True)
                if not self._same_client(shell,verified):
                    _reject("task_window_changed")
                shell=verified
        interaction_started=False
        def mark_dispatch():
            nonlocal interaction_started
            interaction_started=True
        for attempt in range(2):
            try:
                return self._prepare_search_once(shell,name,authorize=authorize,strict=strict,
                                                 require_exact_query=require_exact_query,
                                                 recover_query_paint=recover_query_paint,on_dispatch=mark_dispatch)
            except (NamedChatError,DesktopError) as exc:
                if attempt or interaction_started:
                    raise
                reason=getattr(exc,"code",str(exc))
                if reason not in {"hybrid_window_geometry_changed","search_client_changed",
                                  "self_chat_window_unverified","accessibility_window_changed",
                                  "accessibility_geometry_mismatch"}:
                    raise
                fresh=shell_identity(shell.id,focused=True)
                if not self._same_client(fresh,shell):
                    raise
                resized=(fresh.width,fresh.height)!=(shell.width,shell.height)
                if not resized and reason not in {"hybrid_window_geometry_changed",
                        "accessibility_window_changed","accessibility_geometry_mismatch"}:
                    raise
                time.sleep(.30)
                stable=shell_identity(shell.id,focused=True)
                first=_geometry(stable)
                time.sleep(.15)
                if stable!=fresh or _geometry(stable)!=first:
                    print("KAKAO_HYBRID geometry_rejected still_moving",flush=True)
                    _reject("hybrid_window_geometry_changed")
                shell=stable
                print("KAKAO_HYBRID geometry_retry_search",first,flush=True)

    def _native_direct_search(self,shell,data,row,name,authorize):
        """Dispatch one validated native Unicode key sequence to Search.

        The fixed receipt only says whether every key was requested. It is
        not a search-value match; use independent proof after dispatch.
        """
        focused=nav._keyboard_search_edit(data)
        if (focused is None or focused[1:6]!=row[1:6] or
                data.get("_verified_native_chat") is not True):
            _reject("hybrid_search_field_unverified")
        x,y,_,_=data["bounds"]
        left,top,right,bottom=_rect(focused)
        rect=",".join(map(str,(x+left,y+top,x+right,y+bottom)))
        self._guard_shell(shell,data)
        authorize()
        try:
            raw=_run("wine","/opt/kakao/kakao-accessibility.exe","direct_search_keys",name,rect,
                     timeout=15,expected_xid=shell.id)
        except (DesktopCommandError,OSError):
            print("KAKAO_SEARCH_TRANSPORT direct_keys uncertain",flush=True)
            _reject("search_text_unverified")
        receipt=raw.strip()
        receipt_kind={b"search_keys prekey rejected":"prekey_rejected",
                      b"search_keys attempted sent":"sent",
                      b"search_keys attempted uncertain":"uncertain"}.get(receipt,"invalid")
        # Log the fixed native outcome even if its post-dispatch focus guard
        # fails. Otherwise a global-shortcut popup masks the actual stage.
        try:
            self._guard_shell(shell,data)
            authorize()
        except (DesktopError,NamedChatError):
            print("KAKAO_SEARCH_TRANSPORT direct_keys result_scope_lost",receipt_kind,flush=True)
            raise
        if receipt==b"search_keys prekey rejected":
            print("KAKAO_SEARCH_TRANSPORT direct_keys prekey_rejected",flush=True)
            return None
        if receipt!=b"search_keys attempted sent":
            print("KAKAO_SEARCH_TRANSPORT direct_keys uncertain",flush=True)
            _reject("search_text_unverified")
        print("KAKAO_SEARCH_TRANSPORT direct_keys sent",flush=True)
        return False

    def _native_replace_search(self,shell,data,row,name,authorize,*,prekey_refusal=None,staged=False,
                               value_source=None):
        # The screenshot is only an alignment witness. The native bridge
        # independently revalidates the actual foreground Edit and caret.
        focused=nav._keyboard_search_edit(data)
        if focused is None or focused[1:6]!=row[1:6] or not nav._header(data):
            _reject("hybrid_search_field_unverified")
        x,y,_,_=data["bounds"]
        left,top,right,bottom=_rect(focused)
        rect=",".join(map(str,(x+left,y+top,x+right,y+bottom)))
        self._guard_shell(shell,data)
        authorize()
        try:
            mode="staged_search_query" if staged else "replace_search_query"
            receipt=_run("wine","/opt/kakao/kakao-accessibility.exe",mode,name,rect,timeout=9,expected_xid=shell.id)
        except DesktopCommandError as exc:
            reason={30:"invalid_query",32:"window",90:"invalid_query",91:"bounds",
                    92:"gui_caret_unverified",93:"uia_focus_contradiction",94:"edit_tree_not_unique",
                    95:"editable_owner_unverified",96:"modifiers_or_focus",
                    97:"selection_unconfirmed",98:"focus_changed_during_action",
                    99:"unicode_dispatch_unconfirmed"}.get(exc.returncode,exc.kind)
            print("KAKAO_HYBRID native_search_replacement",reason,flush=True)
            # These focus-only refusals precede *all* key input. Do not
            # override an unsafe Edit, a held modifier, or ambiguous/partial
            # execution by falling back to physical typing.
            if exc.kind=="exit" and exc.returncode in {92,93}:
                if prekey_refusal is not None:
                    prekey_refusal(reason)
                return None
            _reject("search_text_unverified")
        parts=receipt.split()
        outcome=parts[0] if parts else b""
        role=int(parts[-1]) if len(parts)==3 and parts[-1].isdigit() and len(parts[-1])<=5 else -1
        if len(parts)==3 and outcome==b"search_prekey_focus":
            role=int(parts[1]) if parts[1].isdigit() and len(parts[1])<=5 else -1
            reason=parts[2]
            allowed={b"role_unavailable",b"concrete_owner_conflict",b"distinct_edit",
                     b"edit_alias_not_focused_or_writable",b"edit_alias_owner_unverified",
                     b"unrelated_role",b"wrapper_owner_unverified",b"wrapper_rect_mismatch",
                     b"virtual_pane_rect_mismatch",b"virtual_pane_edit_hit_unverified"}
            if (role==0 or 50000<=role<=50100) and reason in allowed:
                print("KAKAO_HYBRID native_search_replacement prekey_focus",
                      "role",role,reason.decode("ascii"),flush=True)
                if reason not in {b"concrete_owner_conflict",b"edit_alias_not_focused_or_writable"}:
                    if prekey_refusal is not None:
                        prekey_refusal(reason.decode("ascii"))
                    return None
                _reject("search_text_unverified")
        capability={b"value_pattern_owner_unverified",b"value_pattern_edit_not_confirmed",
                    b"value_pattern_unsupported",b"value_pattern_writability_unverified",
                    b"value_pattern_read_unavailable",b"value_pattern_already_exact",
                    b"value_pattern_native_edit_class_unverified",b"value_pattern_native_edit_owner_unverified",
                    b"value_pattern_native_edit_style_unverified",b"value_pattern_native_edit_read_unavailable"}
        if staged and len(parts)==2 and outcome==b"search_value_prekey" and parts[1] in capability:
            reason=parts[1].decode("ascii")
            print("KAKAO_HYBRID native_search_replacement prekey_value_capability",reason,flush=True)
            if prekey_refusal is not None:
                prekey_refusal(reason)
            return None
        success={b"search_input_exact",b"search_input_unconfirmed"}
        methods={b"win32_caret",b"uia_exact",b"uia_edit_alias",b"uia_ancestor",
                 b"uia_native_root_wrapper",b"uia_owned_virtual_pane"}
        detailed=(len(parts)==3 and parts[1] in methods and (role==0 or 50000<=role<=50100)
                  and (parts[1]!=b"uia_owned_virtual_pane" or role==50033))
        if staged and len(parts)==3 and parts[1] in {b"uia_value_pattern",b"native_standard_edit"}:
            detailed=role==50004
        if outcome not in success or (len(parts)!=1 and not detailed):
            print("KAKAO_HYBRID native_search_replacement invalid_receipt",flush=True)
            _reject("search_text_unverified")
        print("KAKAO_HYBRID native_search_replacement",
              "exact" if outcome==b"search_input_exact" else "value_unconfirmed",
              parts[1].decode("ascii") if detailed else "legacy",
              "role",role if detailed else 0,flush=True)
        if value_source is not None and outcome==b"search_input_exact" and detailed:
            value_source({b"uia_value_pattern":"uia_value",b"native_standard_edit":"win32_value"}
                         .get(parts[1],"native_exact"))
        return outcome==b"search_input_exact"

    def _native_read_search_value(self,shell,data,row,name,authorize):
        """Read a single proven focused Edit; the helper returns a fixed verdict."""
        caret=nav._keyboard_search_edit(data)
        if ((caret is not None and caret[1:6]!=row[1:6]) or not nav._header(data) or
                row[5]!=50004 or not 58<=row[2]<=125 or not 12<=row[4]<=48):
            return "unavailable"
        # Read-only native mode now independently checks one scoped Edit
        # even if caret/hit is unavailable (unlike any actual input action).
        x,y,_,_=data["bounds"]
        l,t,r,b=_rect(row)
        rect=",".join(map(str,(x+l,y+t,x+r,y+b)))
        self._guard_shell(shell,data)
        authorize()
        try:
            raw=_run("wine","/opt/kakao/kakao-accessibility.exe","read_search_value",name,rect,timeout=5,expected_xid=shell.id)
        except DesktopCommandError as exc:
            self._guard_shell(shell,data)
            authorize()
            # Old helper/COM capability absent is an unavailable provider,
            # not permission to use a different or unsafe field.
            if exc.kind=="exit" and exc.returncode in {30,31,92}:
                print("KAKAO_SEARCH_READ capability_unavailable",exc.returncode,flush=True)
                return "unavailable"
            print("KAKAO_SEARCH_READ failed",exc.kind,
                  exc.returncode if type(exc.returncode) is int else 0,flush=True)
            return "blocked"
        self._guard_shell(shell,data)
        authorize()
        receipts={b"search_value_read uia":"uia_value",b"search_value_read msaa":"msaa_value",
                  b"search_value_read win32":"win32_value",b"search_value_read mismatch":"mismatch",
                  b"search_value_read conflict":"mismatch",b"search_value_read unavailable":"unavailable"}
        verdict=receipts.get(raw.strip(),"blocked")
        print("KAKAO_SEARCH_READ verdict",verdict,flush=True)
        return verdict

    def _owned_search_readback(self,shell,data,edit,name,authorize,observe,*,copy_used=None):
        """Use native readback, then exact copy only from the same owned Edit."""
        if edit[10]&1536:
            return "uia_value" if edit[10]&16384 else "mismatch"
        method=self._native_read_search_value(shell,data,edit,name,authorize)
        if method!="unavailable":
            return method
        def same_owned_edit():
            frame=observe()
            self._guard_shell(shell,frame)
            items=nav._search_edits(frame)
            caret=nav._keyboard_search_edit(frame)
            authorize()
            if (not nav._header(frame) or len(items)!=1 or caret is None or
                    items[0][1:6]!=caret[1:6] or caret[1:6]!=edit[1:6]):
                _reject("search_copy_target_changed")
            if caret[10]&1536 and not caret[10]&16384:
                _reject("search_value_mismatch")
            return frame,caret
        # A caret-only wrapped Pane does not authorize physical copy keys.
        items=nav._search_edits(data)
        if len(items)!=1 or items[0][1:6]!=edit[1:6] or nav._keyboard_search_edit(data) is None:
            return "unavailable"
        if copy_used is not None:
            if copy_used[0]:
                return "unavailable"
            copy_used[0]=True
        return copy_guarded_search(self.desktop,same_owned_edit,name)

    def _late_query_readback(self,shell,data,edit,name,authorize,*,deadline):
        """Read an already-dispatched filter, without a second input or resize.

        Only a provider-unavailable caller may enter this path. A later
        authoritative empty/mismatching value is a hard veto, never OCR.
        Two stable owned Edit and result frames must agree before returning.
        """
        from app.handler.open_review import _snapshot_evidence, _equal_edit
        expected_geometry=tuple(self._guard_shell(shell,data))
        expected_bounds=tuple(data["bounds"])
        expected_edit=tuple(edit[1:6])
        previous=None
        last=data
        # Read-only samples are bounded by both a wall-clock deadline and
        # four observations; two early identical placeholder frames must not
        # prematurely end the delayed-render check.
        for attempt in range(4):
            remaining=deadline-time.monotonic()
            if remaining<1.4:
                break
            authorize()
            try:
                frame=inspect(authorize,self.desktop,target_name=name,native_context=True,
                              native_timeout=min(2.0,remaining-.9))
            except DesktopError as exc:
                # A transient repaint can be observed again; don't tolerate
                # owner, geometry or concrete value contradictions.
                if str(exc)=="accessibility_frame_changed" and attempt<3:
                    print("KAKAO_HYBRID late_query_readback frame_changing",attempt+1,flush=True)
                    continue
                raise
            if (tuple(self._guard_shell(shell,frame))!=expected_geometry or
                    tuple(frame["bounds"])!=expected_bounds):
                _reject("search_repaint_unconfirmed")
            if not nav._header(frame):
                # Use only public heading evidence; no coordinate or Name
                # guessing from the search result text.
                if not nav.visually_chat(frame,structural=True):
                    _reject("search_repaint_unconfirmed")
                frame["_verified_visual_chat"]=True
            options=[r for r in nav._search_edits(frame) if r[2]>=58 and 12<=r[4]<=48]
            caret=nav._keyboard_search_edit(frame)
            if (len(options)!=1 or tuple(options[0][1:6])!=expected_edit or
                    not nav._hit(options[0]) or (caret is not None and
                    tuple(caret[1:6])!=expected_edit)):
                _reject("search_repaint_unconfirmed")
            row=options[0]
            if row[10]&1536 and not row[10]&16384:
                print("KAKAO_HYBRID late_query_readback native_contradiction",attempt+1,flush=True)
                _reject("search_value_mismatch")
            # Native focus is not required for this read-only crop; when
            # available it may not contradict the exact owned Edit.
            last=frame
            try:
                evidence,query,_,_=_snapshot_evidence(frame)
            except NamedChatError as exc:
                if exc.code=="hybrid_result_unverified":
                    previous=None
                    print("KAKAO_HYBRID late_query_readback results_not_ready",attempt+1,flush=True)
                    continue
                raise
            if previous is not None:
                old,old_row,old_evidence,old_query=previous
                def identities(e):
                    return tuple((tuple(r[1:6]),bool(r[10]&65536)) for r in e.rows)
                if (old_evidence.heading_image==evidence.heading_image and
                        identities(old_evidence)==identities(evidence) and
                        old_evidence.image_digests==evidence.image_digests and
                        _equal_edit(old,old_row,old_query,frame,row)):
                    if row[10]&16384:
                        authorize()
                        self._guard_shell(shell,frame)
                        print("KAKAO_HYBRID late_query_readback uia",attempt+1,flush=True)
                        return frame,"uia"
                    # Both distinct OCR profiles must read exactly the same
                    # complete filter, *including* punctuation and whitespace.
                    # No title OCR, neighboring text or input replay here.
                    reads=[]
                    for language in ("kor+eng","kor"):
                        remaining=deadline-time.monotonic()
                        if remaining<.25:
                            print("KAKAO_HYBRID late_query_readback deadline",attempt+1,flush=True)
                            return frame,"unavailable"
                        lines=[r for r in _ocr(_image(frame),_rect(row),psm=7,language=language,
                                              seconds=min(1.0,remaining-.1)) if r]
                        if len(lines)!=1 or any(w.confidence<60 for w in lines[0]):
                            break
                        reads.append(_norm(" ".join(w.text for w in sorted(lines[0],key=lambda w:w.x))))
                    if reads==[_norm(name),_norm(name)]:
                        authorize()
                        self._guard_shell(shell,frame)
                        # Guard the last image as well; OCR ran outside the
                        # capture transaction and the user may have moved.
                        if not same_frame(_image(frame),_crop(self.desktop.screenshot_png(),frame["bounds"]),frame):
                            _reject("search_repaint_unconfirmed")
                        print("KAKAO_HYBRID late_query_readback exact_crop",flush=True)
                        return frame,"late_crop_exact"
                    # Provider did not expose a contradictory value: early
                    # pixels may be the placeholder. Wait for a new stable
                    # pair inside the same bound; never paste again.
                    print("KAKAO_HYBRID late_query_readback crop_not_exact",attempt+1,flush=True)
            previous=(frame,row,evidence,query)
            time.sleep(.15)
        print("KAKAO_HYBRID late_query_readback unavailable",flush=True)
        return last,"unavailable"

    def _repaint_search_readback(self,shell,data,name,authorize,observe,*,copy_used=None,request_deadline=None):
        """Repaint the same client once after a write; never enter text again."""
        try:
            authorize()
            before=self._guard_shell(shell,data)
            expected=window_maximize.Window(shell.id,shell.pid,shell.process_start,shell.title)
            mode=window_maximize.display_mode(authorize,expected=expected)
            initial=mode.get("mode")
            if (mode.get("state")!="observed" or initial not in {"normal","maximized"} or
                    mode.get("geometry",{}).get("after")!=list(before[2:])):
                _reject("search_repaint_unconfirmed")
            expected_size=list(before[2:])
            if initial=="normal":
                print("KAKAO_HYBRID search_readback_repaint maximize",flush=True)
                resized=window_maximize.display_mode(authorize,"maximize",expected=expected)
                measured=resized.get("geometry",{})
                if (resized.get("state")!="changed" or resized.get("mode")!="maximized" or
                        measured.get("before")!=expected_size or measured.get("after")==expected_size):
                    _reject("search_repaint_unconfirmed")
                expected_size=measured.get("after")
            else:
                # A readback failure does not justify discarding working
                # geometry. Restoring here strands subsequent requests in a
                # narrow Wine pane whose heading/control hits may disappear.
                print("KAKAO_HYBRID search_readback_keep_maximized",flush=True)
            time.sleep(.28)
            fresh=shell_identity(shell.id,focused=True)
            if not self._same_client(shell,fresh) or expected_size!=[fresh.width,fresh.height]:
                _reject("search_repaint_unconfirmed")

            def read():
                frame=observe()
                self._guard_shell(fresh,frame)
                if nav.main_render_missing(frame) or not nav._header(frame):
                    _reject("search_repaint_unconfirmed")
                options=[r for r in nav._search_edits(frame) if r[2]>=58]
                caret=nav._keyboard_search_edit(frame)
                if len(options)>1 or (options and caret is not None and options[0][1:6]!=caret[1:6]):
                    _reject("search_repaint_unconfirmed")
                edit=options[0] if options else caret
                if edit is None:
                    _reject("search_repaint_unconfirmed")
                return frame,edit,caret is not None

            result,edit,focused=read()
            if edit[10]&16384:
                method="uia"
            elif edit[10]&1536:
                method="mismatch"
            else:
                method="unavailable"
                if focused:
                    method=self._owned_search_readback(fresh,result,edit,name,authorize,observe,
                                                       copy_used=copy_used)
                    again,current,_=read()
                    if current[1:6]!=edit[1:6]:
                        _reject("search_repaint_unconfirmed")
                    result,edit=again,current
                if edit[10]&1536 and not edit[10]&16384:
                    method="mismatch"
                elif edit[10]&16384 and method not in {"mismatch","blocked"}:
                    method="uia"
                elif method=="unavailable":
                    # Bounded, fresh read-only observations allow delayed
                    # rendering to settle; no re-input or blind click.
                    deadline=min(time.monotonic()+6.0, request_deadline or float("inf"))
                    result,method=self._late_query_readback(fresh,result,edit,name,authorize,deadline=deadline)
                # Do not hand a stale crop/row to the caller after a reflow.
                authorize()
                self._guard_shell(fresh,result)
            print("KAKAO_HYBRID search_readback_repaint_result",method,flush=True)
            if method in {"mismatch","blocked"}:
                _reject("search_text_unverified")
            return fresh,result,method in {"uia","uia_value","msaa_value","win32_value","clipboard","late_crop_exact"}
        except (NamedChatError,DesktopError,OSError,ValueError):
            # The outer search loop may retry pre-input geometry failures.
            # It must never repeat a write because this repaint/readback failed.
            print("KAKAO_HYBRID search_readback_repaint_result", "not_confirmed",flush=True)
            _reject("search_text_unverified")

    def _prepare_search_once(self,shell,name,*,authorize,strict=False,require_exact_query=False,
                             recover_query_paint=False,on_dispatch=lambda:None):
        tab_trace=[]
        copy_used=[False]
        request_deadline=time.monotonic()+24.0

        def log_tab_failure(reason):
            print("KAKAO_CHAT_TAB_DIAG "+json.dumps(
                {"reason":reason,"strict":strict,"frames":tab_trace},
                ensure_ascii=False,separators=(",",":")),flush=True)

        def snapshot():
            data=self._observe(authorize,name)
            # Wine sometimes omits the Chats heading element on a maximized
            # pane. Verify only the public heading in the just-captured frame.
            # No click point, room name or query is inferred from this proof.
            if not strict and data["bounds"][2]>=720 and not nav._header(data):
                nav.record_chat_tab(tab_trace,"wide_heading_probe",data)
                probes=tab_trace[-1]["visual"]=[]
                if nav.visually_chat(data,probes=probes,structural=True):
                    data={**data,"_verified_visual_chat":True}
                    print("KAKAO_HYBRID chats_heading_verified_in_frame",flush=True)
            return data

        recovery=nav.MainRenderRecovery(shell,authorize,snapshot)
        returning_from_room=False
        room_reflow_used=False

        def public_main_ready(frame):
            if nav.main_render_missing(frame):
                return False
            if nav._header(frame):
                return nav.visually_chat(frame,structural=True) or frame.get("_verified_visual_chat") is True
            img=_image(frame)
            x,y,_,_=frame["bounds"]
            heading=AutoSelfRoom.header(Frame(img,x,y))
            return bool(heading and heading[0]=="친구")

        def recover_returned_main(reason,*,explicit_preparation=False,white=False):
            nonlocal shell,room_reflow_used,recovery
            if room_reflow_used or (not returning_from_room and not explicit_preparation):
                _reject("main_reactivation_render_unverified")
            room_reflow_used=True
            authorize()
            before=self._guard_shell(shell)
            chosen=window_maximize.Window(shell.id,shell.pid,shell.process_start,shell.title)
            result=window_maximize.display_mode(authorize,"maximize",expected=chosen)
            measured=result.get("geometry",{})
            state=result.get("state")
            if (result.get("mode")!="maximized" or state not in {"changed","unchanged"} or
                    measured.get("before")!=list(before[2:]) or not measured.get("after") or
                    (measured.get("before")==measured.get("after"))!=(state=="unchanged")):
                _reject("main_reactivation_render_unverified")
            if state=="unchanged" and white:
                # The same-window shortcut proves both resize edges and
                # returns to the original maximized geometry before use.
                window_maximize.repaint_shortcut(authorize,chosen)
            time.sleep(.30)
            fresh=shell_identity(shell.id,focused=True)
            after=_geometry(fresh)
            if (not self._same_client(fresh,shell) or measured.get("after")!=list(after[2:]) or
                    (state=="unchanged" and after!=before)):
                _reject("task_window_changed")
            shell=fresh
            try:
                result=snapshot()
                self._guard_shell(shell,result)
            except DesktopError as exc:
                # The measured alternate size has already been applied.
                # Don't return a geometry code that restarts the outer search.
                raise NamedChatError("main_reactivation_render_unverified",409) from exc
            if not public_main_ready(result):
                _reject("main_reactivation_render_unverified")
            recovery=nav.MainRenderRecovery(shell,authorize,snapshot)
            recovery.used=True  # only one measured resize in this recovery
            print("KAKAO_HYBRID main_reactivation recovered",reason,after[2:],flush=True)
            return result

        def narrow_main_needs_preparation(frame):
            if not recover_query_paint or strict or frame["bounds"][2]>=720:
                return False
            if nav.main_render_missing(frame):
                return True
            if nav._header(frame):
                if nav._search_edit(frame):
                    return False
                try:
                    nav.target(frame,"search_button",visual=False)
                    return False
                except nav.NavigationError:
                    return True
            # The narrow public Friends heading can make a confirmed,
            # independently owned tab actionable without maximizing.
            # Visible Chats pixels alone never authorize a click or a key.
            img=_image(frame)
            x,y,_,_=frame["bounds"]
            heading=AutoSelfRoom.header(Frame(img,x,y))
            if heading and heading[0]=="친구":
                try:
                    nav.target(frame,"chat_tab",visual=False)
                    return False
                except nav.NavigationError:
                    pass
            return True

        def recover():
            nonlocal shell
            frame=recovery()
            if frame is not None:
                shell=recovery.shell
                self._guard_shell(shell,frame)
            return frame

        def require_rendered_client(frame):
            if nav.main_render_missing(frame):
                frame=recover()
                if frame is None or nav.main_render_missing(frame):
                    _reject("main_render_unconfirmed")
            return frame

        with phase(Phase.ACTIVATE_CLIENT):
            authorize()
            if recover_query_paint and not strict:
                try:
                    previous=current_focus()
                except DesktopError:
                    previous=None
                if (previous is not None and previous.window!=shell.id and
                        (previous.pid,previous.process_start)==(shell.pid,shell.process_start)):
                    assert_unique_room(previous.title,previous)
                    returning_from_room=True
            self.native.activate(shell,authorize=authorize)
            if recover_query_paint and not strict:
                def same_active_main():
                    authorize()
                    self._guard_shell(shell)
                raised=self.desktop.raise_active_window(shell.id,guard=same_active_main)
                print("KAKAO_HYBRID main_raise",bool(raised),flush=True)
            try:
                data=snapshot()
            except DesktopError as exc:
                if str(exc)!="accessibility_frame_changed":
                    raise
                if recover_query_paint and not strict and shell.width<720:
                    data=recover_returned_main("narrow_frame_changed",explicit_preparation=True)
                elif returning_from_room:
                    data=recover_returned_main("frame_changed")
                else:
                    raise
            self._guard_shell(shell,data)
            if narrow_main_needs_preparation(data):
                data=recover_returned_main("narrow_controls_unverified",explicit_preparation=True,
                                           white=nav.main_render_missing(data))
            elif returning_from_room and not public_main_ready(data):
                data=recover_returned_main("main_surface_unverified",white=nav.main_render_missing(data))
            data=require_rendered_client(data)
            nav.record_chat_tab(tab_trace,"activated",data)

        def verify_chat_view(data,*,allow_recovery=True):
            if strict:
                return data,nav._header(data) and not nav.main_render_missing(data)
            return nav._refresh_logical_chat(data,shell,authorize,self.desktop,
                observer=snapshot,trace=tab_trace,recovery=recover if allow_recovery else (lambda:None))

        with phase(Phase.UIA_TAB):
            # Friends and Chats have different search boxes. Never send a
            # search shortcut or query until the Chats view is confirmed.
            data,rendered=verify_chat_view(data)
            if recovery.failed:
                _reject("main_render_unconfirmed")
            last_probes=tab_trace[-1].get("visual",[])
            shows_friends=any(p["result"]=="친구" for p in last_probes)
            if not rendered and (not nav._header(data) or shows_friends):
                try:
                    r=nav.target(data,"chat_tab")
                except nav.NavigationError:
                    log_tab_failure("chat_tab_target_unverified")
                    _reject("hybrid_chat_header_unverified")
                # All attempts remain the same authorized public Chats tab.
                # Never repeat a search input, a result click, or a message.
                tab_geometry=self._guard_shell(shell,data)
                tab_shell=shell
                tab_bounds=tuple(data["bounds"])
                signature=tuple(r[1:6])
                attempts=0
                retry_started=None
                def same_tab_window():
                    authorize()
                    if shell!=tab_shell or self._guard_shell(tab_shell)!=tab_geometry:
                        _reject("hybrid_window_geometry_changed")
                def mark_tab_dispatch():
                    tab_retry.record_dispatch()
                    on_dispatch()
                class LateTabSelected(DesktopError):
                    pass
                def retry_observe():
                    # A newly rendered target during neutral pointer motion
                    # is not a reason to click again. Revalidate the exact
                    # named target and the current public heading again.
                    current=inspect(authorize,self.desktop,include_names=True,native_context=True,native_timeout=6)
                    same_tab_window()
                    tab_retry.same_named_target(current,"chats",signature,tab_shell,tab_geometry,tab_bounds)
                    state=nav.public_tab_view(current)
                    if state=="chats":
                        raise LateTabSelected()
                    if state!="friends":
                        _reject("hybrid_chat_header_unverified")
                    return current
                while True:
                    headings_before=bool(nav._heading_candidates(data))
                    nav.record_chat_tab(tab_trace,"tab_target",data)
                    tab_trace[-1]["selected_row"]=r[0]
                    tab_trace[-1]["attempt"]=attempts+1
                    try:
                        clicked=self._click_main(shell,data,r,authorize,on_dispatch=mark_tab_dispatch,
                                                 observe=retry_observe if attempts else snapshot)
                    except LateTabSelected:
                        data=snapshot()
                        data,rendered=verify_chat_view(data,allow_recovery=False)
                        break
                    attempts+=1
                    returned_at=time.monotonic()
                    if isinstance(clicked,tuple):
                        tab_trace[-1]["screen_point"]=clicked
                        print("KAKAO_NAV_POINT chat_tab",data["bounds"],r[1:5],clicked,flush=True)
                    time.sleep(.5)
                    data=snapshot()
                    nav.record_chat_tab(tab_trace,"after_tab_click",data)
                    needs_recovery=(not nav._header(data) and not headings_before and
                                    bool(nav._heading_candidates(data)))
                    blank=nav.main_render_missing(data)
                    if needs_recovery or blank:
                        refreshed=recover() if blank else snapshot()
                        if refreshed is not None:
                            data=refreshed
                            nav.record_chat_tab(tab_trace,"after_tab_render_recovery",data)
                        if blank and (refreshed is None or nav.main_render_missing(data)):
                            _reject("main_render_unconfirmed")
                    data,rendered=verify_chat_view(data,allow_recovery=not (needs_recovery or blank))
                    if recovery.failed:
                        _reject("main_render_unconfirmed")
                    if strict and needs_recovery and rendered:
                        rendered=any(row[6] or (row[10]&64) for row in nav._header_rows(data))
                    if rendered and nav._header(data):
                        print("KAKAO_HYBRID chat_tab_verified after_tab_click",attempts,flush=True)
                        break
                    # Strict UIA requests never add OCR. For ordinary search,
                    # only a positively rendered Friends header permits waiting.
                    if strict or blank or shell!=tab_shell or self._guard_shell(tab_shell)!=tab_geometry:
                        break
                    observed=nav.public_tab_view(data)
                    if observed!="friends":
                        break
                    if retry_started is None:
                        retry_started=time.monotonic()
                    if not tab_retry.wait_for_retry("chats",attempts,returned_at,observed,same_tab_window):
                        break
                    try:
                        fresh=inspect(authorize,self.desktop,include_names=True,native_context=True,native_timeout=6)
                        same_tab_window()
                        selected=tab_retry.same_named_target(fresh,"chats",signature,tab_shell,tab_geometry,tab_bounds)
                        observed=nav.public_tab_view(fresh)
                    except (DesktopError,OSError,ValueError):
                        break
                    print("KAKAO_TAB_RETRY","chats","hybrid_fresh_view",observed,flush=True)
                    if observed=="chats":
                        data=snapshot()
                        data,rendered=verify_chat_view(data,allow_recovery=False)
                        break
                    if observed!="friends":
                        break
                    data,r=fresh,selected
                if retry_started is not None:
                    # Waiting and tab-only reproof must not consume the
                    # original independent budget for later search readback.
                    request_deadline+=time.monotonic()-retry_started
                print("KAKAO_TAB_RETRY","chats","hybrid_finished",attempts,"verified",bool(rendered and nav._header(data)),flush=True)
            if not rendered or not nav._header(data):
                print("KAKAO_HYBRID search_blocked header",len(nav._header_rows(data)),rendered,flush=True)
                log_tab_failure("chat_header_unverified")
                _reject("hybrid_chat_header_unverified")
        def keyboard_edit(frame):
            return None if strict else nav._keyboard_search_edit(frame)

        with phase(Phase.FIND_SEARCH_FIELD):
            search_activated=False
            # Unlike a message composer, search text is a disposable filter.
            # The exact owned UIA Edit is sufficient to replace the old query.
            # No OCR of a pale placeholder is required. Never do this in a room.
            if not nav._search_edit(data) and keyboard_edit(data) is None:
                if strict or data["bounds"][2]>=720:
                    # On a wide Wine window the toolbar button may have a
                    # different root under its center. Use the existing native
                    # keyboard action only on the freshly verified Chats client.
                    authorize()
                    self._guard_shell(shell,data)
                    on_dispatch()
                    self.native.shortcut(shell)
                    print("KAKAO_HYBRID search_shortcut verified_chat_window",flush=True)
                else:
                    try:
                        button=nav.target(data,"search_button")
                    except nav.NavigationError:
                        self._guard_shell(shell,data)
                        on_dispatch()
                        self.native.shortcut(shell)
                        print("KAKAO_HYBRID search_shortcut toolbar_unverified",flush=True)
                    else:
                        self._click_main(shell,data,button,authorize,on_dispatch=on_dispatch,observe=snapshot)
                search_activated=True
                time.sleep(.45)
                data=snapshot()
            recovery_allowed=search_activated and recover_query_paint and not strict
            if not recovery_allowed:
                data=require_rendered_client(data)
            blank=nav.main_render_missing(data)
            owned=not blank and nav._search_edit(data)
            keyboard=keyboard_edit(data) if not blank else None
            if recovery_allowed and not owned and keyboard is None:
                # The public heading can stay painted while the activated
                # search filter never appears. Do not accept the y~=33 title
                # overlap, replay activation, or go on from a narrow frame.
                time.sleep(.35)
                data=snapshot()
                self._guard_shell(shell,data)
                data,rendered=verify_chat_view(data,allow_recovery=False)
                before=self._guard_shell(shell,data)
                owned=rendered and nav._search_edit(data)
                keyboard=keyboard_edit(data) if rendered else None
                if (not owned and keyboard is None and (rendered or nav.main_render_missing(data)) and
                        nav.search_activation_needs_redraw(data)):
                    nav.record_chat_tab(tab_trace,"search_edit_before_resize",data)
                    recovery.used=True  # no second resize cycle in this request
                    def observe_search(fresh,size):
                        frame=snapshot()
                        if self._guard_shell(fresh,frame)!=size:
                            _reject("hybrid_window_geometry_changed")
                        return frame
                    def field_state(frame):
                        if nav.main_render_missing(frame):
                            return "blank"
                        caret=keyboard_edit(frame)
                        if not nav._header(frame) or not (
                                frame.get("_verified_visual_chat") is True or
                                nav.visually_chat(frame,structural=True)):
                            x,y,_,_=frame["bounds"]
                            heading=AutoSelfRoom.header(Frame(_image(frame),x,y))
                            if heading and heading[0]=="친구":
                                return "different_view"
                            return "caret_view_unconfirmed" if caret is not None else "view_unconfirmed"
                        edits=nav._search_edits(frame)
                        if len(edits)>1 or (edits and caret is not None and edits[0][1:6]!=caret[1:6]):
                            return "focus_missing"
                        if caret is not None:
                            return "focused"
                        return "owned_unfocused" if len(edits)==1 else "focus_missing"
                    def receipt(code):
                        print("KAKAO_HYBRID search_activation_repaint",code,flush=True)
                    try:
                        shell,_,data,state=nav.recover_activated_search(
                            shell,before,authorize,observe_search,field_state,receipt)
                    except (NamedChatError,DesktopError,OSError,ValueError) as exc:
                        log_tab_failure("search_edit_resize_unconfirmed")
                        raise NamedChatError("hybrid_search_field_unverified",409) from exc
                    nav.record_chat_tab(tab_trace,"search_edit_after_resize",data)
                    owned=state in {"focused","owned_unfocused"} and nav._search_edit(data)
                    keyboard=keyboard_edit(data) if state=="focused" else None
                    print("KAKAO_HYBRID search_edit_resize_verified",bool(owned or keyboard is not None),flush=True)
            if not nav._header(data) or (not owned and keyboard is None):
                print("KAKAO_HYBRID search_blocked edit",len(nav._header_rows(data)),len(nav._search_edits(data)),flush=True)
                nav.record_chat_tab(tab_trace,"search_edit_unverified",data)
                log_tab_failure("search_edit_unverified")
                _reject("strict_uia_search_unverified" if strict else "hybrid_search_field_unverified")
            row=nav.target(data,"query_self") if owned else keyboard
        owned_fallback=False
        if keyboard is not None:
            with phase(Phase.ENTER_QUERY):
                if keyboard[1:6]!=row[1:6]:
                    _reject("hybrid_search_field_unverified")

                def focused_search(*,require_caret):
                    checked=snapshot()
                    caret=nav._keyboard_search_edit(checked)
                    current=caret
                    if current is None and not require_caret:
                        edits=nav._search_edits(checked)
                        current=edits[0] if len(edits)==1 else None
                    if (current is None or current[1:6]!=row[1:6] or not nav._header(checked)):
                        _reject("hybrid_search_field_unverified")
                    self._guard_shell(shell,checked)
                    return checked,current,caret is not None

                def strong_caret_edit(frame,candidate):
                    owned_edits=nav._search_edits(frame)
                    native_caret=nav._keyboard_search_edit(frame)
                    return (len(owned_edits)==1 and nav._hit(owned_edits[0]) and
                            native_caret is not None and
                            owned_edits[0][1:6]==native_caret[1:6]==candidate[1:6])

                checked,edit,_=focused_search(require_caret=True)
                clipboard_first=strong_caret_edit(checked,edit)
                if clipboard_first:
                    # Choose the transport before *any* native key dispatch.
                    # Actual caret focus and the separately owned hit must
                    # still describe this same Edit after clipboard staging
                    # and after select-all. A lost proof cannot lead to paste.
                    print("KAKAO_HYBRID search_transport clipboard_owned_caret",flush=True)
                    try:
                        with temporary_clipboard(name.encode("utf-8")):
                            staged,current,_=focused_search(require_caret=True)
                            if not strong_caret_edit(staged,current):
                                _reject("search_text_unverified")
                            on_dispatch()
                            self.desktop.press("ctrl+a")
                            selected,current,_=focused_search(require_caret=True)
                            if not strong_caret_edit(selected,current):
                                _reject("search_text_unverified")
                            self.desktop.press("ctrl+v")
                            # Wine requests the X selection asynchronously. Keep
                            # xclip alive through the same settling interval as
                            # the established owned-click search. Do not copy
                            # here: the exact readback replaces the X selection.
                            time.sleep(.75)
                        print("KAKAO_HYBRID search_transport clipboard_settled",flush=True)
                    except (NamedChatError,DesktopError):
                        # Do not switch to native input or retry a physical
                        # action after selection/paste may have started.
                        print("KAKAO_HYBRID search_transport clipboard_not_verified",flush=True)
                        _reject("search_text_unverified")
                    exact=False  # A successful key call is not value proof.
                else:
                    on_dispatch()
                    exact=self._native_replace_search(shell,checked,edit,name,authorize)
                if exact is None:
                    # A definite pre-key rejection is not an ambiguous
                    # dispatch. Re-read current ownership instead of reusing
                    # the weak caret or trusting the previous rectangle.
                    data=snapshot()
                    self._guard_shell(shell,data)
                    strong=nav._search_edits(data)
                    if not strong and nav._header(data):
                        data=require_rendered_client(data) if nav.main_render_missing(data) else snapshot()
                        self._guard_shell(shell,data)
                        strong=nav._search_edits(data)
                        print("KAKAO_HYBRID native_search_fallback reobserved",
                              "owned_edits",len(strong),flush=True)
                    if (len(strong)!=1 or not nav._header(data) or not nav._hit(strong[0]) or
                            strong[0][1:6]!=edit[1:6]):
                        print("KAKAO_HYBRID native_search_fallback blocked_no_owned_edit",flush=True)
                        _reject("search_text_unverified")
                    row=strong[0]
                    owned_fallback=True
                    print("KAKAO_HYBRID native_search_fallback verified_owned_edit",flush=True)
                else:
                    try:
                        if not clipboard_first:
                            time.sleep(.65)
                        result,current,still_focused=focused_search(require_caret=False)
                        if current[10]&1024 and not current[10]&16384:
                            if recover_query_paint:
                                _reject("search_value_mismatch")
                            exact=False  # fresh UIA explicitly disagrees
                        exact=exact or bool(current[10]&16384)
                        if not exact and still_focused and not strict:
                            if recover_query_paint:
                                method=self._owned_search_readback(shell,result,current,name,authorize,snapshot,
                                                                   copy_used=copy_used)
                                if method in {"mismatch","blocked"}:
                                    _reject("search_text_unverified")
                                exact=method in {"uia_value","msaa_value","win32_value","clipboard"}
                            else:
                                try:
                                    self.native.verify_query(shell,name)
                                except DesktopError:
                                    pass
                                else:
                                    exact=True
                            result,current,_=focused_search(require_caret=False)
                            if current[10]&1024 and not current[10]&16384:
                                if recover_query_paint:
                                    _reject("search_value_mismatch")
                                exact=False
                    except (NamedChatError,DesktopError):
                        # A geometry/focus failure after possible input must not
                        # rerun query replacement against a new desktop state.
                        _reject("hybrid_search_field_unverified")
                    if not exact and recover_query_paint and not strict:
                        shell,result,exact=self._repaint_search_readback(shell,result,name,authorize,snapshot,
                                                                        copy_used=copy_used,request_deadline=request_deadline)
                    elif nav.main_render_missing(result):
                        # Recover and re-read ownership/value only. No search write is replayed.
                        result=require_rendered_client(result)
                        exact=bool(nav.target(result,"query_self")[10]&16384)
                    print("KAKAO_HYBRID query_verified",exact,
                          "clipboard_owned_caret" if clipboard_first else "native_search_caret",flush=True)
                    if not exact and not require_exact_query:
                        _reject("search_text_unverified")
                    return shell,result,exact
        owned_input_started=False
        def enter_owned(data,row):
            nonlocal owned_input_started
            with phase(Phase.ENTER_QUERY):
                if owned_fallback:
                    print("KAKAO_HYBRID native_search_fallback pointer_attempt",flush=True)
                clicked=self._click_main(shell,data,row,authorize,on_dispatch=on_dispatch,observe=snapshot)
                owned_input_started=True
                if owned_fallback:
                    print("KAKAO_HYBRID native_search_fallback pointer_checked",flush=True)
                if isinstance(clicked,tuple):
                    print("KAKAO_NAV_POINT search_edit",data["bounds"],row[1:5],clicked,flush=True)
                self._guard_shell(shell,data)
                def keep_search_focus():
                    checked=snapshot()
                    current=nav._keyboard_search_edit(checked)
                    owned=nav._search_edits(checked)
                    self._guard_shell(shell,checked)
                    authorize()
                    if (not nav._header(checked) or current is None or
                            len(owned)!=1 or owned[0][1:6]!=row[1:6] or current[1:6]!=row[1:6]):
                        _reject("search_copy_target_changed")
                    return checked,current
                if recover_query_paint and not strict:
                    keep_search_focus()
                self.desktop.press("ctrl+a")
                with temporary_clipboard(name.encode("utf-8")):
                    self._guard_shell(shell,data)
                    if recover_query_paint and not strict:
                        keep_search_focus()
                    self.desktop.press("ctrl+v")
                    if owned_fallback:
                        print("KAKAO_HYBRID native_search_fallback paste_issued",flush=True)
                    time.sleep(.75)
                self._guard_shell(shell,data)
                copied=False
                if recover_query_paint and not strict:
                    checked,edit=keep_search_focus()
                    method=self._owned_search_readback(shell,checked,edit,name,authorize,snapshot,copy_used=copy_used)
                    if method in {"mismatch","blocked"}:
                        _reject("search_text_unverified")
                    copied=method in {"uia_value","msaa_value","win32_value","clipboard"}
                elif not strict:
                    try:
                        self.native.verify_query(shell,name)
                        copied=True
                    except DesktopError:
                        pass  # A fixed OCR check follows; never retype.
                try:
                    data=snapshot()
                    if recover_query_paint and not strict and nav.main_render_missing(data):
                        return self._repaint_search_readback(shell,data,name,authorize,snapshot,copy_used=copy_used,
                                                             request_deadline=request_deadline)
                    data=require_rendered_client(data)
                except (NamedChatError,DesktopError) as exc:
                    if recover_query_paint:
                        _reject("search_text_unverified")
                    raise
                if not nav._header(data) or not nav._search_edit(data):
                    _reject("hybrid_control_unverified")
                self._guard_shell(shell,data)
                value_flags=nav.target(data,"query_self")[10]
                query_uia=bool(value_flags&16384)
                if recover_query_paint and not strict and value_flags&1536 and not query_uia:
                    _reject("search_value_mismatch")
                search_reads=set() if strict or require_exact_query or query_uia or copied else _ocr_names(_image(data),_rect(nav.target(data,"query_self")))
                query_verified=query_uia or copied or any(_name_match(t,name) for t in search_reads)
                if not query_verified and recover_query_paint and not strict:
                    return self._repaint_search_readback(shell,data,name,authorize,snapshot,copy_used=copy_used,
                                                             request_deadline=request_deadline)
                print("KAKAO_HYBRID query_verified",query_verified,"uia",query_uia,flush=True)
            return shell,data,query_verified

        try:
            return enter_owned(data,row)
        except (NamedChatError,DesktopError) as exc:
            if owned_fallback:
                if isinstance(exc,NamedChatError):
                    detail=exc.code
                elif isinstance(exc,DesktopCommandError):
                    detail=exc.kind
                else:
                    detail=type(exc).__name__
                print("KAKAO_HYBRID native_search_fallback blocked",detail,flush=True)
                # The fallback's physical click/paste may have run. Do not
                # let prepare_search's geometry retry repeat that action.
                _reject("search_text_unverified")
            if recover_query_paint or owned_input_started:
                _reject("search_text_unverified")
            raise

    def open_uia(self,name,*,authorize,before_search=None,open_only=False):
        """UIA-only automatic room open; never re-enter a dispatched query."""
        options={"before_search":before_search} if before_search is not None else {}
        if open_only:
            options["open_only"]=True
        shell,data,verified=self.prepare_search_uia(name,authorize=authorize,
                                                    allow_existing_result=True,**options)
        if not verified:
            _reject("search_text_unverified")
        if data.get("_query_list_proof") is not None:
            row=_uia_result_choice(data)
            if row is None:
                _reject("hybrid_result_unverified")
            data={**data,"_uia_exact_result":tuple(row[1:6])}
            return self.select_open(shell,data,row,name,authorize=authorize)
        # Exact Value-only query can still select a current exact result.
        # One fresh same-capture Name list, no screenshot or tree geometry join.
        from app.uia.automatic_navigation import ActiveMain
        active=ActiveMain(shell,authorize,self.desktop)
        active._check_identity(data.get("_native_identity"))
        for attempt in range(3):
            self._guard_shell(active.shell)
            observed=active._named_search(name)
            selected=active.existing_result(name,observed,
                         **({"open_only":True} if open_only else {})) if observed is not None else None
            if selected is not None:
                row=_uia_result_choice(selected)
                if row is None:
                    _reject("hybrid_result_unverified")
                selected={**selected,"_uia_exact_result":tuple(row[1:6])}
                return self.select_open(active.shell,selected,row,name,authorize=authorize)
            entries=observed[2] if observed is not None else None
            missing=entries is None or not entries or any(state=="unknown" for _,state in entries)
            reason="name_unavailable" if missing else "no_exact_title"
            print("KAKAO_SEARCH_REFRESH existing_value_read_unconfirmed",attempt+1,reason,flush=True)
            if attempt==2:
                break
            if attempt==0:
                # The already exact Edit Value is not proof the list has
                # caught up. Use the same observed public tab recovery,
                # without entering the search text a second time.
                active.refresh_query_tabs()
            elif missing and active.resizes<2:
                active.resizes+=1
                active.repaint()
            else:
                time.sleep(.35)
        _reject("hybrid_result_unverified")

    def _uia_result_action_guard(self,shell,data,row,authorize,name):
        """No screenshot coincidence or other-row hit ownership as click proof."""
        def check(point=None,*,final=False):
            authorize()
            self._guard_shell(shell,data)
            if final:
                # Fresh actual query and actual Name of the uniquely selected
                # result, in the same active window at the same rectangle.
                # No second click/resize/retype if this last proof is missing.
                proof=data.get("_query_list_proof")
                options={"list_proof":proof} if proof is not None else {}
                fresh=self.verify_search_uia(shell,name,authorize=authorize,recover=False,**options)
                if "_open_result_names" not in fresh:
                    fresh=self._read_open_result_names(shell,fresh,name,authorize,
                                                      required=True,native_only=True)
                chosen=_uia_result_choice(fresh)
                if chosen is None or chosen[1:6]!=row[1:6]:
                    _reject("hybrid_result_unverified")
                self._guard_shell(shell,fresh)
            self._guard_shell(shell,data)
            if point is not None and confirm_pointer(point,shell.id,
                      observe=lambda:_pointer_path(require_idle=True)) is not None:
                _reject("hybrid_control_unverified")
            return final  # Existing final dispatch re-probes the Win32 hit.
        return check

    def open(self,name,*,authorize,before_search=None,recover_query_paint=False):
        options={"before_search":before_search} if before_search is not None else {}
        if recover_query_paint:
            options["recover_query_paint"]=True
        shell,data,query_verified=self.prepare_search(name,authorize=authorize,**options)
        if recover_query_paint and not query_verified:
            _reject("search_text_unverified")
        # The explicit web Open flow already verified the query. Read the
        # actual scoped list Names first; only unavailable/ambiguous titles
        # fall back to the historical localized OCR. This does not modify
        # the strict send or accessibility-only exact-title contract.
        if recover_query_paint:
            data=self._read_open_result_names(shell,data,name,authorize)
        row=_row(data,name)
        data,row=self._park_exact_result(shell,data,row,name,authorize)
        return self.select_open(shell,data,row,name,authorize=authorize)

    def _park_exact_result(self,shell,data,row,name,authorize,*,strict=False):
        from app.desktop.pointer_neutral import park_from_rail
        from app.handler.open_review import _snapshot_evidence, _same_evidence
        x,y,_,_=data["bounds"]
        point=(x+row[1]+min(row[3]//4,81),y+row[2]+min(row[4]//3,22))
        def guard():
            authorize()
            self._guard_shell(shell,data)
        def idle_pointer():
            return _pointer_path(require_idle=True)
        parked=park_from_rail(data,shell.id,point,guard=guard,observe=idle_pointer,
                              move=_run,capture=self.desktop.screenshot_png)
        if parked is None:
            return data,row
        # The query and every candidate's bounded title crop must remain
        # exactly the same. Retain the strict UIA-only route when requested.
        before,_,_,_=_snapshot_evidence(data,authorized_recheck=True)
        fresh=self._observe(authorize,name)
        self._guard_shell(shell,fresh)
        after,_,_,rows=_snapshot_evidence(fresh,authorized_recheck=True)
        if (not _same_evidence(before,after) or
                confirm_pointer(parked,shell.id,observe=idle_pointer) is not None):
            _reject("hybrid_frame_changed")
        if strict:
            candidates=[r for r in rows if r[10]&65536]
            if len(rows)!=1 or len(candidates)!=1:
                _reject("strict_uia_room_unverified")
            selected=candidates[0]
        else:
            fresh=self._recheck_open_result_names(shell,data,fresh,row,name,authorize)
            selected=_row(fresh,name)
        if selected[1:6]!=row[1:6]:
            _reject("hybrid_result_unverified")
        print("KAKAO_HYBRID neutral_result_rechecked",len(rows),flush=True)
        return fresh,selected

    def open_accessibility(self,name,*,authorize):
        shell,data,query_verified=self.prepare_search(name,authorize=authorize,strict=True)
        candidates=result_rows(data)
        exact=[r for r in candidates if r[10]&65536]
        print("KAKAO_STRICT_UIA result_rows",len(candidates),"exact",len(exact),"query",query_verified,flush=True)
        # A unique UIA exact result and exact native title independently prove
        # the target, even when Wine does not expose the search input value.
        if len(candidates)!=1 or len(exact)!=1:
            _reject("strict_uia_room_unverified")
        data,row=self._park_exact_result(shell,data,exact[0],name,authorize,strict=True)
        return self.select_open(shell,data,row,name,authorize=authorize)

    def select_open(self,shell,data,row,name,*,authorize,direct_only=False,selection_guard=None):
        from app.uia.automatic_navigation import FilteredListProof
        proof=data.get("_query_list_proof")
        favorite=isinstance(proof,FilteredListProof) and proof.favorite_filtered
        recent=isinstance(proof,FilteredListProof) and proof.recent_panel
        if (("_favorite_search_edit" in data and not favorite) or
                (favorite and recent) or
                ((favorite or recent) and (proof.name!=name or direct_only or not callable(selection_guard))) or
                (recent and (not proof.existing or proof.unread_candidates))):
            _reject("hybrid_result_unverified")
        native_tag="KAKAO_APP_FAVORITE_NATIVE" if favorite else "KAKAO_APP_RECENT_NATIVE"
        with phase(Phase.SELECT_ROOM):
            if row not in result_rows(data):
                _reject("hybrid_result_unverified")
            # A fresh, verified search selection is required even for an
            # existing window. Duplicate native titles remain a hard block.
            prior=None
            try:
                prior=_unique_candidate(name)
            except RoomTargetError as exc:
                if exc.code!="room_not_found":
                    raise
            if favorite or recent:
                from app.uia.favorite_search import dispatch_open, dispatch_recent_open
                def exact_guard():
                    authorize()
                    self._guard_shell(shell,data)
                    selection_guard()
                    self._guard_shell(shell,data)
                if recent:
                    dispatch_recent_open(shell,data,row,exact_guard)
                else:
                    dispatch_open(shell,data,row,exact_guard)
            elif direct_only:
                self._invoke_reviewed_result(shell,data,row,authorize)
            else:
                self._click_verified_result(shell,data,row,authorize,name=name,**({"selection_guard":selection_guard} if selection_guard is not None else {}))
        with phase(Phase.VERIFY_NEW_WINDOW):
            from app.handler.favorite_request import bounded_room_timeout
            deadline=time.monotonic()+bounded_room_timeout(4)
            while time.monotonic()<deadline:
                authorize()
                try:
                    focus=verified_new_foreground(name)
                except RoomTargetError as exc:
                    if exc.code!="room_not_found":
                        raise
                else:
                    if (focus.title!=name or focus.window==shell.id or
                            (focus.pid,focus.process_start)!=(shell.pid,shell.process_start)):
                        _reject("hybrid_window_unverified")
                    if prior is not None and prior!=focus:
                        _reject("hybrid_window_unverified")
                    self._guard_room(focus,authorize)
                    if favorite or recent:
                        print(native_tag,"row_open_room_foreground_verified",flush=True)
                    return focus
                time.sleep(.15)
            if favorite or recent:
                print(native_tag,"row_open_room_foreground_unverified",flush=True)
            _reject("direct_uia_open_unconfirmed" if direct_only else "hybrid_window_unverified")

    def _invoke_reviewed_result(self,shell,data,row,authorize):
        # The caller already consumed a one-use visually confirmed review.
        # Use only the matching freshly enumerated UIA row, never a pointer.
        if result_rows(data)!=[row]:
            _reject("direct_uia_row_unverified")
        authorize()
        self._guard_shell(shell,data)
        x,y,w,h=row[1:5]
        ox,oy,_,_=data["bounds"]
        if not same_frame(_image(data),_crop(self.desktop.screenshot_png(),data["bounds"]),data):
            _reject("open_review_frame_changed")
        self._guard_shell(shell,data)
        spec=f"{ox+x},{oy+y},{w},{h},{row[5]}"
        try:
            raw=_run("wine","/opt/kakao/kakao-accessibility.exe","direct_reviewed_open","채팅",spec,timeout=8,expected_xid=shell.id)
        except (DesktopError,OSError):
            print("KAKAO_UIA_DIRECT helper_unconfirmed",flush=True)
            _reject("direct_uia_open_unconfirmed")
        lines=raw.decode("ascii",errors="replace").strip().splitlines()
        import re
        if len(lines)==1 and lines[0]=="row_unverified":
            print("KAKAO_UIA_DIRECT row_unverified",flush=True)
            _reject("direct_uia_row_unverified")
        if (len(lines)!=2 or not re.fullmatch(r"patterns [0-7] owner [01] ready [01]",lines[0]) or
                lines[1] not in {"ownership_unverified","unsupported","invoke_dispatched","invoke_failed",
                    "selection_dispatched","selection_failed","legacy_dispatched","legacy_failed"}):
            _reject("direct_uia_open_unconfirmed")
        print("KAKAO_UIA_DIRECT",*lines,flush=True)
        if lines[1]=="unsupported":
            _reject("direct_uia_unsupported")
        if lines[1]=="ownership_unverified":
            _reject("direct_uia_ownership_unverified")
        if not lines[1].endswith("_dispatched"):
            _reject("direct_uia_open_unconfirmed")
        # Do not retry or fall back to coordinates even when action fails to open.

    def select_open_for_emoji_review(self,shell,data,row,name,*,authorize):
        # This entry point is only consumed by an explicit one-use Open
        # Review. Named sending must continue to use the exact selector above.
        from app.handler.room_title import emoji_review_title_matches
        with phase(Phase.SELECT_ROOM):
            rows=result_rows(data)
            if len(rows)!=1 or row!=rows[0]:
                _reject("open_review_emoji_ambiguous")
            self._click_verified_result(shell,data,row,authorize)
        with phase(Phase.VERIFY_NEW_WINDOW):
            deadline=time.monotonic()+4
            while time.monotonic()<deadline:
                try:
                    focus=current_focus()
                except DesktopError:
                    focus=None
                if focus is not None and focus.window!=shell.id:
                    if ((focus.pid,focus.process_start)!=(shell.pid,shell.process_start) or
                            not emoji_review_title_matches(name,focus.title)):
                        _reject("open_review_title_unverified")
                    self._guard_room(focus,authorize)
                    return focus
                time.sleep(.15)
            _reject("open_review_title_unverified")

    def _result_action_guard(self,shell,data,row,authorize,name):
        """An optional result-only frame guard. Never grants a click by itself.

        Preserve the exact previously checked filter, public heading and ALL
        visible candidate title crops. On unrelated redraw only, require a
        fresh owned UIA result enumeration before dispatch; no candidate may
        have appeared, moved, changed title or changed exact-name flags.
        """
        from app.handler.open_review import _snapshot_evidence,_same_evidence
        original=None
        scoped=False
        evidence=None
        panel=None

        def list_gaps(frame,image):
            # Protect the gaps and remaining list area too: a new row cannot
            # appear in a previously blank slot merely because its location
            # lies outside the old candidate title crops. Geometry from a
            # unique enclosing UIA List/DataGrid is used for protection ONLY.
            from PIL import ImageDraw
            import hashlib
            rows=result_rows(frame)
            boxes=[_rect(r) for r in rows]
            containers=[_rect(r) for r in frame["rows"] if r[5] in {50008,50028} and
                        all(r[1]<=l and r[2]<=t and r[1]+r[3]>=rr and r[2]+r[4]>=bb
                            for l,t,rr,bb in boxes)]
            if len(containers)!=1:
                _reject("hybrid_frame_changed")
            bounds=containers[0]
            l,t,r,b=bounds
            if not (0<=l<r<=image.width and 0<=t<b<=image.height):
                _reject("hybrid_frame_changed")
            gaps=image.crop(bounds)
            draw=ImageDraw.Draw(gaps)
            for x,y,right,bottom in boxes:
                draw.rectangle((x-l,y-t,right-l-1,bottom-t-1),fill=(0,0,0))
            return bounds,hashlib.sha256(gaps.tobytes()).digest()

        def check(point=None,*,final=False):
            nonlocal scoped,evidence,original,panel
            if original is None:
                original=_image(data)
            authorize()
            self._guard_shell(shell,data)
            current=_crop(self.desktop.screenshot_png(),data["bounds"])
            if not same_frame(original,current,data):
                delta=ImageChops.difference(original,current).getbbox() if original.size==current.size else None
                try:
                    if evidence is None:
                        evidence,_,_,_=_snapshot_evidence(data,authorized_recheck=True)
                        panel=list_gaps(data,original)
                    # No OCR-derived coordinates, no hidden crop: same
                    # geometry and all candidate titles from exact prior tree.
                    out=BytesIO();current.save(out,format="PNG")
                    pixels={**data,"png":base64.b64encode(out.getvalue()).decode("ascii")}
                    actual,_,_,_=_snapshot_evidence(pixels,authorized_recheck=True)
                    protected=_same_evidence(evidence,actual) and panel==list_gaps(data,current)
                except (DesktopError,NamedChatError,ValueError,OSError):
                    protected=False
                print("KAKAO_RESULT_FRAME capture_delta",delta,"protected_same",protected,flush=True)
                if not protected:
                    _reject("hybrid_frame_changed")
                scoped=True
            if final and (scoped or "_open_result_names" in data):
                # Fresh all-candidate re-observation is mandatory if any
                # outside-region pixels changed, or the selected title relied
                # on scoped read-only Name. Recheck native hit after either.
                if evidence is None:
                    evidence,_,_,_=_snapshot_evidence(data,authorized_recheck=True)
                    panel=list_gaps(data,original)
                fresh=inspect(authorize,self.desktop,target_name=name,native_context=True,native_timeout=4)
                self._guard_shell(shell,fresh)
                fresh=self._recheck_open_result_names(shell,data,fresh,row,name,authorize)
                after,_,_,rows=_snapshot_evidence(fresh,authorized_recheck=True)
                edit=nav._search_edits(fresh)
                exact_edit=edit[0] if len(edit)==1 else nav._keyboard_search_edit(fresh)
                if (not _same_evidence(evidence,after) or panel!=list_gaps(fresh,_image(fresh)) or exact_edit is None or
                        exact_edit[10]&1536 and not exact_edit[10]&16384 or
                        sum(r[1:6]==row[1:6] for r in rows)!=1):
                    _reject("hybrid_frame_changed")
                # Recheck the bounded crops after the potentially expensive
                # provider call, then prove target Win32 hit one last time.
                latest=_crop(self.desktop.screenshot_png(),fresh["bounds"])
                out=BytesIO();latest.save(out,format="PNG")
                pixels={**fresh,"png":base64.b64encode(out.getvalue()).decode("ascii")}
                final_evidence,_,_,_=_snapshot_evidence(pixels,authorized_recheck=True)
                if not _same_evidence(after,final_evidence) or panel!=list_gaps(fresh,latest):
                    _reject("hybrid_frame_changed")
                print("KAKAO_RESULT_FRAME fresh_all_candidates_verified",len(rows),flush=True)
                scoped=True
            self._guard_shell(shell,data)
            if point is not None and confirm_pointer(point,shell.id,observe=lambda:_pointer_path(require_idle=True)) is not None:
                _reject("hybrid_control_unverified")
            return scoped
        return check

    def _dual_result_point(self,shell,data,row,authorize,*,frame_guard=None):
        """Prove the current reviewed row's hit in both window systems.

        UIA's anonymous list item can report HWND/PID zero. Its rectangle
        remains a selector, not proof of ownership: require a freshly
        enumerated unique native row, Win32 foreground-root/PID equality,
        and the actual X11 pointer path through the exact active client.
        """
        from app.uia.ownership_probe import ClipRecovery, parse_win32
        authorize()
        geom=self._guard_shell(shell,data)
        ox,oy,vw,vh=data["bounds"]
        x,y,w,h=row[1:5]
        gx,gy,gw,gh=geom
        if (row not in result_rows(data) or
                not (0<=x<x+w<=vw and 0<=y<y+h<=vh) or
                not (gx<=ox+x<ox+x+w<=gx+gw and gy<=oy+y<oy+y+h<=gy+gh)):
            _reject("hybrid_result_unverified")
        anchor=(ox+x+min(w//4,81),oy+y+min(h//3,22))
        points=tuple(dict.fromkeys((anchor[0]+dx,anchor[1]+dy) for dx,dy in
            ((0,0),(-14,0),(14,0),(0,-6),(0,6),(-14,-6),(14,6))
            if ox+x+15<anchor[0]+dx<ox+x+w-15 and oy+y+4<anchor[1]+dy<oy+y+h//2))
        expected_frame=_image(data) if frame_guard is None else None
        def verify_frame(point=None):
            if frame_guard is not None:
                return frame_guard(point)
            return self._guard_click_frame(shell,data,authorize,point)
        recovery=ClipRecovery()
        # UIA automation permits at most three candidate pointer proofs.
        for point in (points[:3] if "_uia_exact_result" in data else points):
            authorize()
            self._guard_shell(shell,data)
            if frame_guard is None:
                if not same_frame(expected_frame,_crop(self.desktop.screenshot_png(),data["bounds"]),data):
                    _reject("hybrid_frame_changed")
            else:
                verify_frame()
            def idle_pointer():
                return _pointer_path(require_idle=True)
            def guarded_move(*args,**kwargs):
                verify_frame()
                idle_pointer()
                _run(*args,**kwargs)
            why=settle_pointer(point,shell.id,move=guarded_move,observe=idle_pointer)
            if why=="owner" and not recovery.attempted:
                recovery.attempt(shell.id,point,lambda:verify_frame())
                why=confirm_pointer(point,shell.id,observe=idle_pointer)
            if why is not None:
                print("KAKAO_DUAL_RESULT x11_rejected",point,why,flush=True)
                continue
            self._guard_shell(shell,data)
            spec=f"{ox+x},{oy+y},{w},{h},{row[5]},{point[0]},{point[1]}"
            try:
                evidence=parse_win32(_run("wine","/opt/kakao/kakao-accessibility.exe",
                    "probe_result_hit","채팅",spec,timeout=8,expected_xid=shell.id),point)
            except (DesktopError,OSError,ValueError):
                print("KAKAO_DUAL_RESULT win32_probe_unconfirmed",flush=True)
                _reject("hybrid_control_unverified")
            foreground,hit=evidence["foreground"],evidence["hit"]
            # Never compare HWND numerically to an XID. Verify their own
            # respective root/identity relations and exact shared point.
            win_ok=(evidence["matches"]==1 and evidence["title_hit_owned"]==1 and
                    foreground["hwnd"]!=0 and foreground["root"]==foreground["hwnd"] and
                    hit["hwnd"]!=0 and hit["root"]==foreground["hwnd"] and
                    foreground["pid"]!=0 and foreground["pid"]==hit["pid"] and
                    foreground["visible"]==1 and hit["visible"]==1)
            # Concrete UIA HWND evidence, if supplied, may not contradict the root.
            uia=evidence["uia_native"]
            if uia["hwnd"] and (uia["root"]!=foreground["hwnd"] or uia["pid"]!=foreground["pid"]):
                win_ok=False
            if not win_ok:
                print("KAKAO_DUAL_RESULT win32_rejected",point,
                      "matches",evidence["matches"],"hit_owned",evidence["title_hit_owned"],flush=True)
                continue
            authorize()
            self._guard_shell(shell,data)
            if frame_guard is None:
                if not same_frame(expected_frame,_crop(self.desktop.screenshot_png(),data["bounds"]),data):
                    _reject("hybrid_frame_changed")
            else:
                verify_frame()
            actual,path=idle_pointer()
            if actual!=point or shell.id not in path:
                print("KAKAO_DUAL_RESULT final_x11_rejected",point,actual,flush=True)
                # A previously verified hit changed during the native probe.
                # Do not chase newly moved targets or try another coordinate.
                _reject("hybrid_control_unverified")
            print("KAKAO_DUAL_RESULT verified",point,"x11",shell.id,"win32",foreground["hwnd"],
                  "uia_native",uia["hwnd"],flush=True)
            return point
        _reject("hybrid_control_unverified")

    def _click_verified_result(self,shell,data,row,authorize,*,name=None,selection_guard=None):
        if name is not None and "_uia_exact_result" in data:
            frame_guard=self._uia_result_action_guard(shell,data,row,authorize,name)
        else:
            frame_guard=self._result_action_guard(shell,data,row,authorize,name) if name is not None else None
        point=self._dual_result_point(shell,data,row,authorize,**({"frame_guard":frame_guard} if frame_guard else {}))
        # One native double-click gesture. All title/window and pointer proof
        # remains; the result-only scoped path never changes output/draft/send.
        def final():
            if frame_guard is None:
                if selection_guard is not None:
                    selection_guard()
                return self._guard_click_frame(shell,data,authorize,point)
            scoped=frame_guard(point,final=True)
            if selection_guard is not None:
                selection_guard()
            if scoped:
                # The additional result enumeration may have consumed time:
                # reprove native exact same selected geometry and hit once.
                from app.uia.ownership_probe import parse_win32
                ox,oy,_,_=data["bounds"];x,y,w,h=row[1:5]
                spec=f"{ox+x},{oy+y},{w},{h},{row[5]},{point[0]},{point[1]}"
                try:
                    receipt=parse_win32(_run("wine","/opt/kakao/kakao-accessibility.exe","probe_result_hit","채팅",spec,timeout=4,expected_xid=shell.id),point)
                except (DesktopError,ValueError,OSError):
                    _reject("hybrid_control_unverified")
                fg,hit,uia=receipt["foreground"],receipt["hit"],receipt["uia_native"]
                if not (receipt["matches"]==1 and receipt["title_hit_owned"]==1 and fg["hwnd"] and
                        fg["root"]==fg["hwnd"] and fg["pid"] and hit["hwnd"] and hit["root"]==fg["hwnd"] and
                        hit["pid"]==fg["pid"] and fg["visible"]==1 and hit["visible"]==1 and
                        (not uia["hwnd"] or uia["root"]==fg["hwnd"] and uia["pid"]==fg["pid"])):
                    _reject("hybrid_control_unverified")
                frame_guard(point)
                print("KAKAO_RESULT_FRAME final_native_hit_verified",flush=True)
        self.desktop.click_positioned(guard=final,count=2)

    def _guard_room(self,focus,authorize):
        authorize()
        if current_focus()!=focus:
            _reject("hybrid_window_unverified")
        assert_unique_room(focus.title,focus)

    def _snapshot_room(self,focus,authorize,expected_text=None,*,fallback=None,allow_equivalent=False,allow_rebind=False,allow_missing_composer=False,allow_render_recovery=True,native_timeout=16):
        self._guard_room(focus,authorize)
        geo=self.desktop.window_geometry(focus.window)
        shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo["width"],geo["height"])
        g1=_geometry(shell)
        before=self.desktop.screenshot_png()
        args=("inspect_message",focus.title,expected_text) if expected_text is not None else ("inspect_room",focus.title)
        data=align_snapshot(parse(_run("wine","/opt/kakao/kakao-accessibility.exe",*args,timeout=native_timeout,expected_xid=focus.window),room=True),g1)
        rect=data["bounds"]
        if _geometry(shell)!=g1:
            print("KAKAO_HYBRID composer_rejected window_geometry",flush=True)
            _reject("hybrid_window_unverified")
        data["native_geometry"]=g1
        if room_surface_state(_crop(before,rect))=="white_blank":
            if not allow_render_recovery:
                _reject("room_render_unconfirmed")
            evidence,_=recover_room(self,focus,authorize,evidence="white_blank")
            if evidence!="rendered" or _geometry(shell)!=g1:
                _reject("room_render_unconfirmed")
            # The previous accessibility tree predates a geometry change.
            before=self.desktop.screenshot_png()
            data=align_snapshot(parse(_run("wine","/opt/kakao/kakao-accessibility.exe",*args,timeout=native_timeout,expected_xid=focus.window),room=True),g1)
            if _geometry(shell)!=g1 or data["bounds"]!=rect or room_surface_state(_crop(before,rect))!="rendered":
                _reject("room_render_unconfirmed")
            data["native_geometry"]=g1


        def edits(snapshot,probe):
            # Count sequential rejection reasons, not names, content or UI coordinates.
            all_edits=[r for r in snapshot["rows"] if r[5]==50004]
            nav_edits=[r for r in all_edits if r[7]]
            lower=[r for r in nav_edits if r[2]>=rect[3]*.65 or
                   (r[10]&262144 and r[2]>=rect[3]*.60-1 and r[2]+r[4]/2>=rect[3]*.72-1)]
            wide=[r for r in lower if r[3]>=rect[2]/3]
            owned=[r for r in wide if nav._hit(r)]
            print("KAKAO_HYBRID composer_probe",probe,"rows",len(snapshot["rows"]),
                  "edit",len(all_edits),"navigation_rejected",len(all_edits)-len(nav_edits),
                  "position_rejected",len(nav_edits)-len(lower),"width_rejected",len(lower)-len(wide),
                  "ownership_rejected",len(wide)-len(owned),"qualified",len(owned),
                  "regions",len({tuple(r[1:6]) for r in owned}),
                  "native_edit",sum(bool(r[10]&262144) for r in owned),flush=True)
            return owned
        rows=edits(data,"message" if expected_text is not None else "room")
        probes=[data]
        if len(rows)!=1 and expected_text is not None:
            ordinary=align_snapshot(parse(_run("wine","/opt/kakao/kakao-accessibility.exe","inspect_room",focus.title,timeout=native_timeout,expected_xid=focus.window),room=True),g1)
            if ordinary["bounds"]==rect:
                probes.append(ordinary)
                rows=edits(ordinary,"room_retry")
                if len(rows)==1:
                    data["rows"] += rows
            else:
                print("KAKAO_HYBRID composer_rejected retry_bounds_changed",flush=True)
                _reject("hybrid_window_unverified")

        # Prior geometry is bound to the same verified native room and request.
        # Do not infer a new input rectangle from OCR, or adopt a moved control.
        if fallback is not None:
            old,old_row,_=fallback
            if old_row[5]!=50004 or not nav._hit(old_row):
                _reject("hybrid_composer_unverified")
            changed=old["bounds"]!=rect or old.get("native_geometry")!=g1
            if changed and allow_rebind and len(rows)==1:
                # A new owned Edit in the same exact native room is fresh
                # evidence, not permission to scale or reuse the prior point.
                row=rows[0]
                data["geometry_rebound"]=True
                print("KAKAO_HYBRID composer_geometry_rebound",flush=True)
            elif changed:
                print("KAKAO_HYBRID composer_rejected prior_geometry_changed",flush=True)
                _reject("hybrid_composer_unverified")
            else:
                # A concrete contradictory hit is not the same as a missing provider.
                if any(r[5]==50004 and r[1:6]==old_row[1:6] and r[7] and not nav._hit(r)
                       for probe in probes for r in probe["rows"]):
                    print("KAKAO_HYBRID composer_rejected prior_ownership_conflict",flush=True)
                    _reject("hybrid_composer_unverified")
                pinned=[r for r in rows if r[1:6]==old_row[1:6]]
                if rows and not pinned:
                    print("KAKAO_HYBRID composer_rejected prior_region_missing",flush=True)
                    _reject("hybrid_composer_unverified")
                if len(rows)==1 and len(pinned)==1:
                    row=pinned[0]
                else:
                    # Qt/Wine can omit or duplicate the Edit after a repaint.
                    # When a prior exact region is still valid, re-read ONLY that
                    # region and require fresh OCR/clipboard or visual approval.
                    # Never recycle the old value/name flags as proof of current text.
                    row=list(old_row)
                    row[10]&=~(512|1024|16384|131072|262144)
                    data["prior_geometry"]=True
                    print("KAKAO_HYBRID composer_prior_geometry",
                          "qualified",len(rows),"pinned",len(pinned),flush=True)
        elif len(rows)==1:
            row=rows[0]
        elif allow_equivalent and rows and len({tuple(r[1:6]) for r in rows})==1:
            # A duplicated provider node at exactly the same rectangle is not
            # a second physical input. Conflicting value evidence is unsafe.
            empty=any(r[10]&512 for r in rows)
            nonempty=any(r[10]&1024 for r in rows)
            if empty and nonempty:
                print("KAKAO_HYBRID composer_rejected conflicting_values",flush=True)
                _reject("hybrid_composer_unverified")
            row=list(rows[0])
            row[10]&=~(512|1024|16384|131072)
            if all(r[10]&131072 for r in rows):
                row[10]|=131072
            if all(r[10]&512 for r in rows):
                row[10]|=512
            if nonempty:
                row[10]|=1024
            if all(r[10]&16384 for r in rows):
                row[10]|=16384
            print("KAKAO_HYBRID composer_equivalent_region",len(rows),flush=True)
        elif allow_missing_composer and not rows and expected_text is None:
            # History needs a verified window, not permission to focus an editor.
            # Never expose this path to an input, verification or send request.
            self._guard_room(focus,authorize)
            if _geometry(shell)!=g1:
                _reject("hybrid_window_unverified")
            return data,None,None
        else:
            print("KAKAO_HYBRID composer_rejected","ambiguous" if rows else "missing",flush=True)
            _reject("hybrid_composer_unverified")
        first=_crop(before,rect).crop(_rect(row))
        second=_crop(self.desktop.screenshot_png(),rect).crop(_rect(row))
        self._guard_room(focus,authorize)
        if _geometry(shell)!=g1 or not _same_pixels(first,second):
            print("KAKAO_HYBRID composer_rejected unstable_frame",flush=True)
            _reject("hybrid_frame_changed")
        return data,row,second

    def _repaint(self,focus,authorize):
        evidence,_=recover_room(self,focus,authorize)
        if evidence in {"white_blank","window_unverified"}:
            _reject("room_render_unconfirmed")

    def _guard_composer_geometry(self,focus,data,authorize):
        self._guard_room(focus,authorize)
        geo=self.desktop.window_geometry(focus.window)
        shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,geo["width"],geo["height"])
        if _geometry(shell)!=data.get("native_geometry"):
            print("KAKAO_HYBRID composer_rejected moved_before_action",flush=True)
            _reject("hybrid_window_geometry_changed")

    @staticmethod
    def _composer_point(data,row):
        x,y,_,_=data["bounds"]
        a,b,w,h=row[1:5]
        return x+a+w//2,y+b+h//2

    def _guard_composer_pointer(self,focus,data,row):
        reason=confirm_pointer(self._composer_point(data,row),focus.window,observe=_pointer_path)
        if reason is not None:
            print("KAKAO_HYBRID composer_pointer_changed",reason,flush=True)
            _reject("hybrid_composer_unverified")

    def _composer_focus_facts(self,focus,data,row,authorize):
        """Read only the exact structural Edit and live keyboard receiver."""
        self._guard_composer_geometry(focus,data,authorize)
        try:
            facts=json.loads(_run("wine","/opt/kakao/kakao-accessibility.exe",
                "probe_room_composer_focus_facts",focus.title,
                ",".join(map(str,composer_rect(data,row))),timeout=4,expected_xid=focus.window))
        except (DesktopError,OSError,ValueError):
            print("KAKAO_COMPOSER_FACTS unavailable",flush=True)
            _reject("hybrid_composer_unverified")
        self._guard_composer_geometry(focus,data,authorize)
        if (not isinstance(facts,dict) or set(facts)!={"candidate_count","eligible","focus_proof","pointer","value"} or
                type(facts["candidate_count"]) is not int or type(facts["eligible"]) is not bool or
                facts["focus_proof"] not in ("uia","msaa","caret","win32","unavailable") or
                facts["pointer"] not in ("same_root","same_pid_background","foreign","unavailable") or
                facts["value"] not in ("empty","nonempty","unavailable")):
            _reject("hybrid_composer_unverified")
        print("KAKAO_COMPOSER_FACTS",facts,flush=True)
        if (facts["candidate_count"]!=1 or not facts["eligible"] or
                facts["pointer"] not in ("same_root","same_pid_background")):
            _reject("hybrid_composer_unverified")
        return facts

    def _keyboard_composer_value(self,focus,data,row,authorize,*,allow_focus_recovery=False,allow_review=False):
        # The Win32 pointer can report the background main HWND for a virtual
        # Edit. Only a fresh same-root native probe and actual keyboard focus
        # can establish an alternative to the pointer-owned row.
        if row[10]&1 and row[10]&6!=6:
            _reject("hybrid_composer_unverified")
        facts=self._composer_focus_facts(focus,data,row,authorize)
        if facts["focus_proof"]=="unavailable" and allow_focus_recovery:
            point=self._composer_point(data,row)
            self._guard_composer_geometry(focus,data,authorize)
            if settle_pointer(point,focus.window,move=_run,observe=_pointer_path) is not None:
                _reject("hybrid_composer_unverified")
            def guard():
                self._guard_composer_geometry(focus,data,authorize)
                self._composer_focus_facts(focus,data,row,authorize)
                self._guard_composer_pointer(focus,data,row)
            try:
                self.desktop.click_positioned(guard=guard,count=1)
            except (DesktopError,OSError,ValueError):
                _reject("hybrid_draft_unverified")
            print("KAKAO_COMPOSER_FACTS focus_click_attempted",flush=True)
            time.sleep(.1)
            facts=self._composer_focus_facts(focus,data,row,authorize)
        if facts["focus_proof"]=="unavailable":
            _reject("hybrid_composer_unverified")
        if facts["value"]=="unavailable":
            if allow_review:
                _reject("current_caret_review_required")
            raise ComposerProofError("value_unavailable")
        try:
            actual=read_native_draft(focus,rect=composer_rect(data,row))
        except DraftRejected:
            raise ComposerProofError("value_unavailable") from None
        self._guard_composer_geometry(focus,data,authorize)
        if (actual=="")!=(facts["value"]=="empty"):
            _reject("hybrid_composer_unverified")
        data["keyboard_composer_proof"]=True
        data["exact_focused_composer"]=True
        data["composer_read_source"]="native_focused_value"
        return actual

    def _native_composer_focus(self,focus,data,row,authorize,*,set_focus=False,native_timeout=8):
        # Only a fresh, owned UIA Edit can be handed to the native bridge.
        # Never focus a replayed geometry, a visual guess, or another HWND.
        if data.get("keyboard_composer_proof"):
            if (set_focus or data.get("prior_geometry") or row not in data.get("rows",()) or
                    row[5]!=50004 or not row[7]):
                _reject("hybrid_composer_unverified")
            facts=self._composer_focus_facts(focus,data,row,authorize)
            if facts["focus_proof"]=="unavailable":
                _reject("hybrid_composer_unverified")
            return
        if (data.get("prior_geometry") or row not in data.get("rows",()) or
                row[5]!=50004 or not row[7] or not nav._hit(row)):
            _reject("hybrid_composer_unverified")
        x,y,_,_=data["bounds"]
        left,top,right,bottom=_rect(row)
        bounds=",".join(map(str,(x+left,y+top,x+right,y+bottom)))
        stage="set" if set_focus else "recheck"
        mode="focus_room_composer" if set_focus else "check_room_composer_focus"
        self._guard_composer_geometry(focus,data,authorize)
        try:
            receipt=_run("wine","/opt/kakao/kakao-accessibility.exe",mode,focus.title,bounds,timeout=native_timeout,expected_xid=focus.window)
        except DesktopCommandError as exc:
            outcome=("timeout" if exc.kind=="timeout" else
                     {32:"window",63:"bounds",64:"edit_missing",65:"set_failed",
                      66:"focus_unverified",67:"tree_unavailable",68:"edit_ambiguous",
                      69:"win32_owner",70:"not_editable",71:"gui_focus",
                      74:"not_focusable",75:"role",76:"targeted_hit_unverified",
                      77:"targeted_down_unconfirmed",78:"targeted_focus_unverified",
                      79:"targeted_up_unconfirmed"}.get(exc.returncode,"helper"))
            print("KAKAO_HYBRID composer_native_focus",stage,outcome,flush=True)
            # A native mouse message may already have been attempted. Stop
            # rather than fall into a second focus attempt with physical input.
            if set_focus and (exc.kind=="timeout" or exc.returncode in {77,78,79}):
                _reject("hybrid_draft_unverified")
            _reject("hybrid_composer_unverified")
        except (DesktopError,OSError):
            print("KAKAO_HYBRID composer_native_focus",stage,"helper",flush=True)
            _reject("hybrid_composer_unverified")
        evidence={b"focused_exact_uia":"uia",b"focused_exact_msaa":"msaa",
                  b"focused_exact_caret":"caret",b"focused_exact_win32":"win32"}.get(receipt.strip())
        if evidence is None and set_focus:
            evidence={b"focused_exact_uia_targeted":"uia_targeted",
                      b"focused_exact_msaa_targeted":"msaa_targeted",
                      b"focused_exact_caret_targeted":"caret_targeted",
                      b"focused_exact_win32_targeted":"win32_targeted"}.get(receipt.strip())
        if evidence is None:
            print("KAKAO_HYBRID composer_native_focus",stage,"receipt",flush=True)
            _reject("hybrid_draft_unverified" if set_focus else "hybrid_composer_unverified")
        self._guard_composer_geometry(focus,data,authorize)
        print("KAKAO_HYBRID composer_native_focus",stage,"verified",evidence,flush=True)

    def _click_composer(self,focus,data,row,image,authorize,*,allow_native_focus=False):
        self._guard_composer_geometry(focus,data,authorize)
        current=_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
        if not _same_pixels(image,current):
            _reject("hybrid_frame_changed")
        if allow_native_focus:
            # A fresh exact native proof that this Edit is already focused
            # needs no pointer movement or additional click.
            try:
                self._native_composer_focus(focus,data,row,authorize)
            except NamedChatError as exc:
                if exc.code!="hybrid_composer_unverified":
                    raise
            else:
                self._guard_composer_geometry(focus,data,authorize)
                current=_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
                if not _same_pixels(image,current):
                    _reject("hybrid_frame_changed")
                return "uia_focus"
        point=self._composer_point(data,row)
        # The X11 move may be queued; poll the exact point without re-clicking
        # or accepting another window. Read geometry/pixels and then verify the
        # pointer again because those guards take longer than the motion.
        reason=settle_pointer(point,focus.window,move=_run,observe=_pointer_path)
        if reason is not None:
            print("KAKAO_HYBRID composer_pointer_unverified",reason,flush=True)
            if reason!="owner" or not allow_native_focus:
                _reject("hybrid_composer_unverified")
            self._guard_composer_geometry(focus,data,authorize)
            current=_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
            if not _same_pixels(image,current):
                _reject("hybrid_frame_changed")
            self._native_composer_focus(focus,data,row,authorize,set_focus=True)
            current=_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
            if not _same_pixels(image,current):
                _reject("hybrid_frame_changed")
            return "uia_focus"
        self._guard_composer_geometry(focus,data,authorize)
        if not _same_pixels(image,_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))):
            _reject("hybrid_frame_changed")
        self._guard_composer_pointer(focus,data,row)
        self.desktop.click(*point)
        self._guard_composer_geometry(focus,data,authorize)
        if not _same_pixels(image,_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))):
            _reject("hybrid_frame_changed")

    def _snapshot_native_composer(self,focus,authorize,expected_text=None,*,require="known",max_attempts=3,allow_focus_recovery=False,allow_review=False):
        """Exact active native Edit; no image sampling/OCR. Retry only absent evidence."""
        if require not in {"known","empty","exact"} or max_attempts not in {1,2,3}:
            raise ValueError("invalid native composer proof")
        deadline=time.monotonic()+18
        observation="snapshot_unavailable"
        target=window_maximize.Window(focus.window,focus.pid,focus.process_start,focus.title)
        args=("inspect_message",focus.title,expected_text) if expected_text is not None else ("inspect_room",focus.title)
        fitted=False
        for attempt in range(max_attempts):
            observation="snapshot_unavailable"
            self._guard_room(focus,authorize)
            size=self.desktop.window_geometry(focus.window)
            shell=Shell(focus.window,focus.pid,focus.process_start,focus.title,size["width"],size["height"])
            geo=_geometry(shell)
            remaining=deadline-time.monotonic()
            if remaining<.5:
                break
            raw=None
            try:
                raw=parse(_run("wine","/opt/kakao/kakao-accessibility.exe",*args,
                    timeout=min(4,remaining),expected_xid=focus.window),room=True)
                data=align_snapshot(raw,geo)
            except DesktopCommandError as exc:
                # Timeout is uncertain rather than evidence that a different
                # target is safe. Never resize/retry a concrete owner mismatch.
                if exc.kind!="timeout":
                    raise
                data=None
            self._guard_room(focus,authorize)
            if _geometry(shell)!=geo:
                _reject("hybrid_window_geometry_changed")
            if data is not None:
                observation="edit_missing"
                rect=data["bounds"]
                data["native_geometry"]=geo
                candidates=_footer_edits(data)
                if not candidates and _edge_clipped_footer(raw,data):
                    observation="edit_edge_clipped"
                # Presence, wrong value or ambiguous ownership is not absence.
                if len(candidates)>1:
                    raise ComposerProofError("edit_ambiguous")
                if candidates:
                    row=candidates[0]
                    observation="value_unavailable"
                    if not nav._hit(row):
                        actual=self._keyboard_composer_value(focus,data,row,authorize,
                            allow_focus_recovery=allow_focus_recovery,allow_review=allow_review)
                        row[10]&=~(512|1024|16384|131072)
                        row[10]|=512 if actual=="" else 1024
                        if expected_text is not None and actual and actual==expected_text:
                            row[10]|=16384
                        del actual
                    empty,nonempty,exact=map(bool,(row[10]&512,row[10]&1024,row[10]&16384))
                    # Some Wine providers expose the Edit/caret but omit Value
                    # from enumeration. Read only that exact focused native
                    # Edit, with independently guarded Win32/UIA ownership.
                    # No Name/placeholder/clipboard inference of an empty
                    # composer; unprovided or conflicting content stays blocked.
                    if not (empty or nonempty or exact) and deadline-time.monotonic()>=4:
                        try:
                            self._guard_composer_geometry(focus,data,authorize)
                            actual=read_native_draft(focus,rect=composer_rect(data,row))
                            self._guard_composer_geometry(focus,data,authorize)
                        except DraftRejected:
                            print("KAKAO_NATIVE_COMPOSER","focused_value","unavailable",flush=True)
                            if allow_review:
                                facts=self._composer_focus_facts(focus,data,row,authorize)
                                if facts["focus_proof"]!="unavailable" and facts["value"]=="unavailable":
                                    _reject("current_caret_review_required")
                        else:
                            empty=actual==""
                            nonempty=not empty
                            exact=expected_text is not None and nonempty and actual==expected_text
                            row[10]|=(512 if empty else 1024)|(16384 if exact else 0)
                            data["composer_read_source"]="native_focused_value"
                            # The actual draft remains only a transient comparison.
                            del actual
                    if (empty and (nonempty or exact)) or (require=="empty" and nonempty):
                        _reject("hybrid_composer_not_empty" if require=="empty" else "hybrid_composer_unverified")
                    if require=="exact" and (empty or (nonempty and not exact)):
                        _reject("strict_uia_draft_unverified")
                    if ((require=="empty" and empty) or (require=="known" and (empty or nonempty)) or
                            (require=="exact" and exact)):
                        print("KAKAO_NATIVE_COMPOSER",require,"verified",attempt+1,
                              "state","empty" if empty else "exact" if exact else "nonempty",flush=True)
                        return data,row,None
            print("KAKAO_NATIVE_COMPOSER",require,"missing",attempt+1,"state",observation,flush=True)
            if attempt+1>=max_attempts or deadline-time.monotonic()<4:
                break
            if observation=="edit_edge_clipped":
                if fitted:
                    break
                fitted=True
                changed=window_maximize.fit_large_room(authorize,target,tuple(geo))
                if tuple(changed)==tuple(geo):
                    break
                # Discard all raw/aligned Edit coordinates and read a new
                # fully contained provider row in the larger normal window.
                self._guard_room(focus,authorize)
                continue
            receipt=window_maximize.display_mode(authorize,expected=target)
            action={"normal":"maximize","maximized":"restore"}.get(receipt.get("mode"))
            if receipt.get("state")!="observed" or action is None or receipt.get("geometry",{}).get("after")!=list(geo[2:]):
                break
            self._guard_room(focus,authorize)
            changed=window_maximize.display_mode(authorize,action,expected=target)
            self._guard_room(focus,authorize)
            if (changed.get("state")!="changed" or changed.get("mode")!=("maximized" if action=="maximize" else "normal") or
                    changed.get("geometry",{}).get("before")!=list(geo[2:]) or
                    changed.get("geometry",{}).get("after")==list(geo[2:])):
                _reject("hybrid_window_geometry_changed")
        if require=="known":
            raise ComposerProofError(observation)
        _reject("strict_uia_draft_unverified" if require=="exact" else "strict_uia_empty_unverified")

    @staticmethod
    def _same_native_composer(first,row,second,edit):
        return (first["native_geometry"]==second["native_geometry"] and first["bounds"]==second["bounds"]
                and row[1:6]==edit[1:6])

    def _focus_native_composer(self,focus,data,row,authorize):
        try:
            self._native_composer_focus(focus,data,row,authorize,native_timeout=3)
        except NamedChatError as exc:
            if exc.code!="hybrid_composer_unverified":
                raise
            self._native_composer_focus(focus,data,row,authorize,set_focus=True,native_timeout=4)
        self._native_composer_focus(focus,data,row,authorize,native_timeout=3)

    def paste_accessibility(self,focus,text,*,authorize,allow_native_focus=True,allow_review=False):
        # The historical allow_native_focus option is accepted for compatibility;
        # automated input now always requires the exact native Edit and focus.
        data,row,_=self._snapshot_native_composer(focus,authorize,require="empty",
            allow_focus_recovery=allow_native_focus,allow_review=allow_review)
        self._focus_native_composer(focus,data,row,authorize)
        def guard_keys():
            fresh,edit,_=self._snapshot_native_composer(focus,authorize,require="empty",max_attempts=1)
            if not self._same_native_composer(data,row,fresh,edit):
                _reject("hybrid_composer_unverified")
            self._native_composer_focus(focus,fresh,edit,authorize,native_timeout=3)
        try:
            paste_draft(text,window_id=focus.window,expected_title=focus.title,
                        rect=composer_rect(data,row),before_dispatch=guard_keys)
        except DraftRejected as exc:
            if str(exc)=="composer_multiline_writer_unavailable":
                _reject("composer_multiline_writer_unavailable")
            raise
        # A completed key sequence isn't proof; the caller verifies the exact
        # native composer value independently, without clipboard or OCR.

    def verify_accessibility(self,focus,text,*,authorize,max_attempts=3):
        return self._snapshot_native_composer(focus,authorize,text,require="exact",max_attempts=max_attempts)

    def send_accessibility(self,focus,text,*,authorize,before_dispatch):
        from app.handler.room_send_button import RoomSendButton
        data,row,_=self.verify_accessibility(focus,text,authorize=authorize)
        self._focus_native_composer(focus,data,row,authorize)
        button=RoomSendButton(self)
        plan=button.plan(focus,data,row,authorize,uia_only=True)
        current,edit,_=self.verify_accessibility(focus,text,authorize=authorize,max_attempts=1)
        if not self._same_native_composer(data,row,current,edit):
            _reject("hybrid_composer_unverified")
        self._native_composer_focus(focus,current,edit,authorize,native_timeout=3)
        before_dispatch()
        try:
            button.dispatch(focus,current,edit,plan,authorize)
        except (DesktopError,NamedChatError,OSError,ValueError):
            raise SendUnconfirmed() from None

    def _verify_empty_composer_anchor(self,focus,data,row,image,authorize):
        # Loaded lazily because the visual path shares _same_pixels from
        # this module. It recognizes only the public empty-placeholder text.
        from app.handler.visual_composer import _anchor, _boundary
        if (data.get("prior_geometry") or row not in data.get("rows",()) or
                row[5]!=50004 or not row[7] or not nav._hit(row) or row[10]&1024):
            print("KAKAO_HYBRID composer_empty_anchor edit_unverified",flush=True)
            return False
        gx,gy,gw,gh=data["native_geometry"]
        x,y,_,_=data["bounds"]
        left,top,right,bottom=_rect(row)
        # Convert the clipped relative UIA rect back to its original
        # absolute position, then to this exact room capture's coordinates.
        region=(x+left-gx,y+top-gy,x+right-gx,y+bottom-gy)
        l,t,r,b=region
        if not (0<=l<r<=gw and 0<=t<b<=gh):
            print("KAKAO_HYBRID composer_empty_anchor bounds_unverified",flush=True)
            return False
        expected_boundary=None
        for attempt in range(2):
            if attempt:
                time.sleep(.12)
            self._guard_composer_geometry(focus,data,authorize)
            frame=_crop(self.desktop.screenshot_png(),(gx,gy,gw,gh))
            self._guard_composer_geometry(focus,data,authorize)
            if not _same_pixels(image,frame.crop(region)):
                print("KAKAO_HYBRID composer_empty_anchor edit_changed",flush=True)
                return False
            boundary=_boundary(frame)
            if boundary is None or (expected_boundary is not None and boundary!=expected_boundary):
                print("KAKAO_HYBRID composer_empty_anchor boundary_unstable",flush=True)
                return False
            expected_boundary=boundary
            anchor=_anchor(frame)
            if anchor is None:
                print("KAKAO_HYBRID composer_empty_anchor placeholder_unverified",flush=True)
                return False
            ax,ay=anchor
            # The visual anchor (+ first glyph interior) must belong to the
            # exact Edit and its upper-left entry line, not a history bubble.
            # This is text evidence, not a click coordinate. OCR profiles
            # split glyphs differently, so don't compare first-token boxes
            # once the measured band, original Edit pixels and region agree.
            if not (l<=ax<min(r-4,l+100) and max(t,boundary)<=ay<min(b-7,t+42,boundary+42)):
                print("KAKAO_HYBRID composer_empty_anchor overlap_unverified",flush=True)
                return False
        print("KAKAO_HYBRID composer_empty_anchor matched_twice",flush=True)
        return True

    def paste(self,focus,text,*,authorize,allow_native_focus=False):
        data,row,image=self._snapshot_room(focus,authorize,allow_equivalent=True)
        if row[10]&1024:
            print("KAKAO_HYBRID composer_rejected nonempty_before_paste",flush=True)
            _reject("hybrid_composer_not_empty")
        if not row[10]&512:
            empty=(self._verify_empty_composer_anchor(focus,data,row,image,authorize)
                   if allow_native_focus else _exact_ocr(image,(0,0,*image.size),"메시지 입력"))
            if not empty:
                print("KAKAO_HYBRID composer_rejected empty_unverified",flush=True)
                _reject("hybrid_composer_unverified")
        if allow_native_focus:
            method=self._click_composer(focus,data,row,image,authorize,allow_native_focus=True)
            if method=="uia_focus":
                try:
                    self._native_composer_focus(focus,data,row,authorize)
                except NamedChatError as exc:
                    if exc.code=="hybrid_composer_unverified":
                        # Focus was already attempted; never try another
                        # physical route if the exact receiver now disagrees.
                        _reject("hybrid_draft_unverified")
                    raise
                current=_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))
                if not _same_pixels(image,current):
                    _reject("hybrid_frame_changed")
                self._guard_composer_geometry(focus,data,authorize)
        else:
            self._click_composer(focus,data,row,image,authorize)
        paste_draft(text,window_id=focus.window,expected_title=focus.title)
        print("KAKAO_HYBRID composer_paste_completed",flush=True)
        self._repaint(focus,authorize)
        return data,row,image

    def verify(self,focus,text,*,authorize,fallback=None,allow_native_focus=False):
        data,row,image=self._snapshot_room(focus,authorize,text,fallback=fallback,allow_rebind=True)
        if row[10]&512:
            print("KAKAO_HYBRID composer_rejected empty_after_paste",flush=True)
            _reject("hybrid_draft_unverified")
        if row[10]&16384:
            print("KAKAO_HYBRID draft_uia_exact",flush=True)
            return data,row,image
        # Only the UIA-pinned input box is read. If the provider disappeared or
        # became ambiguous, verify the exact cropped text instead of guessing.
        if data.get("prior_geometry"):
            exact=_exact_ocr(image,(0,0,*image.size),text)
            print("KAKAO_HYBRID composer_crop_ocr_exact",exact,flush=True)
            if not exact:
                _reject("hybrid_draft_unverified")
            return data,row,image
        if allow_native_focus:
            method=self._click_composer(focus,data,row,image,authorize,allow_native_focus=True)
            if method=="uia_focus":
                self._native_composer_focus(focus,data,row,authorize)
        else:
            self._click_composer(focus,data,row,image,authorize)
        try:
            verify_test_draft(focus,text)
            print("KAKAO_HYBRID composer_clipboard_exact True",flush=True)
        except DesktopError:
            data,row,image=self._snapshot_room(focus,authorize,text,fallback=(data,row,image),allow_rebind=True)
            exact=_exact_ocr(image,(0,0,*image.size),text)
            print("KAKAO_HYBRID composer_crop_ocr_exact",exact,flush=True)
            if not exact:
                _reject("hybrid_draft_unverified")
            return data,row,image
        self._guard_room(focus,authorize)
        new_data,new_row,new_image=self._snapshot_room(focus,authorize,text,fallback=(data,row,image),allow_rebind=True)
        if not _same_pixels(image,new_image):
            print("KAKAO_HYBRID composer_rejected draft_changed_after_readback",flush=True)
            _reject("hybrid_frame_changed")
        return new_data,new_row,new_image

    def send(self,focus,text,*,authorize,before_dispatch,fallback=None):
        data,row,image=self.verify(focus,text,authorize=authorize,fallback=fallback)
        self._click_composer(focus,data,row,image,authorize)
        before_dispatch()
        try:
            self._guard_composer_geometry(focus,data,authorize)
            if not _same_pixels(image,_crop(self.desktop.screenshot_png(),data["bounds"]).crop(_rect(row))):
                raise SendUnconfirmed()
            self.desktop.press("Return")
        except DesktopError:
            raise SendUnconfirmed() from None
        # Cosmetic repaint cannot trigger another send.
        try:
            self._repaint(focus,authorize)
        except (DesktopError,NamedChatError):
            pass
