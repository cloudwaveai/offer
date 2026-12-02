'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const Module=require('node:module');
const load=Module._load;let complete,calls=[];
Module._load=function(name,parent,isMain){
  if(name==='node:child_process'&&parent?.filename.endsWith('baidu-window.cjs'))return {execFile(file,args,options,callback){
    calls.push({file,args,options});complete(callback);
  }};
  return load.call(this,name,parent,isMain);
};
const {prepareBaiduWindow}=require('../baidu-window.cjs');Module._load=load;

test('a renderable background window requires no helper process or focus change',async()=>{
  calls=[];await prepareBaiduWindow({isMinimized:()=>false});assert.equal(calls.length,0);
});

test('recovery waits for a successful native operation and actual restored window state',async()=>{
  calls=[];let minimized=true;
  const window={isMinimized:()=>minimized,getNativeWindowHandle:()=>Buffer.from([1,0,0,0,0,0,0,0])};
  complete=callback=>{minimized=false;callback(null);};
  await prepareBaiduWindow(window);
  assert.equal(calls.length,1);assert.equal(calls[0].options.windowsHide,true);assert.equal(calls[0].options.timeout,5000);
});

test('a failed or ineffective background restoration stops before any browser input',async()=>{
  const window={isMinimized:()=>true,getNativeWindowHandle:()=>Buffer.from([1,0,0,0])};
  complete=callback=>callback(new Error('native failure'));
  await assert.rejects(prepareBaiduWindow(window),e=>e.code==='BAIDU_INPUT_NOT_SENT'&&e.not_sent);
  complete=callback=>callback(null);
  await assert.rejects(prepareBaiduWindow(window),e=>e.code==='BAIDU_INPUT_NOT_SENT'&&e.not_sent);
});

test('invalid owned window handles never launch a native helper',async()=>{
  calls=[];
  await assert.rejects(prepareBaiduWindow({isMinimized:()=>true,getNativeWindowHandle:()=>Buffer.alloc(1)}),
    e=>e.code==='BAIDU_INPUT_NOT_SENT'&&e.not_sent);
  assert.equal(calls.length,0);
});
