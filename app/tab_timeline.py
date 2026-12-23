"""Bounded, read-only server observations after one authenticated Chats-tab click."""
from __future__ import annotations

import json
import time

from PIL import ImageChops

from app.accessibility_overlay import _crop
from app.desktop_control import DesktopCommandError, DesktopError, _run
from app.wine_list_previews import _ocr, _text

NSEC=1_000_000_000
SAMPLE_NS=NSEC//2
WINDOW_NS=5*NSEC


def _ms(ns):
    return max(0,round(ns/1_000_000))


def _command_observation(timeout):
    try:
        raw=_run("wine","/opt/kakao/kakao-accessibility.exe","observe_chat_tab_state","가",timeout=timeout)
        if len(raw)>180:
            return {"state":"invalid_receipt"}
        data=json.loads(raw)
        if (not isinstance(data,dict) or set(data)!={"uia_selected","msaa_selected","heading"} or
                any(type(data[key]) is not int or data[key] not in {-2,-1,0,1}
                    for key in ("uia_selected","msaa_selected")) or
                data["heading"] not in ("uia_chats","msaa_chats","unavailable")):
            return {"state":"invalid_receipt"}
        def state(value):
            return {-2:"ambiguous",-1:"unavailable",0:"not_selected",1:"selected"}[value]
        uia,msaa=(state(data[key]) for key in ("uia_selected","msaa_selected"))
        proved={v for v in (uia,msaa) if v in {"selected","not_selected"}}
        selected=("ambiguous" if "ambiguous" in (uia,msaa) or len(proved)>1 else
                  next(iter(proved)) if proved else "unavailable")
        return {"state":"observed","uia_selection":uia,"msaa_selection":msaa,
                "selection":selected,"native_heading":data["heading"]}
    except DesktopCommandError as exc:
        return {"state":exc.kind if exc.kind in {"timeout","unavailable"} else "command_failed"}
    except (DesktopError,OSError,ValueError,TypeError):
        return {"state":"unavailable"}


def baseline(guard):
    guard()
    outcome=_command_observation(.8)
    guard()
    return outcome


def _area_images(image):
    w,h=image.size
    rail=int(min(w/7,68))
    # Use only the fixed public header band, above any contact or chat row.
    heading=image.crop((rail+8,22,min(w,rail+165),min(h,77))).convert("RGB")
    rail_rgb=image.crop((0,0,rail,h)).resize((24,48)).convert("RGB")
    body=image.crop((rail,min(h-1,103),w,h)).resize((48,48)).convert("RGB")
    return heading,rail_rgb,body


def _same(a,b):
    return a.size==b.size and ImageChops.difference(a,b).getbbox() is None


def _heading(image,timeout):
    rows=_ocr(image,(0,0,*image.size),psm=7,language="kor",seconds=timeout)
    for row in rows:
        label=_text(row).strip(" ▼▾▸▿▴-–").replace(" ","")
        if row and label in {"친구","채팅"} and min(w.confidence for w in row)>=60:
            return "chats" if label=="채팅" else "friends"
    return "unavailable"


def rendered_baseline(reference):
    return _heading(_area_images(reference)[0],.38)


