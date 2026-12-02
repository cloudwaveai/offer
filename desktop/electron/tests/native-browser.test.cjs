'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const vm = require('node:vm');
const { parseHTML } = require('linkedom');
const { NativeBrowser } = require('../native-browser.cjs');

class Contents extends EventEmitter {
  constructor(role = 'recruit') {
    super(); this.role=role; this.url=role==='weibo'?'https://m.weibo.cn/':'https://www.zhipin.com/web/chat/search';
    this.commands=[];this.inputs=[];this.protocolInputs=[];this.attached=false;this.bodies=new Map();this.sequence=0;
    const { document }=parseHTML('<html><body><div class="card">半糖</div></body></html>');
    this.context=vm.createContext({document,innerWidth:1200,innerHeight:800});
    for(const node of document.querySelectorAll('*')) {
      node.getBoundingClientRect=()=>({left:10,top:20,right:110,bottom:60,width:100,height:40});
      node.scrollBy=({top,left})=>{node.scrollTop=(node.scrollTop||0)+top;node.scrollLeft=(node.scrollLeft||0)+left;};
    }
    this.debugger=new EventEmitter();
    Object.assign(this.debugger,{isAttached:()=>this.attached,attach:()=>{this.attached=true;},
      detach:()=>{this.attached=false;this.debugger.emit('detach');},sendCommand:async(method,args)=>{
        this.commands.push(method);
        if(method.startsWith('Input.')) { this.protocolInputs.push({method,args});return {}; }
        if(method==='Network.getResponseBody') return {body:this.bodies.get(args.requestId)};
        if(method==='DOM.getDocument') return {root:{nodeId:1}};
        if(method==='DOM.performSearch') return {searchId:'search',resultCount:1};
        if(method==='DOM.getSearchResults') return {nodeIds:[2]};
        if(method==='DOM.getBoxModel') return {model:{content:[10,20,110,20,110,60,10,60]}};
        if(method==='DOM.getOuterHTML') return {outerHTML:'<div class="card">半糖</div>'};
        return {};
      }});
  }
  getURL(){return this.url;} getTitle(){return this.role;} isDestroyed(){return false;}
  setBackgroundThrottling(value){this.throttling=value;}
  async executeJavaScriptInIsolatedWorld(world,scripts){assert.equal(world,1088);return vm.runInContext(scripts[0].code,this.context);}
  async loadURL(url){
    this.url=url;this.emit('did-navigate',{},url);
    if(this.role==='company') this.emitDocument('<html><script>window.__BOSSCOMPANY__={data:[{brandName:"测试企业"}]};</script></html>');
    if(this.role==='weibo'&&url.startsWith('https://m.weibo.cn/')) this.emitJSON('https://m.weibo.cn/api/container/getIndex',{
      ok:1,data:{cards:[{mblog:{id:'weibo-1',text:'半糖完整微博正文',user:{screen_name:'来源'}}}]} });
  }
  emitJSON(url,data){
    const id=String(++this.sequence);this.bodies.set(id,JSON.stringify(data));
    this.debugger.emit('message',{},'Network.responseReceived',{requestId:id,response:{url,mimeType:'application/json',status:200}});
    this.debugger.emit('message',{},'Network.loadingFinished',{requestId:id});
    return id;
  }
  emitDocument(html){
    const id=String(++this.sequence);this.bodies.set(id,html);
    this.debugger.emit('message',{},'Network.requestWillBeSent',{requestId:id,type:'Document',request:{url:this.url}});
    this.debugger.emit('message',{},'Network.responseReceived',{requestId:id,response:{url:this.url,mimeType:'text/html',status:200}});
    this.debugger.emit('message',{},'Network.loadingFinished',{requestId:id});
  }
  sendInputEvent(event){
    this.inputs.push(event);
    if(event.type==='mouseUp'&&this.role==='recruit') this.emitJSON('https://www.zhipin.com/wapi/zpitem/web/boss/search/geeks.json',{code:0,zpData:{value:'半糖候选人详情'}});
    if(event.type==='mouseUp'&&this.role==='company') this.emitJSON('https://www.zhipin.com/wapi/zpgeek/seo/job/detail.json',{
      code:0,zpData:{jobInfo:{encryptId:'job-full',postDescription:'完整岗位职责：半糖\n完整任职要求：环平'}}});
    if(event.type==='mouseWheel'&&this.role==='company') this.emitJSON('https://www.zhipin.com/wapi/zpgeek/brand/job/querylist.json',{
      code:0,zpData:{jobList:[{encryptJobId:'job-full',jobName:'真实岗位'}]}});
  }
  async insertText(value){this.text=value;}
}

