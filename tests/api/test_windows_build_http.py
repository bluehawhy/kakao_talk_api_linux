"""Actual FastAPI app and gateway boundaries, synthetic authorization/CI only."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx

from app import main, gateway
from app.handler.app_device_auth import DeviceRegistry
from app.handler.app_viewer_session import AppViewerSessions
from app.handler.app_windows_build import VerifiedDownload

P="/v1/desktop-app"

class WindowsBuildHttpTests(TestCase):
    def setUp(self):
        self.stack=self.enterContext(ExitStack())
        self.dir=Path(self.enterContext(TemporaryDirectory()))
        self.registry=DeviceRegistry(self.dir/"devices")
        self.views=AppViewerSessions(self.registry)
        self.stack.enter_context(patch.object(main,"device_registry",self.registry))
        self.stack.enter_context(patch.object(main,"authorize_app_device",self.registry.authorize))
        self.stack.enter_context(patch.object(main,"app_viewers",self.views))
        self.service=self.stack.enter_context(patch.object(main,"_windows_builds"))
        self.bootstrap=self.stack.enter_context(patch.object(main,"bootstrap_store"))
        self.service.availability.return_value={"configured":True,"allowed":True}
        self.client=TestClient(main.app,base_url="https://api.bluewaikiki.top")
        self.addCleanup(self.client.close)

    def session(self):
        code=self.registry.issue("synthetic test device")["code"]
        d=self.registry.exchange(code,"peer")["device_token"]
        headers={"X-Kakao-Device-Authorization":"Bearer "+d}
        result=self.client.post(P+"/session",json={},headers=headers)
        self.assertEqual(result.status_code,200)
        headers["Authorization"]="Bearer "+result.json()["session_token"]
        return headers

    def test_public_default_status_and_package_only_no_build(self):
        self.bootstrap.info.return_value={"available":False}
        self.assertEqual(self.client.get(P+"/windows-download/default/status").json(),{"available":False})
        self.bootstrap.download.side_effect=HTTPException(404,detail={"code":"bootstrap_package_unavailable"})
        self.assertEqual(self.client.get(P+"/windows-download/default").status_code,404)
        self.assertEqual(self.client.post(P+"/windows-build",json={"request_id":str(uuid4()),"basename":"Glass"}).status_code,401)
        self.assertEqual(self.client.post(P+"/windows-download/default").status_code,401)
        self.service.start.assert_not_called()
        self.bootstrap.download.side_effect=None
        file=self.dir/"KakaoDesktop-win-x64.zip"
        file.write_bytes(b"PK\x03\x04test")
        self.bootstrap.download.return_value=Mock(path=file)
        response=self.client.get(P+"/windows-download/default")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.content,file.read_bytes())
        self.assertIn("KakaoDesktop-win-x64.zip",response.headers["content-disposition"])

    def test_scoped_build_and_grant_status_and_verified_download_cleanup(self):
        headers=self.session();id=str(uuid4());name="Glass 채팅 QA"
        principal=self.registry.authorize(headers["X-Kakao-Device-Authorization"])
        self.assertEqual(self.client.get(P+"/windows-build/availability",headers=headers).json(),{"configured":True,"allowed":True})
        self.service.availability.assert_called_once_with(principal)
        body={"request_id":id,"basename":name}
        self.service.start.return_value={"request_id":id,"basename":name,"state":"dispatch_unknown"}
        result=self.client.post(P+"/windows-build",headers=headers,json=body)
        self.assertEqual(result.status_code,202)
        self.service.start.assert_called_once_with(principal,id,name)
        self.service.status.return_value={"request_id":id,"basename":name,"state":"succeeded"}
        self.assertEqual(self.client.get(P+"/windows-build/"+id,headers=headers).json()["state"],"succeeded")
        self.service.status.assert_called_once_with(principal,id)
        download_dir=self.dir/"download"
        download_dir.mkdir()
        path=download_dir/(name+"-win-x64.zip")
        path.write_bytes(b"PK\x03\x04synthetic archive")
        self.service.download.return_value=VerifiedDownload(path,path.name,download_dir)
        result=self.client.get(P+"/windows-build/"+id+"/download",headers=headers)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.content,b"PK\x03\x04synthetic archive")
        self.assertIn("filename*=",result.headers["content-disposition"])
        self.assertFalse(download_dir.exists())
        self.service.download.assert_called_once_with(principal,id)

    def test_invalid_scope_or_grant_is_rejected(self):
        headers=self.session();id=str(uuid4())
        self.service.start.side_effect=HTTPException(403,detail={"code":"windows_build_grant_required"})
        self.assertEqual(self.client.post(P+"/windows-build",headers=headers,
            json={"request_id":id,"basename":"safe"}).status_code,403)
        self.assertEqual(self.client.get(P+"/windows-build/"+id,
            headers={"X-Kakao-Device-Authorization":headers["X-Kakao-Device-Authorization"]}).status_code,401)
        self.service.status.assert_not_called()
        # Developer Viewer tokens are never accepted as registered app sessions.
        self.assertEqual(self.client.get(P+"/windows-build/availability",headers={"Authorization":"Bearer viewer-test"}).status_code,401)

class _ZipStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"PK\x03\x04"
        yield b"zip"

class GatewayWindowsStreamTests(TestCase):
    def test_zip_path_streams_verified_body(self):
        def handler(request):
            self.assertEqual(request.url.host,"fn-kakao-desktop")
            self.assertTrue(request.url.path.endswith("/windows-download/default"))
            return httpx.Response(200,headers={"Content-Type":"application/zip","Content-Length":"7",
                                  "Content-Disposition":"attachment; filename=KakaoDesktop-win-x64.zip"},stream=_ZipStream())
        client_class=httpx.AsyncClient
        transport=httpx.MockTransport(handler)
        with patch.object(gateway.httpx,"AsyncClient",side_effect=lambda **kwargs:client_class(transport=transport,**kwargs)):
            response=TestClient(gateway.app).get(P+"/windows-download/default")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.content,b"PK\x03\x04zip")
        self.assertIn("KakaoDesktop-win-x64.zip",response.headers["content-disposition"])
