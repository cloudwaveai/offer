'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {parseHTML}=require('linkedom');
const {imageRegion,captureImage}=require('../weibo-images.cjs');
const {PassiveImages,imageKey,imageURL}=require('../passive-images.cjs');
const ID='008KNaQjgy1ij8mn1nya6j30k00qogub.jpg',URL_REF='https://wx2.sinaimg.cn/orj480/'+ID;
const PNG=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64');
function dom(html=`<div class="card" data-mid="123"><img src="https://wx1.sinaimg.cn/orj360/${ID}"></div>`) {
  const {document}=parseHTML('<html><body>'+html+'</body></html>');
  Object.defineProperty(document,'visibilityState',{value:'visible',configurable:true});
  for(const node of document.querySelectorAll('*'))node.getBoundingClientRect=()=>({left:20,top:30,right:120,bottom:110,width:100,height:80});
  for(const img of document.querySelectorAll('img')){img.complete=true;img.naturalWidth=100;img.naturalHeight=80;img.currentSrc=img.getAttribute('src');}
  return {document,URL,location:new URL('https://m.weibo.cn/p/index'),innerWidth:800,innerHeight:600,scrollX:0,scrollY:0,
    getComputedStyle:()=>({display:'block',visibility:'visible',opacity:'1'})};
}
function region(context) {
  const prior=new Map(Object.keys(context).map(key=>[key,Object.getOwnPropertyDescriptor(globalThis,key)]));
  try{Object.assign(globalThis,context);return imageRegion('123',[URL_REF],imageKey,imageURL);}
  finally{for(const [key,descriptor] of prior){if(descriptor)Object.defineProperty(globalThis,key,descriptor);else delete globalThis[key];}}
}
test('only the uniquely associated loaded picture supplies its visible region, including received size variants',()=>{
  const value=region(dom());assert.deepEqual(value.region,{x:20,y:30,width:100,height:80});
  assert.equal(value.received_url,'https://wx1.sinaimg.cn/orj360/'+ID);
  for(const html of [`<div data-mid="456"><img src="${URL_REF}"></div>`,
    `<div class="card"><a href="/detail/456">other</a><img src="${URL_REF}"></div>`,
    `<img src="https://evil.example/orj480/${ID}">`])assert.equal(region(dom(html)).reason,'not_matched');
  assert.equal(region(dom(`<img src="${URL_REF}"><img src="${URL_REF}">`)).reason,'ambiguous_image');
  const unfinished=dom();unfinished.document.querySelector('img').complete=false;assert.equal(region(unfinished).reason,'not_visible');
  const hidden=dom();hidden.document.querySelector('.card').hidden=true;assert.equal(region(hidden).reason,'not_visible');
  const offscreen=dom();offscreen.document.querySelector('img').getBoundingClientRect=()=>({left:10,top:900,right:110,bottom:980});assert.equal(region(offscreen).reason,'not_visible');
});
test('short names, different image identifiers, external origins and hidden documents are never fuzzy-matched',()=>{
  for(const value of ['https://wx1.sinaimg.cn/large/a.jpg','https://evil.example/'+ID,'https://user:secret@wx1.sinaimg.cn/'+ID])assert.equal(imageKey(value),'');
  assert.equal(region(dom('<img src="https://wx1.sinaimg.cn/orj360/00000000000000000000.jpg">')).reason,'not_matched');
  const hidden=dom();Object.defineProperty(hidden.document,'visibilityState',{value:'hidden'});assert.equal(region(hidden).reason,'not_visible');
});
test('visible pixels are saved locally once and a capture budget stops further screenshots without any request',async t=>{
  const folder=fs.mkdtempSync(path.join(os.tmpdir(),'offer-weibo-visible-'));t.after(()=>fs.rmSync(folder,{recursive:true,force:true}));
  const images=new PassiveImages(folder,()=>assert.fail('no response body or network call'),{maxTotal:PNG.length});
  const context=dom();let count=0;
  const contents={executeJavaScriptInIsolatedWorld:async(world,scripts)=>{assert.equal(world,1091);return vm.runInNewContext(scripts[0].code,context);},
    capturePage:async()=>{count++;return {toPNG:()=>PNG};}};
  const result=await captureImage(contents,'123',[URL_REF],null,images,()=>true);
  assert.equal(result.status,'saved');assert.deepEqual(fs.readFileSync(path.join(folder,result.asset_id)),PNG);
  assert.equal((await captureImage(contents,'123',[URL_REF],null,images,()=>true)).reason,'capture_limit');assert.equal(count,1);
});
test('moving the page or releasing a lease during capture cannot attach pixels to the old post',async t=>{
  const folder=fs.mkdtempSync(path.join(os.tmpdir(),'offer-weibo-visible-change-'));t.after(()=>fs.rmSync(folder,{recursive:true,force:true}));
  const images=new PassiveImages(folder,()=>assert.fail('no body requests')),context=dom();
  const contents={executeJavaScriptInIsolatedWorld:async(_world,scripts)=>vm.runInNewContext(scripts[0].code,context),
    capturePage:async()=>{context.scrollY=30;return {toPNG:()=>PNG};}};
  assert.equal((await captureImage(contents,'123',[URL_REF],null,images,()=>true)).reason,'page_changed');
  contents.capturePage=async()=>{images.reset();return {toPNG:()=>PNG};};
  assert.equal(await captureImage(contents,'123',[URL_REF],null,images,()=>true),null);
  assert.equal(fs.readdirSync(folder).length,0);
});
