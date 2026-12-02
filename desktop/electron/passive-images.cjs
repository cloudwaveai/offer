'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash, randomUUID } = require('node:crypto');
const MAX_FILE = 5 * 1024 * 1024, MAX_TOTAL = 32 * 1024 * 1024;

function imageURL(value) {
  try {
    const u = new URL(value);
    return value.length <= 1024 && u.protocol === 'https:' && !u.username && !u.password && !u.port &&
      ['sinaimg.cn', 'sinaimg.com'].some(host => u.hostname === host || u.hostname.endsWith('.' + host));
  } catch { return false; }
}
function imageType(bytes) {
  if (bytes.subarray(0, 8).equals(Buffer.from([137,80,78,71,13,10,26,10]))) return ['png', 'image/png'];
  if (bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255) return ['jpg', 'image/jpeg'];
  if (/^GIF8[79]a/.test(bytes.subarray(0, 6).toString())) return ['gif', 'image/gif'];
  if (bytes.toString('ascii', 0, 4) === 'RIFF' && bytes.toString('ascii', 8, 12) === 'WEBP') return ['webp', 'image/webp'];
  if (bytes.toString('ascii', 4, 8) === 'ftyp' && /avif|avis/.test(bytes.toString('ascii', 8, 24))) return ['avif', 'image/avif'];
  return null;
}

function imageKey(value) {
  try {
    const u=new URL(value),name=u.pathname.split('/').at(-1);
    if(u.protocol!=='https:' || u.username || u.password || u.port || value.length>1024 ||
      !['sinaimg.cn','sinaimg.com'].some(host=>u.hostname===host || u.hostname.endsWith('.'+host)))return '';
    return /^[a-z0-9]{16,80}\.(?:jpg|jpeg|png|gif|webp|avif)$/i.test(name)?name:'';
  } catch{return '';}
}

