'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {BaiduPageInput}=require('../baidu-page-input.cjs');
const vm=require('node:vm');

function fixture(send=async()=>({})) {
  let attached=false;const calls=[],native=[];
  const contents={isDestroyed:()=>false,isFocused:()=>false,sendInputEvent:event=>native.push(event),
    debugger:{isAttached:()=>attached,attach:()=>{attached=true;},detach:()=>{attached=false;},
      sendCommand:(method,args)=>{calls.push({method,args});return send(method,args);}}};
  return {contents,calls,native,attached:()=>attached};
}

test('background scrolling advances the actual viewport even when protocol wheels only acknowledge',async()=>{
  const f=fixture(),input=new BaiduPageInput(f.contents,{isForeground:()=>false});
  const root={scrollTop:0,clientHeight:600,scrollHeight:3000,scrollBy({top}){this.scrollTop+=top;}};
  f.contents.executeJavaScriptInIsolatedWorld=async(_world,scripts)=>vm.runInNewContext(scripts[0].code,{
    document:{scrollingElement:root,elementFromPoint:()=>root},innerWidth:1000,innerHeight:600,
    getComputedStyle:()=>({overflowY:'auto'})});
  await input.send({type:'mouseWheel',x:500,y:300,deltaX:0,deltaY:-330});
  assert.equal(root.scrollTop,330);
  assert.deepEqual(f.calls,[]);
  assert.deepEqual(f.native,[]);input.release();assert.equal(f.attached(),false);
});

test('only the fixed Baidu keyboard and pointer operations can reach the owned page',async()=>{
  const f=fixture(),input=new BaiduPageInput(f.contents,{isForeground:()=>false});
  for(const event of [{type:'keyDown',keyCode:'F12'},{type:'mouseDown',x:-1,y:20},{type:'mouseWheel',x:20,y:20,deltaY:NaN}])
    await assert.rejects(input.send(event));
  assert.deepEqual(f.calls,[]);
  await input.send({type:'keyDown',keyCode:'A',modifiers:['control']});
  assert.equal(f.calls[0].args.modifiers,2);assert.equal(f.calls[0].args.windowsVirtualKeyCode,65);
  await input.insert('环平保险');assert.deepEqual(f.calls[1],{method:'Input.insertText',args:{text:'环平保险'}});
  await input.send({type:'keyDown',keyCode:'Return'});
  assert.equal(f.calls[2].args.text,'\r'); // Enter must trigger the real form's default submission.
  input.release();
});

test('a timed out background input cannot be replayed and retains its pending slot until settlement',async()=>{
  let finish;const f=fixture(()=>new Promise(resolve=>{finish=resolve;}));
  const input=new BaiduPageInput(f.contents,{isForeground:()=>false,timeout:20});
  const event={type:'mouseDown',x:20,y:20};
  await assert.rejects(input.send(event),/超时/);
  assert.equal(input.pending,1);
  await assert.rejects(input.send(event),/超时/);assert.equal(f.calls.length,1);
  input.release();assert.equal(f.attached(),true);
  finish({});await new Promise(resolve=>setImmediate(resolve));
  assert.equal(input.pending,0);assert.equal(f.attached(),false);
  await assert.rejects(input.send(event),/超时/);assert.equal(f.calls.length,1);
});

test('foreground input uses native events while an unfocused child keeps its own background channel',async()=>{
  const f=fixture();f.contents.isFocused=()=>true;
  const input=new BaiduPageInput(f.contents,{isForeground:()=>true});
  await input.send({type:'mouseMove',x:20,y:20});assert.equal(f.native.length,1);assert.equal(f.calls.length,0);
  f.contents.isFocused=()=>false;
  await input.send({type:'mouseMove',x:30,y:30});assert.equal(f.calls.length,1);assert.equal(f.native.length,1);
  input.release();
});
