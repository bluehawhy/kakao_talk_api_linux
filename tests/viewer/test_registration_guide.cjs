const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync(new URL("../../index.html",require("node:url").pathToFileURL(__filename)),"utf8");
const source=html.slice(html.indexOf("    // Registration guide:"),html.indexOf("    // End registration guide."));
// Public markup contains only short commands, while real host logic is in
// the standalone downloadable asset.
const command=kind=>html.match(new RegExp('<code id="app-register-command-'+kind+'">([^<]+)</code>'))[1];
const download=command("download"),docker=command("docker"),compose=command("compose");
const scriptFile=new URL("../../scripts/kakao-device-manager.sh",require("node:url").pathToFileURL(__filename));
const manager=fs.readFileSync(scriptFile,"utf8");
class Node{
  constructor(){this.textContent="";this.events={};this.style={};}
  addEventListener(n,f){this.events[n]=f;}
  setAttribute(){}
  focus(){this.focused=true;}
  select(){this.selected=true;}
  setSelectionRange(a,b){this.range=[a,b];}
  remove(){this.removed=true;}
}
function fixture({modern=true,reject=false,legacy=false}={}){
  const nodes={},writes=[],created=[],commands=[];
  const get=id=>nodes[id]??=new Node();
  get("app-register-command-download").textContent=download;
  get("app-register-command-docker").textContent=docker;
  get("app-register-command-compose").textContent=compose;
  const document={getElementById:get,createElement:()=>{const n=new Node();created.push(n);return n;},
    body:{append(){}},execCommand:command=>{commands.push(command);return legacy;}};
  const world={document,window:{isSecureContext:modern},navigator:{clipboard:{writeText:async t=>{writes.push(t);if(reject)throw Error("denied");}}}};
  vm.runInNewContext(source,world);
  return {get,writes,created,commands};
}
test("commands and terminal-only 1–4 menu described with no new admin HTTP endpoints",()=>{
  assert.equal(download,"curl -fSLo kakao-device-manager.sh https://app.bluewaikiki.top/kakao_talk/kakao-device-manager.sh");
  assert.equal(docker,"bash kakao-device-manager.sh");
  assert.equal(compose,"bash kakao-device-manager.sh --compose");
  assert.match(html,/<a id="app-register-script-download" href=".\/kakao-device-manager.sh" download="kakao-device-manager.sh">/);
  const guide=html.slice(html.indexOf('id="app-registration-guide"'),html.indexOf('id="app-windows-build-panel"'));
  assert.doesNotMatch(guide,/docker ps|docker inspect|docker exec|docker compose exec|cid=|com\.bluewaikiki|curl[^<]*\|[^<]*bash/);
  assert.match(manager,/^#!\/bin\/sh\n/);
  assert.doesNotMatch(manager,/\r/);
  assert.match(manager,/docker ps --no-trunc/);
  for(const filter of ["status=running","label=com.bluewaikiki.project.slug=kakao_talk","label=com.bluewaikiki.function.name=kakao-desktop","label=com.docker.compose.service=function"])assert.ok(manager.includes("--filter '"+filter+"'"));
  assert.match(manager,/--format '\{\{\.ID\}\}'/);
  assert.match(manager,/docker inspect --type=container/);
  assert.ok(manager.includes('true|kakao_talk|kakao-desktop|function'));
  assert.match(manager,/docker exec -it "\$cid" python -m app\.handler\.app_device_auth/);
  assert.doesNotMatch(manager,/bwp-|docker ps.*name=|grep |head /);
  for(const item of ["1. 등록코드 발급","2. 등록 기기 목록","3. 등록 기기 삭제","4. 종료","5분 이내에 한 번만"])assert.ok(html.includes(item));
  assert.doesNotMatch(source,/fetch\(|localStorage|sessionStorage/);
  assert.doesNotMatch(html,/app-device-admin|X-Kakao-Control-Authorization/);
  assert.match(html,/<details id="app-registration-guide"[^>]*open>/);
});
test("all three buttons copy just their exact commands; clipboard access is click-initiated",async()=>{
  const f=fixture();assert.deepEqual(f.writes,[]);
  await f.get("app-copy-command-download").events.click();
  await f.get("app-copy-command-docker").events.click();
  await f.get("app-copy-command-compose").events.click();
  assert.deepEqual(f.writes,[download,docker,compose]);assert.equal(f.created.length,0);
  assert.match(f.get("app-register-copy-status").textContent,/복사했습니다/);
});
test("denied Clipboard API falls back to selected command text and restores focus",async()=>{
  const f=fixture({reject:true,legacy:true});
  await f.get("app-copy-command-compose").events.click();
  assert.deepEqual(f.writes,[compose]);assert.deepEqual(f.commands,["copy"]);
  const n=f.created[0];assert.equal(n.value,compose);assert.equal(n.selected,true);assert.equal(n.removed,true);
  assert.equal(f.get("app-copy-command-compose").focused,true);
  assert.match(f.get("app-register-copy-status").textContent,/복사했습니다/);
});
test("when both copy routes fail the page reports manual selection, not success",async()=>{
  const f=fixture({modern:false,legacy:false});
  await f.get("app-copy-command-docker").events.click();
  assert.deepEqual(f.writes,[]);assert.deepEqual(f.commands,["copy"]);
  assert.equal(f.created[0].removed,true);
  assert.match(f.get("app-register-copy-status").textContent,/직접 선택해 복사/);
});

test("legacy copy preserves exact download command, never executes or pipes it",async()=>{
  const f=fixture({reject:true,legacy:true});
  await f.get("app-copy-command-download").events.click();
  assert.deepEqual(f.writes,[download]);
  assert.equal(f.created[0].value,download);
  assert.deepEqual(f.created[0].range,[0,download.length]);
  assert.doesNotMatch(download,/\||;|&&/);
});

const os=require("node:os"),path=require("node:path"),cp=require("node:child_process");
const id="a".repeat(64),second="b".repeat(64);
// Run the actual downloadable script ONLY against a fake executable. No Docker daemon, network or real operation.
function shellFixture(output,{psStatus=0,inspectStatus=0,inspectOutput="true|kakao_talk|kakao-desktop|function\n",execStatus=0,args=[]}={}){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),"enrollment-command-"));
  const log=path.join(dir,"calls"),fake=path.join(dir,"docker");
  try{
    fs.writeFileSync(fake,`#!/bin/sh
printf '%s\n' "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  ps) printf '%s' "$FAKE_DOCKER_OUTPUT"; exit "$FAKE_DOCKER_PS_STATUS" ;;
  inspect) printf '%s' "$FAKE_DOCKER_INSPECT_OUTPUT"; exit "$FAKE_DOCKER_INSPECT_STATUS" ;;
  exec|compose) exit "$FAKE_DOCKER_EXEC_STATUS" ;;
  *) exit 91 ;;
esac
`,{mode:0o700});
    // The shell after the pasted command must stay alive, even when the
    // command itself returns nonzero. Its result is propagated explicitly.
    const result=cp.spawnSync("/bin/sh",["-c",'bash "$@"; result=$?; printf "%s\\n" parent-shell-alive; exit "$result"',"sh",require("node:url").fileURLToPath(scriptFile),...args],{encoding:"utf8",
      env:{...process.env,PATH:dir+path.delimiter+process.env.PATH,FAKE_DOCKER_LOG:log,
        FAKE_DOCKER_OUTPUT:output,FAKE_DOCKER_PS_STATUS:String(psStatus),FAKE_DOCKER_INSPECT_OUTPUT:inspectOutput,FAKE_DOCKER_INSPECT_STATUS:String(inspectStatus),FAKE_DOCKER_EXEC_STATUS:String(execStatus)}});
    assert.equal(result.error,undefined);
    assert.match(result.stdout,/parent-shell-alive/);
    return {result,calls:fs.existsSync(log)?fs.readFileSync(log,"utf8").trim().split("\n"):[]};
  } finally {fs.rmSync(dir,{recursive:true,force:true});}
}

