"""Reviewed self-chat import: actual HTTP paths, synthetic pixels, temporary DB."""
from contextlib import nullcontext
from io import BytesIO
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.ocr import chat_ocr
from app import main
from app.history import message_history as h, reviewed_history as r
from app.handler.internal_draft import Focus


SELF="ㄱㄴ"
VIEWER="Bearer synthetic-review"
OTHER_VIEWER="Bearer different-review"
URL="/v1/desktop/chat-history/reviewed/"
OWNER_ENV={"KAKAO_WEB_AUTO_SELF_CHAT_NAME":SELF}
RECT=(1150,123,1278,576)


def rows(*keys):
    return [(k,k,88) for k in keys]


class ArchiveReviewTests(TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.archive=h.Archive(Path(self.tmp),clock=lambda:100)
        self.auth=Mock()

    def save(self,req,frame,items,viewer="viewer",room=SELF):
        payload=r._payload_hash([t for _,t,_ in items])
        return self.archive.save_reviewed(req,viewer,room,frame,payload,items,self.auth)

    def test_baseline_repeat_and_unique_anchor_append_preserve_identical_neighbors(self):
        # 목적/방법: 완전히 동일한 말풍선이 붙어 있어도 서로 다른 관측 줄을 합치지 않는다.
        # 같은 티켓 및 같은 화면은 중복 저장하지 않으며, 유일한 순서가 이어지면 뒤만 추가한다.
        first=rows("TEST","TEST","ㅋㅋㅋ","완료","완료","완료","완료","완료")
        self.assertEqual(self.save("one","frame1",first)["saved"],8)
        self.assertEqual(self.save("one","frame1",first)["saved"],8)
        self.assertEqual(self.save("reimport","frame1",first)["mode"],"unchanged")
        newer=rows("ㅋㅋㅋ","완료","완료","완료","완료","완료","완료","완료")
        self.assertEqual(self.save("two","frame2",newer),{"state":"complete","mode":"incremental","saved":2})
        out=self.archive.page(SELF,20)["items"]
        self.assertEqual([i["text"] for i in out],["TEST","TEST","ㅋㅋㅋ",*["완료"]*7])
        self.assertEqual(len({i["id"] for i in out}),10)
        self.assertTrue(all(i["direction"]=="outgoing" and i["source"]=="reviewed_self" for i in out))
        self.assertTrue(all(i["ocr_confidence"] is None for i in out))

    def test_missing_repeated_or_historical_anchor_and_conflicting_correction_never_write(self):
        # 목적/방법: 겹침 없음, 동일 문구만 겹침, 예전에도 나타난 같은 문자열 지문,
        # 같은 장면의 사후 교정 충돌을 구분하고 쓰지 않는다.
        baseline=rows("A","B","C","C","X","A","B","C","C")
        self.save("one","frame1",baseline)
        for i,new in enumerate((rows("X","Z"),rows("C","C","D"),rows("A","B","C","C","D"),
                                rows("A","B"),rows("A","B","X","A","B","C","C","A","B","X","A","B","C","C"))):
            with self.subTest(i=i), self.assertRaisesRegex(h.HistoryError,"history_review_anchor_unverified"):
                self.save(f"bad-{i}",f"frame-{i}",new)
        changed=[("A","수정",88),*baseline[1:]]
        with self.assertRaisesRegex(h.HistoryError,"history_review_conflict"):
            self.save("reimport","frame1",changed)
        with self.assertRaisesRegex(h.HistoryError,"history_review_expired"):
            self.save("one","frame1",baseline,viewer="someone else")
        self.assertEqual(len(self.archive.page(SELF,20)["items"]),len(baseline))

    def test_all_identical_visible_slots_save_once_but_are_ambiguous_across_tickets(self):
        # 목적/방법: 첫 화면의 동일 말풍선 개수는 유지하되, 바뀐 기록인지
        # 구분할 수 없는 동일 화면을 새 티켓으로 다시 합치지 않는다.
        repeated=rows("같은 말","같은 말","같은 말")
        self.assertEqual(self.save("one","frame1",repeated)["saved"],3)
        self.assertEqual(self.save("one","frame1",repeated)["saved"],3)
        with self.assertRaisesRegex(h.HistoryError,"history_review_anchor_unverified"):
            self.save("reimport","frame1",repeated)
        self.assertEqual(len(self.archive.page(SELF,20)["items"]),3)

    def test_legacy_schema_and_received_anchor_isolation_through_paging(self):
        # 목적/방법: 예전 파일을 실제 스키마로 열어서 미수신 방향을 유지하며,
        # 보낸 확인본이 받기 기준점에 노출되지 않고 전체 보관함만 ID 순으로 페이지 분리된다.
        path=Path(self.tmp)/"received.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, room TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, body TEXT NOT NULL, confidence REAL NOT NULL, observed_at INTEGER NOT NULL)")
            db.execute("INSERT INTO messages VALUES(1,?,'legacy','left-1','기존 수신',87,98)",(SELF,))
            db.execute("INSERT INTO messages VALUES(2,'다른 방','other','other1','다른 내용',86,99)")
        path.chmod(0o600)
        self.save("one","frame1",rows("보낸 첫째","보낸 둘째"))
        self.archive.start("new-incoming",SELF)
        self.archive.finish("new-incoming",SELF,"incremental",[("left-2","추가 수신",89)],self.auth)
        self.assertEqual(self.archive.tail(SELF)[0],["left-1","left-2"])
        self.assertEqual([m["text"] for m in self.archive.latest(SELF)],["기존 수신","추가 수신"])
        last=self.archive.page(SELF,2)
        first=self.archive.page(SELF,2,last["next_before"])
        self.assertEqual([(i["id"],i["direction"]) for i in first["items"]+last["items"]],
                         [(1,"incoming"),(3,"outgoing"),(4,"outgoing"),(5,"incoming")])
        self.assertIsNone(first["next_before"])
        self.assertEqual([i["text"] for i in self.archive.page("다른 방",20)["items"]],["다른 내용"])


