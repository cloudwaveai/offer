'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const vm = require('node:vm');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const { parseHTML } = require('linkedom');
const { BaiduNative, searchIdentity, readSearchDocument } = require('../baidu-native.cjs');

function fixtureHTML({ challenge = false, empty = false } = {}) {
  if (challenge) return '<html><body>百度安全验证：请完成安全验证</body></html>';
  if (empty) return '<html><body>抱歉，没有找到相关结果</body></html>';
  return `<html><body><input id="kw" name="wd"><div id="content_left">
    <div class="result c-container" mu="https://example.com/article"><h3><a href="https://www.baidu.com/link?url=redirect">半糖业务动态</a></h3>
      <div class="c-abstract">半糖与环平的相关搜索摘要。</div><span class="source-text">来源站点</span></div>
    <div class="result-op"><h3><a href="https://example.com/second">元保相关资讯</a></h3><div class="c-span-last">第二条摘要</div></div>
    <div class="result" data-tuiguang="1"><h3><a href="https://example.com/ad">广告</a></h3></div>
    <div class="result"><h3><a href="https://example.com/label-ad">推广结果</a></h3><span class="c-color-gray">广告</span></div>
    <div class="result" data-hidden="1"><h3><a href="https://example.com/hidden">隐藏结果</a></h3></div>
    <div class="result"><h3><a href="javascript:alert(1)">无效地址</a></h3></div>
    <div class="result" mu="https://example.com/article"><h3><a href="https://example.com/duplicate">重复网址</a></h3></div>
    <div class="result" mu="null"><h3><a href="https://example.com/fallback">来源信息为空的结果</a></h3><div class="c-abstract">有效的原始链接</div></div>
  </div><div id="content_right"><section><h3>相关搜索</h3><a href="/s?wd=半糖服务">半糖服务</a></section></div>
  <div id="page"><a href="/s?wd=${encodeURIComponent('半糖')}&pn=10">下一页 &gt;</a></div></body></html>`;
}

function domResult(html, url, code = `(${readSearchDocument.toString()})()`, input = {}) {
  const { document, Element } = parseHTML(html);
  Element.prototype.getClientRects = function () { return this.closest('[data-hidden]') ? [] : [{}]; };
  Element.prototype.getBoundingClientRect = function () { const top=this.tagName==='INPUT'?40:700,height=this.tagName==='IMG'?80:30;return {left:20,top,right:320,bottom:top+height,width:300,height}; };
  Object.defineProperty(document,'visibilityState',{value:'visible'});
  for(const image of document.querySelectorAll('img')) {image.complete=input.imagesReady!==false;image.naturalWidth=300;image.naturalHeight=80;image.currentSrc=image.getAttribute('src');}
  const field=document.querySelector('#kw');
  if(field)field.value=input.value || '';
  Object.defineProperty(document,'activeElement',{value:input.focused?field:null});
  const context = { document, location: new URL(url), URL,
    innerWidth:1200,innerHeight:900,
    getComputedStyle: () => ({ visibility: 'visible' }) };
  if(code===`(${readSearchDocument.toString()})()`) {
    const prior=new Map(Object.keys(context).map(key=>[key,Object.getOwnPropertyDescriptor(globalThis,key)]));
    try{Object.assign(globalThis,context);return readSearchDocument();}
    finally{for(const [key,descriptor] of prior){if(descriptor)Object.defineProperty(globalThis,key,descriptor);else delete globalThis[key];}}
  }
  return JSON.parse(JSON.stringify(vm.runInNewContext(code, context, { timeout: 1000 })));
}

