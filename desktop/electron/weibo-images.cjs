'use strict';
const {imageURL,imageKey}=require('./passive-images.cjs');
const captures=new WeakMap();

function imageRegion(postId,urls,keyOf,trusted) {
  if(document.visibilityState!=='visible')return {reason:'not_visible'};
  const matches=[];let associated=false;
  for(const img of [...document.querySelectorAll('img')].slice(0,256)) {
    const source=img.currentSrc || img.src;
    if(!trusted(source) || !urls.some(url=>url===source || keyOf(url) && keyOf(url)===keyOf(source)))continue;
    const card=img.closest('[data-mid],[mid],[data-id],.card,article');
    if(card) {
      const ids=['data-mid','mid','data-id'].map(key=>card.getAttribute(key)).filter(value=>/^\d{1,32}$/.test(value || ''));
      if(ids.length && !ids.includes(postId))continue;
      const links=[...card.querySelectorAll('a[href]')].map(anchor=>{
        try{const url=new URL(anchor.href,location.href);return url.origin===location.origin && /^\/(detail|status)\/\d+$/.test(url.pathname)?url.pathname.split('/').at(-1):null;}catch{return null;}
      }).filter(Boolean);
      if(!ids.length && links.length && !links.includes(postId))continue;
    }
    associated=true;
    if(!img.complete || !(img.naturalWidth>=24 && img.naturalHeight>=24))continue;
    let visible=true;
    for(let node=img;node;node=node.parentElement){const s=getComputedStyle(node);if(node.hidden || s.display==='none' || s.visibility==='hidden' || s.opacity==='0')visible=false;}
    const rect=img.getBoundingClientRect(),x=Math.max(0,Math.ceil(rect.left)),y=Math.max(0,Math.ceil(rect.top));
    const width=Math.floor(Math.min(innerWidth,rect.right))-x,height=Math.floor(Math.min(innerHeight,rect.bottom))-y;
    if(visible && width>=24 && height>=24 && width*height<=4000000)matches.push({region:{x,y,width,height},
      viewport:{x:scrollX,y:scrollY,width:innerWidth,height:innerHeight},received_url:source});
  }
  return matches.length===1?matches[0]:{reason:matches.length>1?'ambiguous_image':associated?'not_visible':'not_matched'};
}

async function captureImage(contents,postId,urls,guard,images,isCurrent) {
  if(!/^\d{1,32}$/.test(postId || '') || typeof contents.capturePage!=='function' || !urls.length || urls.length>4 || urls.some(url=>!imageURL(url)))return null;
  let state=captures.get(images);
  if(!state || state.epoch!==images.epoch){state={epoch:images.epoch,busy:false,count:0,bytes:0};captures.set(images,state);}
  if(state.busy || state.count>=32 || state.bytes>=images.maxTotal)return {status:'unavailable',reason:state.busy?'capture_busy':'capture_limit'};
  state.busy=true;let timer,expired=false;
  const current=()=>!expired && state.epoch===images.epoch && isCurrent();
  const script=`(${imageRegion.toString()})(${JSON.stringify(postId)},${JSON.stringify(urls)},${imageKey.toString()},${imageURL.toString()})`;
  const read=()=>contents.executeJavaScriptInIsolatedWorld(1091,[{code:script}]);
  const work=(async()=>{
    await guard?.check();if(!current())return null;
    const before=await read();if(!current())return null;
    if(!before || before.reason)return {status:'not_received',reason:before?.reason || 'not_matched'};
    state.count++;
    const bitmap=await contents.capturePage(before.region,{stayHidden:true,stayAwake:false});
    if(!current())return null;
    const after=await read();if(!current() || JSON.stringify(before)!==JSON.stringify(after))return {status:'not_received',reason:'page_changed'};
    const bytes=bitmap.toPNG();
    if(state.bytes+bytes.length>images.maxTotal)return {status:'unavailable',reason:'capture_limit'};
    const saved=await images.save(bytes);state.bytes+=bytes.length;if(!current())return null;
    return {...saved,received_url:before.received_url,capture_mode:'visible_image_region'};
  })().catch(()=>({status:'unavailable',reason:'visible_capture_failed'})).finally(()=>{state.busy=false;});
  try{return await Promise.race([work,new Promise(resolve=>{timer=setTimeout(()=>{expired=true;resolve({status:'unavailable',reason:'visible_capture_timeout'});},1200);})]);}
  finally{clearTimeout(timer);}
}
module.exports={imageRegion,captureImage};
