'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {parseHTML}=require('linkedom');
const {videoRegion,capturePreview}=require('../weibo-preview.cjs');

function page(t, html) {
  const {document}=parseHTML('<html><body>'+html+'</body></html>');
  Object.defineProperty(document,'visibilityState',{value:'visible',writable:true});
  for(const video of document.querySelectorAll('video')) {
    video.poster=video.getAttribute('poster')||'';
    video.getBoundingClientRect=()=>({left:10,top:20,right:110,bottom:100});
    video.play=()=>{throw Error('must not play')};
  }
  for(const [name,value] of Object.entries({document,innerWidth:500,innerHeight:400,
    location:{href:'https://m.weibo.cn/',origin:'https://m.weibo.cn'},
    getComputedStyle:node=>({display:node.hidden?'none':'block',visibility:'visible',opacity:'1'})})) {
    const previous=Object.getOwnPropertyDescriptor(globalThis,name);
    Object.defineProperty(globalThis,name,{value,configurable:true});
    t.after(()=>{if(previous)Object.defineProperty(globalThis,name,previous);else delete globalThis[name]});
  }
  return document;
}

test('only a visible frame with matching post identity is eligible',t=>{
  const document=page(t,'<article data-mid="123"><video poster="https://wx1.sinaimg.cn/a.jpg"></video></article>');
  assert.deepEqual(videoRegion('123',[]),{x:10,y:20,width:100,height:80});
  assert.equal(videoRegion('999',['https://wx1.sinaimg.cn/a.jpg']),null);
  document.visibilityState='hidden';assert.equal(videoRegion('123',[]),null);
});

test('ambiguous posters, hidden and off-screen videos are not captured',t=>{
  const document=page(t,'<video poster="same.jpg"></video><video poster="same.jpg"></video>');
  assert.equal(videoRegion('123',['same.jpg']),null);
  const videos=document.querySelectorAll('video');videos[1].remove();
  assert.deepEqual(videoRegion('123',['same.jpg']),{x:10,y:20,width:100,height:80});
  videos[0].hidden=true;assert.equal(videoRegion('123',['same.jpg']),null);
  videos[0].hidden=false;videos[0].getBoundingClientRect=()=>({left:10,top:600,right:110,bottom:680});
  assert.equal(videoRegion('123',['same.jpg']),null);
});

test('verification, session end or missing video regions never capture a bitmap',async()=>{
  let captures=0;
  const contents={capturePage:async()=>{captures++;},executeJavaScriptInIsolatedWorld:async()=>null};
  assert.equal(await capturePreview(contents,'123',[],{check:async()=>{throw Error('verification')}},{},()=>true),null);
  assert.equal(await capturePreview(contents,'123',[],null,{},()=>false),null);
  assert.equal(await capturePreview(contents,'123',[],null,{},()=>true),null);
  assert.equal(captures,0);
  assert.equal(await capturePreview(contents,'not-a-post',[],null,{},()=>true),null);
});

test('navigation during a pixel capture prevents saving a frame under the wrong post',async()=>{
  let finish, current=true, saves=0;
  const contents={executeJavaScriptInIsolatedWorld:async()=>({x:0,y:0,width:50,height:50}),
    capturePage:()=>new Promise(resolve=>{finish=resolve})};
  const pending=capturePreview(contents,'123',[],null,{save:async()=>{saves++;}},()=>current);
  await new Promise(resolve=>setImmediate(resolve));current=false;
  finish({toPNG:()=>Buffer.from('frame')});assert.equal(await pending,null);assert.equal(saves,0);
});