test('exclusive role leases and fixed operations forbid scripts, other pages and unseen responses', async t=>{
  const wc=new Contents(), browser=new NativeBrowser(wc,'recruit');t.after(()=>browser.close());
  const {lease}=browser.open();
  assert.throws(()=>browser.open(),/已有/);
  for(const op of ['Runtime.enable','Runtime.evaluate','Target.createTarget','executeJavaScript'])
    await assert.rejects(browser.command({lease,op,args:{}}),/未知/);
  await assert.rejects(browser.command({lease,op:'navigate',args:{url:'https://www.zhipin.com/'}}),/禁止/);
  await assert.rejects(browser.command({lease,op:'response-body',args:{requestId:'unseen'}}),/观察/);
  await assert.rejects(browser.command({lease:'other',op:'dom-enable'}),/会话/);
  await browser.command({lease,op:'capture-enable'});
  await browser.command({lease,op:'dom-root',args:{depth:-1,pierce:true}});
  await browser.command({lease,op:'mouse',args:{type:'mousePressed',x:20,y:30,clickCount:1}});
  assert.equal(wc.inputs[0].type,'mouseDown');
  await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:20,y:30,deltaY:600,deltaX:20}});
  assert.equal(wc.inputs[1].deltaY,-600);assert.equal(wc.inputs[1].deltaX,-20);
  assert.ok(!wc.commands.some(method=>/Runtime|Input|Page\.navigate/.test(method)));
  await browser.release({lease});assert.equal(wc.throttling,true);assert.equal(wc.attached,false);
});

test('a timed out native action retains its slot and cannot be replayed until it settles', async t=>{
  const wc=new Contents(), browser=new NativeBrowser(wc,'recruit');t.after(()=>browser.close());
  const {lease}=browser.open();let finish;
  const pending=new Promise(resolve=>{finish=resolve;});
  await assert.rejects(browser.bounded(pending,10,browser.lease),/超时/);
  assert.equal(browser.inflight.size,1);
  await browser.release({lease});
  assert.throws(()=>browser.open(),/尚未完成/);
  finish({});await new Promise(resolve=>setImmediate(resolve));
  const next=browser.open();assert.notEqual(next.lease,lease);
  await assert.rejects(browser.command({lease,op:'dom-enable'}),/已结束/);
});

test('Douyin reads only the visible search controls and reports current field contents', async t => {
  const wc = new Contents('douyin');
  wc.url = 'https://www.douyin.com/jingxuan';
  const browser = new NativeBrowser(wc, 'douyin');
  t.after(() => browser.close());
  const { document } = wc.context;
  document.body.innerHTML = '<header><input data-e2e="searchbar-input"><button>搜索</button></header>';
  const field = document.querySelector('input'), button = document.querySelector('button');
  field.value = '环平保险';
  document.activeElement = field;
  field.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 20 });
  button.getBoundingClientRect = () => ({ left: 100, top: 0, width: 30, height: 20 });
  document.elementFromPoint = x => x < 100 ? field : button;
  const { lease } = browser.open();
  const read = () => browser.command({ lease, op: 'douyin-search-form' });
  const form = await read();
  assert.equal(form.value, '环平保险');
  assert.equal(form.focused, true);
  assert.equal(form.button.x, 115);
  document.elementFromPoint = () => document.body;
  assert.equal((await read()).field, undefined);
});

test('search-only form input cannot enable capture or read results from the document', async t => {
  const wc = new Contents('douyin');
  wc.url = 'https://www.douyin.com/';
  const browser = new NativeBrowser(wc, 'douyin');
  t.after(() => browser.close());
  const { lease } = browser.open('search-only');
  for (const op of ['capture-enable', 'response-body', 'dom-html', 'media-assets'])
    await assert.rejects(browser.command({lease, op}), /只搜索/);
  assert.equal(wc.debugger.isAttached(), false);
});

test('background content input stays inside its owned page without native window focus',async t=>{
  const wc=new Contents('weibo'),browser=new NativeBrowser(wc,'weibo',{isWindowFocused:()=>false});t.after(()=>browser.close());
  wc.sendInputEvent=()=>{throw Error('native input needs focus');};
  wc.focus=()=>{throw Error('must not steal focus');};
  const {lease}=browser.open();
  await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:30,y:400,deltaY:600,deltaX:0}});
  await browser.command({lease,op:'key',args:{type:'keyDown',key:'Enter'}});
  await browser.command({lease,op:'text',args:{text:'保险'}});
  assert.equal(wc.context.document.documentElement.scrollTop,600);
  assert.deepEqual(wc.protocolInputs.map(value=>value.method),['Input.dispatchKeyEvent','Input.insertText']);
  assert.equal(wc.protocolInputs[0].args.windowsVirtualKeyCode,13);
  await assert.rejects(browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:30,y:400,deltaY:Infinity}}),/距离/);
  assert.equal(wc.protocolInputs.length,2);
  await browser.release({lease});
});

