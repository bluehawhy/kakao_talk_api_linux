"""숫자 전용 QA: 5개 합성 방, 검색창 혼동·오래된 프레임·정확 삭제."""
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import Mock, patch
from dataclasses import replace
from app.desktop.window_switch import Native, Target
from app.handler.internal_draft import Focus

from PIL import Image, ImageDraw, ImageFont
from app.handler.draft_qa import AttemptStore, LiveBackend, DraftQa, Proof, QaBlocked, QaNoDispatch, _parse_probe, numeric_ocr


class Fixture:
    """No network/UI or send method; deliberately separate look-alike search."""
    def __init__(self, name="합성 방 A", *, active=None, value="", provider=True, writer=True,
                 after_type=None, after_clear=None, stale=False, no_dispatch=False):
        self.name=name
        self.active=active or name
        self.search="기존 검색어"
        self.value=value
        self.provider=provider
        self.writer="n:123" if writer else None
        self.events=[]
        self.after_type=after_type
        self.after_clear=after_clear
        self.stale=stale
        self.no_dispatch=no_dispatch

    def pin(self,name):
        if name!=self.name or self.active!=name:
            raise QaBlocked("qa_exact_room_unverified")
        self.events.append("pin")

    def guard(self):
        if self.active!=self.name:
            raise QaBlocked("qa_target_changed")

    def probe(self,n):
        self.guard()
        value=("unavailable" if not self.provider else "empty" if not self.value else
               "exact" if self.value==str(n) else "different")
        return Proof(value,value,bool(self.value),self.writer if self.provider else None)

    def capture(self):
        self.guard()
        image=Image.new("RGB",(160,34),"white")
        text="" if self.stale else self.value
        if text:
            ImageDraw.Draw(image).text((4,3),text,fill="black")
        image.info["fixture_test_number"]=text
        self.events.append("capture")
        return image

    def type_number(self,n,writer):
        self.guard()
        if self.no_dispatch:
            raise QaNoDispatch("qa_native_input_blocked")
        assert self.value=="" and writer==self.writer and self.provider
        self.events.append(("type",n))
        self.value=str(n)
        if self.after_type:
            self.after_type(self)

    def redraw(self,n,writer):
        self.guard()
        self.events.append("redraw")
        return not self.stale

    def clear(self,n,writer):
        self.guard()
        assert self.value==str(n) and self.writer==writer and self.provider
        self.events.append(("clear",n))
        self.value=""
        if self.after_clear:
            self.after_clear(self)


def fixture_ocr(image,expected):
    """Fixture bus, not an actual OCR engine. Real engine tested separately."""
    s=image.info["fixture_test_number"]
    return "exact" if s==expected else "empty" if not s else "unverified"


class DraftQaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"qa.sqlite3"
        self.store=AttemptStore(self.path)
        self.qa=DraftQa(self.store,ocr=fixture_ocr,sleep=lambda _:None)

    def run_cycle(self,b,n=1,rid=None):
        return self.qa.cycle(b,b.name,n,rid or str(uuid4()))

    def test_all_500_synthetic_cycles(self):
        """Regression fixture, not production KakaoTalk: each number and window."""
        total=0
        for i in range(5):
            backend=Fixture(f"합성 방 {i+1}")
            for n in range(1,101):
                r=self.run_cycle(backend,n)
                self.assertEqual((r["state"],r["uia_after"],r["ocr"],r["cleanup_value"],r["cleanup_ocr"]),
                                 ("complete","exact","exact","empty","empty"))
                self.assertFalse(r["send_dispatched"])
                self.assertEqual(backend.value,"")
                total+=1
            self.assertEqual(backend.search,"기존 검색어")
            self.assertEqual(sum(isinstance(x,tuple) and x[0]=="type" for x in backend.events),100)
            self.assertEqual(sum(isinstance(x,tuple) and x[0]=="clear" for x in backend.events),100)
        self.assertEqual(total,500)

    def test_missing_value_nonempty_or_writer_blocks_before_dispatch(self):
        for b in (Fixture(provider=False),Fixture(value="사용자 초안"),Fixture(writer=False)):
            r=self.run_cycle(b)
            self.assertEqual(r["input_dispatch"],"not_attempted")
            self.assertEqual(r["state"],"blocked")
            self.assertFalse(any(isinstance(x,tuple) for x in b.events))

    def test_lookalike_search_focus_never_writes(self):
        b=Fixture(active="카카오톡 메인 검색")
        r=self.run_cycle(b)
        self.assertEqual(r["state"],"blocked")
        self.assertEqual(b.search,"기존 검색어")
        self.assertEqual(b.events,[])

    def test_foreground_loss_after_keys_does_not_clear_or_repeat(self):
        b=Fixture(after_type=lambda x:setattr(x,"active","카카오톡 메인 검색"))
        r=self.run_cycle(b)
        self.assertEqual(r["state"],"needs_review")
        self.assertEqual(b.value,"1")
        self.assertNotIn(("clear",1),b.events)
        self.assertEqual(b.search,"기존 검색어")
        # Restart store/service; no more writes after uncertain dispatch.
        new=DraftQa(AttemptStore(self.path),ocr=fixture_ocr,sleep=lambda _:None)
        c=Fixture()
        again=new.cycle(c,c.name,2,str(uuid4()))
        self.assertEqual(again["reason"],"qa_prior_attempt_needs_review")
        self.assertNotIn(("type",2),c.events)

    def test_provider_changes_after_keys_and_writer_identity_changes(self):
        for mutation in (lambda x:setattr(x,"provider",False),lambda x:setattr(x,"writer","n:124"),
                         lambda x:setattr(x,"value","사용자 변경")):
            # Each test uses a fresh journal: uncertain first case deliberately locks its journal.
            with tempfile.TemporaryDirectory() as root:
                q=DraftQa(AttemptStore(Path(root)/"qa.sqlite"),ocr=fixture_ocr,sleep=lambda _:None)
                b=Fixture(after_type=mutation)
                r=q.cycle(b,b.name,1,str(uuid4()))
                self.assertEqual(r["state"],"needs_review")
                self.assertNotIn(("clear",1),b.events)

    def test_ocr_stale_after_input_still_removes_exact_native_value(self):
        b=Fixture(after_type=lambda x:setattr(x,"stale",True))
        r=self.run_cycle(b)
        self.assertEqual(r["uia_after"],"exact")
        self.assertEqual(r["ocr"],"empty")
        self.assertTrue(r["cleanup_verified"])
        self.assertEqual(b.value,"")
        self.assertEqual(r["state"],"complete")

    def test_ocr_does_not_authorize_clear_without_native_exact(self):
        b=Fixture(after_type=lambda x:setattr(x,"provider",False))
        r=self.run_cycle(b)
        self.assertEqual(r["state"],"needs_review")
        self.assertEqual(r["ocr"],"not_run")
        self.assertNotIn(("clear",1),b.events)

    def test_cleanup_value_unverified_blocks_following_work(self):
        b=Fixture(after_clear=lambda x:setattr(x,"provider",False))
        r=self.run_cycle(b)
        self.assertEqual(r["state"],"needs_review")
        self.assertFalse(r["cleanup_verified"])
        c=Fixture()
        self.assertEqual(self.run_cycle(c,2)["reason"],"qa_prior_attempt_needs_review")
        self.assertNotIn(("type",2),c.events)

    def test_request_id_never_replayed_and_prekey_block_is_not_an_attempt(self):
        rid=str(uuid4())
        b=Fixture(no_dispatch=True)
        self.assertEqual(self.run_cycle(b,rid=rid)["input_dispatch"],"not_attempted")
        b.no_dispatch=False
        self.assertEqual(self.run_cycle(b,rid=rid)["reason"],"qa_request_already_used")
        self.assertEqual(self.run_cycle(b,rid=str(uuid4()))["state"],"complete")

    def test_proof_receipt_rejects_unexpected_plaintext(self):
        valid=b'{"value_state":"empty","uia_state":"unavailable","send_button_count":1,"send_enabled":false,"writer":"n:123"}'
        self.assertEqual(_parse_probe(valid),Proof("empty","unavailable",False,"n:123"))
        with self.assertRaises(QaBlocked):
            _parse_probe(valid.replace(b'n:123',b'private draft'))
        with self.assertRaises(QaBlocked):
            _parse_probe(valid.replace(b'"send_enabled":false',b'"send_enabled":"false"'))

    def test_qt_anchor_requires_both_nonzero_window_and_fragment(self):
        probe=b'{"value_state":"empty","uia_state":"empty","send_button_count":1,"send_enabled":false,"writer":"q:123,-42"}'
        self.assertEqual(_parse_probe(probe).writer,"q:123,-42")
        for invalid in (b"q:0,-42",b"q:123,0",b"q:123",b"q:123,45,67",b"q:123,word"):
            with self.assertRaises(QaBlocked):
                _parse_probe(probe.replace(b"q:123,-42",invalid))

    def test_restore_must_rebind_same_window_before_qa_probe(self):
        old=Target("room",Focus(1,1,"room",5,"10"),Native(8,6,"20",(0,0,800,600),True),(0,0,800,600))
        fitted=(0,0,640,480)
        current=Mock()
        current.focus.return_value=old.focus
        switched=replace(old,rect=fitted,native=replace(old.native,hwnd=9,rect=fitted))
        backend=LiveBackend(current,Mock(side_effect=[old,switched]),Mock(),Mock())
        with patch("app.desktop.window_maximize.fit_review_window",return_value=fitted), \
             patch("app.uia.composer_sources.inspect") as inspect:
            with self.assertRaisesRegex(QaBlocked,"qa_target_changed"):
                backend.pin("room")
            inspect.assert_not_called()

    def test_native_qa_only_targeted_clear_and_no_send_branch(self):
        code=Path("docker/kakao-accessibility.cpp").read_text()
        section=code[code.index("struct DraftQaWriter"):code.index("// Read only the unique footer Pane/Group")]
        self.assertIn("WM_SETTEXT",section)
        self.assertIn("SetValue(empty.get())",section)
        self.assertIn("writer.anchor!=sep",section)
        self.assertIn('strcmp(state,"exact")',section)
        self.assertIn('strcmp(state,"empty")',section)
        self.assertNotIn("VK_RETURN",section)
        self.assertNotIn("->Invoke(",section)
        self.assertNotIn("VK_BACK",section)


class OcrFixtureTests(unittest.TestCase):
    @unittest.skipUnless(__import__("shutil").which("tesseract"),"tesseract not installed")
    def test_actual_ocr_at_least_one_two_three_digits(self):
        # Real independent engine, synthetic pixels (not the live app).
        font=ImageFont.truetype("DejaVuSans.ttf",14)
        for n in (1,2,9,10,47,99,100):
            im=Image.new("RGB",(160,34),"white")
            ImageDraw.Draw(im).text((4,3),str(n),font=font,fill="black")
            result=numeric_ocr(im,str(n))
            self.assertEqual(result,"exact",f"number {n}")
            self.assertNotEqual(numeric_ocr(im,"77" if n!=77 else "78"),"exact")
        self.assertEqual(numeric_ocr(Image.new("RGB",(160,34),"white"),"1"),"empty")