class Contents extends EventEmitter {
  constructor() { super(); this.urls = []; this.events=[];this.submissions=[];this.value='';this.focused=false;
    this.scripts = []; this.throttling = true; this.html = fixtureHTML(); }
  isDestroyed() { return false; }
  setBackgroundThrottling(value) { this.throttling = value; }
  getURL() { return this.url || ''; }
  async loadURL(url) {
    this.urls.push(url); this.url = url;
    this.emit('did-start-navigation', {}, url, false, true);
    this.emit('dom-ready');
  }
  async executeJavaScriptInIsolatedWorld(world, scripts) {
    assert.equal(world, 1087); this.scripts.push(scripts[0].code);
    return domResult(this.html, this.url, scripts[0].code,this);
  }
  sendInputEvent(event) {
    this.events.push(event);
    if(event.type==='mouseUp' && event.y<200)this.focused=true;
    if(event.type==='mouseUp' && event.y>600)this.submit(domResult(this.html,this.url).next_url);
    if(event.type==='keyDown' && event.keyCode==='Return'){
      const url=new URL('https://www.baidu.com/s');url.searchParams.set('wd',this.value);this.submit(url.href);
    }
  }
  async insertText(value) { assert.ok(this.focused);this.value=value; }
  submit(url) { this.url=url;this.submissions.push(url);this.emit('did-start-navigation',{},url,false,true);this.emit('dom-ready'); }
  get debugger() { assert.fail('native Baidu must not attach a debugger'); }
}

test('Baidu submits through the page search box rather than loading a constructed result URL', async t=>{
  const contents=new Contents(),native=new BaiduNative(contents);
  t.after(()=>native.close());
  const session=await native.start({keyword:'环平保险',task_id:1});
  assert.equal(contents.urls[0],'https://www.baidu.com/');
  assert.equal(contents.value,'环平保险');
  assert.equal(contents.submissions.length,1);
  assert.equal((await native.read(session)).page,0);
});

test('result images describe only already loaded visible pixels and never request their URLs', () => {
  const { document }=parseHTML('<html><body><div id="content_left"><div class="result" mu="https://example.com/a"><h3><a href="https://example.com/a">标题</a></h3><img src="https://img.example/a.jpg"></div></div></body></html>');
  for(const n of document.querySelectorAll('*')){
    n.getClientRects=()=>[{}];n.getBoundingClientRect=()=>({left:20,top:50,right:120,bottom:130,width:100,height:80});
  }
  const image=document.querySelector('img');image.complete=true;image.naturalWidth=100;image.naturalHeight=80;image.currentSrc=image.getAttribute('src');
  Object.defineProperty(document,'visibilityState',{value:'visible'});
  const result=vm.runInNewContext(`(${readSearchDocument.toString()})()`,{document,location:new URL('https://www.baidu.com/s?wd=x'),URL,
    innerWidth:500,innerHeight:400,getComputedStyle:()=>({visibility:'visible',display:'block',opacity:'1'})});
  assert.equal(result.rows[0].media[0].urls[0],'https://img.example/a.jpg');
  assert.deepEqual(JSON.parse(JSON.stringify(result.rows[0].media[0].region)),{x:20,y:50,width:100,height:80});
  const direct=domResult(fixtureHTML().replace('<div class="c-abstract">','<img src="https://img.example/a.jpg"><div class="c-abstract">'),'https://www.baidu.com/s?wd=半糖');
  assert.equal(direct.rows[0].media[0].status,'not_received');
  assert.deepEqual(direct.rows[0].media[0].region,{x:20,y:700,width:300,height:80});
});

test('normal pagination returns late visible images for the previous page without extra navigation or image requests',async t=>{
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'offer-native-baidu-images-'));
  const contents=new Contents();contents.imagesReady=false;
  contents.html=fixtureHTML().replace('<div class="c-abstract">','<img src="https://img.example/thumbnail.jpg"><div class="c-abstract">');
  const execute=contents.executeJavaScriptInIsolatedWorld.bind(contents);
  contents.executeJavaScriptInIsolatedWorld=async(world,scripts)=>scripts[0].code.startsWith('({x:scrollX')
    ? {x:0,y:0,width:1200,height:900} : execute(world,scripts);
  let captures=0,now=0;
  contents.capturePage=async()=>{captures++;return {toPNG:()=>Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64')}};
  const native=new BaiduNative(contents,{assetDirectory:directory,now:()=>now});
  t.after(()=>{native.close();fs.rmSync(directory,{recursive:true,force:true})});
  const lease=await native.start({keyword:'半糖',task_id:99});
  const initial=await native.read(lease);assert.equal(initial.rows[0].media[0].status,'not_received');assert.equal(captures,0);
  contents.imagesReady=true;now=60000;native.touch(lease);now=120001;
  const next=await native.next(lease);
  assert.equal(next.state,'loading');assert.equal(next.previous_page.page,0);
  assert.equal(next.previous_page.rows[0].media[0].status,'saved');assert.equal(captures,1);
  assert.equal(contents.submissions.length,2);assert.equal(contents.urls.length,1);
});

