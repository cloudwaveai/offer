'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
require('./sync-ui.cjs');

// 优先使用显式配置；构建机已有 NSIS 缓存时复用，避免重复下载。
const environment = { ...process.env };
const candidates = {
  ELECTRON_BUILDER_7ZIP_PATH: path.join(__dirname, 'node_modules/7zip-bin/win/x64/7za.exe'),
  ELECTRON_BUILDER_NSIS_DIR: path.join(process.env.LOCALAPPDATA || '', 'electron-builder/Cache/nsis/nsis-3.0.4.1'),
  ELECTRON_BUILDER_NSIS_RESOURCES_DIR: path.join(process.env.LOCALAPPDATA || '', 'electron-builder/Cache/nsis/nsis-resources-3.4.1'),
};
for (const [name, candidate] of Object.entries(candidates)) {
  if (!environment[name] && fs.existsSync(candidate)) environment[name] = candidate;
}
const cli = require.resolve('electron-builder/cli.js');
const result = spawnSync(process.execPath, [cli, '--win', 'portable', '--x64'], {
  cwd: __dirname, env: environment, stdio: 'inherit', windowsHide: true });
if (result.error) throw result.error;
if (result.status !== 0) process.exit(result.status ?? 1);
require('./verify-release.cjs').verify();
