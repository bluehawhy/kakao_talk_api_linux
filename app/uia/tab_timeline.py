"""Independent read-only observations after one authenticated public tab action."""
from __future__ import annotations

import json
import os
import subprocess
import time

from PIL import ImageChops

from app.uia.accessibility_overlay import _crop, align_snapshot
from app.desktop.desktop_control import DesktopCommandError, DesktopError, _run, native_context_env
from app.history.wine_list_previews import _ocr, _text

NSEC=1_000_000_000
SAMPLE_NS=NSEC//2
WINDOW_NS=5*NSEC
NATIVE_BUDGET_NS=2_700_000_000
NATIVE_COMMAND=("wine","/opt/kakao/kakao-accessibility.exe","observe_chat_tab_state","가")


def _ms(ns):
    return max(0,round(ns/1_000_000))


def _decode_native(raw,geometry,target="chats"):
    try:
        if len(raw)>256:
            return {"state":"invalid_receipt"},None
        data=json.loads(raw)
        if (not isinstance(data,dict) or set(data)!={"uia_selected","msaa_selected","heading","identity",
                                                     "bounds","client_bounds"} or
                any(type(data[key]) is not int or data[key] not in {-2,-1,0,1}
                    for key in ("uia_selected","msaa_selected")) or
                data["heading"] not in ("uia_"+target,"msaa_"+target,"unavailable")):
            return {"state":"invalid_receipt"},None
        identity=data["identity"]
        if (not isinstance(identity,list) or len(identity)!=2 or
                any(type(value) is not int or not 0<value<2**64 for value in identity)):
            return {"state":"invalid_receipt"},None
        for key in ("bounds","client_bounds"):
            rect=data[key]
            if (not isinstance(rect,list) or len(rect)!=4 or
                    any(type(v) is not int for v in rect) or
                    not all(-256<=v<=10000 for v in rect[:2]) or
                    not all(1<=v<=4096 for v in rect[2:])):
                return {"state":"invalid_receipt"},None
        # Reuse the ordinary Win32/X11 decoration-aware geometry check.
        align_snapshot({"bounds":data["bounds"],"client_bounds":data["client_bounds"],"rows":[]},geometry)
        def state(value):
            return {-2:"ambiguous",-1:"unavailable",0:"not_selected",1:"selected"}[value]
        uia,msaa=(state(data[key]) for key in ("uia_selected","msaa_selected"))
        proved={v for v in (uia,msaa) if v in {"selected","not_selected"}}
        selected=("ambiguous" if "ambiguous" in (uia,msaa) or len(proved)>1 else
                  next(iter(proved)) if proved else "unavailable")
        return ({"state":"observed","uia_selection":uia,"msaa_selection":msaa,
                 "selection":selected,"native_heading":data["heading"]},tuple(identity))
    except DesktopError:
        return {"state":"geometry_unverified"},None
    except (OSError,ValueError,TypeError):
        return {"state":"invalid_receipt"},None


def _command_failure(exc):
    if exc.kind in {"timeout","unavailable"}:
        return exc.kind
    return "context_unverified" if exc.returncode==32 else "command_failed"


def _native_command(target):
    if target=="friends":
        return (*NATIVE_COMMAND[:2],"observe_friends_tab_state","가")
    return NATIVE_COMMAND


def baseline(guard,geometry,*,target="chats",expected_xid=None):
    guard()
    try:
        options={} if expected_xid is None else {"expected_xid":expected_xid}
        receipt=_decode_native(_run(*_native_command(target),timeout=1.7,**options),geometry,target)
    except DesktopCommandError as exc:
        receipt={"state":_command_failure(exc)},None
    guard()
    return receipt


