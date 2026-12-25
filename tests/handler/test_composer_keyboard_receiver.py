from unittest import TestCase
from unittest.mock import Mock, patch

from app.handler import hybrid_room as h
from app.handler.internal_draft import Focus, DraftRejected
from app.handler.named_chat import NamedChatError


class ComposerKeyboardReceiverTests(TestCase):
    def setUp(self):
        self.room=h.HybridRoom(desktop=Mock(),native=Mock())
        self.focus=Focus(25165845,25165845,"합성방",68,"123")
        self.auth=Mock()
        self.row=[41,14,485,839,64,50004,0,1,0,0,32]
        self.geo=(213,100,853,600)
        self.data={"bounds":list(self.geo),"native_geometry":self.geo,"rows":[self.row]}
        self.room.desktop.window_geometry.return_value={"width":853,"height":600}
        self.guard=self.enterContext(patch.object(self.room,"_guard_room"))
        self.enterContext(patch.object(h,"_geometry",return_value=self.geo))

    def facts(self,focus="caret",value="empty",pointer="same_pid_background"):
        return {"candidate_count":1,"eligible":True,"focus_proof":focus,
                "pointer":pointer,"value":value}

    def test_exact_ui_focus_and_empty_value_ignore_background_win32_hit(self):
        with patch.object(self.room,"_composer_focus_facts",return_value=self.facts()), \
             patch.object(h,"read_native_draft",return_value="") as read:
            out=self.room._keyboard_composer_value(self.focus,self.data,self.row,self.auth)
        self.assertEqual(out,"")
        self.assertTrue(self.data["keyboard_composer_proof"])
        read.assert_called_once_with(self.focus,rect=(227,585,1066,649))
        self.room.desktop.click_positioned.assert_not_called()

    def test_one_guarded_pointer_focus_recheck_then_read(self):
        missing=self.facts(focus="unavailable",value="unavailable")
        with patch.object(self.room,"_composer_focus_facts",side_effect=[missing,missing,self.facts()]), \
             patch.object(h,"settle_pointer",return_value=None), \
             patch.object(self.room,"_guard_composer_pointer") as pointer, \
             patch.object(h,"read_native_draft",return_value=""),patch.object(h.time,"sleep"):
            self.room.desktop.click_positioned.side_effect=lambda *,guard,count:guard()
            out=self.room._keyboard_composer_value(self.focus,self.data,self.row,self.auth,allow_focus_recovery=True)
        self.assertEqual(out,"")
        self.room.desktop.click_positioned.assert_called_once()
        pointer.assert_called_once()

    def test_focus_or_value_missing_does_not_type_or_retry(self):
        for facts in (self.facts(focus="unavailable",value="unavailable"),self.facts(value="unavailable")):
            with self.subTest(facts=facts),patch.object(self.room,"_composer_focus_facts",return_value=facts), \
                 patch.object(h,"read_native_draft") as read:
                with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                    self.room._keyboard_composer_value(self.focus,self.data,self.row,self.auth)
                read.assert_not_called()
        self.room.desktop.click_positioned.assert_not_called()

    def test_pointer_rejected_and_actual_value_changed(self):
        with patch.object(self.room,"_composer_focus_facts",return_value=self.facts(focus="unavailable",value="unavailable")), \
             patch.object(h,"settle_pointer",return_value="owner"):
            with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                self.room._keyboard_composer_value(self.focus,self.data,self.row,self.auth,allow_focus_recovery=True)
        self.room.desktop.click_positioned.assert_not_called()
        with patch.object(self.room,"_composer_focus_facts",return_value=self.facts()), \
             patch.object(h,"read_native_draft",return_value="existing"):
            with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                self.room._keyboard_composer_value(self.focus,self.data,self.row,self.auth)

    def test_native_receiver_probe_never_accepts_foreign_or_ineligible(self):
        import json
        for facts in (self.facts(pointer="foreign"),{**self.facts(),"eligible":False},
                      {**self.facts(),"candidate_count":2}):
            with patch.object(h,"_run",return_value=json.dumps(facts).encode()):
                with self.assertRaisesRegex(NamedChatError,"hybrid_composer_unverified"):
                    self.room._composer_focus_facts(self.focus,self.data,self.row,self.auth)
