const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(new URL('../../index.html',require('node:url').pathToFileURL(__filename)),'utf8');
const keyboard=html.slice(html.indexOf('    const viewerPasswordKeyboard='),html.indexOf('    const apiBase ='));
const submit=html.slice(html.indexOf('    document.getElementById("viewer-login-form").addEventListener'),html.indexOf('    (() => {\n      const form=document.getElementById("kakao-login-form");'));
class Field{
  constructor(value=''){this.events={};this.value=value;this.selectionStart=this.selectionEnd=value.length;this.selectionDirection='none';this.checked=true;}
  addEventListener(k,f){this.events[k]=f;}
  fire(k,event={}){return this.events[k]?.(event);}
  setSelectionRange(a,b,d='none'){this.selectionStart=a;this.selectionEnd=b;this.selectionDirection=d;}
  replace(text){let a=this.selectionStart,b=this.selectionEnd;this.value=this.value.slice(0,a)+text+this.value.slice(b);this.setSelectionRange(a+text.length,a+text.length);}
}
function fixture(value=''){
  const field=new Field(value),toggle=new Field(),form=new Field(),button={},timers=new Map(),requests=[],messages=[];
  let id=0;
  const world={field,toggle,passwordInput:field,viewerLoginButton:button,token:'',apiBase:'https://example.invalid',
    document:{getElementById:()=>form},setTimeout:f=>{timers.set(++id,f);return id;},clearTimeout:k=>timers.delete(k),
    status:(...args)=>messages.push(args),screenMessage:()=>{},setSession:()=>{},clearSession:()=>{},
    api:async()=>{},fetch:async(url,options)=>{requests.push({url,body:JSON.parse(options.body)});return {ok:true,json:async()=>({session_token:'synthetic',expires_at:1})}}};
  vm.createContext(world);vm.runInContext(keyboard,world);vm.runInContext('const passwordKeyboard=viewerPasswordKeyboard.bind(field,toggle)',world);vm.runInContext(submit,world);
  const type=(text,inputType='insertText')=>{field.fire('beforeinput',{inputType});field.replace(text);field.fire('input',{inputType});};
  const compose=(text,{after=false}={})=>{field.fire('compositionstart');field.fire('beforeinput',{inputType:'insertCompositionText',isComposing:true});field.replace(text);field.fire('input',{inputType:'insertCompositionText',isComposing:true});field.fire('compositionend');if(after)field.fire('input',{inputType:'insertFromComposition'});};
  return {world,field,toggle,type,compose,requests,messages,submit:()=>form.fire('submit',{preventDefault(){}}),
    flush:()=>{for(const [key,f] of [...timers]){timers.delete(key);f();}},convert:text=>vm.runInContext(`viewerPasswordKeyboard.convert(${JSON.stringify(text)})`,world)};
}
test('two-set conversion handles syllables, compatibility/conjoining jamo, shifted doubles, compounds and preserves non-Hangul',()=>{
  const f=fixture();
  for(const [input,expected] of [['안녕','dkssud'],['한글','gksrmf'],['값 읽 왜 꽤','rkqt dlfr dho Rho'],['까따빠싸짜ㅒㅖ','RkEkQkTkWkOP'],['ㅁㅅㅋㅋ','a t z z'.replaceAll(' ','')],['꽶','Rhoqt'],['ㄳㄵㄶㅘㅙㅚㅝㅞㅟㅢ','rtsw sghkhohlnjnpnlml'.replaceAll(' ','')],['AbC12-!😀é 한','AbC12-!😀é gks']])assert.equal(f.convert(input),expected,input);
  assert.match(html,/id="vnc-password" type="password" lang="en" inputmode="text" autocapitalize="none" spellcheck="false" autocomplete="current-password"/);
  assert.match(html,/id="viewer-password-english" type="checkbox" checked/);
});
test('composition text remains untouched while composing, and commit maps once with either final input ordering',async()=>{
  for(const after of [false,true]){
    const f=fixture('A1');f.field.fire('compositionstart');f.field.replace('한');f.field.fire('input',{inputType:'insertCompositionText',isComposing:true});
    assert.equal(f.field.value,'A1한');await f.submit();assert.equal(f.requests.length,0);
    f.field.fire('compositionend');if(after)f.field.fire('input',{inputType:'insertFromComposition'});f.flush();
    assert.equal(f.field.value,'A1gks');assert.equal(f.field.selectionStart,5);await f.submit();
    assert.deepEqual(f.requests[0].body,{password:'A1gks'});assert.equal(f.field.value,'');
  }
});
test('paste and password manager preserve real Hangul; directly typed replacement only maps the changed range',async()=>{
  const f=fixture();f.type('한글','insertFromPaste');assert.equal(f.field.value,'한글');
  f.field.setSelectionRange(1,1);f.type('까');assert.equal(f.field.value,'한Rk글');assert.equal(f.field.selectionStart,3);
  f.field.setSelectionRange(1,3);f.type('값');assert.equal(f.field.value,'한rkqt글');assert.equal(f.field.selectionStart,5);
  f.field.setSelectionRange(4,5);f.type('','deleteContentBackward');assert.equal(f.field.value,'한rkq글');
  await f.submit();assert.deepEqual(f.requests[0].body,{password:'한rkq글'});
  const g=fixture();g.type('한글A','insertReplacementText');await g.submit();assert.deepEqual(g.requests[0].body,{password:'한글A'});
});
test('toggle off keeps direct Hangul and typed conversion overlength never truncates or sends',async()=>{
  const f=fixture();f.toggle.checked=false;f.toggle.fire('change');f.compose('한글');f.flush();await f.submit();
  assert.deepEqual(f.requests[0].body,{password:'한글'});
  const g=fixture();g.compose('값'.repeat(33));await g.submit();assert.equal(g.field.value,'rkqt'.repeat(33));assert.equal(g.requests.length,0);assert.match(g.messages.at(-1)[1],/128자 이하/);
});

test('blur before IME completion does not allow an incomplete credential to submit',async()=>{
  const f=fixture('Ab');f.field.fire('compositionstart');f.field.replace('한');f.field.fire('input',{inputType:'insertCompositionText',isComposing:true});
  f.field.fire('blur');await f.submit();assert.equal(f.requests.length,0);
  f.field.fire('compositionend');await f.submit();assert.deepEqual(f.requests[0].body,{password:'Abgks'});
});
