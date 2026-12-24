"""Generic visual continuation of the same UIA pipeline, for uncertain OCR.

The operator sees only cropped search/title/composer pixels. Every confirmation
is one-use, session-bound, and rechecked against the exact same pixels before a
server-side action. Applies identically to all exact room names in an authenticated viewer session.
"""
from __future__ import annotations
import base64
import hashlib
from io import BytesIO
import secrets
import time
from threading import Lock

from app.uia.accessibility_overlay import same_frame, _crop
from app.desktop.desktop_control import desktop_transaction, DesktopError
from app.handler.hybrid_room import _image, _rect, title_rect, result_rows, _same_pixels, _reject, _exact_ocr
from app.uia import accessibility_navigation as nav
from app.handler.internal_draft import paste_draft
from app.handler.named_chat import NamedChatError


def png(image):
    out=BytesIO()
    image.save(out,format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


class HybridReview:
    def __init__(self, service):
        self.service=service
        self.lock=Lock()
        self.pending={}

    def _issue(self,record,stage,**response):
        token=secrets.token_urlsafe(24)
        with self.lock:
            for k,v in list(self.pending.items()):
                if v["expires"]<=time.monotonic():
                    del self.pending[k]
            while len(self.pending)>=8:
                del self.pending[next(iter(self.pending))]
            self.pending[token]={**record,"stage":stage,"expires":time.monotonic()+120}
        self._log(record,stage,"ready")
        return {"state":stage,"ticket":token,**response}

    def _take(self,session,token,stage):
        with self.lock:
            r=self.pending.get(token)
            if (not r or r["session"]!=hashlib.sha256(session.encode()).digest() or
                    r["stage"]!=stage or r["expires"]<=time.monotonic()):
                _reject("hybrid_review_expired")
            del self.pending[token]
            return r

    def _log(self,r,stage,outcome):
        # Correlate stages of one request without logging the room, message or ticket.
        correlation=hashlib.sha256(r["request_id"].encode()).hexdigest()[:12]
        print("KAKAO_HYBRID_REVIEW trace",correlation,stage,outcome,flush=True)

    def _block(self,r,stage,exc):
        reason=exc.code if isinstance(exc,NamedChatError) else type(exc).__name__
        self._log(r,stage,reason)
        self.service.ledger.change(r["request_id"],"prepared","blocked")

    def start(self,session,request_id,name,text,authorize):
        if (not name or name.strip()!=name or len(name)>120 or not name.isprintable()
                or not text.strip() or len(text)>512 or len(text.encode())>2048
                or not all(c.isprintable() or c=="\u200d" for c in text)):
            raise NamedChatError("invalid_chat_request",422)
        with desktop_transaction(timeout=5):
            authorize()
            fp=self.service._fingerprint(name,text)
            if self.service.ledger.read(request_id):
                _reject("hybrid_review_expired")
            self.service.ledger.begin(request_id,fp)
            r={"session":hashlib.sha256(session.encode()).digest(),"request_id":request_id,
               "name":name,"text":text}
            try:
                shell,data,query_verified=self.service.hybrid.prepare_search(name,authorize=authorize)
                rows=result_rows(data)
                img=_image(data)
                r.update(shell=shell,data=data,rows=rows)
                return self._issue(r,"review_room",
                    query_png=png(img.crop(_rect(nav.target(data,"query_self")))),
                    query_uia=bool(nav.target(data,"query_self")[10]&16384),
                    candidates=[{"index":i,"png":png(img.crop(title_rect(row))),"uia_exact":bool(row[10]&65536)} for i,row in enumerate(rows)])
            except Exception as exc:
                self._block(r,"start",exc)
                raise

    def open(self,session,token,index,authorize):
        with desktop_transaction(timeout=5):
            r=self._take(session,token,"review_room")
            try:
                authorize()
                if type(index) is not int or not 0<=index<len(r["rows"]):
                    _reject("hybrid_result_unverified")
                h=self.service.hybrid
                data=h._observe(authorize,r["name"])
                row=r["rows"][index]
                if row not in result_rows(data) or data["bounds"][2:]!=r["data"]["bounds"][2:] or not same_frame(_image(r["data"]),_image(data),data):
                    _reject("hybrid_frame_changed")
                focus=h.select_open(r["shell"],data,row,r["name"],authorize=authorize)
                data,row,image=h._snapshot_room(focus,authorize,r["text"],allow_equivalent=True)
                r.update(focus=focus,composer=(data,row,image))
                r.pop("rows",None);r.pop("data",None);r.pop("shell",None)
                # Existing text must never be overwritten. An operator may
                # instead verify the exact requested text, without retyping.
                return self._issue(r,"review_empty",composer_png=png(image),
                    empty_allowed=not bool(row[10]&1024),existing_allowed=not bool(row[10]&512))
            except Exception as exc:
                self._block(r,"open",exc)
                raise

    def draft(self,session,token,authorize):
        with desktop_transaction(timeout=5):
            r=self._take(session,token,"review_empty")
            try:
                authorize()
                h=self.service.hybrid
                focus=r["focus"]
                old,old_row,old_image=r["composer"]
                data,row,image=h._snapshot_room(focus,authorize,fallback=r["composer"],allow_rebind=True)
                if row[10]&1024 or data["bounds"][2:]!=old["bounds"][2:] or row[1:6]!=old_row[1:6] or not _same_pixels(old_image,image):
                    _reject("hybrid_frame_changed")
                h._click_composer(focus,data,row,image,authorize)
                paste_draft(r["text"],window_id=focus.window,expected_title=focus.title)
                self._log(r,"draft","paste_completed")
                h._repaint(focus,authorize)
                data,row,image=h._snapshot_room(focus,authorize,r["text"],fallback=(old,old_row,old_image),allow_rebind=True)
                if data.get("prior_geometry"):
                    # Visual review remains available when OCR is inconclusive.
                    exact=_exact_ocr(image,(0,0,*image.size),r["text"])
                    self._log(r,"draft","crop_ocr_exact" if exact else "crop_ocr_unconfirmed")
                print("KAKAO_HYBRID_REVIEW draft_uia_exact",bool(row[10]&16384),
                      "chat_values",sum(bool(x[10]&32768) for x in data["rows"]),flush=True)
                if row[10]&512:
                    _reject("hybrid_draft_unverified")
                r["composer"]=(data,row,image)
                r["chat_matches_before"]=sum(bool(x[10]&32768 and x[10]&16384) for x in data["rows"])
                return self._issue(r,"review_draft",composer_png=png(image),
                    uia_exact=bool(row[10]&16384),chat_values=sum(bool(x[10]&32768) for x in data["rows"]))
            except Exception as exc:
                self._block(r,"draft",exc)
                raise

    def existing(self,session,token,authorize):
        with desktop_transaction(timeout=5):
            r=self._take(session,token,"review_empty")
            try:
                authorize()
                h=self.service.hybrid
                focus=r["focus"]
                old,old_row,old_image=r["composer"]
                data,row,image=h._snapshot_room(focus,authorize,r["text"],fallback=r["composer"],allow_rebind=True)
                if row[10]&512 or data["bounds"][2:]!=old["bounds"][2:] or row[1:6]!=old_row[1:6] or not _same_pixels(old_image,image):
                    _reject("hybrid_frame_changed")
                r["composer"]=(data,row,image)
                r["chat_matches_before"]=sum(bool(x[10]&32768 and x[10]&16384) for x in data["rows"])
                return self._issue(r,"review_draft",composer_png=png(image),
                    uia_exact=bool(row[10]&16384),chat_values=sum(bool(x[10]&32768) for x in data["rows"]))
            except Exception as exc:
                self._block(r,"existing",exc)
                raise

    def send(self,session,token,authorize):
        with desktop_transaction(timeout=5):
            r=self._take(session,token,"review_draft")
            reserved=False
            try:
                authorize()
                h=self.service.hybrid
                focus=r["focus"]
                old,old_row,old_image=r["composer"]
                data,row,image=h._snapshot_room(focus,authorize,r["text"],fallback=r["composer"],allow_rebind=True)
                if row[10]&512 or data["bounds"][2:]!=old["bounds"][2:] or row[1:6]!=old_row[1:6] or not _same_pixels(old_image,image):
                    _reject("hybrid_frame_changed")
                h._click_composer(focus,data,row,image,authorize)
                h._guard_room(focus,authorize)
                self.service.ledger.change(r["request_id"],"prepared","dispatching")
                reserved=True
                h._guard_composer_geometry(focus,data,authorize)
                h.desktop.press("Return")
                self._log(r,"send","return_dispatched_once")
            except Exception as exc:
                if reserved:
                    self.service.ledger.change(r["request_id"],"dispatching","dispatch_unknown")
                    return {"state":"dispatch_unknown"}
                self._block(r,"send",exc)
                raise
            self.service.ledger.change(r["request_id"],"dispatching","dispatched_unconfirmed")
            result={"state":"dispatched_unconfirmed"}
            try:
                h._repaint(focus,authorize)
                after,_,_=h._snapshot_room(focus,authorize,r["text"],fallback=r["composer"],allow_rebind=True)
                result["chat_values"]=sum(bool(x[10]&32768) for x in after["rows"])
                result["chat_exact_matches"]=sum(bool(x[10]&32768 and x[10]&16384) for x in after["rows"])
                result["chat_new_exact"]=result["chat_exact_matches"]>r.get("chat_matches_before",0)
                print("KAKAO_HYBRID_REVIEW after_dispatch",result["chat_values"],result["chat_exact_matches"],flush=True)
            except (DesktopError,NamedChatError,ValueError,OSError,KeyError):
                pass
            return result
