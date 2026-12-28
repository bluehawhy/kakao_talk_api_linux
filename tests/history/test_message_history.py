from pathlib import Path
from io import BytesIO
import time
from types import SimpleNamespace
from contextlib import contextmanager
from threading import Event, Thread
from app.desktop.desktop_control import DesktopLockTimeout
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.history import message_history as h
from app import main, gateway


def msg(key,y=0,side="left"):
    return h.BubbleFrame(side,key,y)


class SelectionTests(unittest.TestCase):
    def test_initial_latest_ten_received_not_outgoing(self):
        # 목적/방법: 처음 저장할 때 나의 메시지는 제외하고 받은 말풍선만 최근 10개 선택.
        items=[msg(str(i),side="right" if i%2 else "left") for i in range(30)]
        mode, selected=h.select_new(items,[],[],exhausted=True)
        self.assertEqual(mode,"initial")
        self.assertEqual([x.key for x in selected],[str(i) for i in range(10,30,2)])

    def test_incremental_preserves_repeated_new_text(self):
        # 목적/방법: 이전 기준 이후 같은 내용이 두 번 와도 개별 행으로 유지한다.
        items=[msg("a"),msg("b"),msg("out",side="right"),msg("b"),msg("b"),msg("c")]
        mode,selected=h.select_new(items,["a","b"],["a","b"],exhausted=True)
        self.assertEqual(mode,"incremental")
        self.assertEqual([x.key for x in selected],["b","b","c"])

    def test_no_new_messages(self):
        # 목적/방법: 마지막으로 저장된 메시지가 최신이면 0건으로 끝난다.
        self.assertEqual(h.select_new([msg("a"),msg("b")],["a","b"],["a","b"],exhausted=True),("incremental",[]))

    def test_missing_anchor_fallback_and_overlap_safety(self):
        # 목적/방법: 기준이 사라졌으면 최근 10개, 중복 여부를 증명할 수 없으면 미저장.
        items=[msg(str(i)) for i in range(15)]
        self.assertIsNone(h.select_new(items,["old1","old2"],["old1","old2"],exhausted=False))
        mode,result=h.select_new(items,["old1","old2"],["old1","old2"],exhausted=True)
        self.assertEqual((mode,len(result)),("fallback_gap",10))
        with self.assertRaisesRegex(h.HistoryError,"history_anchor_ambiguous"):
            h.select_new(items,["old1","old2"],["old1","old2","12"],exhausted=True)

    def test_ambiguous_anchor_blocks(self):
        # 목적/방법: 반복 문맥이 두 군데 존재할 때 어느 쪽 이후인지 추측하지 않는다.
        items=[msg(k) for k in "ababz"]
        self.assertIsNone(h.anchor_index(items,["a","b"]))
        with self.assertRaisesRegex(h.HistoryError,"history_anchor_ambiguous"):
            h.select_new(items,["a","b"],["a","b"],exhausted=True)

    def test_scroll_merge_requires_overlap_and_geometry(self):
        # 목적/방법: 한 페이지 위로 이동해 겹친 두 버블을 정확히 한 번만 이어 붙인다.
        newer=[msg("b",15),msg("c",55),msg("d",100)]
        older=[msg("a",15),msg("b",90),msg("c",130)]
        self.assertEqual([x.key for x in h.merge_older(older,newer,newer)],list("abcd"))
        with self.assertRaisesRegex(h.HistoryError,"history_scroll_overlap_unverified"):
            h.merge_older([msg("a",15),msg("b",90),msg("c",110)],newer,newer)
        with self.assertRaisesRegex(h.HistoryError,"history_scroll_overlap_unverified"):
            h.merge_older([msg("a",15),msg("x",90)],newer,newer)

    def test_crop_only_and_outgoing_not_retained(self):
        # 목적/방법: 파란 대화 배경의 흰색/노란색 말풍선을 별도로 검출하며 발신 이미지 사본은 보존하지 않는다.
        image=Image.new("RGB",(380,240),"#b4c8d8")
        draw=ImageDraw.Draw(image)
        draw.rounded_rectangle((42,23,211,65),radius=7,fill="white")
        draw.rounded_rectangle((160,100,345,141),radius=8,fill="#ffeb37")
        rows=h.view_bubbles(image)
        self.assertEqual([r.side for r in rows],["left","right"])
        self.assertIsNotNone(rows[0].crop)
        self.assertIsNone(rows[1].crop)
        with self.assertRaises(h.HistoryError):
            h.view_bubbles(Image.new("RGB",(380,240),"white"))

    def test_widescreen_conversation_crop_passes_but_area_cap_is_kept(self):
        # 목적/방법: 운영 최대화 크기에서도 각 말풍선을 분리하되 픽셀 예산은 유지한다.
        image=Image.new("RGB",(1276,576),"#b4c8d8")
        draw=ImageDraw.Draw(image)
        draw.rounded_rectangle((45,42,211,82),radius=6,fill="white")
        draw.rounded_rectangle((1000,140,1210,180),radius=6,fill="#ffeb37")
        self.assertEqual([row.side for row in h.view_bubbles(image)],["left","right"])
        for size in ((1281,576),(1280,800)):
            with self.subTest(size=size), self.assertRaisesRegex(h.HistoryError,"history_region_unverified"):
                h.view_bubbles(Image.new("RGB",size,"#b4c8d8"))

    def test_region_uses_live_composer_position(self):
        # 목적/방법: 창 위치 및 크기가 바뀌어도 메시지 영역은 상대 좌표로 재계산한다.
        row=[3,0,520,400,90,50004,1,1,0,0,48]
        data={"bounds":[400,80,400,640],"native_geometry":(400,80,400,640),"rows":[]}
        self.assertEqual(h.history_region(data,row),(402,163,798,595))
        moved={**data,"bounds":[0,0,408,674],"native_geometry":(0,0,408,674)}
        self.assertEqual(h.history_region(moved,row),(2,87,406,515))
        with self.assertRaises(h.HistoryError):
            h.history_region({**data,"native_geometry":(0,0,400,640)},row)