test('an unfocused start reports no input sent and does not navigate or acquire a lease',async t=>{
  const contents=new Contents(),native=new BaiduNative(contents,{canInput:()=>false});
  t.after(()=>native.close());
  await assert.rejects(native.start({keyword:'环平保险',task_id:1}),error=>
    error.code==='BAIDU_INPUT_NOT_SENT' && error.not_sent===true);
  assert.deepEqual(contents.urls,[]);
  assert.deepEqual(contents.events,[]);
  assert.equal(native.lease,null);
});

test('final-page browsing retains the lease and saves late visible images without clicking another page',async t=>{
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'offer-baidu-final-page-'));
  const contents=new Contents();contents.imagesReady=false;
  contents.html=fixtureHTML().replace('<div class="c-abstract">','<img src="https://img.example/last.jpg"><div class="c-abstract">');
  const root={scrollTop:0,scrollHeight:1300,clientHeight:900,scrollBy({top}){this.scrollTop=Math.min(400,this.scrollTop+top);}};
  const context=vm.createContext({innerWidth:1200,innerHeight:900,document:{scrollingElement:root,elementFromPoint:()=>null}});
  const execute=contents.executeJavaScriptInIsolatedWorld.bind(contents);
  contents.executeJavaScriptInIsolatedWorld=async(world,scripts)=>{
    if(world===1088)return vm.runInContext(scripts[0].code,context);
    if(scripts[0].code.startsWith('({x:scrollX'))return {x:0,y:root.scrollTop,width:1200,height:900};
    return execute(world,scripts);
  };
  let now=0,captures=0;const locked=[];
  contents.capturePage=async()=>{captures++;return {toPNG:()=>Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64')}};
  const native=new BaiduNative(contents,{assetDirectory:directory,now:()=>now,onLeaseChange:value=>locked.push(value)});
  t.after(()=>{native.close();fs.rmSync(directory,{recursive:true,force:true});});
  const lease=await native.start({keyword:'半糖',task_id:1});await native.read(lease);
  assert.equal((await native.browse(lease)).state,'cooldown');assert.equal(root.scrollTop,0);
  now=60000;native.touch(lease);now=120001;contents.imagesReady=true;
  const result=await native.browse(lease);
  assert.equal(result.page,0);assert.equal(result.rows[0].media[0].status,'saved');
  assert.equal(root.scrollTop,400);assert.equal(captures,1);assert.equal(contents.submissions.length,1);
  assert.deepEqual(locked,[true]);native.release(lease);assert.deepEqual(locked,[true,false]);
});

test('background Baidu search and pagination use only the owned Input channel and release it',async t=>{
  let now=0,attached=false;const commands=[],contents=new Contents();
  Object.defineProperty(contents,'debugger',{value:{isAttached:()=>attached,attach:()=>{attached=true;},
    detach:()=>{attached=false;},async sendCommand(method,args){
      commands.push({method,args});
      if(method==='Input.insertText')contents.value=args.text;
      if(method==='Input.dispatchMouseEvent' && args.type==='mouseReleased') {
        if(args.y<200)contents.focused=true;
        else contents.submit(domResult(contents.html,contents.url).next_url);
      }
      if(method==='Input.dispatchKeyEvent' && args.type==='keyDown' && args.key==='Enter') {
        const url=new URL('https://www.baidu.com/s');url.searchParams.set('wd',contents.value);contents.submit(url.href);
      }
      return {};
    }}});
  const native=new BaiduNative(contents,{now:()=>now,canInput:()=>true,isForeground:()=>false});
  t.after(()=>native.close());
  const session=await native.start({keyword:'半糖',task_id:1});
  assert.equal(contents.events.length,0);
  assert.equal(commands.filter(x=>x.method==='Input.insertText').length,1);
  assert.equal(contents.submissions.length,1);
  await native.read(session);
  now=60000;native.touch(session);now=120000;native.touch(session);
  await native.next(session);
  assert.equal(new URL(contents.submissions[1]).searchParams.get('pn'),'10');
  assert.ok(commands.every(x=>x.method.startsWith('Input.')));
  assert.equal(contents.events.length,0);
  native.release(session);assert.equal(attached,false);
});

