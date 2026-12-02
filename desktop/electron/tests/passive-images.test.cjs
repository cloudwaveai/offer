'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path'), crypto = require('node:crypto');
const { NativeBrowser } = require('../native-browser.cjs');
const { PassiveImages } = require('../passive-images.cjs');
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=', 'base64');
const tick = () => new Promise(resolve => setImmediate(resolve));

function fixture(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-passive-images-'));
  const contents = new EventEmitter(), debuggerApi = new EventEmitter(), bodies = new Map(), calls = [];
  Object.assign(debuggerApi, { isAttached: () => true, detach() {}, async sendCommand(method, args) {
    calls.push([method, args]); assert.equal(method, 'Network.getResponseBody', 'passive images cannot navigate or request resources');
    const value = bodies.get(args.requestId); if (value instanceof Error) throw value;
    return { body: value.toString('base64'), base64Encoded: true };
  } });
  Object.assign(contents, { debugger: debuggerApi, isDestroyed: () => false,
    getURL: () => 'https://m.weibo.cn/p/index?containerid=search', getTitle: () => 'Weibo', setBackgroundThrottling() {},
    executeJavaScriptInIsolatedWorld: async () => ({}) });
  const browser = new NativeBrowser(contents, 'weibo', { assetDirectory: directory });
  const { lease } = browser.open();
  t.after(() => { browser.close(); fs.rmSync(directory, { recursive: true, force: true }); });
  function image(id, url, value = PNG, mime = 'image/png') {
    bodies.set(id, value);
    debuggerApi.emit('message', {}, 'Network.responseReceived', { requestId: id, type: 'Image', response: { url, mimeType: mime, status: 200 } });
    debuggerApi.emit('message', {}, 'Network.loadingFinished', { requestId: id, encodedDataLength: value.length || 0 });
  }
  const read = urls => browser.command({ lease, op: 'media-assets', args: { urls } });
  return { directory, browser, image, read, calls, lease };
}

test('only an already received image is saved; equal bytes share a local file with no extra request', async t => {
  const f = fixture(t), first = 'https://wx1.sinaimg.cn/orj360/one.png', second = 'https://wx2.sinaimg.cn/thumb180/two.png';
  f.image('a', first); f.image('b', second); await tick();
  const result = await f.read([first, second]);
  assert.equal(result.items.length, 2);
  assert.equal(result.items[0].status, 'saved');
  assert.equal(result.items[0].asset_id, crypto.createHash('sha256').update(PNG).digest('hex') + '.png');
  assert.equal(result.items[0].asset_id, result.items[1].asset_id);
  assert.deepEqual(fs.readFileSync(path.join(f.directory, result.items[0].asset_id)), PNG);
  assert.equal(fs.readdirSync(f.directory).length, 1);
  assert.deepEqual(f.calls.map(([method]) => method), ['Network.getResponseBody', 'Network.getResponseBody']);
});

test('an already received size variant associates by the exact long image identifier without downloading the requested URL',async t=>{
  const f=fixture(t),id='008KNaQjgy1ij8mn1nya6j30k00qogub.jpg';
  const displayed='https://wx1.sinaimg.cn/orj360/'+id,reference='https://wx2.sinaimg.cn/orj480/'+id;
  f.image('displayed',displayed);await tick();
  const result=await f.read([reference]);
  assert.equal(result.items[0].status,'saved');
  assert.equal(result.items[0].received_url,displayed);
  assert.deepEqual(f.calls.map(([,args])=>args.requestId),['displayed']);
});

test('unrelated identifiers and short shared names cannot borrow received pixels',async t=>{
  const f=fixture(t);f.image('short','https://wx1.sinaimg.cn/large/a.jpg');
  f.image('other','https://wx1.sinaimg.cn/orj360/0000000000000000.jpg');await tick();
  const result=await f.read(['https://wx1.sinaimg.cn/orj480/a.jpg','https://wx1.sinaimg.cn/orj360/1111111111111111.jpg']);
  assert.ok(result.items.every(item=>item.status==='not_received' && item.reason==='not_observed'));
  assert.equal(f.calls.length,2);assert.equal(fs.readdirSync(f.directory).length,0);
});

