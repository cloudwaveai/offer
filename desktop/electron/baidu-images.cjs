'use strict';
const { PassiveImages } = require('./passive-images.cjs');

// Storage reuse only. Baidu never reads a Network response body or attaches a
// debugger for images; capturePage copies the already rendered thumbnail pixels.
class BaiduImages {
  constructor(contents,directory) {
    this.contents=contents;this.busy=false;
    this.store=new PassiveImages(directory,()=>{throw Error('Baidu image network reads are forbidden');});
    this.reset();
  }
  reset(){this.epoch=(this.epoch||0)+1;this.saved=new Map();this.attempted=new Set();}
  key(page,row,item){return JSON.stringify([page,row.source_url,row.position,item.order,item.urls]);}
  async capture(rows,page,isCurrent,limit=8) {
    const epoch=this.epoch;let remaining=limit;
    const current=()=>epoch===this.epoch && isCurrent();
    const output=[];
    for(const row of rows) {
      if(!row.media?.length){output.push(row);continue;}
      const media=[];
      for(const raw of row.media.slice(0,12)) {
        const {region,viewport,...item}=raw,key=this.key(page,row,item);
        let value=this.saved.get(key);
        if(!value && region && remaining>0 && !this.busy && this.attempted.size<128 && current()) {
          remaining--;this.attempted.add(key);
          value=await this.captureOne(region,current,viewport);
          if(current())this.saved.set(key,value || {status:'not_received'});
        }
        media.push({...item,...value});
      }
      output.push({...row,media});
    }
    return output;
  }
  async captureOne(region,isCurrent,viewport) {
    const {x,y,width,height}=region;
    if(![x,y,width,height].every(Number.isSafeInteger) || x<0 || y<0 || width<1 || height<1 || width*height>4000000 || typeof this.contents.capturePage!=='function')return null;
    this.busy=true;let timer,expired=false;
    const work=(async()=>{
      const before=await this.contents.executeJavaScriptInIsolatedWorld(1087,[{code:'({x:scrollX,y:scrollY,width:innerWidth,height:innerHeight})'}]);
      if(expired || !isCurrent() || viewport && JSON.stringify(before)!==JSON.stringify(viewport))return null;
      const bitmap=await this.contents.capturePage(region,{stayHidden:true,stayAwake:false});
      if(expired || !isCurrent())return null;
      const after=await this.contents.executeJavaScriptInIsolatedWorld(1087,[{code:'({x:scrollX,y:scrollY,width:innerWidth,height:innerHeight})'}]);
      if(expired || !isCurrent() || JSON.stringify(before)!==JSON.stringify(after))return null;
      const bytes=bitmap.toPNG();if(!bytes.length)return null;
      return await this.store.save(bytes);
    })().catch(()=>null).finally(()=>{this.busy=false;});
    try{return await Promise.race([work,new Promise(resolve=>{timer=setTimeout(()=>{expired=true;resolve(null);},200);})]);}
    finally{clearTimeout(timer);}
  }
}
module.exports={BaiduImages};
