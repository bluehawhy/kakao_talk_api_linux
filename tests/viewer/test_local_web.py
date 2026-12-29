"""Local browser view regression; no production or network calls."""
import hashlib
import shutil
import subprocess
from pathlib import Path
import unittest

from app.local_mode.web import (
    LOCAL_API_BASE, LOCAL_ORIGIN, SOURCE_SHA256, bootstrap_page,
    render_local_web, screen_page,
)

ROOT = Path(__file__).resolve().parents[2]


class LocalWebTests(unittest.TestCase):
    def setUp(self):
        self.raw = (ROOT / "index.html").read_bytes()
        self.source = self.raw.decode("utf-8")
        self.local = render_local_web(self.source)

    def test_exact_source_and_production_unchanged(self):
        self.assertEqual(hashlib.sha256(self.raw).hexdigest(), SOURCE_SHA256)
        self.assertEqual((ROOT / "index.html").read_bytes(), self.raw)
        self.assertNotIn("local-screen-panel", self.source)
        self.assertNotIn("X-Kakao-Local-Request", self.source)
        self.assertIn("https://api.bluewaikiki.top/kakao_talk", self.source)
        self.assertEqual(render_local_web(self.source), self.local)
        for bad in ("", self.source+" ", self.source.replace("const apiBase","const invalid",1), self.local):
            with self.assertRaisesRegex(ValueError, "local_web_source_drift"):
                render_local_web(bad)

    def test_local_auth_only_and_existing_chat_guard_retained(self):
        self.assertIn(f'const apiBase = "{LOCAL_API_BASE}";', self.local)
        self.assertIn(f'location.origin!=="{LOCAL_ORIGIN}"', self.local)
        self.assertIn('const local={"X-Kakao-Local-Request":"1"};', self.local)
        self.assertIn('Authorization:"Bearer "+session', self.local)
        self.assertNotIn('X-Kakao-App-Browser":"1"', self.local)
        self.assertIn('if(path==="/enroll"||path==="/device/forget"||path==="/privileged/session"||path==="/favorites/migrate")', self.local)
        self.assertIn('async function migrateFavorites(){return false;}',self.local)
        # The audited local copy shares the fixed status diagnostics, while
        # preserving its own independently proven start-button eligibility.
        self.assertIn('id="app-account-diagnostic"',self.local)
        self.assertIn('launching:"창 확인 중 · 계정 확인 대기"',self.local)
        self.assertIn('localStartProof=null;\n        const d=await readAppStatus(bootstrap)',self.local)
        self.assertIn('rememberLocalStartStatus(d);',self.local)
        self.assertIn('credentials:"same-origin"', self.local)
        self.assertIn('pendingKey="kakaoGeneralPending-v1"', self.local)
        self.assertIn('photoKey="kakaoPendingPhoto-v1"', self.local)
        for guard in ('request("/rooms/refresh",{})','if(ui.compose.value||photo)', 'normalizeChatMessage(ui.compose.value)===flowText',
                      'roomNeedsReview||staged||uncertain||pending||pendingBroken||photo',
                      'request("/send/"+pending)', 'requestFlow("/send-flow",{room_id:selected,text,request_id:id})','request("/photo",file',
                      'rows=d.rooms.slice(0,5);favs=d.favorites;', 'completeInitialRecent(d,bootstrap)', 'request("/status",bootstrap?{}:undefined)', 'scheduleInitialRecent()', 'roomsRead({initial:true})', 'await loadSavedFavorites();', 'await request("/favorites")', 'favorite_metadata_unverified'):
            self.assertIn(guard, self.local)

    def test_read_only_favorite_capability_and_compose_photo_send_fences_survive_local_transform(self):
        for guard in (
            'id="app-room-access"', '읽기 전용 · 방 종류 미확인', '읽기 전용 · 검색어/목록 정리 미완료', 'favorite_opened_read_only', 'roomCleanupPending=true',
            'favorite_reactivated', 'favorite_existing_candidate', 'favorite_confirm_existing', 'roomExistingUnverified=readOnly',
            'favorite_prepare_auto', 'favorite_select_auto', 'favorite_cleanup_auto', '화면 밖 같은 이름의 방은 확인하지 못했어요',
            'favorite_bind_search', 'favorite_select_write', 'favorite_cleanup_write', 'exact_search_row', 'app-favorite-bind-write',
            'favorite_open_recent', 'exact_recent_row', 'markRecentRevalidate', 'recent_revalidate===true',
            'id="app-favorite-choice"', 'await chooseFavorite(', 'finishFavoriteChoice(pendingFavoriteChoice,null)',
            'd.room_access!=="read_only"',
            'roomReadOnly=readOnly', 'ui.compose.disabled=roomReadOnly||',
            'ui.send.disabled=roomReadOnly||', 'get("photo-send").disabled=roomReadOnly||',
            'if(roomReadOnly||!photo||photo.room!==room',
            'if(roomReadOnly||account!=="logged_in"||!selected',
            '(roomReadOnly?d.room_access!=="read_only":d.room_access!==undefined)',
        ):
            self.assertIn(guard,self.local)

    def test_no_production_manual_or_build_grant_from_local_copy(self):
        for panel in ("app-developer-disclosure","app-screen-disclosure","app-windows-build-panel"):
            self.assertIn(f'<details hidden inert id="{panel}"',self.local)
        self.assertIn('ui.enroll.hidden=ui["register-code"].hidden=registrationGuide.hidden=true;',self.local)
        self.assertIn('ui.forget.hidden=true;',self.local)
        self.assertIn('throw Error("local_manual_route_disabled")',self.local)
        self.assertIn('async function requestManualPrivilege(){return;}',self.local)
        self.assertIn('throw Error("local_remote_build_disabled")',self.local)
        self.assertIn('if(false&&typeof createWindowsBuildPanel',"".join(self.local.splitlines()))

    def test_screen_requires_explicit_request_and_verified_start_then_stop(self):
        self.assertIn('id="local-screen-start" disabled', self.local)
        self.assertIn('mode="local-screen";app.inert=true;sync();',self.local)
        self.assertIn('await localScreenRequest("start");',self.local)
        self.assertIn('frame.src="/local/screen"',self.local)
        self.assertIn('await localScreenRequest("stop");',self.local)
        self.assertIn('location.reload();',self.local)
        self.assertIn('action==="start"?{Authorization:"Bearer "+localScreenToken}:{}',self.local)
        self.assertIn('result?.state!==(action==="start"?"started":"stopped")',self.local)
        self.assertIn('일반 채팅은 계속 잠겨 있습니다',self.local)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_local_client_start_synthetic_action_guards(self):
        start = self.local.index("      let localScreenActive=")
        end = self.local.index("      async function localScreenRequest(",start)
        controller = self.local[start:end]
        fixture = r"""
const assert=require("node:assert/strict"),nodes={};
const document={getElementById:id=>nodes[id]??={hidden:false,disabled:false,textContent:"",addEventListener(name,fn){this[name]=fn;}}};
let session="T".repeat(43),mode="general",busy=false,device=true,expires=Date.now()/1000+600,sessionExpiry=expires,
  room="",roomNeedsReview=false,staged="",uncertain=false,pending="",pendingBroken=false,photo=null,
  ui={compose:{value:""}},calls=[],bad=false;
const id="12345678-1234-4123-8123-123456789abc";
const crypto={randomUUID:()=>id};
const sync=()=>syncLocalScreen(true);
const run=async work=>{if(busy)return;busy=true;sync();try{await work();}finally{busy=false;sync();}};
const request=async(path,body)=>{calls.push([path,body]);return {action:"start",request_id:id,status:bad?"failed":"queued"};};
"""
        cases = r"""
(async()=>{
const stopped={installation:{package_installed:true},client_process_state:"stopped",account_state:"unknown",account_state_reason:"uia_unverified"};
for(const d of [{...stopped,client_process_state:"unknown"},{...stopped,client_process_state:"running"},
  {...stopped,installation:{package_installed:false}},{...stopped,account_state:"logged_in"},{...stopped,account_state_reason:"lifecycle_busy"}]){
  rememberLocalStartStatus(d);sync();assert.equal(localClientStart.hidden,true);
  await localClientStart.click();
}
assert.equal(calls.length,0);
rememberLocalStartStatus(stopped);sync();assert.equal(localClientStart.hidden,false);assert.equal(localClientStart.disabled,false);
assert.equal(calls.length,0);
pending="pending";sync();assert.equal(localClientStart.disabled,true);await localClientStart.click();assert.equal(calls.length,0);
pending="";roomNeedsReview=true;sync();await localClientStart.click();assert.equal(calls.length,0);
roomNeedsReview=false;sync();await localClientStart.click();
assert.deepEqual(calls,[["/lifecycle",{action:"start",request_id:id,confirm:"KAKAO_CLIENT_ONLY"}]]);
assert.match(localClientStatus.textContent,/아직 확인되지 않았습니다/);
await localClientStart.click();assert.equal(calls.length,1);
bad=true;rememberLocalStartStatus(stopped);sync();await localClientStart.click();
assert.equal(calls.length,2);assert.match(localClientStatus.textContent,/자동으로 다시 실행하지 않습니다/);
await localClientStart.click();assert.equal(calls.length,2);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        result = subprocess.run(["node","-e",fixture+controller+cases],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_bootstrap_and_screen_documents_use_only_fixed_local_endpoints(self):
        boot, screen = bootstrap_page(), screen_page()
        self.assertLess(boot.index("history.replaceState"),boot.index('fetch("/local/bootstrap"'))
        self.assertIn("location.hash.slice(1)",boot)
        self.assertIn('result?.state!=="ready"',boot)
        self.assertIn('JSON.stringify({capability})',boot)
        self.assertIn('credentials:"same-origin"',boot)
        self.assertIn('await import("/local/assets/core/rfb.js")',screen)
        self.assertIn('"ws://127.0.0.1:8080/local/screen/ws"',screen)
        self.assertIn('credentialsrequired',screen)
        self.assertIn("old.disconnect()",screen)
        for page in (boot,screen):
            self.assertNotIn("bluewaikiki",page)
            self.assertNotIn("localStorage",page)
            self.assertNotIn("sessionStorage",page)
            self.assertNotIn("postMessage",page)
            self.assertNotIn("sendCredentials",page)


if __name__ == "__main__":
    unittest.main()
