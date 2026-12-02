'use strict';
const fs = require('node:fs');
const path = require('node:path');
const contract = require('../storage-contract.json');

function checkCompatibility(directory) {
  const marker = path.join(directory, 'storage-state.json');
  if (!fs.existsSync(marker)) return;
  const state = JSON.parse(fs.readFileSync(marker, 'utf8'));
  if (!state || state.app_id !== contract.app_id || state.format_version !== contract.format_version) {
    throw new Error('本地数据版本不兼容，请使用匹配的软件版本；未打开平台登录数据');
  }
}

module.exports = { checkCompatibility };
