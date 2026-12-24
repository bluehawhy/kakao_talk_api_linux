import json
import os
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from PIL import Image,ImageDraw
from app.uia import tab_timeline as t
from app.desktop.desktop_control import DesktopError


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


class Process:
    def __init__(self,clock,finish_ns,raw):
        self.clock,self.finish_ns=clock,finish_ns
        self.killed=False
        self.waited=False
        read,write=os.pipe()
        self.stdout=os.fdopen(read,"rb")
        os.write(write,raw)
        os.close(write)
    def poll(self):
        if self.killed:
            return -9
        return 0 if self.clock()>=self.finish_ns else None
    def kill(self):
        self.killed=True
    def wait(self):
        self.waited=True
        return self.poll()


def wire(*,uia=-1,msaa=-1,heading="unavailable",identity=(9,10),xy=(0,0)):
    return json.dumps({"uia_selected":uia,"msaa_selected":msaa,"heading":heading,
                       "bounds":[*xy,400,640],"client_bounds":[*xy,400,640],
                       "identity":identity}).encode()


class TabTimelineTests(TestCase):
    @staticmethod
    def images():
        base=Image.new("RGB",(400,640),"white")
        rail=base.copy()
        ImageDraw.Draw(rail).rectangle((12,52,48,76),fill="red")
        chat=rail.copy()
        ImageDraw.Draw(chat).rectangle((80,28,126,64),fill="black")
        return base,rail,chat

    def observe(self,reference,frames,schedules,*,guard=lambda:None,heading=None,request=0):
        clock=Clock()
        desktop=Desktop(clock,frames)
        proc=[]
        planned=iter(schedules)
        def create(*args,**kwargs):
            interval,receipt=next(planned)
            self.assertEqual(args[0],t.NATIVE_COMMAND)
            p=Process(clock,clock()+interval,receipt)
            proc.append(p)
            return p
        with (patch.object(t.subprocess,"Popen",side_effect=create),
              patch.object(t,"_heading",side_effect=heading or (lambda *args,**kw:"chats"))):
            result=t.observe(desktop,guard,(0,0,400,640),(0,0,400,640),reference,"friends",
                             ({"selection":"not_selected"},(9,10)),0,clock(),request,
                             clock=clock,sleep=clock.advance)
        return desktop,result,proc

    def test_render_and_native_intervals_are_independent(self):
        # 목적/방법: Wine 처리 완료 전에 반초 간격으로 두 장 이상
        # 캡처하고, 이후 확인된 native 선택과 캡처 시각을 분리한다.
        base,rail,chat=self.images()
        desk,r,p=self.observe(base,[rail,chat],[(1_850_000_000,wire(uia=1,heading="uia_chats"))])
        self.assertGreaterEqual(desk.count,3)
        self.assertEqual(r["x11_command_return_ms"],100)
        self.assertEqual(r["first_rendered_chats_capture_ms"],[600,625])
        self.assertEqual(r["first_native_chats_ms"][0],100)
        self.assertGreaterEqual(r["first_native_chats_ms"][1],1950)
        self.assertEqual(r["result"],"both_confirmed_observation_intervals_overlap")
        self.assertTrue(r["samples"][0]["rail_pixels_changed"])
        self.assertEqual([f["capture_ms"][0] for f in r["samples"][:3]],[100,600,1100])
        self.assertEqual(r["stop"],"rendered_and_native_chats_observed")
        self.assertTrue(p[0].stdout.closed)
        self.assertFalse(p[0].killed)
        self.assertNotIn("identity",str(r))

    def test_native_timeout_does_not_shift_captures_and_children_are_reaped(self):
        # 목적/방법: 접근성이 계속 응답하지 않아도 서버 캡처는
        # 반초 간격이고 각 읽기 자식은 예산 만료 후 종료·회수된다.
        base,rail,_=self.images()
        d,r,p=self.observe(base,[rail],[(9*t.NSEC,wire()),(9*t.NSEC,wire())])
        self.assertEqual(d.count,10)
        self.assertEqual(r["end_ms"],5100)
        self.assertEqual([f["capture_ms"][0] for f in r["samples"]],list(range(100,5100,500)))
        self.assertEqual([x["state"] for x in r["native_observations"]],["timeout","timeout"])
        self.assertTrue(all(x.killed and x.waited and x.stdout.closed for x in p))
        self.assertIsNone(r["first_native_chats_ms"])
        self.assertIsNone(r["first_rendered_chats_capture_ms"])
        self.assertEqual(r["result"],"transition_unconfirmed")

    def test_changed_public_crop_gets_one_bounded_second_ocr_mode(self):
        # 목적/방법: 한 글자도 못 읽은 첫 OCR 결과가 같은 화면에
        # 영구 캐시되지 않도록, 동일 공개 영역에 두 번째 읽기를 검증한다.
        base,_,chat=self.images()
        modes=[]
        def read(*_,psm):
            modes.append(psm)
            return "unavailable" if psm==7 else "chats"
        _,r,_=self.observe(base,[chat],[(200_000_000,wire(uia=1))],heading=read)
        self.assertEqual(modes,[7,11])
        self.assertEqual(r["first_rendered_chats_capture_ms"],[100,125])
        self.assertEqual(r["samples"][1]["heading_ocr_mode"],11)
        self.assertEqual(r["samples"][1]["capture_ms"],[600,625])

    def test_native_receipt_distinguishes_unavailable_contradiction_and_wrong_geometry(self):
        # 목적/방법: 지원되지 않음과 제공자 모순을 선택으로 승격하지
        # 않고, X11과 맞지 않는 Win32 영역은 결과에서 제거한다.
        for raw,expected in ((wire(),"unavailable"),(wire(uia=1,msaa=0),"ambiguous"),
                             (wire(uia=0),"not_selected")):
            result,identity=t._decode_native(raw,(0,0,400,640))
            self.assertEqual(result["selection"],expected)
            self.assertEqual(identity,(9,10))
        result,identity=t._decode_native(wire(uia=1,xy=(200,0)),(0,0,400,640))
        self.assertEqual(result,{"state":"geometry_unverified"})
        self.assertIsNone(identity)

    def test_other_win32_identity_cannot_be_a_positive_sample(self):
        # 목적/방법: 같은 크기·위치라도 확인된 네이티브 창이
        # 달라지면 그 읽기를 채팅 전환 증거로 쓰지 않는다.
        base,_,_=self.images()
        _,r,_=self.observe(base,[base],[(200_000_000,wire(uia=1,identity=(15,16)))])
        self.assertEqual(r["native_observations"][0]["state"],"context_unverified")
        self.assertIsNone(r["first_native_chats_ms"])

    def test_guard_loss_immediately_cancels_live_native_and_skips_capture(self):
        # 목적/방법: 최초 소유권 검사 후 실제 창이 바뀌면 대기
        # 중인 읽기 자식을 먼저 정리하고 무관한 화면을 찍지 않는다.
        base,_,_=self.images()
        calls=[]
        def lost():
            calls.append(True)
            if len(calls)>1:
                raise DesktopError("other window")
        d,r,p=self.observe(base,[base],[(9*t.NSEC,wire(uia=1))],guard=lost)
        self.assertEqual(d.count,0)
        self.assertEqual(r["result"],"context_unverified")
        self.assertTrue(p[0].killed and p[0].waited and p[0].stdout.closed)
        self.assertEqual(r["native_observations"][0]["state"],"cancelled")

    def test_completed_child_first_observed_after_its_deadline_is_not_proof(self):
        # 목적/방법: 캡처가 처리 중인 사이 지나간 Wine 기한을
        # 늦게 발견하더라도, 그 결과를 제시간에 확인한 것으로 기록하지 않는다.
        clock=Clock()
        with patch.object(t.subprocess,"Popen",side_effect=lambda *_a,**_k:
                          Process(clock,clock()+2_800_000_000,wire(uia=1))):
            lane=t._NativeLane((0,0,400,640),(9,10),0,5*t.NSEC,lambda:None,clock)
            lane.poll()
            proc=lane.process
            clock.advance(2.9)
            lane.poll()
        self.assertTrue(proc.waited and proc.stdout.closed)
        self.assertEqual(lane.observations,[{"window_ms":[100,3000],"state":"timeout"}])

    def test_expired_overall_budget_starts_no_children_and_never_captures(self):
        # 목적/방법: 웹 요청 전체 예산이 소진됐으면 추가 프로브나
        # 스크린샷을 보내지 않고 기존 검증 결과 경로로 제어를 돌려준다.
        base,_,_=self.images()
        d,r,p=self.observe(base,[base],[],request=-22*t.NSEC)
        self.assertEqual(d.count,0)
        self.assertEqual(r["samples"],[])
        self.assertEqual(p,[])

    def test_reverse_keyboard_direction_observes_friends_not_chats(self):
        # 친구 후보 전용 native selector 및 독립 OCR 반대 방향. 원래 클릭
        # 계측의 X11 명령 시간 대신 ACK→Wine 응답 시간을 명시한다.
        base,_,friends=self.images()
        clock=Clock()
        desktop=Desktop(clock,[friends])
        def launch(command,**_):
            self.assertEqual(command[2],"observe_friends_tab_state")
            return Process(clock,clock()+100_000_000,wire(msaa=1,heading="msaa_friends"))
        with (patch.object(t.subprocess,"Popen",side_effect=launch),
              patch.object(t,"_heading",return_value="friends")):
            result=t.observe(desktop,lambda:None,(0,0,400,640),(0,0,400,640),base,"chats",
                             ({"selection":"not_selected"},(9,10)),0,clock(),0,
                             clock=clock,sleep=clock.advance,target="friends",transport="native_tab_space")
        self.assertEqual(result["stop"],"rendered_and_native_friends_observed")
        self.assertEqual(result["dispatch_clock"],"server_prekey_ack")
        self.assertEqual(result["first_rendered_target_capture_ms"],[100,125])
        self.assertIsNotNone(result["first_native_target_ms"])
        self.assertNotIn("x11_command_return_ms",result)