test('foreground content clicks retain the native input path',async t=>{
  const wc=new Contents('weibo'),browser=new NativeBrowser(wc,'weibo',{isWindowFocused:()=>true});t.after(()=>browser.close());
  const {lease}=browser.open();
  await browser.command({lease,op:'mouse',args:{type:'mousePressed',x:30,y:400}});
  assert.equal(wc.inputs[0].type,'mouseDown');
  assert.equal(wc.protocolInputs.length,0);
  await browser.release({lease});
});

test('background company input uses its owned page without raising the window or executing scripts',async t=>{
  const wc=new Contents('company'),browser=new NativeBrowser(wc,'company',{isWindowFocused:()=>false});
  t.after(()=>browser.close());
  wc.sendInputEvent=()=>{throw Error('unfocused native input would silently miss the page');};
  wc.focus=()=>{throw Error('must not take foreground focus');};
  wc.executeJavaScriptInIsolatedWorld=()=>{throw Error('BOSS must not execute page scripts');};
  const {lease}=browser.open();
  for(const type of ['mouseMoved','mousePressed','mouseReleased'])
    await browser.command({lease,op:'mouse',args:{type,x:312,y:650,button:'left',clickCount:1}});
  await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:312,y:600,deltaY:300}});
  assert.deepEqual(wc.protocolInputs.map(p=>p.args.type),['mouseMoved','mousePressed','mouseReleased','mouseWheel']);
  assert.equal(wc.protocolInputs[3].args.deltaY,300);
  wc.url='https://www.zhipin.com/web/user/';
  await assert.rejects(browser.command({lease,op:'mouse',args:{type:'mousePressed',x:312,y:650}}),/禁止自动输入/);
  assert.equal(wc.protocolInputs.length,4);
});

test('an unfocused content tab uses owned input even when the desktop window is focused',async t=>{
  const wc=new Contents('weibo');wc.isFocused=()=>false;
  const browser=new NativeBrowser(wc,'weibo',{isWindowFocused:()=>true});t.after(()=>browser.close());
  const {lease}=browser.open();
  await browser.command({lease,op:'mouse',args:{type:'mouseMoved',x:30,y:400}});
  assert.equal(wc.inputs.length,0);
  assert.equal(wc.protocolInputs[0].args.type,'mouseMoved');
  await browser.release({lease});
});

test('a lazy content page initializes its renderer without a website-home request',async t=>{
  const wc=new Contents('weibo');wc.url='';const loads=[];
  const originalLoad=wc.loadURL.bind(wc);wc.loadURL=async url=>{loads.push(url);return originalLoad(url);};
  const originalAttach=wc.debugger.attach;wc.debugger.attach=()=>{assert.notEqual(wc.getURL(),'');originalAttach();};
  const browser=new NativeBrowser(wc,'weibo');t.after(()=>browser.close());
  const {lease}=browser.open();
  await browser.command({lease,op:'capture-enable'});
  assert.deepEqual(loads,['about:blank']);
  assert.equal(wc.attached,true);
  await browser.command({lease,op:'dom-enable'});
  await browser.command({lease,op:'navigate',args:{url:'https://m.weibo.cn/p/index?containerid=search'}});
  assert.equal(loads.length,2);
  await browser.release({lease});
});

test('failed responses and off-platform redirects cannot leak response bodies',async t=>{
  const wc=new Contents('company'), browser=new NativeBrowser(wc,'company');t.after(()=>browser.close());
  const {lease}=browser.open();await browser.command({lease,op:'capture-enable'});
  wc.debugger.emit('message',{},'Network.requestWillBeSent',{requestId:'redirect',type:'Document',request:{url:wc.url}});
  wc.debugger.emit('message',{},'Network.loadingFailed',{requestId:'redirect'});
  const events=(await browser.poll({lease})).events;
  assert.deepEqual(events.map(event=>event.type),['document','failed']);
  await assert.rejects(browser.command({lease,op:'response-body',args:{requestId:'redirect'}}),/观察/);
  wc.debugger.emit('message',{},'Network.requestWillBeSent',{requestId:'external',type:'Document',request:{url:wc.url}});
  wc.debugger.emit('message',{},'Network.responseReceived',{requestId:'external',response:{url:'https://example.com/private',status:200}});
  await assert.rejects(browser.command({lease,op:'response-body',args:{requestId:'external'}}),/离开/);
});

