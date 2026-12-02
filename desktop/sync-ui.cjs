'use strict';
const fs = require('node:fs');
const path = require('node:path');
fs.copyFileSync(path.resolve(__dirname, '../frontend/src/styles/tokens.css'), path.join(__dirname, 'electron/tokens.css'));
