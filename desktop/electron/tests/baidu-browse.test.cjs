'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {nativeDOM}=require('../native-browser.cjs');
const browseModule=require('../baidu-input.cjs');

test('final-page browsing reaches the bottom with bounded existing input and captures each ordinary viewport',async()=>{
  const root={scrollTop:0,scrollHeight:1300,clientHeight:600,scrollBy({top}){this.scrollTop=Math.min(700,this.scrollTop+top);}};
  const context={innerWidth:1000,innerHeight:600,document:{scrollingElement:root,elementFromPoint:()=>null},globalThis:{}};
  const positions=[],events=[];
  const contents={executeJavaScriptInIsolatedWorld:async(_world,scripts)=>vm.runInNewContext(scripts[0].code,context)};
  if(browseModule.browseThroughPage)await browseModule.browseThroughPage(contents,{
    canInput:()=>true,isCurrent:()=>true,onViewport:async()=>positions.push(root.scrollTop),
    input:{async send(event){events.push(event);await contents.executeJavaScriptInIsolatedWorld(1088,[{code:`(${nativeDOM.toString()})('scroll',${JSON.stringify({x:500,y:300,deltaY:-event.deltaY})},0)`}]);}},
  });
  assert.equal(root.scrollTop,700);assert.equal(events.length,3);
  assert.deepEqual(positions,[0,330,660,700]);
  assert.ok(events.every(event=>event.type==='mouseWheel'));
});

test('a cancelled or verified page never receives a final-page scroll',async()=>{
  const contents={executeJavaScriptInIsolatedWorld(){assert.fail('no page reads after cancellation');}};
  await assert.rejects(browseModule.browseThroughPage(contents,{canInput:()=>true,isCurrent:()=>false}),/会话/);
  await assert.rejects(browseModule.browseThroughPage(contents,{canInput:()=>true,isCurrent:()=>true,
    guard:{async check(){throw Error('verification');}}}),/verification/);
});

test('a stalled viewport stops after one scroll instead of retrying blindly',async()=>{
  let scrolls=0;
  const contents={executeJavaScriptInIsolatedWorld:async()=>({cssVisualViewport:{clientWidth:1000,clientHeight:600},scrollState:{top:0,atEnd:false}})};
  await assert.rejects(browseModule.browseThroughPage(contents,{canInput:()=>true,isCurrent:()=>true,
    input:{async send(){scrolls++;}}}),/未响应滚动/);
  assert.equal(scrolls,1);
});