test('an early URL change during next-page loading cannot save the previous page under the new offset',async t=>{
  let now=0,loading=false;const contents=new Contents();contents.isLoadingMainFrame=()=>loading;
  const native=new BaiduNative(contents,{now:()=>now});t.after(()=>native.close());
  const session=await native.start({keyword:'半糖',task_id:1});await native.read(session);
  now=60000;native.touch(session);now=120000;native.touch(session);
  await native.next(session);
  loading=true;contents.emit('did-navigate-in-page',{},contents.url);
  const before=contents.scripts.length;
  assert.deepEqual(await native.read(session),{state:'loading'});
  assert.equal(contents.scripts.length,before);
  loading=false;contents.html=fixtureHTML({empty:true});
  const result=await native.read(session);
  assert.equal(result.page,10);assert.equal(result.empty,true);assert.deepEqual(result.rows,[]);
});

test('pagination waits for the rendered page number to match the new URL',async t=>{
  let now=0;const contents=new Contents();
  contents.html=fixtureHTML().replace('<div id="page">','<div id="page"><strong><span class="pc">1</span></strong>');
  const native=new BaiduNative(contents,{now:()=>now});t.after(()=>native.close());
  const session=await native.start({keyword:'半糖',task_id:1});await native.read(session);
  now=60000;native.touch(session);now=120000;native.touch(session);await native.next(session);
  assert.deepEqual(await native.read(session),{state:'loading'});
  contents.html=contents.html.replace('class="pc">1','class="pc">2').replace('第二条摘要','第二页真实内容');
  const page=await native.read(session);assert.equal(page.page,10);assert.equal(page.rows[1].snippet,'第二页真实内容');
});

test('read-only DOM extraction retains occurrence positions, aliases, ads filtering and original links', () => {
  const result = domResult(fixtureHTML(), 'https://www.baidu.com/s?wd=%E5%8D%8A%E7%B3%96');
  assert.equal(result.rows.length, 4);
  assert.equal(result.rows[0].source_url, 'https://example.com/article');
  assert.ok(result.rows[0].url_aliases.includes('https://www.baidu.com/link?url=redirect'));
  assert.equal(result.rows[0].position,1);
  assert.equal(result.rows[0].author, '来源站点');
  assert.equal(result.rows[2].source_url, result.rows[0].source_url);
  assert.equal(result.rows[2].position,3);
  assert.equal(result.rows[3].source_url, 'https://example.com/fallback');
  assert.ok(result.rows[0].snippet.includes('环平'));
  assert.equal(result.next_url, 'https://www.baidu.com/s?wd=%E5%8D%8A%E7%B3%96&pn=10');
  assert.equal(result.empty, false);
  assert.equal(domResult(fixtureHTML({ empty: true }), 'https://www.baidu.com/s?wd=x').empty, true);
});

test('search identity rejects other sites, different keywords, credentials and invalid offsets', () => {
  for (const url of ['https://baidu.com.example/s?wd=半糖', 'https://www.baidu.com/s?wd=元保',
    'https://user:pass@www.baidu.com/s?wd=半糖', 'https://www.baidu.com/s?wd=半糖&pn=-10',
    'https://www.baidu.com/s?wd=半糖&pn=NaN', 'https://www.baidu.com:444/s?wd=半糖']) assert.equal(searchIdentity(url, '半糖'), null);
  assert.equal(searchIdentity('https://www.baidu.com/s?word=半糖&pn=10', '半糖').page, 10);
});

