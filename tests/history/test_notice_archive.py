from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app import gateway, main
from app.history import notice_archive as n
from app.ocr.screen_ocr import Word


class NoticeArchiveTests(unittest.TestCase):
    def setUp(self):
        self.profile = n.Config("",("FixtureNotice","FixtureNotice"),(320,90),frozenset({"합성 검수방"}))
        self.item = n.Window(8, 9, "12345", 320, 90)

    def test_default_disabled_and_strict_profile(self):
        # 목적: 명시적으로 켜고 제한된 팝업 프로필을 지정할 때만 활성화.
        # 방법: 기본 환경, 누락된 프로필, 로그인 창, 정상 합성 프로필을 입력.
        self.assertIsNone(n.Config.from_env({}))
        env = {"KAKAO_NOTICE_ARCHIVE_ENABLED":"1"}
        with self.assertRaises(ValueError):
            n.Config.from_env(env)
        env["KAKAO_NOTICE_PROFILE"] = '{"title":"PC 로그인","wm_class":["FixtureNotice","FixtureNotice"],"size":[320,90],"rooms":["합성 검수방"]}'
        with self.assertRaises(ValueError):
            n.Config.from_env(env)
        self.assertEqual(n.Config.from_env({k:v.replace("PC 로그인","") for k,v in env.items()}),self.profile)

    def test_x11_title_class_type_process_and_visibility(self):
        # 목적: 채팅창·설치 같은 알림 외 창을 캡처하지 않음.
        # 방법: 합성 X11 메타데이터의 유형/가시성/소유 프로세스를 바꿔 거부 확인.
        props = ('WM_CLASS(STRING) = "FixtureNotice", "FixtureNotice"\n_NET_WM_PID(CARDINAL) = 9\n'
                 '_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_NOTIFICATION\n')
        geometry = {"width":320,"height":90}
        def output(*args,**kw):
            return {"xdotool":b"\n","xprop":props.encode(),"xwininfo":b"  Map State: IsViewable\n"}[args[0]]
        with patch.object(n,"_run",side_effect=output),patch.object(n,"_proc_identity",return_value="12345") as ident,patch.object(n,"DesktopControl") as dc:
            dc.return_value.window_geometry.return_value=geometry
            self.assertEqual(n.identify(8,self.profile),self.item)
            props = props.replace("NOTIFICATION","NORMAL")
            self.assertIsNone(n.identify(8,self.profile))
            ident.assert_called_once_with(9)

    def test_only_target_window_is_captured_and_checked_again(self):
        # 목적: 캡처 중 대상이 사라지면 버리고 화면 전체 또는 다른 방을 읽지 않음.
        # 방법: 실제 PNG 바이트를 반환하고 창 ID를 재검증하는 호출과 실패를 확인.
        data = BytesIO()
        Image.new("RGB",(320,90),"white").save(data,format="PNG")
        with patch.object(n,"desktop_transaction",return_value=nullcontext()),patch.object(
                n,"identify",side_effect=[self.item,self.item,self.item,None]),patch.object(
                n,"_run",return_value=data.getvalue()) as run:
            self.assertEqual(n.capture(self.item,self.profile).size,(320,90))
            run.assert_called_once_with("import","-silent","-window","0x8","png:-",timeout=.7)
            with self.assertRaises(n.DesktopError):
                n.capture(self.item,self.profile)

    def test_exact_heading_confidence_no_login_contents(self):
        # 목적: 등록한 방 헤더와 충분한 확신이 없으면 본문을 저장하지 않음.
        # 방법: OCR 결과에 정상·비인가·로그인·낮은 확신 헤더를 각각 주입.
        image = Image.new("RGB",(320,90))
        def row(text,y,c=96): return [Word(text,c,20,y,50,10)]
        with patch.object(n,"_read") as ocr:
            for heading,c in [("합성 검수방",96),("합성 검수둥",98),("PC 로그인",99),("합성 검수방",50)]:
                ocr.return_value = [row(heading,5,c),row("화면에 표시된 본문",40)]
                self.assertEqual(n.recognize(image,self.profile),
                                 ("합성 검수방","화면에 표시된 본문") if heading == "합성 검수방" and c>80 else None)

    def test_two_visible_messages_and_one_missed_frame_are_not_duplicates(self):
        # 목적: 다른 미리보기 두 건은 구분하고 같은 팝업의 반복 프레임은 중복 저장 금지.
        # 방법: 한 XID에 같은 화면 반복, 한 번 누락, 다른 본문, 빈 화면을 순차 공급.
        black=Image.new("RGB",(320,90),"black");white=Image.new("RGB",(320,90),"white")
        store=Mock(); frames=Mock(side_effect=[[self.item],[self.item],[],[self.item],[self.item],[self.item]])
        snap=Mock(side_effect=[black,black,black,white,white])
        read=Mock(side_effect=[("합성 검수방","첫째"),("합성 검수방","둘째")])
        with patch.object(n,"desktop_transaction",return_value=nullcontext()):
            job=n.Collector(self.profile,store,frames,snap,read)
            for _ in range(6): job.tick()
        self.assertEqual([c.args for c in store.put.call_args_list],[("합성 검수방","첫째"),("합성 검수방","둘째")])
        self.assertEqual(read.call_count,2)

    def test_private_db_order_and_retention(self):
        # 목적: 별도 파일 권한과 보존 기간, 허용된 방만 읽는 정책 검증.
        # 방법: 임시 DB에 합성 미리보기를 저장하고 시계를 옮겨 물리 삭제를 확인.
        now = [1728000]
        with tempfile.TemporaryDirectory() as tmp:
            store=n.Archive(Path(tmp)/"notices",lambda:now[0])
            store.put("합성 검수방","이전 글")
            store.put("다른 방","미리보기")
            store.put("합성 검수방","최근 글…")
            self.assertEqual([x["preview"] for x in store.latest(self.profile.rooms)],["최근 글…","이전 글"])
            self.assertEqual(store.path.stat().st_mode & 0o777,0o600)
            now[0]+=n.RETENTION
            store.prune()
            self.assertEqual(store.latest(self.profile.rooms),[])
            with store.connect() as db:
                self.assertEqual(db.execute("select count(*) from previews").fetchone()[0],0)

    def test_probe_reports_metadata_without_storage(self):
        # 목적: 인증된 검수만 메타데이터를 반환하고 알림 DB나 이미지 캡처는 하지 않음.
        # 방법: 실제 POST에 허용 세션을 주입하고 저장/캡처 호출이 없음을 확인.
        profile = {"title":"","wm_class":["FixtureNotice","FixtureNotice"],"size":[320,90]}
        route = "/v1/desktop/notification-previews/probe"
        client = TestClient(main.app)
        def verify(v):
            if v != "Bearer fixture":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=verify),patch.object(
                main,"desktop_transaction",return_value=nullcontext()),patch.object(
                n,"probe_native_windows",return_value=[profile]) as probe,patch.object(
                main,"_notice_db") as db,patch.object(n,"capture") as cap:
            self.assertEqual(client.post(route).status_code,401)
            r = client.post(route,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(r.json(),{"state":"observed","profiles":[profile]})
            self.assertEqual(r.headers["cache-control"],"no-store")
            self.assertEqual(db.mock_calls,[])
            cap.assert_not_called()
            probe.assert_called_once()

    def test_http_requires_viewer_and_never_exposes_disabled_data(self):
        # 목적: 웹은 인증된 조회만 허용하고 미설정이면 데이터를 열지 않음.
        # 방법: ASGI에서 토큰 없는 GET, 인증 GET, POST 거부와 라우팅을 확인.
        client=TestClient(main.app)
        route="/v1/desktop/notification-previews"
        def verify_auth(v):
            if v != "Bearer fixture":
                raise HTTPException(401)
        with patch.object(main,"authorize_viewer_session",side_effect=verify_auth),patch.object(main,"_notice_config",return_value=None),patch.object(main,"_notice_db") as db:
            self.assertEqual(client.get(route).status_code,401)
            allowed=client.get(route,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(allowed.json(),{"enabled":False,"items":[],"collector":{"state":"paused","reason":"uia_only_ocr_disabled","body_state":"uia_unavailable","stored_new_preview":False}})
            self.assertEqual(allowed.headers["cache-control"],"no-store")
            self.assertEqual(client.post(route,headers={"Authorization":"Bearer fixture"}).status_code,405)
            db.latest.assert_not_called()
        self.assertEqual(gateway.upstream_for(route.lstrip("/")),gateway.DESKTOP_URL)

    def test_all_rooms_requires_explicit_opt_in_and_keeps_popup_guards(self):
        # 목적: 전체 방은 명시 설정에서만 허용하고 로그인 등의 헤더는 저장하지 않음.
        # 방법: 빈 목록, 전체 모드, 불확실한 제목과 실제로 다른 합성 방 이름을 대조.
        env = {
            "KAKAO_NOTICE_ARCHIVE_ENABLED": "1",
            "KAKAO_NOTICE_PROFILE": '{"title":"","wm_class":["FixtureNotice","FixtureNotice"],"size":[320,90],"rooms":[]}',
        }
        with self.assertRaises(ValueError):
            n.Config.from_env(env)
        all_rooms = n.Config.from_env({**env, "KAKAO_NOTICE_ALL_CHATS":"1"})
        with patch.object(n,"_read") as ocr:
            for heading, confidence, accepted in [
                ("방 하나🩷",96,True),("방 둘",95,True),("카카오톡 보안 인증",99,False),("방 셋",50,False),
            ]:
                ocr.return_value=[[Word(heading,confidence,20,5,50,10)],[Word("미리보기",96,20,40,50,10)]]
                actual=n.recognize(Image.new("RGB",(320,90)),all_rooms)
                self.assertEqual(actual, (heading,"미리보기") if accepted else None)
        with tempfile.TemporaryDirectory() as tmp:
            db=n.Archive(Path(tmp)/"notices")
            db.put("방 하나","one")
            db.put("방 둘","two")
            self.assertEqual([r["label"] for r in db.latest(all_rooms.rooms)],["방 둘","방 하나"])
            self.assertEqual(db.latest(frozenset()),[])

    def test_continuous_watch_metadata_remains_available_without_archiving(self):
        # 목적: 브라우저 검수 요청 없이도 검출 시각을 기록하고 본문 수집은 하지 않음.
        # 방법: 합성 X11 관찰과 빈 프레임을 연속 주입한 뒤 인증 웹 GET을 검증.
        profile={"title":"","wm_class":["FixtureNotice","FixtureNotice"],"size":[320,90]}
        scanner=Mock(side_effect=[[profile],[]])
        watch=n.DetectionWatch(scanner,clock=lambda:1234)
        with patch.object(n,"desktop_transaction",return_value=nullcontext()):
            watch.scan()
            watch.scan()
        def verify_auth(value):
            if value != "Bearer fixture":
                raise HTTPException(401)
        client=TestClient(main.app)
        route="/v1/desktop/notification-previews"
        with patch.object(main,"authorize_viewer_session",side_effect=verify_auth),patch.object(main,"_notice_config",return_value=None),patch.object(main,"_notice_watch",watch),patch.object(main,"_notice_db") as db,patch.object(n,"capture") as capture:
            self.assertEqual(client.get(route).status_code,401)
            response=client.get(route,headers={"Authorization":"Bearer fixture"})
            self.assertEqual(response.json(),{"enabled":False,"items":[],"watch":{"last_observed_at":1234,"profiles":[profile]},"collector":{"state":"paused","reason":"uia_only_ocr_disabled","body_state":"uia_unavailable","stored_new_preview":False}})
            self.assertEqual(response.headers["cache-control"],"no-store")
            capture.assert_not_called()
            self.assertEqual(db.mock_calls,[])

    def test_untyped_wine_popup_diagnostic_is_not_a_stored_message(self):
        # 목적: 기존 알림 유형이 없는 Wine 창도 원인만 확인하고, 이름·본문은 읽거나 기록하지 않음.
        # 방법: 합성 X11 창 두 개 중 확인된 카카오 프로세스만 진단 레코드에 남는지 검사.
        tree=b'     0xb "fixture title": () 170x34+5+12 +5+12\n     0xc "other": () 150x24+0+0 +0+0\n'
        def out(*args,**kwargs):
            if args[:3]==("xwininfo","-root","-tree"):
                return tree
            if args[0]=="xprop":
                return b'_NET_WM_PID(CARDINAL) = 19\n' if args[2]=="0xb" else b'_NET_WM_PID(CARDINAL) = 20\n'
            if args[:3]==("xwininfo","-id","0xb"):
                return b'  Map State: IsViewable\n  Override Redirect State: yes\n'
            raise AssertionError("unexpected X11 call")
        def owner(pid):
            if pid!=19:
                raise n.DesktopError("not Kakao")
            return "5"
        with patch.dict(n.os.environ,{"DISPLAY":":99"}), patch.object(n,"_run",side_effect=out),patch.object(n,"_proc_identity",side_effect=owner):
            rows=n.popup_diagnostics()
        self.assertEqual(rows,[{"reason":"wine_type_missing","size":[170,34],"override_redirect":True,"owned":True}])
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"private"/"watch.json"
            with patch.object(n,"desktop_transaction",return_value=nullcontext()),patch.object(n,"capture") as capture:
                watch=n.DetectionWatch(lambda:[],diagnostic=lambda:rows,path=path)
                watch.scan()
                self.assertIsNone(watch.status()["last_observed_at"])
                capture.assert_not_called()
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            self.assertNotIn("fixture title",path.read_text())
            reused=n.DetectionWatch(lambda:[],diagnostic=lambda:[],path=path)
            self.assertEqual(reused.status()["diagnostic"]["candidates"],rows)
