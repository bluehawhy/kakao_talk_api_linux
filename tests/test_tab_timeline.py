from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from PIL import Image,ImageDraw
from app import tab_timeline as t
from app.desktop_control import DesktopError


class Clock:
    def __init__(self):
        self.ns=100_000_000
    def __call__(self):
        return self.ns
    def advance(self,seconds):
        self.ns+=int(seconds*t.NSEC)


class Desktop:
    def __init__(self,clock,frames):
        self.clock,self.frames,self.count=clock,frames,0
    def screenshot_png(self,*,timeout):
        self.count+=1
        self.clock.advance(min(timeout,.025))
        buf=BytesIO()
        self.frames[min(self.count-1,len(self.frames)-1)].save(buf,format="PNG")
        return buf.getvalue()


class TabTimelineTests(TestCase):
    @staticmethod
    def images():
        base=Image.new("RGB",(400,640),"white")
        rail=base.copy()
        ImageDraw.Draw(rail).rectangle((12,52,48,76),fill="red")
        chat=rail.copy()
        ImageDraw.Draw(chat).rectangle((80,28,126,64),fill="black")
        return base,rail,chat

    def observe(self,reference,frames,native,*,guard=lambda:None,heading=lambda *args:"chats",request=0):
        clock=Clock()
        desktop=Desktop(clock,frames)
        def provider(timeout):
            clock.advance(min(timeout,.04))
            return native(desktop.count)
        with patch.object(t,"_command_observation",side_effect=provider),patch.object(t,"_heading",side_effect=heading):
            result=t.observe(desktop,guard,(0,0,400,640),reference,"friends",
                             {"selection":"not_selected"},0,clock(),request,clock=clock,sleep=clock.advance)
        return desktop,result

    def test_separate_native_and_capture_intervals_show_render_lag(self):
        # 목적/방법: 선택은 첫 샘플, 새 채팅 헤딩은 둘째 캡처에 보이게
        # 만들어 네이티브/렌더 시간의 서로 다른 관측 구간을 검증한다.
        base,rail,chat=self.images()
        desk,r=self.observe(base,[rail,chat],lambda _i:{"selection":"selected"})
        self.assertEqual(desk.count,2)
        self.assertEqual(r["x11_command_return_ms"],100)
        self.assertEqual(r["first_native_chats_ms"],[125,165])
        self.assertEqual(r["first_rendered_chats_capture_ms"],[600,625])
        self.assertEqual(r["result"],"native_confirmation_precedes_capture")
        self.assertTrue(r["samples"][0]["rail_pixels_changed"])
        self.assertEqual(r["samples"][0]["rendered_heading"],"friends")
        self.assertEqual(r["stop"],"rendered_chats_observed")

    def test_rail_change_and_unsupported_selection_do_not_verify_transition(self):
        # 목적/방법: 좌측 레일만 달라지는 실패를 재현하고, 지원되지
        # 않는 접근성 값과 5초 만료를 전환 성공으로 착각하지 않는다.
        base,rail,_=self.images()
        d,r=self.observe(base,[rail],lambda _i:{"state":"observed","selection":"unavailable"})
        self.assertEqual(d.count,10)
        self.assertEqual(r["end_ms"],5100)
        self.assertTrue(r["samples"][0]["rail_pixels_changed"])
        self.assertIsNone(r["first_native_chats_ms"])
        self.assertIsNone(r["first_rendered_chats_capture_ms"])
        self.assertEqual(r["result"],"transition_unconfirmed")

    def test_native_receipt_distinguishes_unavailable_and_contradiction(self):
        # 목적/방법: 침묵(-1)은 '선택 안 됨'이 아니며 서로 모순되는
        # 제공자 값도 긍정 증거로 나오지 않도록 파싱한다.
        for wire,expected in (
                (b'{"uia_selected":-1,"msaa_selected":-1,"heading":"unavailable"}',"unavailable"),
                (b'{"uia_selected":1,"msaa_selected":0,"heading":"unavailable"}',"ambiguous"),
                (b'{"uia_selected":0,"msaa_selected":-1,"heading":"unavailable"}',"not_selected")):
            with patch.object(t,"_run",return_value=wire) as run:
                self.assertEqual(t._command_observation(.4)["selection"],expected)
                self.assertEqual(run.call_args.args[2],"observe_chat_tab_state")

    def test_guard_loss_prevents_capture_and_late_request_skips_diagnostic(self):
        # 목적/방법: 소유권이 사라진 뒤 화면을 찍거나 읽지 않고
        # 요청 전체 예산이 이미 소진됐을 때 추가 프로브를 보내지 않는다.
        base,_,_=self.images()
        def lost():
            raise DesktopError("other window")
        d,r=self.observe(base,[base],lambda _i:{"selection":"selected"},guard=lost)
        self.assertEqual(d.count,0)
        self.assertEqual(r["stop"],"capture_or_context_unverified")
        d,r=self.observe(base,[base],lambda _i:{"selection":"selected"},request=-22*t.NSEC)
        self.assertEqual(d.count,0)
        self.assertEqual(r["samples"],[])
