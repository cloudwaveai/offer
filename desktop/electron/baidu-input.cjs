'use strict';
const {nativeDOM}=require('./native-browser.cjs');

// Only inspect existing controls. Input is sent through Electron, never a DOM setter.
function readControl(kind) {
  if(location.origin!=='https://www.baidu.com' || !['/','/s'].includes(location.pathname))return null;
  const text = node => (node?.innerText || node?.textContent || '').trim();
  const visible = node => {
    if(!node?.getClientRects().length)return false;
    const r=node.getBoundingClientRect(),s=getComputedStyle(node);
    return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none' && s.opacity!=='0';
  };
  const node = kind === 'search' ? [...document.querySelectorAll('#kw,#chat-textarea,input[name="wd"],textarea[name="wd"]')].find(visible)
    : [...document.querySelectorAll('#page a[href],a.n[href]')].find(node => visible(node) && /下一页/.test(text(node)));
  if (!node || node.disabled || node.readOnly || node.getAttribute('aria-disabled') === 'true') return null;
  const box = node.getBoundingClientRect();
  const x = Math.round(box.left + box.width / 2), y = Math.round(box.top + box.height / 2);
  if (!(box.width > 0 && box.height > 0)) return null;
  const inView=x >= 0 && x < innerWidth && y >= 0 && y < innerHeight;
  if(inView && typeof document.elementFromPoint==='function'){
    const top=document.elementFromPoint(x,y);
    if(!top || !(node===top || node.contains(top)))return null;
  }
  return { x, y, value: node.value || '', focused: document.activeElement === node,
    in_view: inView, width: innerWidth, height: innerHeight,
    url: kind === 'next' ? new URL(node.getAttribute('href'), location.href).href : '' };
}

async function control(contents, kind) {
  let timer;
  try{return await Promise.race([
    contents.executeJavaScriptInIsolatedWorld(1087, [{ code: `(${readControl.toString()})(${JSON.stringify(kind)})` }]),
    new Promise((_resolve,reject)=>{timer=setTimeout(()=>reject(new Error('百度控件读取超时，已停止')),2000);})]);}
  finally{clearTimeout(timer);}
}

function interactive(options) {
  if(options.isCurrent?.()===false)throw new Error('百度采集会话已结束');
  if (!options.canInput()) throw new Error('百度页已切换或尚不可交互，已停止；不会自动抢前台或重试');
}

async function send(contents,options,event) {
  interactive(options);
  if(options.input)return options.input.send(event);
  contents.sendInputEvent(event);
}

async function click(contents, kind, options, expectedURL) {
  try { interactive(options); }
  catch(error) {
    if(options.isCurrent?.()!==false && !options.canInput()){error.code='BAIDU_INPUT_NOT_SENT';error.not_sent=true;}
    throw error;
  }
  let target = await control(contents, kind);
  if (!target || expectedURL && target.url !== expectedURL) {
    const error=new Error('百度操作控件不可见或已变化，已停止');
    if(kind==='search'){error.code='BAIDU_INPUT_NOT_SENT';error.not_sent=true;}
    throw error;
  }
  if (target.in_view === false && kind === 'next') {
    let deadline=Date.now()+7000;
    for(let step=0;target.in_view===false && step<18 && Date.now()<deadline;step++) {
      const beforeImage=Date.now();await options.onViewport?.();deadline+=Date.now()-beforeImage;
      await options.guard?.check({ input: true });
      interactive(options);
      const previousY=target.y,distance=target.height*.6-target.y;
      const amount=Math.sign(distance)*Math.min(Math.abs(distance),Math.max(120,Math.round(target.height*.55)));
      await send(contents,options,{type:'mouseWheel',x:Math.round(target.width*.5),y:Math.round(target.height*.5),
        deltaX:0,deltaY:Math.round(amount),canScroll:true});
      await new Promise(resolve=>setTimeout(resolve,250));
      target=await control(contents,kind);
      if(!target || target.url!==expectedURL)throw new Error('百度下一页控件已变化，未点击');
      if(target.in_view===false && target.y===previousY)throw new Error('百度页面未响应滚动，未点击');
    }
    if(target.in_view===false)throw new Error('百度下一页未进入可点击区域，已停止');
  }
  if(kind==='next')await options.onViewport?.();
  if(target.in_view===false)throw new Error('百度操作控件不在可交互区域，已停止');
  await options.guard?.check({ input: true, x: target.x, y: target.y });
  interactive(options);
  const current = await control(contents, kind);
  if (!current || current.in_view===false || current.x !== target.x || current.y !== target.y || current.url !== target.url) throw new Error('百度操作控件位置已变化，未点击');
  target = current;
  options.beforeClick?.();
  for (const type of ['mouseMove', 'mouseDown', 'mouseUp']) {
    await send(contents,options,{ type, x: target.x, y: target.y, ...(type === 'mouseMove' ? {} : { button: 'left', clickCount: 1 }) });
  }
}

