import hashlib
import io
import os
from pathlib import Path
import struct
import unittest
import tempfile
import zipfile
from fastapi import HTTPException
from app.handler.windows_bootstrap import BootstrapStore

def fixture_zip(extra=None):
    data=bytearray(128);data[:2]=b"MZ";struct.pack_into("<I",data,60,64)
    data[64:68]=bytes((80,69,0,0));struct.pack_into("<H",data,68,0x8664);struct.pack_into("<H",data,88,0x20b)
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w") as package:
        for f in ("KakaoDesktop.exe","Qt6Core.dll","Qt6Gui.dll","Qt6Widgets.dll","Qt6Network.dll","platforms/qwindows.dll","tls/qschannelbackend.dll"):
            package.writestr("KakaoDesktop/"+f,bytes(data))
        package.writestr("KakaoDesktop/qt-desktop-build.md","Synthetic")
        if extra:package.writestr(extra,"synthetic")
    return stream.getvalue()

class WindowsBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store=BootstrapStore(self.dir/"bootstrap")
        self.source=self.dir/"archive.zip"
        self.data=fixture_zip()
        self.source.write_bytes(self.data)
        self.sha=hashlib.sha256(self.data).hexdigest()
        self.commit="a"*40

    def test_no_automatic_fetch_or_build_and_verified_persistence(self):
        self.assertFalse(self.store.info()["available"])
        with self.assertRaises(HTTPException) as e:self.store.download()
        self.assertEqual(e.exception.status_code,404)
        result=self.store.install(self.source,self.sha,self.commit)
        self.assertTrue(result["available"])
        again=BootstrapStore(self.store.directory)
        self.assertEqual(again.info()["sha256"],self.sha)
        path=again.download().path
        self.assertEqual(path.read_bytes(),self.data)
        self.assertEqual(self.store.directory.stat().st_mode&0o777,0o700)
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        # Modification invalidates the cached fingerprint and forces failure.
        path.write_bytes(b"x"*len(self.data))
        self.assertFalse(again.info()["available"])

    def test_invalid_checksum_and_unsafe_archive_rejected(self):
        with self.assertRaises(HTTPException):self.store.install(self.source,"b"*64,self.commit)
        for name in ("../outside.exe","KakaoDesktop/extra.exe","KakaoDesktop/install.bat"):
            data=fixture_zip(name);self.source.write_bytes(data)
            with self.assertRaises(HTTPException):self.store.install(self.source,hashlib.sha256(data).hexdigest(),self.commit)
        self.assertFalse(self.store.info()["available"])

    def test_public_download_rate_limit_and_permissions(self):
        self.store.install(self.source,self.sha,self.commit)
        for _ in range(16):self.store.download()
        with self.assertRaises(HTTPException) as e:self.store.download()
        self.assertEqual(e.exception.status_code,429)
        os.chmod(self.store.directory,0o755)
        self.assertFalse(self.store.info()["available"])