test("POSIX shell selects only one exact running label-matched full container ID",{skip:process.platform==="win32"},()=>{
  const f=shellFixture(id+"\n");
  assert.equal(f.result.status,0);
  assert.deepEqual(f.calls,[
    "ps --no-trunc --filter status=running --filter label=com.bluewaikiki.project.slug=kakao_talk --filter label=com.bluewaikiki.function.name=kakao-desktop --filter label=com.docker.compose.service=function --format {{.ID}}",
    'inspect --type=container --format {{.State.Running}}|{{index .Config.Labels "com.bluewaikiki.project.slug"}}|{{index .Config.Labels "com.bluewaikiki.function.name"}}|{{index .Config.Labels "com.docker.compose.service"}} '+id,
    "exec -it "+id+" python -m app.handler.app_device_auth"]);
  assert.equal(f.result.stderr,"");
});

test("POSIX shell refuses zero, multiple, short, invalid IDs and failed discovery",{skip:process.platform==="win32"},()=>{
  for(const [output,options] of [["",{}],[id+"\n"+second+"\n",{}],["abc123\n",{}],
    ["A".repeat(64)+"\n",{}],[id+" injected",{}],[id+"\n",{psStatus:9}]]){
    const f=shellFixture(output,options);
    assert.equal(f.result.status,1);
    assert.equal(f.calls.length,1);assert.match(f.calls[0],/^ps /);
    assert.match(f.result.stderr,/실패|확인/);
  }
});

