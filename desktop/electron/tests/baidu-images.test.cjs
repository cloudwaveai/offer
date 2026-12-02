'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {BaiduImages}=require('../baidu-images.cjs');
const PNG=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64');
function fixture(t){
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'offer-baidu-images-'));let captures=0;
  const viewport={x:0,y:0,width:800,height:600};
  const contents={async executeJavaScriptInIsolatedWorld(){return {...viewport}},async capturePage(rect,options){
    assert.deepEqual(options,{stayHidden:true,stayAwake:false});captures++;return {toPNG:()=>PNG};},
    loadURL(){assert.fail('must not navigate')},sendInputEvent(){assert.fail('must not scroll or click')}};
  Object.defineProperty(contents,'debugger',{get(){assert.fail('Baidu image capture must not use a debugger')}});
  const images=new BaiduImages(contents,directory);
  t.after(()=>{images.reset();fs.rmSync(directory,{recursive:true,force:true})});
  const row={source_url:'https://example.com/article',position:1,media:[{kind:'image',order:0,urls:['https://img.example/a.jpg'],
    status:'not_received',viewport:{...viewport},region:{x:10,y:20,width:100,height:80}}]};
  return {directory,images,contents,row,viewport,captures:()=>captures};
}
test('Baidu saves already visible pixels once without fetching an image or changing the page',async t=>{
  const f=fixture(t);const rows=await f.images.capture([f.row],'page',()=>true);
  assert.equal(rows[0].media[0].status,'saved');assert.equal(rows[0].media[0].mime,'image/png');
  assert.deepEqual(fs.readFileSync(path.join(f.directory,rows[0].media[0].asset_id)),PNG);
  assert.equal('region' in rows[0].media[0],false);assert.equal('viewport' in rows[0].media[0],false);
  await f.images.capture([f.row],'page',()=>true);assert.equal(f.captures(),1);
});
test('unloaded or invisible images are skipped until ordinary browsing exposes them',async t=>{
  const f=fixture(t);const hidden={...f.row,media:f.row.media.map(({region,...item})=>item)};
  const first=await f.images.capture([hidden],'page',()=>true);assert.equal(first[0].media[0].status,'not_received');assert.equal(f.captures(),0);
  const next=await f.images.capture([f.row],'page',()=>true);assert.equal(next[0].media[0].status,'saved');
});
test('changed viewport or released session cannot save pixels under the old result',async t=>{
  const f=fixture(t);f.viewport.y=100;
  const first=await f.images.capture([f.row],'page',()=>true);assert.equal(first[0].media[0].status,'not_received');assert.equal(f.captures(),0);
  f.images.reset();f.viewport.y=0;
  let finish;f.contents.capturePage=()=>new Promise(resolve=>{finish=resolve});
  const pending=f.images.capture([f.row],'page',()=>true);await new Promise(resolve=>setImmediate(resolve));f.images.reset();
  finish({toPNG:()=>PNG});const rows=await pending;
  assert.equal(rows[0].media[0].status,'not_received');assert.equal(fs.readdirSync(f.directory).length,0);assert.equal(f.images.saved.size,0);
});
