from contextlib import nullcontext
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from app.handler.closed_room_target import Anchor, ClosedRoomError, ClosedRoomLauncher, NativeSearch, Shell
from app.handler.internal_draft import Focus
from app.handler.internal_room_target import RoomTargetError
from app.handler.named_chat import NamedChat


class ClosedRoomTargetTests(unittest.TestCase):
    shell = Shell(10, 74, "27", "카카오톡", 400, 640)
    entry = Anchor((50, 45, 330, 35), (105, 60), "a" * 64)
    result = Anchor((50, 200, 342, 380), (160, 240), "b" * 64)
    name = "합성 검수방"
    focus = Focus(40, 40, name, 74, "27")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gui = Mock()
        self.front = Mock(return_value=self.focus)
        self.launch = ClosedRoomLauncher(Path(self.tmp.name), gui=self.gui,
                                         foreground=self.front, wait=lambda _: None)
        self.matched(self.entry.digest, self.result.digest)
        self.launch.enroll("entry", self.name, self.shell, self.entry.rect, self.entry.point, 2)
        self.launch.enroll("result", self.name, self.shell, self.result.rect, self.result.point, 2)
        self.gui.reset_mock()

    def matched(self, entry=None, result=None):
        self.gui.snapshot.side_effect = lambda shell, anchor: (
            (entry if anchor.rect == self.entry.rect else result) or "c"*64, anchor.point)

    def test_opens_closed_after_stable_enrolled_full_result_panel(self):
        # 목적: 등록한 검색 화면이 다시 나타난 경우만 클릭 1회로 열기 수행.
        # 방법: 두 번 동일한 패널과 새 창의 같은 프로세스를 공급하고 실제 동작 인자를 검증.
        self.matched(self.entry.digest, self.result.digest)
        self.assertEqual(self.launch.open(self.name), self.focus)
        self.gui.enter_query.assert_called_once_with(self.shell, self.entry.point, self.name)
        self.gui.choose.assert_called_once_with(self.shell, self.result.point, 2)
        self.front.assert_called_once_with(self.name)

    def test_changed_or_ambiguous_results_never_clicked(self):
        # 목적: 동명 행 추가나 목록 변경 등 승인 때와 다른 패널에는 클릭하지 않음.
        # 방법: 승인 스냅샷과 다른 결과 해시를 계속 보이며 선택·열기를 검증.
        self.matched(self.entry.digest, "c"*64)
        with self.assertRaisesRegex(ClosedRoomError, "search_results_changed"):
            self.launch.open(self.name)
        self.gui.choose.assert_not_called()
        self.front.assert_not_called()

    def test_discordant_last_frame_never_clicked(self):
        # 목적: 직전까지 일치했어도 클릭 직전 화면이 바뀌면 중단.
        # 방법: 마지막 결과 스냅샷에만 다른 해시를 반환.
        results = iter((self.result.digest, self.result.digest, "c"*64))
        self.gui.snapshot.side_effect = lambda shell, anchor: (
            self.entry.digest if anchor.rect == self.entry.rect else next(results), anchor.point)
        with self.assertRaisesRegex(ClosedRoomError, "search_results_changed"):
            self.launch.open(self.name)
        self.gui.choose.assert_not_called()

    def test_entering_search_once_and_refusing_query_or_process_changes(self):
        # 목적: 검색창을 다시 여는 동작은 1회; 검색어 되읽기나 PID가 다르면 중단.
        # 방법: 첫 빈 화면만 다르게 하고 검색 실패와 재생성된 프로세스를 각각 주입.
        states = iter(("c"*64, *([self.entry.digest]*4)))
        self.gui.snapshot.side_effect = lambda shell, anchor: (next(states), anchor.point)
        self.gui.enter_query.side_effect = ClosedRoomError("search_text_unverified")
        with self.assertRaisesRegex(ClosedRoomError, "search_text_unverified"):
            self.launch.open(self.name)
        self.gui.shortcut.assert_called_once_with(self.shell)
        self.gui.choose.assert_not_called()
        self.gui.enter_query.side_effect = None
        self.matched(self.entry.digest, self.result.digest)
        self.front.return_value = Focus(40,40,self.name,99,"2")
        with self.assertRaisesRegex(ClosedRoomError, "closed_room_open_unconfirmed"):
            self.launch.open(self.name)

    def test_uses_only_hash_and_refuses_unregistered_or_partial_capture(self):
        # 목적: 저장소에 원본 이미지·이름을 남기지 않고 미등록 방과 좁은 행 캡처를 차단.
        # 방법: 저장한 레코드의 필드·권한과 미등록/행만 포함한 선택의 실패를 검증.
        file = self.launch._file(self.name)
        doc = json.loads(file.read_text())
        self.assertNotIn(self.name, file.read_text())
        self.assertEqual(doc["result"]["digest"], self.result.digest)
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ClosedRoomError, "closed_room_not_enrolled"):
            self.launch.open("등록되지 않은 이름")
        with self.assertRaises(ValueError):
            self.launch.enroll("result", self.name, self.shell, (50,200,150,22), (90,205), 2)

    def test_native_crop_uses_client_geometry_and_foreground_guard(self):
        # 목적: 절대 화면 좌표와 창 내부 좌표를 혼동하지 않고 활성 창 범위만 캡처.
        # 방법: 가짜 서버 화면 이미지와 실제 좌표 계산으로 해시와 클릭 좌표를 확인.
        img = Image.new("RGB",(800,800),"white")
        stream = BytesIO()
        img.save(stream, format="PNG")
        native = NativeSearch()
        with patch.object(native,"guard") as guard, patch.object(
            native.desktop,"capture_foreground_png",return_value=(
                stream.getvalue(),(100,100,500,740),(10,"title-hash",100,100,400,640)
            )
        ):
            fingerprint, point = native.snapshot(self.shell, self.entry)
        self.assertEqual(len(fingerprint),64)
        self.assertEqual(point,(205,160))
        self.assertEqual(guard.call_count,2)

    def test_native_query_retries_read_only_for_delayed_wine_clipboard(self):
        # 목적: 지연된 복사 응답만 재확인하고 새 입력이나 전송 키는 누르지 않음.
        # 방법: 첫 복사를 시간 초과로 만들고 두 번째에 정확한 문구만 제공.
        from app.desktop.desktop_control import DesktopError
        native = NativeSearch()
        native.desktop = Mock()
        native.desktop.copy_selection.side_effect = [DesktopError("timeout"), self.name]
        with patch.object(native, "guard"), patch("app.handler.closed_room_target.time.sleep"):
            native.verify_query(self.shell, self.name)
        self.assertEqual([c.args[0] for c in native.desktop.press.call_args_list],
                         ["Home", "shift+End", "Home", "shift+End", "Right"])
        native.desktop.click.assert_not_called()

    def test_api_only_falls_back_when_room_is_closed_not_when_ambiguous(self):
        # 목적: 동명 또는 위험한 활성 창이면 등록된 클릭 경로로 우회하지 않음.
        # 방법: 네이티브 후보의 미발견과 중복 예외를 각각 주입해 분기 확인.
        native, closed = Mock(side_effect=RoomTargetError("room_not_found")), Mock()
        named = NamedChat(ledger=Mock(),navigate=native,assert_unique=Mock(),open_closed=closed)
        with patch.dict("os.environ",{"KAKAO_ALLOWED_CHAT_NAMES":json.dumps([self.name])}):
            named.open(self.name)
            closed.assert_called_once_with(self.name)
            native.side_effect = RoomTargetError("room_ambiguous")
            with self.assertRaisesRegex(RoomTargetError,"room_ambiguous"):
                named.open(self.name)
        closed.assert_called_once()

    def test_visual_proof_requires_full_panel_and_never_overrides_exact_mismatch(self):
        # 목적: 복사 불능에서만 검색어와 전체 결과의 시각 증거로 진행.
        # 방법: 검색어가 빠진 선택, 정상 전체 영역, 실제 문자열 불일치 순으로 검증.
        unavailable=ClosedRoomError("search_copy_unavailable")
        self.gui.verify_query.side_effect=unavailable
        with self.assertRaisesRegex(ClosedRoomError,"search_control_unverified"):
            self.launch.enroll("result",self.name,self.shell,self.result.rect,self.result.point,2,
                               expected_digest=self.result.digest,visual_readback=True)
        complete=Anchor((45,42,355,556),self.result.point,self.result.digest)
        self.matched(self.entry.digest,complete.digest)
        self.launch.enroll("result",self.name,self.shell,complete.rect,complete.point,2,
                           expected_digest=complete.digest,visual_readback=True)
        self.gui.enter_query.side_effect=unavailable
        self.assertEqual(self.launch.open(self.name),self.focus)
        self.gui.choose.assert_called_once()
        self.gui.choose.reset_mock()
        self.gui.enter_query.side_effect=ClosedRoomError("search_text_unverified")
        with self.assertRaisesRegex(ClosedRoomError,"search_text_unverified"):
            self.launch.open(self.name)
        self.gui.choose.assert_not_called()

    def test_native_empty_query_paste_never_dispatches_global_add_friend_shortcut(self):
        # 목적: 비어 있는 검색 입력에 붙여넣을 때 앱 단축키 Ctrl+A를 누르지 않음.
        # 방법: 서버 클립보드와 창 확인을 모의하고 정확히 한 번 붙여넣기 검증.
        native=NativeSearch()
        native.desktop=Mock()
        with patch.object(native,"guard"), patch.object(native,"verify_query") as verify, patch(
                "app.handler.closed_room_target.temporary_clipboard",return_value=nullcontext()), patch("app.handler.closed_room_target.time.sleep"):
            native.enter_query(self.shell,self.entry.point,self.name)
        native.desktop.press.assert_called_once_with("ctrl+v")
        verify.assert_called_once_with(self.shell,self.name)

    def test_native_compatibility_jamo_search_uses_unicode_without_clipboard(self):
        # 목적: 한글 자모 검색은 클립보드나 Enter 없이 정확한 유니코드 키만 사용.
        # 방법: 한글 자모 4개를 입력하고 키 목록과 검색어 되읽기를 검사.
        native=NativeSearch()
        native.desktop=Mock()
        name="ㅁㅅㅋㅋ"
        with patch.object(native,"guard"), patch.object(native,"verify_query") as verified, patch(
                "app.handler.closed_room_target.temporary_clipboard") as clip, patch("app.handler.closed_room_target.time.sleep"):
            native.enter_query(self.shell,self.entry.point,name)
        clip.assert_not_called()
        self.assertEqual([c.args[0] for c in native.desktop.press.call_args_list],["U3141","U3145","U314B","U314B"])
        verified.assert_called_once_with(self.shell,name)

    def test_explicit_clipboard_jamo_uses_existing_single_paste(self):
        # 목적/방법: 접근성으로 선택한 한글 자모 입력칸에 기존 클립보드 경로를 강제한다.
        native=NativeSearch()
        native.desktop=Mock()
        name="ㅁㅅㅋㅋ"
        with patch.object(native,"guard"),patch.object(native,"verify_query") as verify,patch(
                "app.handler.closed_room_target.temporary_clipboard",return_value=nullcontext()) as clip,patch("app.handler.closed_room_target.time.sleep"):
            native.enter_query(self.shell,self.entry.point,name,force_clipboard=True)
        clip.assert_called_once_with(name.encode("utf-8"))
        native.desktop.press.assert_called_once_with("ctrl+v")
        verify.assert_called_once_with(self.shell,name)

    def test_blank_copy_is_not_an_exact_name_or_a_known_other_name(self):
        # 목적: 빈 복사 결과는 시각 검증 대상이나 실제 다른 이름은 즉시 차단.
        # 방법: 빈 값과 다른 이름을 각각 모의해 서로 다른 실패 코드 확인.
        native=NativeSearch()
        native.desktop=Mock()
        with patch.object(native,"guard"), patch("app.handler.closed_room_target.time.sleep"):
            native.desktop.copy_selection.return_value=""
            with self.assertRaisesRegex(ClosedRoomError,"search_copy_unavailable"):
                native.verify_query(self.shell,"ㅁㅅㅋㅋ")
            native.desktop.copy_selection.return_value="다른 방"
            with self.assertRaisesRegex(ClosedRoomError,"search_text_unverified"):
                native.verify_query(self.shell,"ㅁㅅㅋㅋ")

    def test_operator_visible_search_result_rechecks_then_opens_only_matching_room(self):
        # 목적: 직접 검색해 표시한 결과도 선택 승인과 새 방 검증 없이는 열리지 않음.
        # 방법: 일치한 화면과 클릭 직전에만 달라지는 화면에서 실제 선택 호출을 대조.
        auth=Mock()
        self.matched(self.entry.digest,self.result.digest)
        self.assertEqual(self.launch.open_visible(self.name,self.shell,self.result,authorize=auth),self.focus)
        self.gui.enter_query.assert_not_called()
        self.gui.choose.assert_called_once()
        self.gui.choose.reset_mock()
        probes=iter([self.result.digest,self.result.digest,"e"*64])
        self.gui.snapshot.side_effect=lambda *args: (next(probes),self.result.point)
        with self.assertRaisesRegex(ClosedRoomError,"search_results_changed"):
            self.launch.open_visible(self.name,self.shell,self.result,authorize=auth)
        self.gui.choose.assert_not_called()
