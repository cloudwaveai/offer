'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('offerDesktop', Object.freeze({
  select: role => ipcRenderer.send('offer:manage-select', role),
  layout: size => ipcRenderer.send('offer:manage-layout', size),
  back: () => ipcRenderer.send('offer:manage-back'),
  reload: () => ipcRenderer.send('offer:manage-reload'),
  openAuth: url => ipcRenderer.send('offer:manage-auth', url),
  onState: callback => {
    const listener=(_event,state)=>callback(state);
    ipcRenderer.on('offer:state',listener);
    ipcRenderer.send('offer:manage-state');
    return ()=>ipcRenderer.removeListener('offer:state',listener);
  },
}));