test('resource and response failures retain a specific reason instead of claiming every picture was unloaded',async t=>{
  const f=fixture(t);
  f.image('failed','https://wx1.sinaimg.cn/failed.png',new Error('body evicted'));await tick();
  assert.equal((await f.read(['https://wx1.sinaimg.cn/failed.png'])).items[0].reason,'body_unavailable');
  for(let i=0;i<128;i++)f.image('limit-'+i,'https://wx1.sinaimg.cn/limit-'+i+'.png');
  const result=await f.read(['https://wx1.sinaimg.cn/limit-127.png']);
  assert.equal(result.items[0].status,'not_received');assert.equal(result.items[0].reason,'resource_limit');
});

test('saving waits for a referenced image response that is still loading instead of finalizing it as missing', async t => {
  const f = fixture(t), url = 'https://wx1.sinaimg.cn/orj360/loading.png';
  const api = f.browser.contents.debugger;
  api.emit('message', {}, 'Network.responseReceived', {requestId:'loading', type:'Image',
    response:{url, mimeType:'image/png', status:200}});
  const read = f.read([url]);
  await tick();
  f.image('loading',url);
  // The original response is already registered; f.image also emits its finish.
  const result = await read;
  assert.equal(result.items[0].status, 'saved');
  assert.deepEqual(fs.readFileSync(path.join(f.directory,result.items[0].asset_id)), PNG);
  assert.deepEqual(f.calls.map(([method])=>method), ['Network.getResponseBody']);
});

test('waiting for image completion is bounded and never requests a missing or unfinished image', async t => {
  const f=fixture(t), url='https://wx1.sinaimg.cn/unfinished.png';
  f.browser.images.timeout=15;
  f.browser.contents.debugger.emit('message', {}, 'Network.responseReceived', {requestId:'unfinished',type:'Image',
    response:{url,mimeType:'image/png',status:200}});
  const result=await f.read([url]);
  assert.equal(result.items[0].status,'not_received');
  assert.equal(f.calls.length,0);
  assert.equal(fs.readdirSync(f.directory).length,0);
});

test('an unrelated unfinished image cannot delay a saved referenced image', async t => {
  const f=fixture(t), url='https://wx1.sinaimg.cn/ready.png';
  f.browser.images.timeout=1000;
  f.image('ready',url);await tick();
  f.browser.contents.debugger.emit('message', {}, 'Network.responseReceived', {requestId:'unrelated',type:'Image',
    response:{url:'https://wx1.sinaimg.cn/unrelated.png',mimeType:'image/png',status:200}});
  const result=await Promise.race([f.read([url]),new Promise((_,reject)=>{
    const timer=setTimeout(()=>reject(Error('Unrelated response delayed saved image')),100);timer.unref();
  })]);
  assert.equal(result.items[0].status,'saved');
  assert.equal(f.calls.length,1);
});

test('releasing a session during its image wait cannot save a later response', async t => {
  const f=fixture(t),url='https://wx1.sinaimg.cn/loading-at-release.png';
  f.browser.contents.debugger.emit('message', {}, 'Network.responseReceived', {requestId:'pending',type:'Image',
    response:{url,mimeType:'image/png',status:200}});
  const read=f.read([url]);
  const rejected=assert.rejects(read,/Image session ended/);
  await tick();f.browser.releaseAll();await rejected;
  f.image('pending',url);await tick();
  assert.equal(f.calls.length,0);
  assert.equal(fs.readdirSync(f.directory).length,0);
});

test('unreceived, failed and unsupported images never cause a replacement request or lose the text session', async t => {
  const f = fixture(t), missing = 'https://wx1.sinaimg.cn/orj360/missing.png', failed = 'https://wx1.sinaimg.cn/orj360/failed.png';
  f.image('bad', failed, new Error('body evicted'));
  f.image('outside', 'https://untrusted.example/image.png');
  f.image('video', 'https://wx1.sinaimg.cn/video.mp4', PNG, 'video/mp4');
  f.image('svg', 'https://wx1.sinaimg.cn/image.svg', Buffer.from('<svg/>'), 'image/svg+xml');
  await tick();
  const result = await f.read([missing, failed]);
  assert.ok(result.items.every(item => item.status !== 'saved'));
  assert.equal(f.calls.length, 1);
  assert.equal(f.browser.failure, '');
  assert.equal(fs.readdirSync(f.directory).length, 0);
});