test('native session uses observed page controls with a host-enforced 120-second pagination interval', async t => {
  let now = 0;
  const contents = new Contents(), native = new BaiduNative(contents, { now: () => now });
  t.after(() => native.close());
  const { lease } = await native.start({ keyword: '半糖', task_id: 1 });
  assert.equal(contents.throttling, false);
  assert.equal((await native.read({ lease })).rows.length, 4);
  const extraction=contents.scripts.at(-1);
  assert.deepEqual(await native.next({ lease }), { state: 'cooldown', retry_after: 120 });
  assert.equal(contents.urls.length, 1);
  now=60000;native.touch({lease});now = 120000;native.touch({lease});
  assert.equal((await native.next({ lease })).state, 'loading');
  assert.equal(new URL(contents.submissions[1]).searchParams.get('pn'), '10');
  assert.equal((await native.read({ lease })).page, 10);
  assert.equal(extraction,contents.scripts.at(-1));
  await assert.rejects(native.start({ keyword: '元保', task_id: 2 }), /已有/);
  native.release({ lease });
  assert.equal(contents.throttling, true);
  assert.equal(contents.urls.length, 1);
});

test('query text is URL data and never becomes executable source', async t => {
  const contents = new Contents(), native = new BaiduNative(contents);
  t.after(() => native.close());
  const keyword = `";globalThis.injected=true;//`;
  const { lease } = await native.start({ keyword, task_id: 9 });
  await native.read({ lease });
  assert.equal(new URL(contents.url).searchParams.get('wd'), keyword);
  assert.ok(contents.scripts.every(code=>!code.includes(keyword)));
});

test('local heartbeats retain exclusive leases through a 120-second wait without website operations',async t=>{
  let now=0;const contents=new Contents(),native=new BaiduNative(contents,{now:()=>now});
  t.after(()=>native.close());
  const session=await native.start({keyword:'半糖',task_id:1});await native.read(session);
  const scriptCount=contents.scripts.length;
  for(now=30000;now<=120000;now+=30000){
    assert.deepEqual(native.touch(session),{alive:true});
    await assert.rejects(native.start({keyword:'元保',task_id:2}),/已有/);
  }
  assert.equal(contents.urls.length,1);assert.equal(contents.scripts.length,scriptCount);
  assert.equal((await native.next(session)).state,'loading');
  native.release(session);
  assert.throws(()=>native.touch(session),/结束/);
});

test('verification and page changes halt navigation while preserving the page and session data', async t => {
  const contents = new Contents(), native = new BaiduNative(contents);
  t.after(() => native.close());
  const { lease } = await native.start({ keyword: '半糖', task_id: 1 });
  contents.html = fixtureHTML({ challenge: true });
  assert.equal((await native.read({ lease })).state, 'risk');
  await assert.rejects(native.next({ lease }), /停止/);
  native.release({ lease });
  contents.html=fixtureHTML();
  const second = await native.start({ keyword: '半糖', task_id: 2 });
  contents.url = 'https://wappass.baidu.com/verify';
  assert.equal((await native.read(second)).state, 'risk');
  assert.equal(contents.urls.length, 1);
});

test('navigation during a read cannot return results from a different document', async t => {
  const contents = new Contents(), native = new BaiduNative(contents);
  t.after(() => native.close());
  const session = await native.start({ keyword: '半糖', task_id: 1 });
  let finish;
  contents.executeJavaScriptInIsolatedWorld = () => new Promise(resolve => { finish = resolve; });
  const pending = native.read(session);
  await contents.loadURL('https://www.baidu.com/s?wd=元保');
  finish({ state: 'ready', rows: [], next_url: '', empty: true });
  assert.equal((await pending).state, 'risk');
});

test('expired leases and shutdown release throttling and event handlers without clearing login state', async t => {
  let now = 0;
  const contents = new Contents(), native = new BaiduNative(contents, { now: () => now });
  t.after(() => native.close());
  const session = await native.start({ keyword: '半糖', task_id: 1 });
  now = 90001;
  await assert.rejects(native.next(session), /过期/);
  assert.equal(contents.throttling, true);
  native.close();
  assert.equal(contents.listenerCount('dom-ready'), 0);
  assert.equal(contents.urls.length, 1);
});

