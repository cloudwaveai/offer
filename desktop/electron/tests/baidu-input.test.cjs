'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { searchThroughPage, nextThroughPage } = require('../baidu-input.cjs');
const { readControl } = require('../baidu-input.cjs');
const { parseHTML } = require('linkedom');
const vm = require('node:vm');

test('new homepage search textarea wins over the old zero-size input',()=>{
  const {document}=parseHTML('<html><body><input id="kw" name="wd"><textarea id="chat-textarea"></textarea></body></html>');
  const old=document.getElementById('kw'),current=document.getElementById('chat-textarea');
  for(const node of [old,current]){
    node.getClientRects=()=>[{}];
    node.getBoundingClientRect=()=>({left:100,top:180,width:node===old?0:700,height:node===old?0:28});
  }
  document.elementFromPoint=()=>current;
  const result=vm.runInNewContext(`(${readControl.toString()})('search')`,{document,
    location:{origin:'https://www.baidu.com',pathname:'/'},innerWidth:900,innerHeight:700,
    getComputedStyle:()=>({visibility:'visible',display:'block',opacity:'1'})});
  assert.equal(result?.x,450);assert.equal(result?.y,194);assert.equal(result?.in_view,true);
});

test('normal search focuses the observed input, verifies inserted text, then presses Enter', async () => {
  const events = []; let value = '', focused = false;
  const contents = {
    async executeJavaScriptInIsolatedWorld() { return { x: 200, y: 80, url: '', value, focused }; },
    sendInputEvent(event) { events.push(event); if (event.type === 'mouseUp') focused = true; },
    async insertText(text) { value = text; },
  };
  await searchThroughPage(contents, '环平保险', { canInput: () => true, beforeSubmit: () => events.push({type:'submit'}) });
  assert.equal(value, '环平保险');
  assert.deepEqual(events.map(e => e.type), ['mouseMove','mouseDown','mouseUp','keyDown','keyUp','submit','keyDown','keyUp']);
  assert.equal(events.at(-2).keyCode, 'Return');
});

test('background input and mismatched next links do not send any events', async () => {
  const events = [];
  const contents = { async executeJavaScriptInIsolatedWorld() { return {x:10,y:10,url:'https://evil.example'}; },
    sendInputEvent(event) { events.push(event); } };
  await assert.rejects(searchThroughPage(contents,'半糖',{canInput:()=>false}), /不可交互/);
  await assert.rejects(nextThroughPage(contents,'https://www.baidu.com/s?wd=x&pn=10',{canInput:()=>true}), /已变化/);
  assert.deepEqual(events, []);
});

test('a missing search control reports a pre-input stop and never emits input',async()=>{
  const events=[];
  const contents={async executeJavaScriptInIsolatedWorld(){return null;},sendInputEvent(event){events.push(event);}};
  await assert.rejects(searchThroughPage(contents,'环平保险',{canInput:()=>true}),error=>error.code==='BAIDU_INPUT_NOT_SENT' && error.not_sent===true);
  assert.deepEqual(events,[]);
});

test('unconfirmed inserted text never sends Enter or a second input attempt',async()=>{
  const events=[];let focused=false,inserts=0;
  const contents={async executeJavaScriptInIsolatedWorld(){return{x:20,y:20,url:'',focused,value:'changed'};},
    sendInputEvent(event){events.push(event);if(event.type==='mouseUp')focused=true;},async insertText(){inserts++;}};
  await assert.rejects(searchThroughPage(contents,'半糖',{canInput:()=>true}),/未确认/);
  assert.equal(inserts,1);assert.ok(!events.some(event=>event.keyCode==='Return'));
});

test('a verification guard or ended lease prevents sending inputs',async()=>{
  const events=[];
  const contents={async executeJavaScriptInIsolatedWorld(){return{x:20,y:20,url:''};},sendInputEvent(event){events.push(event);}};
  await assert.rejects(searchThroughPage(contents,'半糖',{canInput:()=>true,guard:{async check(){throw Error('verification');}}}),/verification/);
  await assert.rejects(searchThroughPage(contents,'半糖',{canInput:()=>true,isCurrent:()=>false}),/会话已结束/);
  assert.deepEqual(events,[]);
});

test('an unresponsive read is bounded and cannot later continue to send input',async()=>{
  let finish;const events=[];
  const contents={executeJavaScriptInIsolatedWorld(){return new Promise(resolve=>{finish=resolve;});},sendInputEvent(event){events.push(event);}};
  await assert.rejects(searchThroughPage(contents,'半糖',{canInput:()=>true}),/读取超时/);
  finish({x:10,y:10,focused:true,value:'半糖',url:''});
  await new Promise(resolve=>setImmediate(resolve));assert.deepEqual(events,[]);
});

test('pagination scrolls in bounded viewport steps before clicking the observed next link',async()=>{
  let y=1800;const events=[],url='https://www.baidu.com/s?wd=x&pn=10';
  const contents={async executeJavaScriptInIsolatedWorld(){return{x:100,y,width:1000,height:600,in_view:y>=0&&y<600,url};},
    sendInputEvent(event){events.push(event);if(event.type==='mouseWheel')y+=event.deltaY;}};
  await nextThroughPage(contents,url,{canInput:()=>true,beforeSubmit:()=>events.push({type:'submit'})});
  const wheels=events.filter(event=>event.type==='mouseWheel');
  assert.ok(wheels.length>=3);assert.ok(wheels.every(event=>Math.abs(event.deltaY)<=330));
  assert.ok(events.findIndex(event=>event.type==='mouseDown')>events.map(event=>event.type).lastIndexOf('mouseWheel'));
  assert.equal(events.filter(event=>event.type==='mouseDown').length,1);
});

test('foreground loss before pagination has a pre-input pause code and sends no events',async()=>{
  const events=[];
  const contents={sendInputEvent(event){events.push(event);}};
  await assert.rejects(nextThroughPage(contents,'https://www.baidu.com/s?wd=x&pn=10',{canInput:()=>false}),
    error=>error.code==='BAIDU_INPUT_NOT_SENT'&&error.not_sent===true);
  assert.deepEqual(events,[]);
});
