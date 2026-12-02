'use strict';
const { app, dialog } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const { DesktopHost } = require('./host.cjs');
const storage = require('../storage-contract.json');
const { checkCompatibility } = require('./storage.cjs');

const dataDirectory = path.resolve(process.env.OFFER_DESKTOP_DATA ||
  path.join(process.env.LOCALAPPDATA || app.getPath('appData'), storage.data_directory));
try { checkCompatibility(dataDirectory); }
catch (error) { dialog.showErrorBox('采集工作台', error.message); app.exit(1); return; }
fs.mkdirSync(path.join(dataDirectory, ...storage.browser_directory), { recursive: true });
app.setPath('userData', path.join(dataDirectory, ...storage.browser_directory));
app.commandLine.removeSwitch('remote-debugging-port');
app.commandLine.removeSwitch('remote-debugging-pipe');
app.enableSandbox();
// Windows occlusion can suspend compositor input acknowledgements even when a
// leased WebContents has backgroundThrottling disabled. Keep background input
// renderable without activating the native window.
if (process.platform === 'win32') app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');

let host, stopping = false, failureShown = false;
function fail(error) {
  if (stopping || failureShown) return;
  failureShown = true;
  dialog.showErrorBox('采集工作台', error.message);
  app.quit();
}

app.on('before-quit', event => {
  if (stopping) return;
  event.preventDefault();
  stopping = true;
  Promise.resolve(host?.close()).finally(() => app.exit(0));
});
app.on('window-all-closed', () => app.quit());
if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => host?.focus());
  app.whenReady().then(() => {
    if (stopping) return;
    host = new DesktopHost(dataDirectory, fail);
    return host.start();
  }).catch(fail);
}
