'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { LocalService } = require('../service.cjs');
const { CommandChannel } = require('../command-channel.cjs');
const { once } = require('node:events');

test('missing service executable reports failure and can be closed', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-missing-service-'));
  const service = new LocalService(path.join(directory, 'absent.exe'), [], directory);
  t.after(async () => {
    await service.close();
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  });
  await assert.rejects(service.wait('ready', 2000), /ENOENT/);
  await service.close();
});

test('source service handshake, registered targets and shutdown without opening a browser', { timeout: 60000 }, async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-electron-test-'));
  const actions = [];
  const channel = new CommandChannel(action => actions.push(action));
  const environment = { ...await channel.listen(), TMP:directory,TEMP:directory, OFFER_DATABASE_MODE:'sqlite',
    PYTHONPATH: path.resolve(__dirname,'../../tests/fixtures/oa_site') };
  const executable = process.env.OFFER_TEST_SERVICE_EXE;
  const service = new LocalService(executable || 'py', executable ? ['--service'] :
    ['-3.13', path.resolve(__dirname, '../../main.py'), '--service'], directory, environment);
  t.after(async () => {
    await service.close();
    await channel.close();
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  });
  const runtime = await service.wait('ready', 45000);
  const response = await fetch(`http://127.0.0.1:${runtime.server_port}/api/health`);
  assert.equal(response.status, 200);
  await assert.rejects(service.request('targets', { targets: { recruit: 'same', company: 'same' } }), /无效/);
  const registered = await service.request('targets', { targets: { recruit: 'native:recruit', company: 'native:company' } });
  assert.deepEqual(Object.keys(registered.workers), ['backend', 'recruit', 'company']);
  assert.equal(new Set(Object.values(registered.workers).map(worker => worker.pid)).size, 3);
  assert.ok(Object.values(registered.workers).every(worker => worker.running));
  await assert.rejects(service.request('targets', { targets: {} }), /已经启动/);
  await assert.rejects(service.request('unknown'), /未知/);
  const pings = await Promise.all(Array.from({ length: 10 }, () => service.request('ping')));
  assert.equal(new Set(pings.map(reply => reply.id)).size, 10);
  assert.equal(service.requests.size, 0);
  const targets = JSON.parse(fs.readFileSync(path.join(directory, 'browser_targets.json'), 'utf8'));
  assert.deepEqual(targets, { recruit: 'native:recruit', company: 'native:company' });
  const address = `http://127.0.0.1:${runtime.server_port}`;
  const login = await fetch(address + '/api/desktop/session', { method: 'POST',
    headers: { 'X-Desktop-Token': runtime.bootstrap_token } });
  const bootstrap=await login.json();
  assert.equal(bootstrap.requires_oa,true);assert.equal(bootstrap.token,'');
  assert.equal((await fetch(address+'/api/collect/nodes')).status,401);
  const auth = { Authorization: 'Bearer offline-member-token' };
  let nodes = [];
  const onlineDeadline = Date.now() + 10000;
  while (Date.now() < onlineDeadline) {
    nodes = (await (await fetch(address + '/api/collect/nodes', { headers: auth })).json()).items;
    if (nodes.length === 2 && nodes.every(node => node.online)) break;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  assert.deepEqual(Object.fromEntries(nodes.map(node => [node.node_id, node.caps])), {
    'desktop-recruit': 'recruit', 'desktop-company': 'company' });
  assert.ok(nodes.every(node => node.online));
  const responses = await Promise.all(['login-recruit', 'login-company', 'open-data'].map(action =>
    fetch(address + '/api/desktop/action/' + action, { method: 'POST', headers: auth })));
  assert.ok(responses.every(response => response.status === 200));
  assert.deepEqual(actions.filter(action=>action!=='desktop-authenticated').sort(), ['login-company', 'login-recruit', 'open-data']);
  assert.equal(fs.existsSync(path.join(directory, 'command.json')), false);
  const failed = once(service, 'worker-failed');
  process.kill(registered.workers.company.pid);
  // 不发送 ping：监管线程自身必须检测退出，其他角色继续工作。
  const deadline = new Promise((_, reject) => {
    const timer = setTimeout(() => reject(new Error('worker exit was not detected')), 5000);
    timer.unref();
  });
  const [failure] = await Promise.race([failed, deadline]);
  assert.equal(failure.role, 'company');
  const status = (await service.request('ping')).workers;
  assert.equal(status.company.running, false);
  assert.equal(status.recruit.running, true);
  assert.equal(status.ocr, undefined);
  assert.equal((await fetch(address + '/api/health')).status, 200);
  await service.close();
  assert.equal(service.process.exitCode, 0);
  await assert.rejects(fetch(`http://127.0.0.1:${runtime.server_port}/api/health`));
});

test('unresponsive service requests time out; closing cancels waiters and is idempotent', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-stalled-service-'));
  const service = new LocalService(process.execPath, ['-e', "process.stdin.resume(); setInterval(() => {}, 1000)"], directory);
  t.after(async () => {
    await service.close();
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  });
  await assert.rejects(service.request('ping', {}, 100), /超时/);
  assert.equal(service.requests.size, 0);
  const pending = assert.rejects(service.request('ping'), /关闭/);
  const waiting = assert.rejects(service.wait('ready'), /关闭/);
  const close = service.close();
  assert.equal(service.close(), close);
  await Promise.all([pending, waiting]);
  service.process.kill();
  await close;
});

test('heartbeat detects a silent service and reports failure once', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-heartbeat-service-'));
  const service = new LocalService(process.execPath, ['-e', 'process.stdin.resume()'], directory);
  t.after(async () => {
    service.process.kill();
    await service.close();
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  });
  let failures = 0;
  service.on('failure', () => failures++);
  const failed = once(service, 'failure');
  service.startHeartbeat(20, 100);
  assert.match((await failed)[0].message, /超时/);
  service.fail(new Error('duplicate'));
  assert.equal(failures, 1);
  assert.equal(service.requests.size, 0);
});

test('source service can be cancelled during backend startup', { timeout: 15000 }, async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-cancel-service-'));
  const executable = process.env.OFFER_TEST_SERVICE_EXE;
  const service = new LocalService(executable || 'py', executable ? ['--service'] :
    ['-3.13', path.resolve(__dirname, '../../main.py'), '--service'], directory,{TMP:directory,TEMP:directory});
  t.after(async () => {
    await service.close();
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  });
  const waiting = assert.rejects(service.wait('ready'), /关闭/);
  await service.close();
  await waiting;
  assert.equal(service.process.exitCode, 0);
});
