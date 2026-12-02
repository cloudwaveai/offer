'use strict';
const {nativeDOM}=require('./native-browser.cjs');

// Fixed inputs to this WebContents only, with the existing bounded page scroll.
// No external debugger, window activation, Network or caller-selected protocol.
class BaiduPageInput {
  constructor(contents,{isForeground=()=>true,guard,timeout=5000}={}) {
    this.contents=contents;this.isForeground=isForeground;this.guard=guard;this.timeout=timeout;
    this.attached=false;this.pending=0;this.failure='';this.released=false;
  }

  async protocol(method,params) {
    if(this.failure)throw new Error(this.failure);
    const debugger_=this.contents.debugger;
    if(!debugger_.isAttached()) { debugger_.attach('1.3');this.attached=true; }
    return this.perform(()=>debugger_.sendCommand(method,params));
  }

  async perform(operation) {
    if(this.failure)throw new Error(this.failure);
    if(this.pending)throw new Error('百度输入仍在进行，禁止重复发送');
    this.pending++;
    let timer;
    const work=Promise.resolve().then(operation).finally(()=>{
      this.pending--;if(this.released)this.detach();
    });
    try {
      return await Promise.race([work,new Promise((_resolve,reject)=>{
        timer=setTimeout(()=>{this.failure='百度输入应答超时，已停止且不会重试';reject(new Error(this.failure));},this.timeout);
      })]);
    } catch(error) { this.failure ||= '百度输入未获确认，已停止且不会重试';throw error; }
    finally {clearTimeout(timer);}
  }

  async send(event) {
    if(this.failure)throw new Error(this.failure);
    const keyboard=['keyDown','keyUp'].includes(event.type);
    const pointer={mouseMove:'mouseMoved',mouseDown:'mousePressed',mouseUp:'mouseReleased',mouseWheel:'mouseWheel'}[event.type];
    if(!keyboard && !pointer)throw new Error('不支持的百度输入');
    if(keyboard && !['A','Return'].includes(event.keyCode))throw new Error('不支持的百度按键');
    if(pointer && ![event.x,event.y].every(n=>Number.isFinite(n)&&n>=0&&n<=16384))throw new Error('百度输入坐标无效');
    if(event.type==='mouseWheel' && ![event.deltaY,event.deltaX||0].every(n=>Number.isFinite(n)&&Math.abs(n)<=5000))throw new Error('百度滚动距离无效');
    const id=this.guard?.audit?.(event.type,'started');
    try {
      if(event.type==='mouseWheel') {
        // Reuse the existing media collector's actual scrolling-element operation.
        // A minimized Chromium view can acknowledge a wheel without moving it.
        const args={x:event.x,y:event.y,deltaX:event.deltaX?-event.deltaX:0,deltaY:-event.deltaY};
        await this.perform(()=>this.contents.executeJavaScriptInIsolatedWorld(1088,[{
          code:`(${nativeDOM.toString()})('scroll',${JSON.stringify(args)},0)`,
        }]));
      } else if(this.isForeground() && this.contents.isFocused?.()!==false)this.contents.sendInputEvent(event);
      else if(keyboard) {
        const enter=event.keyCode==='Return';
        await this.protocol('Input.dispatchKeyEvent',{type:event.type,key:enter?'Enter':'a',code:enter?'Enter':'KeyA',
          windowsVirtualKeyCode:enter?13:65,modifiers:event.modifiers?.includes('control')?2:0,
          ...(enter&&event.type==='keyDown'?{text:'\r'}:{})});
      } else {
        await this.protocol('Input.dispatchMouseEvent',{type:pointer,x:event.x,y:event.y,
          ...(event.type==='mouseMove'?{}:{button:'left',clickCount:1})});
      }
      this.guard?.audit?.(event.type,'acknowledged','',id);
    } catch(error) {this.guard?.audit?.(event.type,'uncertain','input_not_confirmed',id);throw error;}
  }

  async insert(text) {
    if(this.failure)throw new Error(this.failure);
    if(typeof text!=='string'||text.length>100)throw new Error('百度输入文本无效');
    if(this.isForeground() && this.contents.isFocused?.()!==false)return this.contents.insertText(text);
    return this.protocol('Input.insertText',{text});
  }

  detach() {
    if(this.attached && !this.contents.isDestroyed() && this.contents.debugger.isAttached())this.contents.debugger.detach();
    this.attached=false;
  }

  release() {this.released=true;if(!this.pending)this.detach();}
}

module.exports={BaiduPageInput};