test('media DOM operations use the native isolated world and release their node references', async t=>{
  const wc=new Contents('weibo'), browser=new NativeBrowser(wc,'weibo');t.after(()=>browser.close());
  const {lease}=browser.open();
  await browser.command({lease,op:'capture-enable'});
  const root=await browser.command({lease,op:'dom-root'});
  const search=await browser.command({lease,op:'dom-search',args:{query:'.card'}});
  const nodes=await browser.command({lease,op:'dom-results',args:{searchId:search.searchId,fromIndex:0,toIndex:1}});
  const html=await browser.command({lease,op:'dom-html',args:{nodeId:nodes.nodeIds[0]}});
  assert.ok(html.outerHTML.includes('半糖'));assert.ok(root.root.nodeId);
  assert.deepEqual(wc.commands,['Network.enable']);
  wc.emit('did-navigate',{},wc.url);
  await assert.rejects(browser.command({lease,op:'dom-html',args:{nodeId:nodes.nodeIds[0]}}),/current/);
  await browser.release({lease});assert.equal(wc.context.__offerOwnedDOM,undefined);
});

test('content scrolls its actual nested container once without a wheel acknowledgement',async t=>{
  const wc=new Contents('weibo'),browser=new NativeBrowser(wc,'weibo');t.after(()=>browser.close());
  const scroller=wc.context.document.querySelector('.card');
  Object.assign(scroller,{scrollTop:200,scrollHeight:2400,clientHeight:800});
  wc.context.document.elementFromPoint=()=>scroller;
  wc.context.getComputedStyle=()=>({overflowY:'auto'});
  const {lease}=browser.open();
  const first=await browser.command({lease,op:'viewport'});
  assert.equal(first.scrollState.top,200);
  assert.equal(first.scrollState.atEnd,false);
  await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:30,y:400,deltaY:500}});
  assert.equal(scroller.scrollTop,700);
  assert.equal(wc.context.document.documentElement.scrollTop,undefined);
  await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:30,y:400,deltaY:900}});
  assert.equal(scroller.scrollTop,1600);
  assert.equal((await browser.command({lease,op:'viewport'})).scrollState.atEnd,true);
  assert.equal(wc.inputs.length,0);
  assert.equal(wc.protocolInputs.length,0);
  await assert.rejects(browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:1500,y:400,deltaY:600}}),/viewport/);
  await browser.release({lease});
});

test('only passive matching responses are queued and verification halts future actions', async t=>{
  const wc=new Contents('company'), browser=new NativeBrowser(wc,'company');t.after(()=>browser.close());
  const {lease}=browser.open();await browser.command({lease,op:'capture-enable'});
  wc.emitJSON('https://example.com/private',{secret:true});
  const id=wc.emitJSON('https://www.zhipin.com/wapi/zpgeek/seo/job/detail.json',{code:0,zpData:{jobInfo:{postDescription:'完整 JD'}}});
  const events=await browser.poll({lease});assert.equal(events.events.length,2);
  const body=await browser.command({lease,op:'response-body',args:{requestId:id}});
  assert.ok(body.body.includes('完整 JD'));
  await assert.rejects(browser.command({lease,op:'response-body',args:{requestId:id}}),/观察/);
  wc.debugger.emit('message',{},'Network.responseReceived',{requestId:'blocked',response:{url:'https://www.zhipin.com/seo/job/detail.json',status:429}});
  assert.equal((await browser.poll({lease})).events[0].type,'gone');
  await assert.rejects(browser.command({lease,op:'mouse',args:{type:'mousePressed',x:1,y:1}}),/限制/);
});

test('child frame response metadata reaches safety checks without exposing its body',async t=>{
  const wc=new Contents('weibo'),seen=[];
  const browser=new NativeBrowser(wc,'weibo',{guard:{observe:(...args)=>seen.push(args)}});t.after(()=>browser.close());
  wc.debugger.emit('message',{},'Network.responseReceived',{requestId:'child',type:'Document',response:{url:'https://verify.example/captcha/page',status:200}},'owned-child-frame');
  assert.equal(seen.length,1);assert.equal(seen[0][1],200);
  assert.equal(browser.requests.size,0);assert.equal(wc.commands.length,0);
});