class ReaderTests(unittest.TestCase):
    def test_missing_composer_uses_stable_read_only_visual_boundary(self):
        # Verify a visible outgoing bubble can be scanned without an Edit;
        # an own-room outgoing-only fixture must save no received messages.
        geometry=(43,72,400,640)
        frame=Image.new("RGB",(443,712),"#888888")
        draw=ImageDraw.Draw(frame)
        draw.rectangle((43,72,442,591),fill="#b4c8d8")
        draw.rectangle((43,592,442,711),fill="white")
        draw.rounded_rectangle((240,330,410,366),radius=6,fill="#ffeb37")
        buf=BytesIO(); frame.save(buf,format="PNG")
        desktop=Mock()
        desktop.screenshot_png.return_value=buf.getvalue()
        hybrid=Mock(desktop=desktop)
        hybrid._snapshot_room.return_value=({"native_geometry":geometry},None,None)
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="테스트방")
        with patch.object(h,"_geometry",return_value=geometry),\
             patch.object(h,"_pointer_path",return_value=((243,371),(42,))),\
             patch.object(h,"_run"),patch.object(h.time,"sleep"),\
             patch.object(h,"decode_received") as decode:
            self.assertEqual(h.Reader(hybrid).scan(focus.title,[],[],lambda:None,None,focus=focus),("initial",[]))
        decode.assert_not_called()
        desktop.click.assert_not_called()
        desktop.press.assert_not_called()

    def test_visual_region_rejects_non_chat_and_moving_boundary(self):
        # Reject a similarly placed white band on a non-chat background,
        # and keep the archive unchanged when the editor moves between frames.
        def frame(edge,bg):
            img=Image.new("RGB",(400,640),bg)
            ImageDraw.Draw(img).rectangle((0,edge,399,639),fill="white")
            return img
        good=frame(520,"#b4c8d8")
        coordinates=(43,72,400,640)
        self.assertEqual(h.visual_history_region(coordinates,good,good),(45,155,441,587))
        for bad in (frame(529,"#b4c8d8"),frame(520,"#808080"),Image.new("RGB",(400,640),"white")):
            with self.subTest(bad=bad),self.assertRaisesRegex(h.HistoryError,"history_region_unverified"):
                h.visual_history_region(coordinates,good,bad)

    def test_wheel_waits_for_exact_pointer_without_second_move(self):
        # 목적/방법: X11 이동 직후 이전 좌표가 보고되면 읽기만 다시 수행.
        # 정확한 위치와 방의 소유권이 확인되기 전에는 실행을 허용하지 않는다.
        old=((3,5),(7,))
        exact=((200,299),(1,42,12))
        with patch.object(h,"_pointer_path",side_effect=[old,old,exact,exact]), \
             patch.object(h,"_run") as run,patch.object(h.time,"sleep") as sleep:
            guard=Mock()
            h._position_history_wheel((2,83,398,515),42,guard)
            run.assert_called_once_with("xdotool","mousemove","200","299",timeout=1)
            sleep.assert_called_once_with(.05)
            self.assertEqual(guard.call_count,2)

    def test_wheel_uses_only_exact_owned_alternate_if_center_is_covered(self):
        # 목적/방법: 중앙 지점이 다른 창에 가려졌을 때 무작정 클릭하지 않고
        # 현재 방의 좌표와 창 계층이 일치한 대화 영역에서만 휠을 허용한다.
        center=((200,299),(1,99))
        alternate=((101,299),(1,42,12))
        with patch.object(h,"_pointer_path",side_effect=[center,center,alternate,alternate]), \
             patch.object(h,"_run") as run,patch("builtins.print") as log:
            h._position_history_wheel((2,83,398,515),42,Mock())
        run.assert_called_once_with("xdotool","mousemove","101","299",timeout=1)
        log.assert_called_once_with("KAKAO_HISTORY wheel pointer_verified",2,9,
            "position_rejected",0,"owner_rejected",1,flush=True)

    def test_wheel_searches_above_a_fully_covered_middle_band(self):
        # 목적/방법: 중앙 가로 3점이 모두 가려져도 상단 가로 지점의 소유권을 별도로 확인.
        point=[(200,299)]
        def move(*args,**kwargs):
            point[0]=tuple(map(int,args[2:]))
        def pointer():
            return point[0],(1,42) if point[0][1]<299 else (1,99)
        with patch.object(h,"_run",side_effect=move),patch.object(h,"_pointer_path",side_effect=pointer), \
             patch.object(h.time,"sleep"):
            h._position_history_wheel((2,83,398,515),42,Mock())
        self.assertEqual(point[0],(200,191))

    def test_history_all_wheel_targets_unowned_never_scrolls_or_decodes(self):
        # 목적/방법: 모든 지점이 다른 창에 속하면 실제 Reader 경로에서
        # 휠과 본문 판독을 차단한다. 로그에는 소유 실패 횟수만 남긴다.
        self.enterContext(patch("app.uia.ownership_probe.release_matching_clip",return_value=False))
        desktop=Mock()
        desktop.raise_active_window.return_value=False
        hybrid=Mock(desktop=desktop)
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="본인 방")
        composer=[3,0,520,400,90,50004,1,1,0,0,48]
        hybrid._snapshot_room.return_value=({"bounds":[0,0,400,640],
            "native_geometry":(0,0,400,640),"rows":[]},composer,None)
        pixels=BytesIO()
        Image.new("RGB",(400,640),"#b4c8d8").save(pixels,format="PNG")
        desktop.screenshot_png.return_value=pixels.getvalue()
        actual=[(200,299)]
        def move(*args,**kwargs):
            actual[0]=tuple(map(int,args[2:]))
        with patch.object(h,"_geometry",return_value=(0,0,400,640)), \
             patch.object(h,"_pointer_path",side_effect=lambda:(actual[0],(1,99))), \
             patch.object(h,"_run",side_effect=move),patch.object(h,"decode_received") as decode, \
             patch("builtins.print") as log, \
             patch.object(h.window_maximize,"alternate_verified_mode",return_value=False):
            with self.assertRaisesRegex(h.HistoryError,"history_pointer_unverified"):
                h.Reader(hybrid).scan(focus.title,[],[],Mock(),None,focus=focus)
        desktop.scroll.assert_not_called()
        decode.assert_not_called()
        log.assert_any_call("KAKAO_HISTORY wheel pointer_unverified",9,
            "position_rejected",0,"owner_rejected",9,flush=True)
        log.assert_any_call("KAKAO_HISTORY pointer_paths","expected",42,
            "rect",(2,83,398,515),"paths",[(1,99)],flush=True)

    def test_covered_history_raises_only_same_window_and_rechecks_pointer(self):
        # 목적/방법: 첫 스크롤 전 포인터 경로가 다른 창이면 정확한 활성 창만 앞으로
        # 가져오고, 다시 확인되기 전에는 절대로 휠을 전달하지 않는다.
        self.enterContext(patch("app.uia.ownership_probe.release_matching_clip",return_value=False))
        for recovered in (True, False):
            with self.subTest(recovered=recovered):
                desktop=Mock()
                hybrid=Mock(desktop=desktop)
                focus=SimpleNamespace(window=42,pid=8,process_start="9",title="정확한 방")
                g=(0,0,400,640)
                composer=[3,0,520,400,90,50004,1,1,0,0,48]
                hybrid._snapshot_room.return_value=({"bounds":g,"native_geometry":g,"rows":[]},composer,None)
                pic=Image.new("RGB",(400,640),"#b4c8d8")
                ImageDraw.Draw(pic).rounded_rectangle((250,160,350,200),radius=7,fill="#ffeb37")
                out=BytesIO()
                pic.save(out,format="PNG")
                desktop.screenshot_png.return_value=out.getvalue()
                point=[(200,299)]
                raised=[False]
                def raise_room(xid,*,guard):
                    self.assertEqual(xid,42)
                    guard()
                    raised[0]=True
                    return True
                def move(*args,**kwargs):
                    point[0]=tuple(map(int,args[2:]))
                def wheel(*args,**kwargs):
                    self.assertTrue(raised[0] and recovered)
                desktop.raise_active_window.side_effect=raise_room
                desktop.scroll.side_effect=wheel
                with patch.object(h,"_geometry",return_value=g), \
                     patch.object(h,"_pointer_path",side_effect=lambda:(point[0],(1,42) if raised[0] and recovered else (1,99))), \
                     patch.object(h,"_run",side_effect=move),patch.object(h.time,"sleep"), \
                     patch.object(h.window_maximize,"alternate_verified_mode",return_value=False):
                    if recovered:
                        self.assertEqual(h.Reader(hybrid).scan(focus.title,[],[],Mock(),None,focus=focus),("initial",[]))
                    else:
                        with self.assertRaisesRegex(h.HistoryError,"history_pointer_unverified"):
                            h.Reader(hybrid).scan(focus.title,[],[],Mock(),None,focus=focus)
                        desktop.scroll.assert_not_called()
                desktop.raise_active_window.assert_called_once()
                desktop.click.assert_not_called()

    def test_wheel_unowned_resize_reacquires_same_room_before_first_scroll(self):
        # 목적/방법: 9점과 창 올리기가 모두 실패하면 같은 창의 크기만 한 번 변경.
        # 새 크기에서 캡처, 포인터 검증이 통과하기 전엔 스크롤하지 않는다.
        self.enterContext(patch("app.uia.ownership_probe.release_matching_clip",return_value=False))
        desktop=Mock()
        desktop.raise_active_window.return_value=True
        hybrid=Mock(desktop=desktop)
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="합성방")
        state={"g":(0,0,400,640),"point":(200,299),"resized":False}
        def snap(*args,**kw):
            g=state["g"]
            return ({"bounds":g,"native_geometry":g,"rows":[]},
                    [3,0,g[3]-120,g[2],90,50004,1,1,0,0,48],None)
        hybrid._snapshot_room.side_effect=snap
        def screenshot():
            pic=Image.new("RGB",state["g"][2:],"#b4c8d8")
            ImageDraw.Draw(pic).rounded_rectangle((250,160,350,200),radius=7,fill="#ffeb37")
            out=BytesIO();pic.save(out,format="PNG");return out.getvalue()
        desktop.screenshot_png.side_effect=screenshot
        def resize(auth,target):
            self.assertEqual(target.xid,42)
            desktop.scroll.assert_not_called()
            state.update(g=(0,0,600,640),resized=True)
            return True
        def move(*args,**kw):
            state["point"]=tuple(map(int,args[2:]))
        def pointer():
            return state["point"],(1,42) if state["resized"] else (1,99)
        desktop.scroll.side_effect=lambda *a,**k:self.assertTrue(state["resized"])
        with patch.object(h,"_geometry",side_effect=lambda *_:state["g"]), \
             patch.object(h,"_pointer_path",side_effect=pointer),patch.object(h,"_run",side_effect=move), \
             patch.object(h.window_maximize,"alternate_verified_mode",side_effect=resize) as change, \
             patch.object(h.time,"sleep"):
            self.assertEqual(h.Reader(hybrid).scan(focus.title,[],[],Mock(),None,focus=focus),("initial",[]))
        change.assert_called_once()
        self.assertEqual(hybrid._snapshot_room.call_count,2)
        desktop.click.assert_not_called()

    def test_real_desktop_lock_serializes_send_and_read(self):
        # 목적/방법: 실제 데스크톱 잠금을 다른 스레드에서 점유한 동안 수신 작업이 인증/창 열기 단계에 진입하지 못하고,
        # 해제된 뒤 이어지는지 검증한다. 실제 카카오톡 UI는 열지 않는다.
        occupied, release, entered, finished=Event(),Event(),Event(),Event()
        errors=[]
        def send_fixture():
            with h.desktop_transaction(timeout=2):
                occupied.set()
                if not release.wait(2):
                    errors.append("send_fixture_timeout")
        def read_fixture():
            try:
                h.Reader(Mock()).scan("방",[],[],auth,None)
            except HTTPException:
                pass
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                finished.set()
        def auth():
            entered.set()
            raise HTTPException(401)
        sender=Thread(target=send_fixture)
        reader=Thread(target=read_fixture)
        sender.start()
        try:
            self.assertTrue(occupied.wait(1))
            reader.start()
            self.assertFalse(entered.wait(.1))
        finally:
            release.set()
            sender.join(2)
            if reader.is_alive(): reader.join(2)
        self.assertTrue(entered.is_set())
        self.assertTrue(finished.is_set())
        self.assertEqual(errors,[])

    def test_reader_waits_for_desktop_then_rechecks_authorization(self):
        # 목적/방법: 전송 작업과 충돌 시 30초까지 기다리며, 잠금 획득 후 인증 만료면 방을 열지 않는다.
        calls=[]
        @contextmanager
        def lock(timeout):
            calls.append(timeout)
            yield
        hybrid=Mock()
        reader=h.Reader(hybrid)
        def expired():
            raise HTTPException(401)
        with patch.object(h,"desktop_transaction",side_effect=lock),patch.object(h,"open_registered_room") as opened:
            with self.assertRaises(HTTPException):
                reader.scan("방",[],[],expired,None)
            opened.assert_not_called()
        self.assertEqual(calls,[30])

    def test_reader_scans_one_exact_room_restores_bottom_and_decodes_only_new(self):
        # 목적/방법: 합성 스크롤 화면으로 수신 기준까지 역탐색한 뒤 새 말풍선만 해석하는 전체 흐름을 검증.
        desktop=Mock()
        hybrid=Mock(desktop=desktop)
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="정확한 방")
        composer=[3,0,520,400,90,50004,1,1,0,0,48]
        data={"bounds":[0,0,400,640],"native_geometry":(0,0,400,640),"rows":[]}
        hybrid._snapshot_room.return_value=(data,composer,None)
        screens=[Image.new("RGB",(400,640),(10,100,200)),Image.new("RGB",(400,640),(20,100,200))]
        position=[0]
        def png():
            buf=BytesIO();screens[position[0]].save(buf,format="PNG");return buf.getvalue()
        def wheel(direction,steps):
            position[0]=min(1,position[0]+1) if direction=="up" else 0
        desktop.screenshot_png.side_effect=png
        desktop.scroll.side_effect=wheel
        def bubbles(img,**kw):
            return ([msg("c",15),msg("d",55),msg("e",100)] if img.getpixel((0,0))[0]==10
                    else [msg("a",10),msg("b",50,side="left"),msg("c",90),msg("d",130)])
        with patch.object(h,"open_registered_room",return_value=focus) as opened,\
             patch.object(h,"_geometry",return_value=(0,0,400,640)),\
             patch.object(h,"_pointer_path",return_value=((200,299),(42,))),\
             patch.object(h,"_run") as run,patch.object(h.time,"sleep"),\
             patch.object(h,"view_bubbles",side_effect=bubbles),\
             patch.object(h,"decode_received",side_effect=lambda item,deadline:(item.key,item.key,99)) as decode:
            # rect is (2,83,398,515), wheel point center is (200,299).
            authorize=lambda:None
            mode,rows=h.Reader(hybrid).scan("정확한 방",["a","b"],["a","b"],authorize,time.monotonic()+10)
        opened.assert_called_once_with("정확한 방",authorize=authorize)
        self.assertEqual(mode,"incremental")
        self.assertEqual([x[1] for x in rows],["c","d","e"])
        self.assertEqual(decode.call_count,3)
        self.assertEqual(position[0],0)
        self.assertTrue(all(call.args[:2]==("xdotool","mousemove") for call in run.call_args_list))
        desktop.press.assert_not_called()
        desktop.paste_text.assert_not_called()

    def test_flat_blue_history_distinguishes_painted_bubbles(self):
        # 목적/방법: 균일한 파란 배경과 작은 말풍선이 그려진 화면을 구별한다.
        page=Image.new("RGB",(1276,576),"#b5c8da")
        self.assertTrue(h._flat_blue_history(page))
        ImageDraw.Draw(page).rounded_rectangle((1140,140,1210,174),radius=6,fill="#ffeb37")
        self.assertFalse(h._flat_blue_history(page))
        self.assertFalse(h._flat_blue_history(Image.new("RGB",page.size,"white")))

    def test_restore_is_bound_to_maximized_same_room(self):
        # 목적/방법: 최대화 상태에서만 동일 창으로 복원하고, 정상 창이나 불확실한 대상에는 실행하지 않는다.
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="정확한 방")
        hybrid=Mock()
        approve=Mock()
        target=h.window_maximize.Window(42,8,"9","정확한 방")
        with patch.object(h.window_maximize,"display_mode",side_effect=[
                {"mode":"normal"},{"mode":"maximized"},{"mode":"normal","state":"changed"}]) as display:
            self.assertFalse(h._restore_blank_history(hybrid,focus,approve))
            self.assertEqual(display.call_count,1)
            self.assertTrue(h._restore_blank_history(hybrid,focus,approve))
            display.assert_called_with(approve,"restore",expected=target)
            self.assertTrue(all(c.kwargs["expected"]==target for c in display.call_args_list))
        with patch.object(h.window_maximize,"display_mode",side_effect=h.NamedChatError("maximize_target_changed")) as display:
            with self.assertRaisesRegex(h.NamedChatError,"maximize_target_changed"):
                h._restore_blank_history(hybrid,focus,approve)
            display.assert_called_once()

    def test_blue_maximized_history_reacquires_geometry_once(self):
        # 목적/방법: 실제 픽셀로 말풍선 감지를 실행해 1280×800 배경 실패 후 853×600에서 재검사한다.
        # 재검사에도 말풍선이 없으면 저장 가능한 0건으로 성공시키지 않고 두 번째 복원도 하지 않는다.
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="정확한 방")
        blue="#b5c8da"
        for paints in (True,False):
            with self.subTest(paints=paints):
                hybrid=Mock()
                mode={"restored":False}
                def geometry(*args):
                    return (0,0,853,600) if mode["restored"] else (0,0,1280,800)
                def snapshot(*args,**kwargs):
                    g=geometry()
                    y=g[3]-108
                    return {"bounds":g,"native_geometry":g,"rows":[]},[3,0,y,g[2],95,50004,1,1,0,0,48],None
                def screenshot():
                    image=Image.new("RGB",geometry()[2:],blue)
                    if paints and mode["restored"]:
                        # 발신만 있는 본인 방과 유사: 화면 읽기는 성공하고 수신 저장은 0건.
                        ImageDraw.Draw(image).rounded_rectangle((700,190,812,232),radius=6,fill="#ffeb37")
                    out=BytesIO()
                    image.save(out,format="PNG")
                    return out.getvalue()
                def display(approve, action=None, *, expected):
                    self.assertEqual(expected.xid,42)
                    if action is None:
                        return {"mode":"maximized"}
                    self.assertEqual(action,"restore")
                    mode["restored"]=True
                    return {"mode":"normal","state":"changed"}
                hybrid._snapshot_room.side_effect=snapshot
                hybrid.desktop.screenshot_png.side_effect=screenshot
                with patch.object(h,"_geometry",side_effect=geometry), \
                     patch.object(h,"_position_history_wheel",return_value=(100,150)), \
                     patch.object(h,"_pointer_path",return_value=((100,150),(1,42))), \
                     patch.object(h.time,"sleep"),patch.object(h.window_maximize,"display_mode",side_effect=display) as size, \
                     patch.object(h,"decode_received") as decode:
                    reader=h.Reader(hybrid)
                    if paints:
                        self.assertEqual(reader.scan(focus.title,[],[],lambda:None,None,focus=focus),("initial",[]))
                    else:
                        with self.assertRaisesRegex(h.HistoryError,"history_blue_render_unverified"):
                            reader.scan(focus.title,[],[],lambda:None,None,focus=focus)
                self.assertEqual(hybrid._snapshot_room.call_count,2)
                self.assertEqual(size.call_count,2)
                decode.assert_not_called()
                hybrid.desktop.press.assert_not_called()

    def test_history_partial_wheel_failure_is_not_replayed(self):
        # 목적/방법: 스크롤 프로세스 실패가 부분 입력을 뜻할 수 있으므로
        # 두 번째 스크롤, 리사이즈, 저장 준비를 하지 않는다.
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="본인")
        hybrid=Mock()
        geo=(0,0,400,640)
        hybrid._snapshot_room.return_value=({"bounds":geo,"native_geometry":geo,"rows":[]},
                                               [3,0,532,400,95,50004,1,1,0,0,48],None)
        out=BytesIO()
        img=Image.new("RGB",geo[2:],"#b5c8da")
        ImageDraw.Draw(img).rounded_rectangle((270,190,382,232),radius=6,fill="#ffeb37")
        img.save(out,format="PNG")
        hybrid.desktop.screenshot_png.return_value=out.getvalue()
        hybrid.desktop.scroll.side_effect=h.DesktopError("wheel timeout")
        with patch.object(h,"_geometry",return_value=geo), \
             patch.object(h,"_position_history_wheel",return_value=(100,150)), \
             patch.object(h,"_pointer_path",return_value=((100,150),(1,42))), \
             patch.object(h.window_maximize,"alternate_verified_mode") as resize:
            with self.assertRaisesRegex(h.HistoryError,"history_scroll_unconfirmed"):
                h.Reader(hybrid).scan(focus.title,[],[],lambda:None,None,focus=focus)
        hybrid.desktop.scroll.assert_called_once_with("down",steps=8)
        hybrid.desktop.raise_active_window.assert_not_called()
        resize.assert_not_called()

    def test_history_uses_room_clip_only_before_exact_wheel_point(self):
        # 목적/방법: 현재 방 이름으로만 복구 요청하고, 같은 좌표와 실제 방 XID
        # 아래의 포인터 경로를 다시 확인한 뒤 스크롤 지점을 넘긴다.
        point=(200,299)
        recovery=h.ClipRecovery(room_title="본인")
        guarded=Mock()
        with patch.object(h,"_pointer_path",side_effect=[(point,(1,9)),(point,(1,42)),(point,(1,42))]), \
             patch("app.uia.ownership_probe.release_matching_clip",return_value=True) as release:
            self.assertEqual(h._position_history_wheel((2,83,398,515),42,guarded,recovery=recovery),point)
        release.assert_called_once_with(42,point,guarded,room_title="본인")


    def test_history_rejects_new_frame_before_clip_recovery_or_scroll(self):
        # 목적/방법: 포커스와 좌표가 같더라도 처음 캡처 직후 다른 화면이
        # 그려지면 클립 해제도 휠도 실행하지 않는다.
        focus=SimpleNamespace(window=42,pid=8,process_start="9",title="본인")
        hybrid=Mock()
        geo=(0,0,400,640)
        hybrid._snapshot_room.return_value=({"bounds":geo,"native_geometry":geo,"rows":[]},
                                               [3,0,532,400,95,50004,1,1,0,0,48],None)
        def painted(changed):
            out=BytesIO()
            img=Image.new("RGB",geo[2:],"#b5c8da")
            draw=ImageDraw.Draw(img)
            draw.rectangle((0,532,400,640),fill="white")
            if changed:
                draw.rectangle((88,110,242,270),fill="black")
            img.save(out,format="PNG")
            return out.getvalue()
        hybrid.desktop.screenshot_png.side_effect=[painted(False),painted(True)]
        point=(200,305)
        def clip(xid,target,guard,*,room_title):
            guard()
            self.fail("검증되지 않은 화면에서 해제를 요청함")
        with patch.object(h,"_geometry",return_value=geo), \
             patch.object(h,"_pointer_path",return_value=(point,(1,9))), \
             patch.object(h,"_run"),patch("app.uia.ownership_probe.release_matching_clip",side_effect=clip), \
             patch.object(h.window_maximize,"alternate_verified_mode") as resize:
            with self.assertRaisesRegex(h.HistoryError,"history_region_changed"):
                h.Reader(hybrid).scan(focus.title,[],[],Mock(),None,focus=focus)
        hybrid.desktop.scroll.assert_not_called()
        resize.assert_not_called()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive=h.Archive(Path(self.temp.name)/"private",clock=lambda:1000)
        self.auth=Mock()

    def test_atomic_and_isolated_by_room(self):
        # 목적/방법: 방별 기준 및 수신 본문을 유지하며 동일 요청 UUID를 재처리하지 않는다.
        rid=str(uuid4())
        self.assertEqual(self.archive.start(rid,"테스트방"),("running",True))
        self.archive.finish(rid,"테스트방","initial",[("key","메시지",99.0),("key","메시지",99.0)],self.auth)
        self.assertEqual(self.archive.start(rid,"테스트방"),("complete",False))
        self.assertEqual(self.archive.status(rid)["saved"],2)
        self.assertEqual([x["text"] for x in self.archive.latest("테스트방")],["메시지","메시지"])
        self.assertEqual(self.archive.latest("다른방"),[])
        self.assertEqual(self.archive.tail("테스트방")[0],["key","key"])
        with self.assertRaisesRegex(h.HistoryError,"history_request_conflict"):
            self.archive.start(rid,"다른방")
        self.assertEqual(self.archive.path.stat().st_mode & 0o777,0o600)

    def test_authorization_expiry_preserves_existing_data(self):
        # 목적/방법: OCR 도중 세션이 만료되면 한 건도 추가하지 않는다.
        rid=str(uuid4())
        self.archive.start(rid,"방")
        def expired(): raise HTTPException(401)
        with self.assertRaises(HTTPException):
            self.archive.finish(rid,"방","initial",[("key","저장금지",99.0)],expired)
        self.assertEqual(self.archive.latest("방"),[])

    def test_failure_never_moves_anchor(self):
        # 목적/방법: 읽기 실패·불완전 경우 저장 기준은 기존 내용 그대로 유지.
        rid=str(uuid4())
        self.archive.start(rid,"방")
        self.archive.finish(rid,"방","initial",[("key","기존",99.0)],self.auth)
        rid2=str(uuid4())
        self.archive.start(rid2,"방")
        reader=Mock()
        reader.scan.side_effect=h.HistoryError("history_content_unverified")
        h.Service(archive=self.archive,reader=reader).sync(rid2,"방",self.auth)
        self.assertEqual(self.archive.status(rid2)["state"],"blocked")
        self.assertEqual(self.archive.tail("방")[0],["key"])

    def test_fallback_segment_and_text_collision(self):
        # 목적/방법: 유실 기준 이후의 새로운 문맥만 다음 기준으로 사용하고 크기 변경으로 지문이 바뀐 중복은 차단.
        rid=str(uuid4())
        self.archive.start(rid,"방")
        self.archive.finish(rid,"방","initial",[("old1","첫 문장",95),("old2","기존",95)],self.auth)
        rid2=str(uuid4())
        self.archive.start(rid2,"방")
        with self.assertRaisesRegex(h.HistoryError,"history_anchor_ambiguous"):
            self.archive.finish(rid2,"방","fallback_gap",[("changed-render","첫문장",95)],self.auth)
        self.archive.finish(rid2,"방","fallback_gap",[("new1","새 메시지",98)],self.auth)
        self.assertEqual(self.archive.tail("방")[0],["new1"])
        self.assertEqual(len(self.archive.latest("방")),3)

    def test_desktop_lock_timeout_is_explicit_and_does_not_write(self):
        # 실제 장애 회귀: 동시 메시지 전송이 잠금을 점유하면 일반 history_unavailable 아닌 busy로 끝난다.
        rid=str(uuid4())
        self.archive.start(rid,"방")
        reader=Mock()
        reader.scan.side_effect=DesktopLockTimeout("desktop is busy")
        h.Service(archive=self.archive,reader=reader).sync(rid,"방",self.auth)
        self.assertEqual(self.archive.status(rid)["reason"],"history_desktop_busy")
        self.assertEqual(self.archive.latest("방"),[])
        reader.scan.assert_called_once()

    def test_expired_running_receipt(self):
        # 목적/방법: 컨테이너 재시작 등 작업이 끊기면 영구 대기 상태로 남지 않는다.
        rid=str(uuid4())
        self.archive.start(rid,"방")
        self.archive.clock=lambda:1000+h.MAX_SECONDS+h.DESKTOP_WAIT_SECONDS+61
        self.assertEqual(self.archive.status(rid)["reason"],"history_interrupted")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive=h.Archive(Path(self.temp.name)/"private")
        self.reader=Mock()
        self.reader.scan.return_value=("initial",[("key","수신 테스트",97)])
        self.service=h.Service(archive=self.archive,reader=self.reader)
        self.web=TestClient(main.app)
        self.headers={"Authorization":"Bearer test"}
        self.payload={"name":"테스트방","request_id":str(uuid4()),"confirm_read":True}

    def test_api_explicit_request_and_read_only_status(self):
        # 목적/방법: 명시 POST에만 수집이 일어나고 GET/DB 조회는 방 열기나 수집을 하지 않는다.
        with patch.object(main,"_message_history",self.service),patch.object(main,"authorize_viewer_session"):
            r=self.web.post("/v1/desktop/chat-history/sync",json=self.payload,headers=self.headers)
            self.assertEqual(r.status_code,409)
            self.assertEqual(r.json()["detail"]["code"],"uia_only_ocr_disabled")
            self.assertEqual(r.headers["cache-control"],"no-store")
            # Seed through isolated legacy service, not production HTTP.
            self.service.archive.start(self.payload["request_id"],self.payload["name"])
            self.service.sync(self.payload["request_id"],self.payload["name"],lambda:None)
            r=self.web.get("/v1/desktop/chat-history/"+self.payload["request_id"],headers=self.headers)
            self.assertEqual(r.json()["state"],"complete")
            r=self.web.post("/v1/desktop/chat-history/latest",json={"name":"테스트방"},headers=self.headers)
            self.assertEqual(r.json()["items"][0]["text"],"수신 테스트")
            self.web.post("/v1/desktop/chat-history/sync",json=self.payload,headers=self.headers)
            self.reader.scan.assert_called_once()
        self.assertEqual(gateway.upstream_for("v1/desktop/chat-history/sync"),gateway.DESKTOP_URL)

    def test_auth_and_confirmation_required(self):
        # 목적/방법: 인증 실패 또는 읽음 동의 누락은 수집 시작 전에 차단한다.
        with patch.object(main,"_message_history",self.service),patch.object(main,"authorize_viewer_session",side_effect=HTTPException(401)):
            self.assertEqual(self.web.post("/v1/desktop/chat-history/sync",json=self.payload).status_code,401)
        with patch.object(main,"_message_history",self.service),patch.object(main,"authorize_viewer_session"):
            r=self.web.post("/v1/desktop/chat-history/sync",json={**self.payload,"confirm_read":False})
            self.assertEqual(r.status_code,422)
            r=self.web.post("/v1/desktop/chat-history/sync",json={**self.payload,"unexpected":"secret"})
            self.assertEqual(r.json()["detail"]["code"],"invalid_chat_request")
            self.assertNotIn("secret",r.text)
        self.reader.scan.assert_not_called()


if __name__=="__main__": unittest.main()
