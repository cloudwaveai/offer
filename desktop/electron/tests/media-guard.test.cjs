'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),vm=require('node:vm');
const {EventEmitter}=require('node:events');
const {parseHTML}=require('linkedom');
const {MediaGuards,MediaAttention,challengeURL,inspectChallenge,retryAfterAt}=require('../media-guard.cjs');

function fixture(t,html='<body>正常搜索结果</body>') {
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'offer-media-guard-'));
  t.after(()=>fs.rmSync(directory,{recursive:true,force:true}));
  const page=new EventEmitter();page.url='https://so.toutiao.com/search?keyword=private&token=SECRET';
  const {document}=parseHTML('<html>'+html+'</html>');
  document.readyState='complete';
  for(const n of document.querySelectorAll('*'))n.getBoundingClientRect=()=>({width:100,height:100});
  const context=vm.createContext({document,location:{href:page.url},innerWidth:1440,innerHeight:900,URL});
  Object.assign(page,{getURL:()=>page.url,isDestroyed:()=>false,mainFrame:{framesInSubtree:[]},
    id:17,session:{webRequest:{onHeadersReceived:handler=>{page.headerHandler=handler;}}},
    executeJavaScriptInIsolatedWorld:async(world,scripts)=>{assert.equal(world,1089);return vm.runInContext(scripts[0].code,context);}});
  const guards=new MediaGuards(directory);const guard=guards.bind('toutiao',page);
  t.after(()=>guards.close());
  return {directory,page,document,guards,guard,context};
}

test('verification URLs include foreign document frames but exclude static assets',()=>{
  assert.equal(challengeURL('https://verify.snssdk.com/captcha/page?token=secret'),true);
  assert.equal(challengeURL('https://outside.example/captcha/get'),true);
  assert.equal(challengeURL('https://outside.example/captcha/widget.js'),false);
  assert.equal(challengeURL('https://so.toutiao.com/search?keyword=captcha'),false);
});

test('HTTP 200 child verification latches across restarts without recording secrets',async t=>{
  const f=fixture(t);
  f.page.emit('did-frame-navigate',{},'https://verify.snssdk.com/captcha/page?token=SECRET',200);
  await assert.rejects(f.guard.check(),e=>e.code==='MEDIA_VERIFICATION');
  const reopened=new MediaGuards(f.directory);
  assert.equal(reopened.status('toutiao').blocked,true);
  const log=fs.readFileSync(path.join(f.directory,'logs','media-actions.jsonl'),'utf8');
  assert.ok(!log.includes('SECRET'));assert.ok(!log.includes('keyword=private'));
});

test('visible verification container blocks input without pressing or solving it',async t=>{
  const f=fixture(t,'<body><div id="captcha_container">安全检查</div></body>');
  await assert.rejects(f.guard.check({input:true,x:10,y:10}),e=>e instanceof MediaAttention);
  assert.equal(f.guards.status('toutiao').blocked,true);
});

test('hidden templates do not count as visible verification',async t=>{
  const f=fixture(t,'<body><div id="captcha_container" style="display:none">模板</div></body>');
  await f.guard.check({input:true,x:10,y:10});
  assert.equal(f.guards.status('toutiao').blocked,false);
});

test('manual clear cannot clear an active challenge and never clears a corrupt safety store',async t=>{
  const f=fixture(t,'<body><iframe src="https://verify.snssdk.com/captcha/page"></iframe></body>');
  f.guards.block('toutiao','verification_frame');
  await assert.rejects(f.guards.clear('toutiao'));
  assert.equal(f.guards.status('toutiao').blocked,true);
  fs.writeFileSync(path.join(f.directory,'media-attention.json'),'{broken');
  const broken=new MediaGuards(f.directory);broken.bind('toutiao',f.page);
  await assert.rejects(broken.clear('toutiao'));
});