test('hidden or occluded content elements never supply click coordinates',async t=>{
  const wc=new Contents('weibo'),browser=new NativeBrowser(wc,'weibo');t.after(()=>browser.close());
  const {lease}=browser.open();const root=await browser.command({lease,op:'dom-root'});
  const found=await browser.command({lease,op:'dom-search',args:{query:'.card'}});
  const {nodeIds}=await browser.command({lease,op:'dom-results',args:{searchId:found.searchId,fromIndex:0,toIndex:1}});
  const card=wc.context.document.querySelector('.card');card.style.visibility='hidden';
  assert.equal((await browser.command({lease,op:'dom-box',args:{nodeId:nodeIds[0]}})).model.content.length,0);
  card.style.visibility='visible';wc.context.document.elementFromPoint=()=>wc.context.document.body;
  assert.equal((await browser.command({lease,op:'dom-box',args:{nodeId:nodeIds[0]}})).model.content.length,0);
  assert.equal(wc.inputs.length,0);assert.ok(root.root.nodeId);
});

test('Python recruiter, company full-JD and media flows use the same authenticated host without websocket discovery', {timeout:45000}, async t=>{
  const fs=require('node:fs'),os=require('node:os'),path=require('node:path'),{spawn}=require('node:child_process');
  const {CommandChannel}=require('../command-channel.cjs');
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'offer-native-unified-'));
  const browsers=new Map(['recruit','company','weibo'].map(role=>[role,new NativeBrowser(new Contents(role),role)]));
  const channel=new CommandChannel((action,payload)=>{
    const browser=browsers.get(payload.role);if(!browser)throw Error('wrong owner');
    return browser[action.slice(8)](payload);
  });
  const environment=await channel.listen();
  t.after(async()=>{await channel.close();for(const browser of browsers.values())browser.close();fs.rmSync(directory,{recursive:true,force:true,maxRetries:5,retryDelay:100});});
  const source=`import asyncio,json,sys,os
from pathlib import Path
root=Path(os.environ['OFFER_TEST_ROOT']);sys.path[:0]=[str(root),str(root/'collector')]
from crawler.safe_session import SafeSession
from crawler.electron_transport import ElectronConnection
from crawler import cdp
import company_collect
from desktop.media_collector import SearchSession
async def until(test):
 for _ in range(100):
  if test(): return
  await asyncio.sleep(.03)
 raise AssertionError('passive capture did not arrive')
async def main():
 assert (await cdp.list_page_targets())[0]['id']=='native:recruit'
 bodies=[]
 async with SafeSession('native:recruit',lambda u:'geeks.json' in u,lambda u,b:bodies.append(b)) as session:
  center=await session.find_center('.card');assert center['x']==60
  await session.real_click(60,40);await until(lambda:bool(bodies));assert '半糖' in bodies[0]
 async with ElectronConnection('company') as connection:
  conn=company_collect._Conn(connection);await conn.start();assert await conn.open_tab()
  await conn.navigate('https://www.zhipin.com/gongsi/job/brand.html')
  assert '__BOSSCOMPANY__' in await conn.get_main_html(3)
  await conn.real_click(60,40);await until(lambda:conn.detail_seq>0)
  assert conn.jd_by_id['job-full']=='完整岗位职责：半糖\\n完整任职要求：环平'
  await conn.wheel(60,40,600);await until(lambda:bool(conn.last_querylist))
  assert json.loads(conn.last_querylist)['zpData']['jobList'][0]['encryptJobId']=='job-full'
  await conn.close_tab()
 async with SearchSession('weibo','native:weibo','electron://weibo') as session:
  await session._session_cmd('Page.navigate',{'url':'https://m.weibo.cn/p/index?containerid=search'})
  await until(lambda:bool(session.payloads));assert session.payloads[0]['content']=='半糖完整微博正文'
 print(json.dumps({'native_flows':'passed','company_full_jd':True}))
asyncio.run(main())`;
  const output=await new Promise((resolve,reject)=>{
    const child=spawn('py',['-3.13','-X','utf8','-c',source],{windowsHide:true,env:{...process.env,...environment,
      COLLECTOR_EMBEDDED_BROWSER:'1',COLLECTOR_DATA_DIR:directory,TMP:directory,TEMP:directory,
      OFFER_TEST_ROOT:path.resolve(__dirname,'../../..')}});
    let text='';child.stdout.on('data',chunk=>{text+=chunk;});child.stderr.on('data',chunk=>{text+=chunk;});
    const timer=setTimeout(()=>{child.kill();reject(Error('native integration timed out: '+text));},30000);
    child.once('error',reject);child.once('exit',code=>{clearTimeout(timer);if(code)reject(Error(text));else resolve(text);});
  });
  assert.ok(output.includes('"native_flows": "passed"'),output);
  assert.ok([...browsers.values()].every(browser=>browser.lease===null));
});
