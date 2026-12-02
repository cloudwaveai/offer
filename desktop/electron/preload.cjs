'use strict';
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('offerHost', Object.freeze({
  select: name => ipcRenderer.send('offer:select', name),
  back: () => ipcRenderer.send('offer:back'),
  reload: () => ipcRenderer.send('offer:reload'),
  layout: height => ipcRenderer.send('offer:layout', height),
  window: action => ipcRenderer.send('offer:window', action),
  onState: callback => ipcRenderer.on('offer:state', (_event, state) => callback(state)),
}));