class PassiveImages {
  constructor(directory, readBody, { maxFile = MAX_FILE, maxTotal = MAX_TOTAL, timeout = 2000 } = {}) {
    this.directory = directory; this.readBody = readBody;
    this.maxFile = maxFile; this.maxTotal = maxTotal; this.timeout = timeout;
    this.epoch = 0; this.running = new Set(); this.reset();
  }
  reset() { this.epoch++; this.requests = new Map(); this.records = new Map(); this.queue = []; this.bytes = 0; this.seen = new Set();this.variants=new Map();this.resourceLimit=false; }
  observe(method, p) {
    if (method === 'Network.responseReceived') {
      const r = p.response || {};
      if (p.type !== 'Image' || !imageURL(r.url) || !/^image\/(png|jpeg|gif|webp|avif)$/i.test(r.mimeType || '') ||
          ![200, 304].includes(r.status) || this.seen.has(r.url)) return;
      if(this.seen.size>=128){this.resourceLimit=true;return;}
      this.seen.add(r.url);
      this.requests.set(p.requestId, { url: r.url, epoch: this.epoch });
      this.records.set(r.url, { url: r.url, status: 'loading' });
      const key=imageKey(r.url);if(key){if(!this.variants.has(key))this.variants.set(key,new Set());this.variants.get(key).add(r.url);}
    } else if (method === 'Network.loadingFinished' || method === 'Network.loadingFailed') {
      const item = this.requests.get(p.requestId); if (!item) return;
      this.requests.delete(p.requestId);
      if (method === 'Network.loadingFailed' || p.encodedDataLength > this.maxFile || this.bytes >= this.maxTotal) {
        this.records.set(item.url, { url: item.url, status: 'unavailable',reason:method==='Network.loadingFailed'?'response_failed':p.encodedDataLength>this.maxFile?'file_limit':'byte_budget' }); return;
      }
      this.queue.push({ ...item, id: p.requestId }); this.pump();
    }
  }
  pump() {
    while (this.running.size < 2 && this.queue.length) {
      const item = this.queue.shift();
      const body = Promise.resolve().then(() => this.readBody(item.id));
      // A timeout does not release the underlying debugger command's slot.
      const work = Promise.allSettled([body, this.receive(item, body)]).finally(() => { this.running.delete(work); this.pump(); });
      this.running.add(work);
    }
  }
  async receive(item, bodyPromise) {
    let timer;
    try {
      const body = await Promise.race([bodyPromise, new Promise((_, reject) => {
        timer = setTimeout(() => reject(Error('body unavailable')), this.timeout);
      })]);
      if (item.epoch !== this.epoch) return;
      if (typeof body?.body !== 'string')throw Error('body');
      if (body.body.length > this.maxFile * 1.4) throw Error('size');
      const bytes = Buffer.from(body.body, body.base64Encoded ? 'base64' : 'utf8'), type = imageType(bytes);
      if(!type)throw Error('format');
      if(bytes.length>this.maxFile)throw Error('size');
      if (this.bytes + bytes.length > this.maxTotal) throw Error('budget');
      this.bytes += bytes.length;
      this.records.set(item.url, { url: item.url, bytes, type, status: 'received' });
    } catch(error) {
      if (item.epoch === this.epoch) this.records.set(item.url, { url: item.url, status: 'unavailable',reason:error.message==='size'?'file_limit':error.message==='budget'?'byte_budget':error.message==='format'?'unsupported_image':'body_unavailable' });
    } finally { clearTimeout(timer); }
  }
  async save(bytes, type = imageType(bytes)) {
    if (!type || bytes.length > this.maxFile) throw Error('Unsupported image');
    const digest = createHash('sha256').update(bytes).digest('hex'), assetId = digest + '.' + type[0];
    await fs.mkdir(this.directory, { recursive: true });
    const target = path.join(this.directory, assetId);
    try {
      const stat = await fs.lstat(target);
      if (!stat.isFile() || stat.isSymbolicLink() || stat.size !== bytes.length ||
          createHash('sha256').update(await fs.readFile(target)).digest('hex') !== digest) throw Error('Corrupt local image');
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      const temporary = path.join(this.directory, '.' + randomUUID() + '.part');
      try { await fs.writeFile(temporary, bytes, { flag: 'wx' }); await fs.rename(temporary, target); }
      finally { await fs.unlink(temporary).catch(error => { if (error.code !== 'ENOENT') throw error; }); }
    }
    return { status: 'saved', asset_id: assetId, mime: type[1], byte_length: bytes.length };
  }
  async take(urls) {
    const epoch = this.epoch;
    if (!Array.isArray(urls) || urls.length > 24 || urls.some(url => typeof url !== 'string' || url.length > 1024)) throw Error('Invalid image references');
    // Wait only for referenced responses already observed by this session,
    // including those whose loadingFinished/body read has not happened yet.
    // This deadline never requests a resource or waits on unrelated pictures.
    const deadline = Date.now() + this.timeout;
    while (epoch === this.epoch && urls.some(url => this.recordFor(url)?.status === 'loading')) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) break;
      await new Promise(resolve => setTimeout(resolve, Math.min(25, remaining)));
    }
    if (epoch !== this.epoch) throw Error('Image session ended');
    const items = [];
    for (const url of urls) {
      const record = this.recordFor(url);
      if (!record?.bytes) { items.push({ url, status: record?.status === 'loading' ? 'not_received' : record?.status || 'not_received',
        reason:record?.reason || (record?.status==='loading'?'receive_pending':this.resourceLimit?'resource_limit':'not_observed') }); continue; }
      try { items.push({ url, received_url:record.url, ...await this.save(record.bytes, record.type) }); }
      catch { items.push({ url, status: 'save_failed',reason:'local_save_failed' }); }
    }
    return { items };
  }

  recordFor(url) {
    const exact=this.records.get(url);if(exact?.bytes)return exact;
    const candidates=[...(this.variants.get(imageKey(url)) || [])].map(value=>this.records.get(value)).filter(Boolean);
    return candidates.find(item=>item.bytes) || candidates.find(item=>item.status==='loading') || exact || candidates[0];
  }
}
module.exports = { PassiveImages, imageURL, imageType, imageKey };
