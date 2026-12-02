'use strict';
const http = require('node:http');
const { randomBytes, timingSafeEqual } = require('node:crypto');

const PLATFORMS = require('../platforms.json');
const ACTIONS = new Set(['desktop-authenticated','open-data', 'browser-info', 'browser-open', 'browser-poll', 'browser-command', 'browser-release',
  'media-clear', 'media-status', 'platform-status',
  'baidu-start', 'baidu-read', 'baidu-next', 'baidu-browse', 'baidu-release', 'baidu-touch', ...Object.keys(PLATFORMS).map(role => `login-${role}`),
  ...Object.entries(PLATFORMS).filter(([, config]) => config.kind === 'content').map(([role]) => `browse-${role}`)]);

function validRecordURL(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password && !!url.hostname;
  } catch { return false; }
}

class CommandChannel {
  constructor(dispatch, onError = () => {}) {
    this.dispatch = dispatch;
    this.onError = onError;
    this.token = randomBytes(32).toString('hex');
    this.port = 0;
    this.stopping = false;
    this.pending = 0;
    this.server = http.createServer((request, response) => this.handle(request, response));
    this.server.requestTimeout = 5000;
    this.server.headersTimeout = 5000;
  }

  async listen() {
    await new Promise((resolve, reject) => {
      this.server.once('error', reject);
      this.server.listen(0, '127.0.0.1', () => {
        this.server.removeListener('error', reject);
        resolve();
      });
    });
    this.port = this.server.address().port;
    return { OFFER_CONTROL_PORT: String(this.port), OFFER_CONTROL_TOKEN: this.token };
  }

  async handle(request, response) {
    response.setHeader('Content-Type', 'application/json');
    response.setHeader('Cache-Control', 'no-store');
    const answer = (status, value) => { response.writeHead(status); response.end(JSON.stringify(value)); };
    const actual = Buffer.from(request.headers.authorization || '');
    const expected = Buffer.from(`Bearer ${this.token}`);
    if (request.headers.origin || request.headers.host !== `127.0.0.1:${this.port}` ||
        actual.length !== expected.length || !timingSafeEqual(actual, expected)) {
      answer(403, {}); request.resume(); return;
    }
    const action = request.url?.startsWith('/action/') ? request.url.slice(8) : '';
    if (request.method !== 'POST' || !ACTIONS.has(action)) {
      answer(404, {}); request.resume(); return;
    }
    if (this.stopping || this.pending >= 32) { answer(503, {}); return; }
    this.pending++;
    try {
      request.setEncoding('utf8');
      let raw = '';
      for await (const chunk of request) {
        raw += chunk;
        if (Buffer.byteLength(raw) > 8192) { answer(413, {}); return; }
      }
      let payload;
      try { payload = raw ? JSON.parse(raw) : {}; }
      catch { answer(400, {}); return; }
      if (!payload || typeof payload !== 'object' || Array.isArray(payload) ||
          (action.startsWith('browse-') && !validRecordURL(payload.url))) {
        answer(400, {}); return;
      }
      const result = await this.dispatch(action, payload);
      answer(200, { success: true, ...(result === undefined ? {} : { result }) });
    } catch (error) {
      try { this.onError(action, error); } catch { /* Diagnostics cannot change command acknowledgements. */ }
      const code=['MEDIA_VERIFICATION','MEDIA_SAFETY_STOP','MEDIA_COOLDOWN','BAIDU_INPUT_NOT_SENT'].includes(error?.code) ? error.code : undefined;
      answer(503, { success: false, ...(code ? {code} : {}),
        ...(code==='MEDIA_COOLDOWN'?{retry_after_at:error.retry_after_at}:{}) });
    } finally { this.pending--; }
  }

  async close() {
    this.stopping = true;
    const done = new Promise(resolve => this.server.close(resolve));
    this.server.closeAllConnections();
    await done;
  }
}

module.exports = { CommandChannel, validRecordURL };