test("POSIX shell reports docker exec failure and leaves invoking shell running",{skip:process.platform==="win32"},()=>{
  const f=shellFixture(id+"\n",{execStatus:7});
  assert.equal(f.result.status,1);
  assert.equal(f.calls.length,3);
  assert.match(f.result.stderr,/기기 관리 메뉴 실행에 실패했습니다/);
});

test("POSIX shell refuses failed inspection, wrong labels, stopped or extra detail output",{skip:process.platform==="win32"},()=>{
  for(const options of [{inspectStatus:7},
    {inspectOutput:"false|kakao_talk|kakao-desktop|function\n"},
    {inspectOutput:"true|other_project|kakao-desktop|function\n"},
    {inspectOutput:"true|kakao_talk|kakao-viewer|function\n"},
    {inspectOutput:"true|kakao_talk|kakao-desktop|other\n"},
    {inspectOutput:"true|kakao_talk|kakao-desktop|function\nextra\n"},
    {inspectOutput:""}]){
    const f=shellFixture(id+"\n",options);
    assert.equal(f.result.status,1);
    assert.equal(f.calls.length,2);
    assert.match(f.calls[1],/^inspect /);
    assert.match(f.result.stderr,/실패|확인/);
  }
});

test("explicit Compose mode uses only the named service and never guesses a Docker host",{skip:process.platform==="win32"},()=>{
  const good=shellFixture("",{args:["--compose"]});
  assert.equal(good.result.status,0);
  assert.deepEqual(good.calls,["compose exec kakao-desktop python -m app.handler.app_device_auth"]);
  const bad=shellFixture("",{args:["--compose"],execStatus:7});
  assert.equal(bad.result.status,1);
  assert.equal(bad.calls.length,1);
  assert.match(bad.result.stderr,/실패/);
  for(const args of [["--unknown"],["--compose","extra"]]){
    const invalid=shellFixture("",{args});
    assert.equal(invalid.result.status,2);
    assert.deepEqual(invalid.calls,[]);
    assert.match(invalid.result.stderr,/사용법/);
  }
});

test("static production build includes script bytes at the exact public download path",()=>{
  const pkg=JSON.parse(fs.readFileSync(new URL("../../package.json",require("node:url").pathToFileURL(__filename)),"utf8"));
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),"kakao-web-package-"));
  try{
    fs.writeFileSync(path.join(dir,"index.html"),html);
    fs.mkdirSync(path.join(dir,"scripts"));fs.copyFileSync(scriptFile,path.join(dir,"scripts","kakao-device-manager.sh"));
    // Run the actual package's node build body without invoking npm against
    // the working tree or racing other regression suites.
    const body=pkg.scripts.build.match(/^node -e "([\s\S]+)"$/)[1];
    const result=cp.spawnSync(process.execPath,["-e",body],{cwd:dir,encoding:"utf8"});
    assert.equal(result.status,0,result.stderr);
    assert.equal(fs.readFileSync(path.join(dir,"dist","index.html"),"utf8"),html);
    assert.deepEqual(fs.readFileSync(path.join(dir,"dist","kakao-device-manager.sh")),fs.readFileSync(scriptFile));
  }finally{fs.rmSync(dir,{recursive:true,force:true});}
});
