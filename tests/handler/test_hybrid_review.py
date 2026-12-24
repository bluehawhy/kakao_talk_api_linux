"""One-use generic review proofs are bound to recipient, session and pixels."""
import hashlib
import unittest
from unittest.mock import Mock,patch
from PIL import Image
from app.handler import hybrid_review as r
from app.handler.internal_draft import Focus
from app.handler.named_chat import NamedChatError
from app.desktop.desktop_control import DesktopError

class HybridReviewTests(unittest.TestCase):
    def setUp(self):
        self.service=Mock()
        self.review=r.HybridReview(self.service)
        self.rec={"session":hashlib.sha256(b"owner").digest(),"name":"합성 채팅","text":"합성 문구","request_id":"abc",
                  "focus":Focus(42,42,"합성 채팅",4,"42")}
        data={"bounds":[0,0,400,640]}
        row=[1,0,500,350,100,50004,1,1,0,0,1024|48]
        image=Image.new("RGB",(350,100),"white")
        self.rec["composer"]=(data,row,image)
        self.service.hybrid._snapshot_room.return_value=(data,row,image)

    def test_wrong_session_does_not_consume_proof(self):
        # 목적: 다른 세션에서 승인 토큰을 재사용하지 못함.
        # 방법: 같은 토큰을 다른 세션으로 호출하고 정상 세션에서는 한 번만 소비.
        proof=self.review._issue(self.rec,"review_draft")["ticket"]
        with self.assertRaisesRegex(NamedChatError,"hybrid_review_expired"):
            self.review._take("other",proof,"review_draft")
        self.assertEqual(self.review._take("owner",proof,"review_draft")["name"],"합성 채팅")
        with self.assertRaisesRegex(NamedChatError,"hybrid_review_expired"):
            self.review._take("owner",proof,"review_draft")

    def test_changed_draft_never_dispatch(self):
        # 목적: 승인한 화면 이후 본문이 변하면 전송 금지.
        # 방법: 이미지 색이 변한 새 composer를 반환하고 입력 횟수를 확인.
        proof=self.review._issue(self.rec,"review_draft")["ticket"]
        data,row,img=self.rec["composer"]
        self.service.hybrid._snapshot_room.return_value=(data,row,Image.new("RGB",img.size,"black"))
        with self.assertRaisesRegex(NamedChatError,"hybrid_frame_changed"):
            self.review.send("owner",proof,Mock())
        self.service.hybrid.desktop.press.assert_not_called()

    def test_existing_draft_is_not_pasted_twice(self):
        # 목적: 앞선 요청에서 남아 있는 정확한 초안을 새로 붙이지 않는다.
        # 방법: 화면·대상 동일한 기존 초안을 확인 후 실제 paste 미호출 검사.
        proof=self.review._issue(self.rec,"review_empty")["ticket"]
        data,row,img=self.rec["composer"];data["rows"]=[row]
        with patch.object(r,"paste_draft") as paste:
            response=self.review.existing("owner",proof,Mock())
            self.assertEqual(response["state"],"review_draft")
            paste.assert_not_called()
            self.service.hybrid.desktop.press.assert_not_called()

    def test_send_reserved_once_and_uncertain_is_not_retried(self):
        # 목적: Enter 한 번 예약하고 불명확한 결과에서도 중복 전송 금지.
        # 방법: 입력 직후 오류 후 같은 승인 토큰을 다시 요청.
        proof=self.review._issue(self.rec,"review_draft")["ticket"]
        self.service.hybrid.desktop.press.side_effect=DesktopError("synthetic")
        self.assertEqual(self.review.send("owner",proof,Mock()),{"state":"dispatch_unknown"})
        self.service.ledger.change.assert_any_call("abc","prepared","dispatching")
        self.service.ledger.change.assert_any_call("abc","dispatching","dispatch_unknown")
        self.service.hybrid.desktop.press.assert_called_once_with("Return")
        with self.assertRaisesRegex(NamedChatError,"hybrid_review_expired"):
            self.review.send("owner",proof,Mock())
        self.service.hybrid.desktop.press.assert_called_once()

    def test_post_paste_pinned_crop_is_reviewed_before_send(self):
        # 목적: 입력 후 UIA 중복으로 떨어진 값 플래그는 승인되지 않은 전송으로 이어지지 않는다.
        # 방법: 안전한 초기 작성란, 재탐색 후 동일 위치의 픽셀을 반환하고 단계 토큰과 전송 횟수를 확인.
        data,row,img=self.rec["composer"]
        data["rows"]=[row]
        empty=list(row);empty[10]=512|48
        changed=Image.new("RGB",img.size,"gray")
        prior_data={**data,"prior_geometry":True}
        new_row=list(row);new_row[10]=48
        self.rec["composer"]=(data,empty,img)
        self.service.hybrid._snapshot_room.side_effect=[(data,empty,img),(prior_data,new_row,changed)]
        ticket=self.review._issue(self.rec,"review_empty")["ticket"]
        with patch.object(r,"paste_draft") as paste,patch.object(r,"_exact_ocr",return_value=False) as ocr:
            result=self.review.draft("owner",ticket,Mock())
        paste.assert_called_once()
        ocr.assert_called_once_with(changed,(0,0,350,100),"합성 문구")
        self.assertEqual(result["state"],"review_draft")
        self.assertFalse(result["uia_exact"])
        self.service.hybrid.desktop.press.assert_not_called()
        self.assertEqual(self.service.hybrid._snapshot_room.call_args.kwargs["fallback"],(data,empty,img))
        self.service.hybrid._snapshot_room.side_effect=None
        self.service.hybrid._snapshot_room.return_value=(prior_data,new_row,changed)
        self.assertEqual(self.review.send("owner",result["ticket"],Mock())["state"],"dispatched_unconfirmed")
        self.service.hybrid.desktop.press.assert_called_once_with("Return")