test('desktop task queue reaches native Baidu and saves real fixture content without a CDP endpoint', { timeout: 60000 }, async t => {
  const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
  const { LocalService } = require('../service.cjs');
  const { CommandChannel } = require('../command-channel.cjs');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-native-baidu-'));
  const contents = new Contents(), native = new BaiduNative(contents);
  const channel = new CommandChannel((action, payload) => {
    if(action==='desktop-authenticated')return {authenticated:payload.authenticated};
    assert.ok(action.startsWith('baidu-'));
    return native[action.slice(6)](payload);
  });
  const environment = { ...await channel.listen(), TMP: directory, TEMP: directory, OFFER_DATABASE_MODE:'sqlite',
    PYTHONPATH:path.resolve(__dirname,'../../tests/fixtures/oa_site') };
  const executable = process.env.OFFER_TEST_SERVICE_EXE;
  const service = new LocalService(executable || 'py', executable ? ['--service'] :
    ['-3.13', path.resolve(__dirname, '../../main.py'), '--service'], directory, environment);
  t.after(async () => {
    for (const filename of fs.readdirSync(path.join(directory, 'logs'))) {
      const log = fs.readFileSync(path.join(directory, 'logs', filename), 'utf8');
      if (/Traceback|Exception in ASGI/.test(log)) t.diagnostic(filename + '\n' + log.slice(-12000));
    }
    await service.close(); await channel.close(); native.close();
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  });
  const runtime = await service.wait('ready', 45000);
  const registered = await service.request('targets', { targets: {
    recruit: 'native:recruit', company: 'native:company', douyin: 'native:douyin',
    weibo: 'native:weibo', toutiao: 'native:toutiao', baidu: 'native:baidu',
  } });
  assert.ok(registered.workers.media.running);
  assert.equal(runtime.platform_ports.baidu, undefined);
  const base = `http://127.0.0.1:${runtime.server_port}`;
  const bootstrap = await fetch(base + '/api/desktop/session', { method: 'POST', headers: { 'X-Desktop-Token': runtime.bootstrap_token } });
  assert.equal((await bootstrap.json()).requires_oa,true);
  const headers = { Authorization: 'Bearer offline-member-token', 'Content-Type': 'application/json' };
  const response = await fetch(base + '/api/desktop/media/tasks', { method: 'POST', headers,
    body: JSON.stringify({ platform: 'baidu', keyword: '半糖', options: { max_items: 1, max_scrolls: 0 } }) });
  assert.equal(response.status, 200);
  const task = await response.json();
  let completed;
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    completed = await (await fetch(base + `/api/desktop/media/tasks/${task.id}`, { headers })).json();
    if (!['pending', 'running'].includes(completed.status)) break;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  assert.equal(completed.status, 'done', JSON.stringify(completed));
  // The small target stops after this page, preserving all three article identities.
  assert.equal(completed.saved, 3);
  assert.equal(completed.collected,3);
  assert.equal(completed.archive.state,'not_generated');
  assert.equal(fs.existsSync(path.join(directory,'results','baidu',`task-${task.id}.zip`)),false);
  const results = await (await fetch(base + `/api/desktop/media/posts?platform=baidu&task_id=${task.id}`, { headers })).json();
  assert.equal(results.total,3);
  const article=results.items.find(row=>row.title==='半糖业务动态');assert.ok(article);
  const detail = await (await fetch(base + `/api/desktop/media/posts/${article.id}?task_id=${task.id}`, { headers })).json();
  assert.equal(detail.source_url, 'https://example.com/article');
  assert.ok(detail.content.includes('环平'));
  assert.equal(detail.data.content_scope, 'search_snippet');
  const related=await (await fetch(base+`/api/desktop/media/related-searches?task_id=${task.id}`,{headers})).json();
  assert.equal(related.total,1);assert.equal(related.items[0].term,'半糖服务');assert.equal(related.items[0].page_offset,0);
  const csv = await (await fetch(base + `/api/desktop/media/export?platform=baidu&task_id=${task.id}`, { headers })).text();
  assert.ok(csv.includes('半糖与环平'));
  assert.equal(native.lease, null);
  assert.equal(contents.throttling, true);
  assert.equal(contents.urls.length, 1);
});