async function searchThroughPage(contents, keyword, options) {
  await click(contents, 'search', options);
  const focused = await control(contents, 'search');
  if (!focused?.focused) throw new Error('百度搜索框未获得输入焦点，已停止');
  interactive(options);
  await send(contents,options,{ type: 'keyDown', keyCode: 'A', modifiers: ['control'] });
  await send(contents,options,{ type: 'keyUp', keyCode: 'A', modifiers: ['control'] });
  let timer;
  try {await Promise.race([options.input?options.input.insert(keyword):contents.insertText(keyword),new Promise((_resolve,reject)=>{
    timer=setTimeout(()=>reject(new Error('百度关键词输入未获得应答，未提交搜索')),2000);})]);}
  finally {clearTimeout(timer);}
  const filled = await control(contents, 'search');
  if (!filled?.focused || filled.value !== keyword) throw new Error('百度关键词输入未确认，未提交搜索');
  await options.guard?.check({ input: true });
  const confirmed=await control(contents,'search');
  if(!confirmed?.focused || confirmed.value!==keyword)throw new Error('提交前搜索框已变化，未继续操作');
  interactive(options);
  options.beforeSubmit();
  await send(contents,options,{ type: 'keyDown', keyCode: 'Return' });
  await send(contents,options,{ type: 'keyUp', keyCode: 'Return' });
}

async function nextThroughPage(contents, url, options) {
  await click(contents, 'next', {...options,beforeClick:options.beforeSubmit}, url);
}

async function browseThroughPage(contents,options) {
  const deadline=Date.now()+10000;
  const viewport=async()=>{
    let timer;
    try{return await Promise.race([contents.executeJavaScriptInIsolatedWorld(1088,[{
      code:`(${nativeDOM.toString()})('viewport',{},0)`,
    }]),new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('百度页内浏览读取超时')),2000);})]);}
    finally{clearTimeout(timer);}
  };
  for(let step=0;step<=18 && Date.now()<deadline;step++) {
    interactive(options);await options.guard?.check({input:true});interactive(options);
    const before=await viewport();interactive(options);
    await options.onViewport?.();interactive(options);
    if(before?.scrollState?.atEnd===true)return;
    const size=before?.cssVisualViewport,scroll=before?.scrollState;
    if(!size || !(size.clientWidth>0 && size.clientHeight>0) || !scroll || step===18)break;
    await send(contents,options,{type:'mouseWheel',x:Math.round(size.clientWidth*.5),y:Math.round(size.clientHeight*.5),
      deltaX:0,deltaY:-Math.round(size.clientHeight*.55),canScroll:true});
    await new Promise(resolve=>setTimeout(resolve,250));
    const after=await viewport();
    if(after?.scrollState?.top===scroll.top)throw Error('百度页面未响应滚动，已停止');
  }
  throw Error('百度页内浏览达到范围上限，已停止');
}

module.exports = { readControl, searchThroughPage, nextThroughPage, browseThroughPage };
