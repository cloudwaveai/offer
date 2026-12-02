'use strict';
const {execFile}=require('node:child_process');
const path=require('node:path');

async function prepareBaiduWindow(window) {
  if(!window.isMinimized())return;
  try {
    if(process.platform!=='win32')throw new Error('最小化后台渲染恢复仅支持 Windows');
    const handle=window.getNativeWindowHandle();
    const value=handle.length===8?handle.readBigUInt64LE():BigInt(handle.readUInt32LE());
    // Electron exposes showInactive, but has no moveBottom API. Both native
    // operations run together on this process's exact HWND without activation.
    const script=`Add-Type @'
using System;
using System.Runtime.InteropServices;
public class OfferBackgroundWindow {
 [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h,out uint pid);
 [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h,int command);
 [DllImport("user32.dll",SetLastError=true)] public static extern bool SetWindowPos(IntPtr h,IntPtr after,int x,int y,int w,int hgt,uint flags);
}
'@
$offerHandle=[IntPtr]::new(${value}); $offerOwner=[uint32]0
[void][OfferBackgroundWindow]::GetWindowThreadProcessId($offerHandle,[ref]$offerOwner)
if($offerOwner -ne ${process.pid}){throw 'Owned application window changed'}
[void][OfferBackgroundWindow]::ShowWindow($offerHandle,4)
if(-not [OfferBackgroundWindow]::SetWindowPos($offerHandle,[IntPtr]::new(1),0,0,0,0,0x13)){throw 'Cannot place application behind other windows'}
`;
    await new Promise((resolve,reject)=>execFile(path.join(process.env.SystemRoot||'C:\\Windows','System32','WindowsPowerShell','v1.0','powershell.exe'),
      ['-NoProfile','-NonInteractive','-EncodedCommand',Buffer.from(script,'utf16le').toString('base64')],
      {windowsHide:true,timeout:5000,maxBuffer:65536},error=>error?reject(new Error('无法恢复后台渲染窗口')):resolve()));
    if(window.isMinimized())throw new Error('后台渲染窗口仍处于最小化状态');
  } catch(error) {error.code='BAIDU_INPUT_NOT_SENT';error.not_sent=true;throw error;}
}

module.exports={prepareBaiduWindow};