def self_screen(*,altered=False,white=False):
    frame=Image.new("RGB",(1280,800),"white")
    d=ImageDraw.Draw(frame)
    if not white:
        d.rectangle((0,95,1279,697),fill=(171,193,209))
    for i,pattern in enumerate((0,0,1,2,2,2,2,2)):
        y=150+i*48
        d.rounded_rectangle((1180,y,1259,y+25),4,fill=(255,225,60))
        d.rectangle((1190,y+9,1213+pattern*6,y+13),fill=(42,42,20))
    if altered:
        d.rectangle((1194,204,1199,215),fill=(28,22,16))
    out=BytesIO()
    frame.save(out,format="PNG")
    return out.getvalue()


class ReviewRouteTests(TestCase):
    def setUp(self):
        # Offline-only legacy algorithm fixtures; HTTP policy covered separately.
        self.enterContext(patch.object(main,"require_legacy_ocr"))
        self.tmp=self.enterContext(TemporaryDirectory())
        self.archive=h.Archive(Path(self.tmp),clock=lambda:101)
        self.reviews=r.Reviews()
        self.focus=Focus(10,10,SELF,20,"1")
        self.client=TestClient(main.app)
        self.desktop=Mock()
        self.frame=self_screen()
        self.desktop.capture_foreground_png.side_effect=lambda *,expected_window_id:(
            self.frame,(0,0,1280,800),(expected_window_id,r._hash((SELF+"\n").encode()),0,0,1280,800))
        self.desktop.capture_foreground_region.side_effect=lambda rect,expected_window_id:(
            Image.open(BytesIO(self.frame)).crop(rect).convert("RGB"),
            (expected_window_id,r._hash((SELF+"\n").encode()),0,0,1280,800))
        for context in (
            patch.dict(os.environ,OWNER_ENV),
            patch.object(main,"_message_history",h.Service(archive=self.archive)),
            patch.object(main,"_reviewed_chat",self.reviews),
            patch.object(main,"authorize_viewer_session",side_effect=self.auth),
            patch.object(r,"current_focus",side_effect=lambda:self.focus),
            patch.object(r,"assert_unique_room"),
            patch.object(r,"_read_room_kind",return_value=("unknown",None)),
            patch.object(r,"DesktopControl",return_value=self.desktop),
            patch.object(r,"desktop_transaction",return_value=nullcontext()),
            patch.object(chat_ocr,"read_bubbles",side_effect=self.ocr)
        ):
            self.enterContext(context)

    @staticmethod
    def auth(viewer):
        if viewer not in {VIEWER,OTHER_VIEWER}:
            raise HTTPException(401,detail={"code":"viewer_session_required"})

    @staticmethod
    def ocr(crop,*,origin):
        boxes,incomplete=chat_ocr._bubble_boxes(crop)
        ox,oy=origin
        false_ocr=["1651","1651","ㅋㅋㅋ",*["테스트 성공!"]*5]
        return [{"text":t,"confidence":88,"side":b.side,"box":{
            "x":ox+b.rect[0],"y":oy+b.rect[1],"width":b.rect[2]-b.rect[0],"height":b.rect[3]-b.rect[1]}}
            for t,b in zip(false_ocr,boxes)],not incomplete and len(boxes)==8

    def preview(self,viewer=VIEWER,rect=RECT):
        x,y,rgt,b=rect
        return self.client.post("/v1/desktop/chat-ocr",headers={"Authorization":viewer},json={
            "region":{"x":x,"y":y,"width":rgt-x,"height":b-y}, "window_id":10,"review_save":True})

    def save(self,ticket,*,viewer=VIEWER,confirm=True,texts=None):
        return self.client.post(URL+"save",headers={"Authorization":viewer},json={"ticket":ticket,
            "confirm":confirm,"texts":texts or ["TEST","TEST","ㅋㅋㅋ",*["테스트 성공!"]*5]})

    def test_exact_live_shape_manual_corrections_replay_and_archive(self):
        # 목적/방법: 실측 ROI 크기의 8개 합성 채팅 말풍선에서 잘못 읽힌
        # OCR을 원본 옆에서 교정한 뒤에만 저장한다. 반복 줄과 페이지 호출을 확인한다.
        preview=self.preview().json()
        self.assertEqual([m["text"] for m in preview["candidates"][:2]],["1651","1651"])
        self.assertEqual(len(preview["review"]["images"]),8)
        self.assertEqual(self.archive.page(SELF,20)["items"],[])
        ticket=preview["review"]["ticket"]
        self.assertEqual(self.save(ticket,confirm=False).status_code,422)
        self.assertEqual(self.save(ticket,viewer=OTHER_VIEWER).status_code,409)
        self.assertEqual(self.save(ticket).json(),{"state":"complete","mode":"initial","saved":8})
        self.frame=self_screen(white=True) # Same request replays without another capture.
        self.assertEqual(self.save(ticket).json(),{"state":"complete","mode":"initial","saved":8})
        headers={"Authorization":VIEWER}
        first=self.client.post(URL+"page",headers=headers,json={"limit":3}).json()
        more=self.client.post(URL+"page",headers=headers,json={"before":first["next_before"],"limit":10}).json()
        self.assertEqual([i["text"] for i in more["items"]+first["items"]],
                         ["TEST","TEST","ㅋㅋㅋ",*["테스트 성공!"]*5])
        self.assertEqual(self.client.post(URL+"page",json={}).status_code,401)
        self.assertEqual(self.client.post(URL+"page",headers=headers,json={"name":"다른 방"}).status_code,422)
        self.desktop.press.assert_not_called()
        self.desktop.click.assert_not_called()

    def test_final_transaction_frame_changes_and_rolls_back_review(self):
        # 목적/방법: 초기 재확인 뒤 실제 DB 쓰기 직전에 말풍선이 바뀌면
        # 기록과 성공 영수증 모두 커밋하지 않는다.
        ticket=self.preview().json()["review"]["ticket"]
        mutated=Image.open(BytesIO(self_screen(altered=True))).crop(RECT).convert("RGB")
        self.desktop.capture_foreground_region.side_effect=lambda *_a,**_k:(
            mutated,(10,r._hash((SELF+"\n").encode()),0,0,1280,800))
        self.assertEqual(self.save(ticket).json()["detail"]["code"],"history_review_frame_changed")
        self.assertEqual(self.archive.page(SELF,20)["items"],[])
        self.assertEqual(self.save(ticket).json()["detail"]["code"],"history_review_expired")

    def test_changed_frame_wrong_room_and_outside_history_do_not_write(self):
        # 목적/방법: 창 정체성, 검토 시점의 실제 픽셀과 본문 영역을 독립 확인한다.
        ticket=self.preview().json()["review"]["ticket"]
        self.frame=self_screen(altered=True)
        self.assertEqual(self.save(ticket).json()["detail"]["code"],"history_review_frame_changed")
        self.assertEqual(self.archive.page(SELF,20)["items"],[])
        self.focus=Focus(10,10,"다른 방",20,"1")
        self.assertEqual(self.preview().json()["detail"]["code"],"history_review_wrong_room")
        self.focus=Focus(10,10,SELF,20,"1")
        self.assertEqual(self.preview(rect=(1150,674,1278,780)).json()["detail"]["code"],"history_review_region_unverified")
