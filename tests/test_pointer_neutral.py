"""Synthetic prior-rail hover regression; never touch a real desktop."""
import base64
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from app import pointer_neutral as park
from app.desktop_control import DesktopError
from app.auto_self_room import AutoSelfError
from app.ownership_probe import ClipRecovery


def png(image):
    f=BytesIO()
    image.save(f,format="PNG")
    return f.getvalue()


def frame(geo):
    x,y,w,h=geo
    return {"bounds":list(geo),"rows":[
        [1,0,0,w,h-60,50033,0,0,0,0,0],
        [3,6,22,56,56,50019,0,1,3,0,48],
        [4,6,82,56,56,50019,0,1,1,0,48],
        [8,w-96,0,32,26,50000,0,1,3,0,48],
        [9,w-64,0,32,26,50000,0,1,3,0,48],
        [10,w-32,0,32,26,50000,0,1,3,0,48],
    ],"png":base64.b64encode(png(Image.new("RGB",(w,h),"white"))).decode()}


class NeutralPointerTests(TestCase):
    def run_park(self,geo,*,target_kind=4,fail=None,frame_mutator=None,source_path=(1,7,8),
                 old=None,exact=False,clip_scenario=None,events=None):
        # 목적/방법: 같은 원본/최대화 창 relative rail에서 기존 hover를
        # 떠날 때도 마우스 클릭은 전혀 실행하지 않고 빈 strip에만 배치한다.
        x,y,w,h=geo
        data=frame(geo)
        if frame_mutator is not None:
            frame_mutator(data)
        old=old if old is not None else (x+34,y+50)
        current=[old]
        path=[source_path]
        commands=[]
        events=events if events is not None else []
        captures=[0]
        guard=Mock()
        def observe():
            if fail=="held":
                raise AutoSelfError("pointer_button_held")
            return current[0],path[0]
        def move(*cmd,**kw):
            commands.append(cmd)
            events.append(("move",cmd))
            current[0]=(int(cmd[2]),int(cmd[3]))
            if fail=="foreign":
                path[0]=(1,123)
        def capture():
            image=Image.new("RGB",(1280,800),"white")
            captures[0]+=1
            if current[0]!=old:
                if fail=="unstable":
                    draw=ImageDraw.Draw(image)
                    draw.rectangle((x+12,y+47,x+56,y+78),fill=("black" if captures[0]%2 else "white"))
                if fail=="list_changes":
                    draw=ImageDraw.Draw(image)
                    draw.rectangle((x+100,y+200,x+w-1,y+h-80),fill=("blue" if captures[0]%2 else "white"))
            return png(image)
        dest=(x+34,y+(110 if target_kind==4 else 50))
        def strict_clip(xid,point,guard):
            events.append(("clip",xid,point))
            guard()
            if clip_scenario=="moved":
                current[0]=(old[0]+1,old[1])
                guard()
            if clip_scenario in {"recover","natural"}:
                path[0]=(1,7,8)
                guard()
                return clip_scenario=="recover"
            if clip_scenario=="held":
                raise AutoSelfError("pointer_button_held")
            return False
        clip=ClipRecovery()
        with patch.object(park.time,"sleep"),patch("app.ownership_probe.release_matching_clip",side_effect=strict_clip):
            try:
                result=park.park_from_rail(data,7,dest,guard=guard,observe=observe,move=move,capture=capture,
                                           exact_rail=exact,recovery=clip)
            except DesktopError as exc:
                result=str(exc)
            if clip.attempted:
                # The same action object cannot recover some new overlay
                # a second time after the original strict clip attempt.
                events.append(("second_attempt",clip.attempt(7,dest,guard)))
        return result,commands,data

    def test_previous_rail_moves_only_to_unoccupied_title_strip_at_two_sizes(self):
        for geo in ((440,80,400,640),(0,0,1280,800)):
            with self.subTest(geo=geo):
                point,commands,data=self.run_park(geo,fail="list_changes")
                x,y,w,h=geo
                self.assertEqual(point,(x+w//2,y+9))
                self.assertEqual(commands,[("xdotool","mousemove",str(point[0]),str(point[1]))])
                self.assertFalse(any(park._inside((point[0]-x,point[1]-y), park._rect(r))
                                     for r in data["rows"] if r[5]!=50033))

    def test_exact_rail_from_owned_body_uses_neutral_even_not_prior_hover(self):
        # 목적/방법: 실제 normal #4 이전 포인터 (640,400)가 rail 밖임을 재현.
        # 같은 main 소유권으로 확인되면 위의 빈 영역으로 1회 이동한다.
        events=[]
        result,commands,_=self.run_park((440,80,400,640),old=(640,400),exact=True,events=events)
        self.assertEqual(result,(640,89))
        self.assertEqual(commands,[("xdotool","mousemove","640","89")])
        self.assertEqual([e[0] for e in events],["move"])

    def test_exact_rail_old_clip_is_recovered_before_neutral_motion(self):
        # 실제 max #3: 이전 커서는 (34,110), full-screen clip leaf가
        # 현재 main을 가린다. strict recovery→same old point→neutral,
        # 한 action 내 clip 복구는 한 번만 허용.
        for scenario in ("recover","natural"):
            events=[]
            result,commands,_=self.run_park((0,0,1280,800),target_kind=3,old=(34,110),
                    source_path=(1,18874373),exact=True,clip_scenario=scenario,events=events)
            self.assertEqual(result,(640,9))
            self.assertEqual(commands,[("xdotool","mousemove","640","9")])
            self.assertEqual(events,[("clip",7,(34,110)),("move",commands[0]),("second_attempt",False)])

    def test_failed_or_changed_old_clip_never_moves_or_clicks(self):
        for scenario,reason in (("foreign","neutral_pointer_unverified"),
                                ("moved","neutral_pointer_changed"),
                                ("held","pointer_button_held")):
            with self.subTest(scenario=scenario):
                events=[]
                result,commands,_=self.run_park((0,0,1280,800),target_kind=3,old=(34,110),
                        source_path=(1,18874373),exact=True,clip_scenario=scenario,events=events)
                self.assertEqual(result,reason)
                self.assertEqual(commands,[])
                self.assertEqual(events,[("clip",7,(34,110)),("second_attempt",False)])

    def test_already_parked_returns_fresh_read_point_without_second_motion(self):
        result,commands,_=self.run_park((0,0,1280,800),old=(640,9),exact=True)
        self.assertEqual(result,(640,9))
        self.assertEqual(commands,[])

    def test_outside_client_never_recovers_foreign_old_pointer(self):
        events=[]
        result,commands,_=self.run_park((440,80,400,640),old=(34,50),exact=True,
                        source_path=(1,18874373),clip_scenario="recover",events=events)
        self.assertIsNone(result)
        self.assertEqual(commands,[])
        self.assertEqual(events,[])

    def test_same_tab_and_unowned_source_do_not_move(self):
        for options in ({"target_kind":3}, {"source_path":(1,123)}):
            result,commands,_=self.run_park((440,80,400,640),**options)
            self.assertIsNone(result)
            self.assertEqual(commands,[])

    def test_button_held_before_any_motion_rejects(self):
        result,commands,_=self.run_park((440,80,400,640),fail="held")
        self.assertEqual(result,"pointer_button_held")
        self.assertEqual(commands,[])

    def test_unknown_title_strip_is_never_guessed(self):
        def cover(data):
            data["rows"].append([11,70,0,330,26,50004,0,1,0,0,48])
        result,commands,_=self.run_park((440,80,400,640),frame_mutator=cover)
        self.assertEqual(result,"neutral_pointer_unavailable")
        self.assertEqual(commands,[])

    def test_foreign_overlay_and_rail_repaint_never_authorize_followup(self):
        for failure,reason in (("foreign","neutral_pointer_unverified"),("unstable","neutral_pointer_unstable")):
            result,commands,_=self.run_park((440,80,400,640),fail=failure)
            self.assertEqual(result,reason)
            self.assertEqual(len(commands),1)
