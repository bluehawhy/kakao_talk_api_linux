"""Local Docker target proof is tested entirely with synthetic receipts."""
from __future__ import annotations
from unittest import TestCase, mock
import json
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory

from app.local_mode.launcher import (
    LocalDocker, LaunchError, PROJECT, MARKER, VALUE, MOUNTS, PORTS, NETWORK,
    configuration, safe_env)
from app.local_mode.host import Grant

IDS={"api":"a"*64,"kakao-desktop":"b"*64,"kakao-viewer":"c"*64}
VALUES={"control":"C"*64,"bridge":"B"*43}

def labels(kind,value):
    return {MARKER:VALUE,"com.docker.compose.project":PROJECT,
            "com.docker.compose."+kind:value}


class FakeDocker:
    def __init__(self):
        self.calls=[]
        self.remote=False
        self.bad_volume=False
        self.bind_volume=False
        self.bad_volume_driver=False
        self.bad_network_driver=False
        self.bad_network=False
        self.bad_live_binding=False
        self.bad_network_mode=False
        self.bad_binding=False
        self.bad_container=False
        self.extra_container=False
    def __call__(self,args,**kwargs):
        self.calls.append((args,kwargs))
        output=""
        if args==["docker","context","show"]: output="default"
        elif args[:3]==["docker","context","inspect"]:
            output=json.dumps("ssh://fixture.invalid" if self.remote else "unix:///var/run/docker.sock")
        elif "volume" in args and "ls" in args:
            output=args[-1].split("name=",1)[1]
        elif "volume" in args and "inspect" in args:
            name=args[args.index("inspect")+1]
            output="\n".join(json.dumps(x) for x in [labels("volume",name) if not self.bad_volume else {},
                "nfs-plugin" if self.bad_volume_driver else "local","local",
                {"type":"none","o":"bind","device":"/fixture-existing"} if self.bind_volume else {}])
        elif "network" in args and "ls" in args:
            output=NETWORK
        elif "network" in args and "inspect" in args:
            if ".Labels" in args[-1]:
                output="\n".join(json.dumps(x) for x in [labels("network","default"),
                    "overlay" if self.bad_network_driver else "bridge","local",{}])
            else:
                output=json.dumps({**{v:{} for v in IDS.values()},**({"d"*64:{}} if self.bad_network else {})})
        elif "compose" in args and "ps" in args:
            if args[-1] in IDS: output=IDS[args[-1]]
            else: output="\n".join(list(IDS.values())+(["d"*64] if self.extra_container else []))
        elif "inspect" in args and "--type" in args:
            cid=args[args.index("--type")+2];service=next(k for k,v in IDS.items() if v==cid)
            port={"8000/tcp":[{"HostIp":"0.0.0.0","HostPort":"18000"}]} if self.bad_binding and service=="api" else PORTS[service]
            info=labels("service",service) if not self.bad_container else {}
            fields=[cid,True,info,
                   [{"Type":"volume","Name":v,"Destination":d} for v,d in MOUNTS[service].items()],
                   port,{NETWORK:{}},
                   "host" if self.bad_network_mode else NETWORK,
                   {"8000/tcp":[{"HostIp":"0.0.0.0","HostPort":"18000"}]} if self.bad_live_binding and service=="api" else PORTS[service]]
            output="\n".join(json.dumps(x) for x in fields)
        elif "exec" in args:
            if args[-1]=="issue":
                import time
                output=json.dumps({"device_token":"D"*43,"device_id":"f"*32,"expires_at":int(time.time())+3600})
            else:output=json.dumps({"revoked":True})
        else: raise AssertionError(args)
        return SimpleNamespace(returncode=0,stdout=output+"\n")


class LauncherTests(TestCase):
    def local(self,fake):
        return LocalDocker(VALUES,runner=fake)
    def test_exact_local_inspection_and_cli_secret_pipe(self):
        fake=FakeDocker();d=self.local(fake)
        self.assertEqual(d.verify_stack(),IDS)
        grant=d.issue(IDS["kakao-desktop"])
        d.revoke(IDS["kakao-desktop"],grant)
        execs=[(a,k) for a,k in fake.calls if "exec" in a]
        self.assertEqual(len(execs),2)
        for args,kwargs in execs:
            self.assertIn(IDS["kakao-desktop"],args)
            self.assertNotIn(VALUES["bridge"],args)
            self.assertEqual(kwargs["input"],VALUES["bridge"]+"\n"+(grant.token+"\n" if "revoke" in args else ""))
        for args,_ in fake.calls:
            if "compose" in args:
                self.assertIn("compose.local.yaml",Path(args[args.index("-f")+1]).name)
                self.assertEqual(args[args.index("-p")+1],"kakao-local")

    def test_remote_context_and_external_docker_host_denied(self):
        fake=FakeDocker();fake.remote=True
        with self.assertRaises(LaunchError): self.local(fake)
        with mock.patch.dict("os.environ",{"DOCKER_HOST":"tcp://fixture.invalid"}):
            with self.assertRaises(LaunchError): safe_env()

    def test_unlabelled_volume_wrong_container_external_binding_network_and_orphan(self):
        for key in ("bad_volume","bind_volume","bad_volume_driver","bad_network_driver","bad_network",
                    "bad_binding","bad_live_binding","bad_network_mode","bad_container","extra_container"):
            with self.subTest(key=key):
                fake=FakeDocker();setattr(fake,key,True)
                d=self.local(fake)
                with self.assertRaises(LaunchError): d.verify_stack()
                with self.assertRaises(LaunchError): d.verify_stack(before_start=True)
                self.assertFalse(any("exec" in a for a,_ in fake.calls))

    def test_private_settings_created_once_and_mode_checked(self):
        with TemporaryDirectory() as tmp, mock.patch("pathlib.Path.home",return_value=Path(tmp)):
            with configuration() as a: first=a.copy()
            with configuration() as b: self.assertEqual(first,b)
            path=Path(tmp)/".local/state/kakao-talk-local/secrets.json"
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            path.chmod(0o644)
            with self.assertRaises(LaunchError):
                with configuration():pass
