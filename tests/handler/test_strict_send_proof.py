import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from app.handler.strict_send_proof import (TailProof, SendProofError, prove_append,
                                   require_same_presend, _read_latest)


class StrictSendProofTests(unittest.TestCase):
    def setUp(self):
        self.room=object()
        self.geo=(0,0,400,640)
        self.old=(("left",b"a"),("right",b"b"),("left",b"c"))

    def proof(self,seq=None,match=False,focus=None,geo=None):
        return TailProof(self.room if focus is None else focus,self.geo if geo is None else geo,
                         self.old if seq is None else seq,match)

    def test_preflight_and_duplicate(self):
        self.assertEqual(require_same_presend(self.proof(),self.proof()),"ready")
        self.assertEqual(require_same_presend(self.proof(match=True),self.proof(match=True)),"already_sent")
        with self.assertRaises(SendProofError):
            require_same_presend(self.proof(),self.proof(focus=object()))
        with self.assertRaises(SendProofError):
            require_same_presend(self.proof(),self.proof(seq=self.old[1:]))

    def test_post_append_requires_verified_exact_new_right_and_clear(self):
        after=self.proof(self.old[1:]+(("right",b"d"),),True)
        self.assertEqual(prove_append(self.proof(),after,composer_empty=True),"outgoing_bubble_verified")
        for bad in (self.proof(match=True),self.proof(self.old+(("left",b"d"),),True),
                    self.proof(self.old+(("right",b"d"),("right",b"e")),True)):
            with self.assertRaises(SendProofError):
                prove_append(self.proof(),bad,composer_empty=True)
        with self.assertRaises(SendProofError):
            prove_append(self.proof(),after,composer_empty=False)

    def test_ambiguous_anchor_rejected(self):
        pair=(("left",b"a"),("right",b"b"))
        before=self.proof(pair+pair)
        after=self.proof(pair+(("right",b"c"),),True)
        with self.assertRaises(SendProofError):
            prove_append(before,after,composer_empty=True)

    def test_latest_ocr_exact_or_uncertain(self):
        image=Image.new("RGB",(100,30),"yellow")
        target="Synthetic check."
        def rows(text,conf=99):
            return [[SimpleNamespace(text=text,confidence=conf)]]
        with patch("app.handler.strict_send_proof.chat_ocr._reading_order",side_effect=lambda words:[words]):
            for reads,expected in (([rows(target),rows(target)],True),
                                   ([rows("Other"),rows("Other")],False),
                                   ([rows("Synthetic check"),rows("Synthetic check")],None),
                                   ([rows(target,30),rows(target)],None),
                                   ([rows("Other"),rows("Different")],None)):
                with patch("app.handler.strict_send_proof.chat_ocr._read",side_effect=reads):
                    if expected is None:
                        with self.assertRaises(SendProofError):
                            _read_latest(image,target,deadline=time.monotonic()+4)
                    else:
                        self.assertEqual(_read_latest(image,target,deadline=time.monotonic()+4),expected)

class TailCaptureTests(unittest.TestCase):
    def setUp(self):
        self.focus=SimpleNamespace(window=1,pid=2,process_start="3",title="synthetic")
        self.geo=(0,0,200,300)
        self.image=Image.new("RGB",(200,300),(160,190,210))
        from io import BytesIO
        self.buf=BytesIO()
        self.image.save(self.buf,format="PNG")
        from unittest.mock import Mock
        self.hybrid=Mock()
        self.hybrid._snapshot_room.return_value=({"native_geometry":self.geo},object(),None)
        self.hybrid.desktop.screenshot_png.return_value=self.buf.getvalue()

    def capture(self,*,direct=True,bottom=True,expected_title="synthetic"):
        from app.handler.strict_send_proof import capture_tail
        from unittest.mock import Mock
        return capture_tail(self.hybrid,self.focus,expected_title,"synthetic text.",Mock(),
                            direct_probe=lambda _:direct,bottom_probe=lambda *_:bottom,
                            deadline=time.monotonic()+4)

    def test_capture_requires_positive_direct_and_bottom(self):
        with patch("app.handler.strict_send_proof.desktop_transaction"), patch("app.handler.strict_send_proof._geometry",return_value=self.geo):
            for direct,bottom,name in ((False,True,"synthetic"),(True,False,"synthetic"),(True,True,"other")):
                with self.assertRaises(SendProofError):
                    self.capture(direct=direct,bottom=bottom,expected_title=name)
        self.hybrid.desktop.screenshot_png.assert_not_called()

    def test_capture_internal_only_and_guarded(self):
        with patch("app.handler.strict_send_proof.desktop_transaction"), patch("app.handler.strict_send_proof._geometry",return_value=self.geo), \
             patch("app.handler.strict_send_proof.room_surface_state",return_value="rendered"), \
             patch("app.handler.strict_send_proof.history_region",return_value=(2,72,198,230)), \
             patch("app.handler.strict_send_proof._frame_signature",return_value=((("right",b"opaque"),),self.image)), \
             patch("app.handler.strict_send_proof._scoped_edit_text",return_value=({0:("uia","synthetic text.")},set())), \
             patch("app.handler.strict_send_proof._read_latest") as ocr:
            proof=self.capture()
        ocr.assert_not_called()
        self.assertTrue(proof.latest_outgoing_equal)
        self.assertEqual(proof.sequence,(("right",b"opaque"),))
        self.assertGreaterEqual(self.hybrid._guard_room.call_count,5)
        self.assertEqual(self.hybrid.desktop.screenshot_png.call_count,3)
        self.hybrid.desktop.scroll.assert_not_called()
        self.hybrid.desktop.press.assert_not_called()