test('release discards late image responses so another task cannot inherit them', async t => {
  const f = fixture(t), url = 'https://wx1.sinaimg.cn/orj360/late.png';
  let finish;
  f.browser.contents.debugger.sendCommand = () => new Promise(resolve => { finish = resolve; });
  f.image('late', url); await tick(); f.browser.releaseAll();
  finish({ body: PNG.toString('base64'), base64Encoded: true }); await tick();
  const opened = f.browser.open();
  const result = await f.browser.command({ lease: opened.lease, op: 'media-assets', args: { urls: [url] } });
  assert.equal(result.items[0].status, 'not_received');
  assert.equal(fs.readdirSync(f.directory).length, 0);
});

test('memory budget and image signatures are enforced without fetching an alternative', async t => {
  const f = fixture(t);
  f.browser.images = new PassiveImages(f.directory, id => Promise.resolve({ body:
    (id === 'html' ? Buffer.from('<html>not an image</html>') : PNG).toString('base64'), base64Encoded: true }),
    { maxTotal: PNG.length });
  const urls = ['one','two','html'].map(name => 'https://wx1.sinaimg.cn/'+name+'.png');
  urls.forEach((url, i) => f.image(['one','two','html'][i], url)); await tick();
  const result = await f.read(urls);
  assert.equal(result.items.filter(item => item.status === 'saved').length, 1);
  assert.equal(f.browser.images.bytes, PNG.length);
});

test('a timed out image read retains its slot until the underlying read ends', async t => {
  const f = fixture(t); let reads = 0;
  f.browser.images = new PassiveImages(f.directory, () => { reads++; return new Promise(() => {}); }, { timeout: 5 });
  for (let i=0;i<5;i++) f.image(String(i),'https://wx1.sinaimg.cn/'+i+'.png');
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.equal(reads, 2);
  assert.equal(f.browser.images.running.size, 2);
  assert.equal(f.browser.images.queue.length, 3);
});

test('visible video preview captures only the owned page pixels and never plays or downloads a video', async t => {
  const f = fixture(t), captures = [];
  f.browser.contents.executeJavaScriptInIsolatedWorld = async (world, scripts) => {
    assert.equal(world,1090); assert.ok(!scripts[0].code.includes('.play('));
    return {x:10,y:20,width:100,height:80};
  };
  f.browser.contents.capturePage = async (region, options) => {
    captures.push({region,options}); return {toPNG:()=>PNG};
  };
  const result = await f.browser.command({lease:f.lease,op:'media-assets',args:{urls:[],video_post_id:'123'}});
  assert.equal(result.preview.status,'saved');
  assert.equal(result.preview.capture_mode,'visible_video_frame');
  assert.deepEqual(captures,[{region:{x:10,y:20,width:100,height:80},options:{stayHidden:true,stayAwake:false}}]);
  assert.equal(f.calls.length,0);
});

test('a displayed picture can be saved from its owned region when no response body is available',async t=>{
  const f=fixture(t),url='https://wx1.sinaimg.cn/orj360/008KNaQjgy1ij8mn1nya6j30k00qogub.jpg',shots=[];
  f.browser.contents.executeJavaScriptInIsolatedWorld=async(world)=>{
    assert.equal(world,1091);return {region:{x:10,y:20,width:100,height:80},viewport:{x:0,y:0,width:800,height:600},received_url:url};
  };
  f.browser.contents.capturePage=async(region,options)=>{shots.push({region,options});return {toPNG:()=>PNG};};
  const result=await f.browser.command({lease:f.lease,op:'media-assets',args:{urls:[url],image_post_id:'123'}});
  assert.equal(result.preview?.status,'saved');assert.equal(result.preview.capture_mode,'visible_image_region');
  assert.deepEqual(shots,[{region:{x:10,y:20,width:100,height:80},options:{stayHidden:true,stayAwake:false}}]);
  assert.equal(f.calls.length,0);
});
