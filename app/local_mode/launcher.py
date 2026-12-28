"""Explicit local host launcher. Never use the production Compose file."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time
import webbrowser

import httpx
import uvicorn

from app.local_mode.host import (Grant, LoopbackBackend, create_app, TOKEN,
                                 HOST, PORT, ORIGIN, API_URL)

ROOT=Path(__file__).resolve().parents[2]
PROJECT="kakao-local"
COMPOSE=ROOT/"compose.local.yaml"
MARKER="io.bluewaikiki.kakao.local"
VALUE="isolated-v1"
SERVICES=("api","kakao-desktop","kakao-viewer")
NETWORK="kakao-local-network"
VOLUMES={"kakao-local-wine":"/data/wine","kakao-local-settings":"/data/settings"}
CID=re.compile(r"[0-9a-f]{64}\Z",re.ASCII)
CONTROL=re.compile(r"[!-~]{32,512}\Z",re.ASCII)
PORTS={"api":{"8000/tcp":[{"HostIp":HOST,"HostPort":"18000"}]},
       "kakao-desktop":{}, "kakao-viewer":{"6080/tcp":[{"HostIp":HOST,"HostPort":"18080"}]}}
MOUNTS={"api":{}, "kakao-desktop":{"kakao-local-wine":"/data/wine"},
        "kakao-viewer":{"kakao-local-settings":"/data/settings"}}


class LaunchError(Exception):
    """Only fixed strings safe for an operator message."""


def safe_env():
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise LaunchError("local_docker_explicit_context_unsupported")
    return {k:v for k,v in os.environ.items()
            if not k.startswith("COMPOSE_") and k not in
            {"KAKAO_CONTROL_TOKEN","KAKAO_LOCAL_BRIDGE_TOKEN","KAKAO_LOCAL_INSTANCE"}}


def state_directory():
    # Fixed per-owner directory, outside the repository. No production
    # environment file or Docker/registry credential is read.
    path=Path.home()/".local"/"state"/"kakao-talk-local"
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
        raise LaunchError("local_state_permissions_invalid")
    return path


def private_open(path,flags):
    fd=os.open(path,flags|os.O_NOFOLLOW,0o600)
    info=os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077 or info.st_nlink!=1:
        os.close(fd)
        raise LaunchError("local_state_permissions_invalid")
    return fd


@contextmanager
def configuration():
    directory=state_directory()
    lock=private_open(directory/"launcher.lock",os.O_CREAT|os.O_RDWR)
    try:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise LaunchError("local_launcher_already_running") from None
        path=directory/"secrets.json"
        try:
            fd=private_open(path,os.O_RDONLY)
        except FileNotFoundError:
            fd=private_open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL)
            values={"control":secrets.token_urlsafe(48),"bridge":secrets.token_urlsafe(32)}
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump(values,f);f.flush();os.fsync(f.fileno())
        else:
            with os.fdopen(fd,"r",encoding="utf-8") as f:
                try: values=json.loads(f.read(2048))
                except (ValueError,UnicodeError): raise LaunchError("local_state_invalid") from None
        if (not isinstance(values,dict) or set(values)!={"control","bridge"} or
                not isinstance(values["control"],str) or not CONTROL.fullmatch(values["control"])
                or not isinstance(values["bridge"],str) or not TOKEN.fullmatch(values["bridge"])):
            raise LaunchError("local_state_invalid")
        yield values
    finally:
        os.close(lock)


class LocalDocker:
    """Use an explicit local Unix-socket Docker context only."""
    def __init__(self,values,runner=subprocess.run):
        self.runner=runner
        self.values=values
        self.env=safe_env()
        self.env.update(KAKAO_CONTROL_TOKEN=values["control"],
                        KAKAO_LOCAL_BRIDGE_TOKEN=values["bridge"])
        self.context=self._run(["docker","context","show"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",self.context):
            raise LaunchError("local_docker_context_invalid")
        host=self._json(self._run(["docker","context","inspect",self.context,
                   "--format","{{json .Endpoints.docker.Host}}"]))
        if (not isinstance(host,str) or not host.startswith("unix:///")
                or "\x00" in host):
            raise LaunchError("local_docker_socket_required")
        self.base=["docker","--context",self.context]
        self.compose=self.base+["compose","--env-file","/dev/null","-p",PROJECT,"-f",str(COMPOSE)]

    def _run(self,args, *, timeout=15, secret=False, grant_token=None, quiet=False):
        # Errors are fixed strings: never echo subprocess output or env.
        try:
            result=self.runner(args,cwd=ROOT,env=self.env,text=True,
                input=(self.values["bridge"]+"\n"+(grant_token+"\n" if grant_token else "")) if secret else None,
                stdout=subprocess.DEVNULL if quiet else subprocess.PIPE,
                stderr=subprocess.DEVNULL,timeout=timeout,check=False)
        except (OSError,subprocess.TimeoutExpired):
            raise LaunchError("local_docker_unavailable") from None
        if result.returncode!=0:
            raise LaunchError("local_docker_command_failed")
        return "" if quiet else result.stdout

    @staticmethod
    def _json(raw):
        try: return json.loads(raw)
        except (ValueError,TypeError): raise LaunchError("local_docker_receipt_invalid") from None

    def ids(self,service, *, all=False):
        command=["ps","--quiet"]+(["--all"] if all else [])+[service]
        ids=self._run(self.compose+command).splitlines()
        if len(ids)>1 or any(not CID.fullmatch(s) for s in ids):
            raise LaunchError("local_docker_target_ambiguous")
        return ids[0] if ids else None

    @staticmethod
    def _labels(labels,kind,expected):
        if (not isinstance(labels,dict) or labels.get(MARKER)!=VALUE
                or labels.get("com.docker.compose.project")!=PROJECT
                or labels.get("com.docker.compose."+kind)!=expected):
            raise LaunchError("local_docker_identity_invalid")

    def verify_resources(self):
        # Do not create/reuse another deployment's volume or network with the
        # same name. Existing resources must independently be local-labelled.
        for name in VOLUMES:
            found=self._run(self.base+["volume","ls","--quiet","--filter","name="+name]).splitlines()
            if name in found:
                template="{{json .Labels}}\n{{json .Driver}}\n{{json .Scope}}\n{{json .Options}}"
                receipt=self._run(self.base+["volume","inspect",name,"--format",template]).splitlines()
                if len(receipt)!=4: raise LaunchError("local_docker_receipt_invalid")
                labels,driver,scope,options=map(self._json,receipt)
                self._labels(labels,"volume",name)
                # A named local-driver volume can still be a bind/NFS mount.
                # Do not trust the label/name if backing storage is configured.
                if driver!="local" or scope!="local" or options not in (None,{}):
                    raise LaunchError("local_docker_volume_backing_invalid")
        found=self._run(self.base+["network","ls","--format","{{.Name}}","--filter","name="+NETWORK]).splitlines()
        if NETWORK in found:
            template="{{json .Labels}}\n{{json .Driver}}\n{{json .Scope}}\n{{json .Options}}"
            receipt=self._run(self.base+["network","inspect",NETWORK,"--format",template]).splitlines()
            if len(receipt)!=4: raise LaunchError("local_docker_receipt_invalid")
            labels,driver,scope,options=map(self._json,receipt)
            self._labels(labels,"network","default")
            if driver!="bridge" or scope!="local" or options not in (None,{}):
                raise LaunchError("local_docker_network_invalid")
        return NETWORK in found

    def verify_container(self,service,cid, *, running=True):
        # Select only needed structured fields; never inspect/emit Config.Env.
        template='{{json .Id}}\n{{json .State.Running}}\n{{json .Config.Labels}}\n{{json .Mounts}}\n{{json .HostConfig.PortBindings}}\n{{json .NetworkSettings.Networks}}\n{{json .HostConfig.NetworkMode}}\n{{json .NetworkSettings.Ports}}'
        lines=self._run(self.base+["inspect","--type","container",cid,"--format",template]).splitlines()
        if len(lines)!=8: raise LaunchError("local_docker_receipt_invalid")
        actual,live,labels,mounts,ports,networks,netmode,liveports=map(self._json,lines)
        if actual!=cid or (running and live is not True):
            raise LaunchError("local_docker_identity_invalid")
        self._labels(labels,"service",service)
        if not isinstance(mounts,list) or any(not isinstance(m,dict) or m.get("Type")!="volume" for m in mounts):
            raise LaunchError("local_docker_mount_invalid")
        if {m.get("Name"):m.get("Destination") for m in mounts}!=MOUNTS[service] or len(mounts)!=len(MOUNTS[service]):
            raise LaunchError("local_docker_mount_invalid")
        if (ports or {})!=PORTS[service]:
            raise LaunchError("local_docker_port_invalid")
        if live is True and (not isinstance(liveports,dict) or
                {k:v for k,v in liveports.items() if v}!=PORTS[service]):
            raise LaunchError("local_docker_port_invalid")
        if netmode!=NETWORK or not isinstance(networks,dict) or set(networks)!={NETWORK}:
            raise LaunchError("local_docker_network_invalid")

    def verify_stack(self, *, before_start=False):
        network_exists=self.verify_resources()
        ids={}
        for service in SERVICES:
            cid=self.ids(service,all=before_start)
            if cid is None:
                if before_start: continue
                raise LaunchError("local_docker_target_missing")
            self.verify_container(service,cid,running=not before_start)
            ids[service]=cid
        all_ids=self._run(self.compose+["ps","--all","--quiet"]).splitlines()
        if any(not CID.fullmatch(cid) for cid in all_ids) or set(all_ids)!=set(ids.values()):
            raise LaunchError("local_docker_unexpected_container")
        if network_exists:
            connected=self._json(self._run(self.base+["network","inspect",NETWORK,
                                                 "--format","{{json .Containers}}"]))
            if (not isinstance(connected,dict) or
                    (not set(connected)<=set(ids.values()) if before_start
                     else set(connected)!=set(ids.values()))):
                raise LaunchError("local_docker_network_invalid")
        elif ids or not before_start:
            raise LaunchError("local_docker_network_invalid")
        return ids

    def up(self):
        self.verify_stack(before_start=True)
        print("격리된 로컬 Docker 환경을 준비합니다. Wine 이미지 빌드는 오래 걸릴 수 있어요.",flush=True)
        self._run(self.compose+["up","-d","--build"],timeout=3600,quiet=True)

    def down(self):
        self.verify_stack(before_start=True)
        self._run(self.compose+["down"],timeout=90,quiet=True)

    def issue(self, cid):
        self.verify_container("kakao-desktop",cid)
        data=self._json(self._run(self.base+["exec","-i",cid,"python","-m","app.handler.local_app_grant","issue"],
                                  secret=True))
        if not isinstance(data,dict) or set(data)!={"device_token","device_id","expires_at"}:
            raise LaunchError("local_grant_receipt_invalid")
        try: grant=Grant(data["device_token"],data["device_id"],data["expires_at"])
        except (ValueError,TypeError): raise LaunchError("local_grant_receipt_invalid") from None
        if not time.time()<grant.expires<=time.time()+3600:
            raise LaunchError("local_grant_receipt_invalid")
        return grant

    def revoke(self,cid,grant):
        self.verify_container("kakao-desktop",cid)
        data=self._json(self._run(self.base+["exec","-i",cid,"python","-m","app.handler.local_app_grant",
                            "revoke","--device-id",grant.device_id],secret=True,grant_token=grant.token))
        if data!={"revoked":True}:
            raise LaunchError("local_grant_revoke_unconfirmed")


def listener():
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        sock.bind((HOST,PORT))
        sock.listen(128)
        return sock
    except OSError:
        sock.close()
        raise LaunchError("local_port_8080_unavailable") from None


def wait_api():
    deadline=time.monotonic()+45
    with httpx.Client(trust_env=False,follow_redirects=False,timeout=2) as client:
        while time.monotonic()<deadline:
            try:
                if client.get(API_URL+"/healthz").status_code==200:return
            except httpx.HTTPError:pass
            time.sleep(1)
    raise LaunchError("local_gateway_not_ready")


def run(values,args):
    docker=LocalDocker(values)
    # Real host listener must be created before any local grant is issued.
    sock=listener()
    grant=None
    cid=None
    opener=None
    try:
        if args.start:
            docker.up()
        cid=docker.verify_stack()["kakao-desktop"]
        wait_api()
        grant=docker.issue(cid)
        capability=secrets.token_urlsafe(32)
        app=create_app(grant=grant,bootstrap=capability,backend=LoopbackBackend(values["bridge"]))
        # Fragment is never sent in the HTTP request. Automatic browser opening
        # avoids pasting or typing it. Explicit TTY fallback prints only once.
        url=ORIGIN+"/#"+capability
        config=uvicorn.Config(app,host=HOST,port=PORT,proxy_headers=False,
                              access_log=False,log_level="warning",ws_max_size=1024**2)
        server=uvicorn.Server(config)
        if args.print_link and not sys.stdout.isatty():
            raise LaunchError("local_link_requires_terminal")

        def open_browser():
            if args.print_link:
                print(url,flush=True)
                return
            try: ok=webbrowser.open(url,new=1)
            except Exception: ok=False
            if not ok:
                print("로컬 브라우저를 열지 못했습니다. 같은 컴퓨터의 터미널에서 --print-link 옵션으로 다시 실행하세요.",file=sys.stderr,flush=True)
                server.should_exit=True

        opener=threading.Timer(1,open_browser)
        opener.daemon=True;opener.start()
        print("로컬 전용 연결을 시작합니다. 종료하려면 Ctrl+C를 누르세요.",flush=True)
        server.run(sockets=[sock])
    finally:
        if opener is not None: opener.cancel()
        sock.close()
        if grant is not None and cid is not None:
            try: docker.revoke(cid,grant)
            except LaunchError:
                print("로컬 임시 권한의 즉시 종료를 확인하지 못했습니다. 자동 만료됩니다.",file=sys.stderr)


def main(argv=None):
    parser=argparse.ArgumentParser(description="Kakao isolated localhost companion (no Caddy)")
    sub=parser.add_subparsers(dest="command",required=True)
    p=sub.add_parser("run")
    p.add_argument("--start",action="store_true",help="build/start the isolated local Compose stack")
    p.add_argument("--print-link",action="store_true",help="explicit TTY-only one-use local URL")
    sub.add_parser("stop",help="stop the isolated stack without deleting its volumes")
    args=parser.parse_args(argv)
    try:
        with configuration() as values:
            if args.command=="run":
                run(values,args)
            else:
                LocalDocker(values).down()
        return 0
    except (LaunchError,OSError,ValueError) as exc:
        print(exc if isinstance(exc,LaunchError) else "local_launcher_unavailable",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
