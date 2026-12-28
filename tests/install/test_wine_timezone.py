"""Container-only KST clock configuration; no production Wine prefix."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

ROOT=Path(__file__).resolve().parents[2]
ENTRY=(ROOT/"docker/entrypoint.sh").read_text()
CONFIGURE=ENTRY[ENTRY.index("configure_timezone() {"):ENTRY.index("\nconfigure_timezone\n")]
PROBE=ENTRY[ENTRY.index("log_wine_clock() {"):ENTRY.index("\nlaunch_kakao() {")]


class WineTimezoneTests(unittest.TestCase):
    def shell(self,script,env=None):
        return subprocess.run(["sh","-eu","-c",script],cwd=ROOT,
                              env={**os.environ,**(env or {})},
                              capture_output=True,text=True,timeout=5)

    def timezone(self,zone,*,matched=True,offset="+0900"):
        script=r'''
readlink() {
  if [ "$2" = /etc/localtime ]; then
    if [ "$MATCHED" = 1 ]; then echo /zoneinfo/Asia/Seoul; else echo /zoneinfo/Etc/UTC; fi
  elif [ "$2" = /usr/share/zoneinfo/Asia/Seoul ]; then
    echo /zoneinfo/Asia/Seoul
  else return 1; fi
}
date() { printf '%s\n' "$OFFSET"; }
'''+CONFIGURE+r'''
configure_timezone
sh -c 'printf "child_tz=%s\n" "${TZ-unset}"'
'''
        return self.shell(script,{"TZ":zone,"MATCHED":"1" if matched else "0","OFFSET":offset})

    def test_default_and_korean_iana_aliases_use_real_container_localtime(self):
        for zone in ("","Asia/Seoul",":Asia/Seoul","ROK",":ROK"):
            with self.subTest(zone=zone):
                result=self.timezone(zone)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertIn("mode=korea_localtime linux_offset=+0900",result.stdout)
                self.assertIn("child_tz=unset",result.stdout)
                self.assertNotIn("warning",result.stderr)

    def test_missing_korean_localtime_uses_crt_compatible_posix_fallback(self):
        for zone in ("","Asia/Seoul","ROK"):
            result=self.timezone(zone,matched=False)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("mode=korea_posix linux_offset=+0900",result.stdout)
            self.assertIn("child_tz=KST-9",result.stdout)
        wrong=self.timezone("",matched=False,offset="+0000")
        self.assertEqual(wrong.returncode,0)
        self.assertIn("warning=linux_kst_unverified",wrong.stderr)

    def test_administrator_explicit_timezone_is_not_replaced(self):
        for zone in ("UTC0","America/New_York","Europe/Paris","KST-9"):
            with self.subTest(zone=zone):
                result=self.timezone(zone,offset="-0500" if zone=="America/New_York" else "+0000")
                self.assertEqual(result.returncode,0)
                self.assertIn("child_tz="+zone,result.stdout)
                self.assertIn("mode=korea_posix" if zone=="KST-9" else "mode=admin_override",result.stdout)
                self.assertNotIn(zone,result.stdout.splitlines()[0]) # diagnostic never dumps arbitrary env

    def test_korea_posix_and_zoneinfo_are_plus_nine_in_winter_and_summer(self):
        script="""from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import time
for month in (1,7):
    instant=datetime(2027,month,15,12,tzinfo=timezone.utc)
    assert instant.astimezone().utcoffset().total_seconds()==32400
    assert time.localtime(instant.timestamp()).tm_isdst==0
    assert instant.astimezone(ZoneInfo('Asia/Seoul')).hour==21
"""
        for zone in ("KST-9","Asia/Seoul"):
            result=subprocess.run(["python","-c",script],env={**os.environ,"TZ":zone},
                                  capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_startup_clock_probe_is_bounded_and_nonblocking(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"clock.exe"
            path.touch()
            function=PROBE.replace("/opt/kakao/kakao-clock-probe.exe",str(path))
            script=r'''timeout() { printf 'probe_command=%s\n' "$*"; return "$PROBE_EXIT"; }
'''+function+"\nlog_wine_clock\necho launch_continues\n"
            for mode,code,expected in (("korea_localtime","0","complete"),("korea_posix","1","unverified"),
                                       ("admin_override","124","unverified")):
                result=self.shell(script,{"KAKAO_TIMEZONE_MODE":mode,"PROBE_EXIT":code})
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertIn("--foreground --signal=TERM --kill-after=2s 8s wine",result.stdout)
                self.assertIn("probe="+expected,result.stdout)
                self.assertIn("launch_continues",result.stdout)
                self.assertEqual("--expect-kst" in result.stdout,mode!="admin_override")
            path.unlink()
            missing=self.shell(script,{"KAKAO_TIMEZONE_MODE":"korea_localtime","PROBE_EXIT":"1"})
            self.assertIn("probe=unavailable",missing.stdout)
            self.assertIn("launch_continues",missing.stdout)
            self.assertNotIn("probe_command=",missing.stdout)

    def test_image_config_and_clock_helper_are_container_only(self):
        docker=(ROOT/"Dockerfile.desktop").read_text()
        self.assertIn("locales tzdata",docker)
        self.assertIn("ln -snf /usr/share/zoneinfo/Asia/Seoul /etc/localtime",docker)
        self.assertIn("Asia/Seoul > /etc/timezone",docker)
        self.assertNotIn("TZ=Asia/Seoul",docker)
        self.assertIn("COPY --from=kakao-wine-input /kakao-clock-probe.exe",docker)
        self.assertLess(ENTRY.index("\nconfigure_timezone\n"),ENTRY.index("wine --version"))
        source=(ROOT/"native/kakao-clock-probe.c").read_text()
        for api in ("GetLocalTime","GetSystemTime","GetDynamicTimeZoneInformation","_localtime64_s","Korea Standard Time"):
            self.assertIn(api,source)
        for banned in ("SetLocalTime(","SetSystemTime(","SetTimeZoneInformation(","SetDynamicTimeZoneInformation(",
                       "RegSetValue","SendInput(","SetForegroundWindow(","SetCursorPos("):
            self.assertNotIn(banned,source)