class _NativeLane:
    """One Wine subprocess at a time; polling never holds the screenshot lane.

    The main thread keeps the existing desktop transaction and authorization
    checks. The child has no input action; we never wait on a desktop lock
    from a second Python thread or signal a shared wineserver.
    """
    def __init__(self,geometry,identity,origin,deadline,guard,clock,target="chats",expected_xid=None):
        self.geometry=geometry
        self.target=target
        self.expected_xid=expected_xid
        self.identity=identity
        self.origin=origin
        self.deadline=deadline
        self.guard=guard
        self.clock=clock
        self.process=None
        self.started=None
        self.cutoff=None
        self.attempts=0
        self.observations=[]

    def _record(self,outcome):
        self.observations.append({"window_ms":[_ms(self.started-self.origin),_ms(self.clock()-self.origin)],
                                  **outcome})

    def poll(self):
        """Check process progress without waiting for Wine or reading a live pipe."""
        now=self.clock()
        if self.process is not None:
            # Completion has no trustworthy timestamp until observed. A
            # result first seen beyond its deadline cannot certify a state.
            if now>=self.cutoff:
                self._stop_running("timeout")
                return
            status=self.process.poll()
            if status is None:
                return
            outcome={"state":"command_failed"}
            try:
                self.guard()
                if status==0:
                    try:
                        raw=os.read(self.process.stdout.fileno(),257)
                    except OSError:
                        outcome={"state":"invalid_receipt"}
                    else:
                        outcome,identity=_decode_native(raw,self.geometry,self.target)
                        if identity is not None:
                            if self.identity is not None and self.identity!=identity:
                                outcome={"state":"context_unverified"}
                            else:
                                self.identity=identity
                elif status==32:
                    outcome={"state":"context_unverified"}
            except (DesktopError,OSError,ValueError):
                outcome={"state":"context_unverified"}
            finally:
                self.process.stdout.close()
                self.process=None
            self._record(outcome)
            return
        if self.attempts>=2 or self.deadline-now<220_000_000:
            return
        if self.observations and self.observations[-1]["state"] in {"context_unverified","geometry_unverified","unavailable"}:
            return
        if any(_selected(x,self.target) for x in self.observations):
            return
        self.guard()
        self.started=self.clock()
        if self.deadline-self.started<220_000_000:
            return
        self.cutoff=min(self.deadline,self.started+NATIVE_BUDGET_NS)
        self.attempts+=1
        proc=None
        try:
            options={} if self.expected_xid is None else {"env":native_context_env(self.expected_xid)}
            proc=subprocess.Popen(_native_command(self.target),stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,**options)
            self.process=proc
            # Even if an unrelated descendant held a copy of stdout open,
            # reading the finished helper's bounded receipt cannot block.
            os.set_blocking(proc.stdout.fileno(),False)
        except OSError:
            if proc is not None:
                self._stop_running("unavailable")
            else:
                self._record({"state":"unavailable"})

    def _stop_running(self,reason):
        proc=self.process
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            # Reap only this read-only helper. Never leave a child doing
            # work after yielding the desktop transaction to another action.
            proc.wait()
        finally:
            proc.stdout.close()
            self.process=None
        self._record({"state":reason})

    def close(self,reason):
        self._stop_running(reason)


def _selected(receipt,target):
    return (receipt.get("selection")=="selected" or
            receipt.get("native_heading") in {"uia_"+target,"msaa_"+target})


def same_public_heading(first,second):
    """Focus acquisition may repaint the rail, but must leave source heading intact."""
    return _same(_area_images(first)[0],_area_images(second)[0])


def _area_images(image):
    w,h=image.size
    rail=int(min(w/7,68))
    # The transcript or chat-list text is never sent to OCR.
    heading=image.crop((rail+8,22,min(w,rail+165),min(h,77))).convert("RGB")
    rail_rgb=image.crop((0,0,rail,h)).resize((24,48)).convert("RGB")
    body=image.crop((rail,min(h-1,103),w,h)).resize((48,48)).convert("RGB")
    return heading,rail_rgb,body


def _same(a,b):
    return a.size==b.size and ImageChops.difference(a,b).getbbox() is None


def _heading(image,timeout,*,psm=7):
    rows=_ocr(image,(0,0,*image.size),psm=psm,language="kor",seconds=timeout)
    for row in rows:
        label=_text(row).strip(" ▼▾▸▿▴-–").replace(" ","")
        if row and label in {"친구","채팅"} and min(w.confidence for w in row)>=60:
            return "chats" if label=="채팅" else "friends"
    return "unavailable"


def rendered_baseline(reference):
    return _heading(_area_images(reference)[0],.38)


