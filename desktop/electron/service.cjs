'use strict';
const { spawn } = require('node:child_process');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const { randomUUID } = require('node:crypto');

class LocalService extends EventEmitter {
  constructor(command, args, dataDirectory, environment = {}) {
    super();
    this.stopping = false;
    this.events = new Map();
    this.requests = new Map();
    this.heartbeatTimer = null;
    this.closePromise = null;
    fs.mkdirSync(path.join(dataDirectory, 'logs'), { recursive: true });
    const logPath = path.join(dataDirectory, 'logs', 'service.log');
    if (fs.existsSync(logPath) && fs.statSync(logPath).size > 5 * 1024 * 1024) {
      fs.rmSync(logPath + '.1', { force: true });
      fs.renameSync(logPath, logPath + '.1');
    }
    const log = fs.createWriteStream(logPath, { flags: 'a' });
    log.on('error', () => {});
    this.process = spawn(command, args, { windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, ...environment, OFFER_DESKTOP_DATA: dataDirectory, PYTHONIOENCODING: 'utf-8' } });
    this.process.stdin.on('error', () => {});
    this.process.stderr.pipe(log);
    this.failure = null;
    this.process.once('error', error => { log.end(); this.fail(error); });
    this.reader = readline.createInterface({ input: this.process.stdout });
    this.reader.on('line', line => {
      try {
        const message = JSON.parse(line);
        if (message.event === 'reply') {
          const pending = this.requests.get(message.id);
          if (pending) {
            if (message.ok) pending.resolve(message);
            else pending.reject(new Error(message.message || '本地服务拒绝请求'));
          }
        } else if (message.event === 'error') this.fail(new Error(message.message));
        else {
          if (['ready', 'collector-ready'].includes(message.event)) this.events.set(message.event, message);
          this.emit(message.event, message);
        }
      } catch (error) { this.fail(error); }
    });
    this.process.once('exit', code => {
      log.end();
      this.reader.close();
      clearTimeout(this.heartbeatTimer);
      if (!this.stopping) this.fail(new Error(`本地服务退出 (${code})，请查看 ${dataDirectory}/logs`));
      this.emit('exit', code);
    });
  }

  fail(error) {
    if (this.failure || this.stopping) return;
    this.failure = error;
    clearTimeout(this.heartbeatTimer);
    this.rejectRequests(error);
    this.emit('failure', error);
  }

  wait(event, timeout = 75000) {
    if (this.stopping) return Promise.reject(new Error('本地服务正在关闭'));
    if (this.failure) return Promise.reject(this.failure);
    if (this.events.has(event)) return Promise.resolve(this.events.get(event));
    return new Promise((resolve, reject) => {
      const cleanup = () => {
        clearTimeout(timer); this.removeListener(event, ready);
        this.removeListener('failure', failed); this.removeListener('stopping', failed);
      };
      const ready = message => { cleanup(); resolve(message); };
      const failed = error => { cleanup(); reject(error); };
      const timer = setTimeout(() => failed(new Error('本地服务启动超时')), timeout);
      this.once(event, ready);
      this.once('failure', failed);
      this.once('stopping', failed);
    });
  }

  send(message) {
    if (this.process.stdin.writable && !this.process.stdin.destroyed) {
      this.process.stdin.write(JSON.stringify(message) + '\n');
      return true;
    }
    return false;
  }

  request(action, values = {}, timeout = 5000) {
    if (this.stopping || this.failure) return Promise.reject(this.failure || new Error('本地服务正在关闭'));
    if (this.requests.size >= 64) return Promise.reject(new Error('本地服务请求过多'));
    return new Promise((resolve, reject) => {
      const id = randomUUID();
      const finish = callback => value => {
        clearTimeout(timer); this.requests.delete(id); callback(value);
      };
      const timer = setTimeout(() => this.requests.get(id)?.reject(new Error(`本地服务请求超时：${action}`)), timeout);
      this.requests.set(id, { resolve: finish(resolve), reject: finish(reject) });
      if (!this.send({ ...values, action, id })) this.requests.get(id).reject(new Error('本地服务管道已关闭'));
    });
  }

  rejectRequests(error) {
    for (const pending of this.requests.values()) pending.reject(error);
  }

  startHeartbeat(interval = 5000, timeout = 5000) {
    clearTimeout(this.heartbeatTimer);
    const beat = async () => {
      if (this.stopping || this.failure) return;
      try { await this.request('ping', {}, timeout); }
      catch (error) { this.fail(error); return; }
      if (!this.stopping) this.heartbeatTimer = setTimeout(beat, interval);
    };
    this.heartbeatTimer = setTimeout(beat, interval);
  }

  close() {
    if (this.closePromise) return this.closePromise;
    this.stopping = true;
    clearTimeout(this.heartbeatTimer);
    const error = new Error('本地服务正在关闭');
    this.rejectRequests(error);
    this.emit('stopping', error);
    if (!this.process.pid || this.process.exitCode !== null || this.process.signalCode !== null) return Promise.resolve();
    this.closePromise = new Promise(resolve => {
      const timer = setTimeout(() => { this.process.kill(); }, 8000);
      this.process.once('exit', () => { clearTimeout(timer); resolve(); });
      this.send({ action: 'shutdown' });
      this.process.stdin.end();
    });
    return this.closePromise;
  }
}

module.exports = { LocalService };