def observe(control,guard,bounds,reference,initial_view,native_baseline,
            dispatch_ns,returned_ns,request_ns,*,clock=time.monotonic_ns,sleep=time.sleep):
    # Reserve the rest of the web timeout for normal verified readback.
    deadline=min(returned_ns+WINDOW_NS,request_ns+21*NSEC)
    trace={"dispatch_monotonic_ns":dispatch_ns,"x11_command_return_ms":_ms(returned_ns-dispatch_ns),
           "native_baseline":native_baseline,"rendered_heading_baseline":initial_view,"samples":[]}
    original=None
    try:
        original=_area_images(reference)
    except (ValueError,OSError):
        pass
    previous=original
    prior_view=initial_view if initial_view in {"friends","chats"} else "unavailable"
    first_native=first_heading=first_pixels=None
    next_sample=returned_ns
    stop="observation_budget"
    for _ in range(11):
        now=clock()
        if next_sample>now:
            sleep(min(next_sample-now,max(0,deadline-now))/NSEC)
        now=clock()
        if now>=deadline:
            break
        sample={"scheduled_ms":_ms(now-dispatch_ns)}
        try:
            guard()
            capture_ns=clock()
            if capture_ns>=deadline:
                break
            png=control.screenshot_png(timeout=min(.45,(deadline-capture_ns)/NSEC))
            captured=clock()
            guard()
            images=_area_images(_crop(png,bounds))
            sample["capture_ms"]=[_ms(capture_ns-dispatch_ns),_ms(captured-dispatch_ns)]
            sample["capture"]="observed"
            if original is not None:
                for key,a,b in zip(("heading_pixels_changed","rail_pixels_changed","body_pixels_changed"),images,original):
                    sample[key]=not _same(a,b)
                if sample["heading_pixels_changed"] and first_pixels is None:
                    first_pixels=sample["capture_ms"]
            if previous is not None and _same(images[0],previous[0]):
                heading=prior_view
                sample["heading_read"]="unchanged_public_heading_pixels"
            elif clock()+90_000_000<deadline:
                ocr_start=clock()
                heading=_heading(images[0],min(.38,(deadline-ocr_start)/NSEC))
                sample["heading_read"]="scoped_ocr"
                sample["heading_read_ms"]=[_ms(ocr_start-dispatch_ns),_ms(clock()-dispatch_ns)]
            else:
                heading="unavailable"
                sample["heading_read"]="budget"
            previous,prior_view=images,heading
            sample["rendered_heading"]=heading
            if heading=="chats" and initial_view!="chats" and first_heading is None:
                first_heading=sample["capture_ms"]
        except (DesktopError,ValueError,OSError):
            # A window/geometry/authorization failure stops this diagnostic
            # rather than using a screenshot from a different active window.
            sample["capture"]="unverified"
            trace["samples"].append(sample)
            stop="capture_or_context_unverified"
            break

        native_start=clock()
        if native_start+90_000_000<deadline:
            sample["native"]=_command_observation(min(.95,(deadline-native_start)/NSEC))
            sample["native_ms"]=[_ms(native_start-dispatch_ns),_ms(clock()-dispatch_ns)]
            try:
                guard()
            except (DesktopError,ValueError,OSError):
                sample["native"]={"state":"context_unverified"}
                trace["samples"].append(sample)
                stop="native_context_unverified"
                break
            if first_native is None and (sample["native"].get("selection")=="selected" or
                    sample["native"].get("native_heading") in {"uia_chats","msaa_chats"}):
                first_native=sample["native_ms"]
        else:
            sample["native"]={"state":"budget"}
        trace["samples"].append(sample)
        if first_heading is not None:
            stop="rendered_chats_observed"
            break
        next_sample=max(next_sample+SAMPLE_NS,clock())
    baseline_chats=(native_baseline.get("selection")=="selected" or
                    native_baseline.get("native_heading") in {"uia_chats","msaa_chats"})
    if initial_view=="chats" or baseline_chats:
        result="chats_evidence_preexisted"
    elif first_native is not None and first_heading is not None:
        result=("native_confirmation_precedes_capture" if first_native[1]<first_heading[0] else
                "capture_precedes_native_confirmation" if first_heading[1]<first_native[0] else
                "both_confirmed_observation_intervals_overlap")
    elif first_native is not None:
        result="native_chats_observed_render_unconfirmed"
    elif first_heading is not None:
        result="rendered_chats_observed_native_unconfirmed"
    else:
        result="transition_unconfirmed"
    trace.update(end_ms=_ms(clock()-dispatch_ns),stop=stop,result=result,
                 first_native_chats_ms=first_native,first_rendered_chats_capture_ms=first_heading,
                 first_header_pixel_change_ms=first_pixels)
    return trace