def observe(control,guard,geometry,bounds,reference,initial_view,native_baseline,
            dispatch_ns,returned_ns,request_ns,*,clock=time.monotonic_ns,sleep=time.sleep,
            target="chats",transport="x11_click",expected_xid=None):
    deadline=min(returned_ns+WINDOW_NS,request_ns+21*NSEC)
    native_before,identity=native_baseline
    native=_NativeLane(geometry,identity,dispatch_ns,deadline,guard,clock,target,expected_xid)
    timing=("x11_command_return_ms" if transport=="x11_click" else "native_key_ack_to_receipt_ms")
    trace={"dispatch_monotonic_ns":dispatch_ns,timing:_ms(returned_ns-dispatch_ns),
           "native_baseline":native_before,"rendered_heading_baseline":initial_view,"samples":[]}
    if transport!="x11_click":
        trace.update(target=target,dispatch_clock="server_prekey_ack")
    try:
        original=_area_images(reference)
    except (ValueError,OSError):
        original=None
    previous=original
    prior_view=initial_view if initial_view in {"friends","chats"} else "unavailable"
    attempted_heading=0
    generation_ms=None
    first_heading=first_pixels=None
    next_sample=returned_ns
    stop="observation_budget"
    try:
        while clock()<deadline:
            native.poll()
            now=clock()
            if now>=deadline:
                break
            if first_heading is not None and any(_selected(n,target) for n in native.observations):
                stop="rendered_and_native_"+target+"_observed"
                break
            if now<next_sample:
                # Poll the other process independently while waiting for the
                # next absolute half-second capture tick.
                sleep(min(next_sample-now,deadline-now,50_000_000)/NSEC)
                continue
            tick=next_sample
            next_sample=returned_ns+((now-returned_ns)//SAMPLE_NS+1)*SAMPLE_NS
            guard()
            capture_ns=clock()
            if capture_ns>=deadline:
                break
            sample={"scheduled_ms":_ms(tick-dispatch_ns)}
            try:
                png=control.screenshot_png(timeout=min(.36,(deadline-capture_ns)/NSEC))
                captured=clock()
                guard()
                images=_area_images(_crop(png,bounds))
            except DesktopCommandError as exc:
                guard()
                sample["capture"]="timeout" if exc.kind=="timeout" else "unavailable"
                trace["samples"].append(sample)
                continue
            sample["capture_ms"]=[_ms(capture_ns-dispatch_ns),_ms(captured-dispatch_ns)]
            sample["capture"]="observed"
            if original is not None:
                for key,a,b in zip(("heading_pixels_changed","rail_pixels_changed","body_pixels_changed"),images,original):
                    sample[key]=not _same(a,b)
                if sample["heading_pixels_changed"] and first_pixels is None:
                    first_pixels=sample["capture_ms"]
            if previous is None or not _same(images[0],previous[0]):
                generation_ms=sample["capture_ms"]
                prior_view="unavailable"
                attempted_heading=0
            if prior_view=="unavailable" and attempted_heading<2:
                ocr_start=clock()
                slice_ns=min(next_sample,deadline)-ocr_start-50_000_000
                if slice_ns>=80_000_000:
                    psm=(7,11)[attempted_heading]
                    attempted_heading+=1
                    prior_view=_heading(images[0],min(.23,slice_ns/NSEC),psm=psm)
                    sample["heading_read"]="scoped_ocr"
                    sample["heading_ocr_mode"]=psm
                    sample["heading_read_ms"]=[_ms(ocr_start-dispatch_ns),_ms(clock()-dispatch_ns)]
                else:
                    sample["heading_read"]="capture_slot_budget"
            else:
                sample["heading_read"]="unchanged_public_heading_pixels"
            previous=images
            sample["rendered_heading"]=prior_view
            if prior_view==target and initial_view!=target and first_heading is None:
                # A later successful OCR may establish the heading in an
                # earlier crop only when the full public crop is unchanged.
                first_heading=generation_ms or sample["capture_ms"]
            trace["samples"].append(sample)
        if clock()<deadline:
            native.poll()
        guard()
    except (DesktopError,ValueError,OSError):
        stop="capture_or_context_unverified"
    finally:
        native.close("timeout" if clock()>=deadline else "cancelled")
    trace["native_observations"]=native.observations
    first_native=next((n["window_ms"] for n in native.observations if _selected(n,target)),None)
    if stop=="capture_or_context_unverified":
        result="context_unverified"
    elif initial_view==target or _selected(native_before,target):
        result=target+"_evidence_preexisted"
    elif first_native is not None and first_heading is not None:
        result=("native_confirmation_precedes_capture" if first_native[1]<first_heading[0] else
                "capture_precedes_native_confirmation" if first_heading[1]<first_native[0] else
                "both_confirmed_observation_intervals_overlap")
    elif first_native is not None:
        result="native_"+target+"_observed_render_unconfirmed"
    elif first_heading is not None:
        result="rendered_"+target+"_observed_native_unconfirmed"
    else:
        result="transition_unconfirmed"
    trace.update(end_ms=_ms(clock()-dispatch_ns),stop=stop,result=result,
                 first_header_pixel_change_ms=first_pixels)
    suffix=target if transport=="x11_click" else "target"
    trace.update({f"first_native_{suffix}_ms":first_native,
                  f"first_rendered_{suffix}_capture_ms":first_heading})
    return trace