test('clear requires explicit call and a readable normal page; zero viewport refuses input',async t=>{
  const f=fixture(t);f.guards.block('toutiao','verification_frame');
  await assert.rejects(f.guard.check());
  assert.equal((await f.guards.clear('toutiao')).state,'clear');
  f.context.innerWidth=0;
  await assert.rejects(f.guard.check({input:true,x:10,y:10}),e=>e.code==='MEDIA_SAFETY_STOP');
  await assert.rejects(f.guards.clear('toutiao'));
});

test('passive observations do not latch unrelated advertising failures',async t=>{
  const f=fixture(t);
  f.guard.observe('https://ads.example/event',403,'XHR');
  assert.equal(f.guards.status('toutiao').blocked,false);
  f.guard.observe('https://so.toutiao.com/search/api',429,'XHR');
  assert.equal(f.guards.status('toutiao').blocked,true);
});

test('audit failure stops inputs rather than silently dropping evidence',async t=>{
  const f=fixture(t);f.guards.log=f.directory;
  assert.throws(()=>f.guard.audit('scroll','started'),e=>e.code==='MEDIA_SAFETY_STOP');
  await assert.rejects(f.guard.check());
});

test('an initial page may be polled while loading but cannot receive input or be cleared',async t=>{
  const f=fixture(t);f.page.url='';
  await f.guard.check({allowUnloaded:true});
  await assert.rejects(f.guard.check({input:true,x:10,y:10}));
  await assert.rejects(f.guards.clear('toutiao'));
});

test('Retry-After accepts seconds or HTTP dates and rejects malformed or elapsed values',()=>{
  const now=Date.UTC(2026,10,12);
  assert.equal(retryAfterAt(['7200'],now),now/1000+7200);
  assert.equal(retryAfterAt(new Date(now+3600000).toUTCString(),now),now/1000+3600);
  for(const value of ['',undefined,'-1','NaN','1e100',new Date(now-1000).toUTCString(),'x'.repeat(101)])assert.equal(retryAfterAt(value,now),0);
});

test('loading reads wait without inspecting an unready document and still honor passive blocks',async t=>{
  const f=fixture(t);f.page.isLoadingMainFrame=()=>true;
  f.page.executeJavaScriptInIsolatedWorld=()=>{throw Error('unready document must not be inspected');};
  await f.guard.check({allowLoading:true});
  f.guard.observe('https://so.toutiao.com/search',429,'Document');
  await assert.rejects(f.guard.check({allowLoading:true}),error=>error.code==='MEDIA_VERIFICATION');
});

test('owned 429 headers persist a longer wait; restarts and other observations cannot shorten it',async t=>{
  const f=fixture(t);let now=Date.UTC(2026,10,12);f.guards.now=()=>now;
  let answer;
  const response={webContentsId:17,url:f.page.url,statusCode:429,resourceType:'xhr',
    responseHeaders:{'Retry-After':['7200'],'Set-Cookie':['SECRET']}};
  f.page.headerHandler({...response,webContentsId:18},value=>{answer=value;});
  assert.equal(f.guard.status().blocked,false);
  f.page.headerHandler(response,value=>{answer=value;});assert.deepEqual(answer,{});
  const until=now/1000+7200;assert.equal(f.guard.status().retry_after_at,until);
  f.guard.observe(f.page.url,429,'XHR');assert.equal(f.guard.status().retry_after_at,until);
  const reopened=new MediaGuards(f.directory,{now:()=>now});reopened.bind('toutiao',f.page);t.after(()=>reopened.close());
  await assert.rejects(reopened.clear('toutiao'),error=>error.code==='MEDIA_COOLDOWN'&&error.retry_after_at===until);
  assert.equal(reopened.status('toutiao').blocked,true);
  const saved=fs.readFileSync(reopened.file,'utf8')+fs.readFileSync(reopened.log,'utf8');assert(!saved.includes('SECRET'));
  now+=7201000;assert.equal((await reopened.clear('toutiao')).state,'clear');
  reopened.close();assert.equal(f.page.headerHandler,null);
});
