'use strict';
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { spawnSync } = require('node:child_process');

function verify() {
  const root = __dirname, output = path.join(root, 'dist/electron');
  const reportPath = path.join(output, 'release-verification.json');
  fs.rmSync(reportPath, { force: true });
  const pkg = require('./package.json'), lock = require('./package-lock.json');
  const contract = require('./storage-contract.json');
  assert.equal(pkg.version, lock.version); assert.equal(pkg.version, lock.packages[''].version);
  assert.equal(pkg.build.appId, contract.app_id);
  const archive = path.join(output, 'win-unpacked/resources/app.asar');
  const asar = require('@electron/asar');
  const archived = JSON.parse(asar.extractFile(archive, 'package.json'));
  assert.equal(archived.version, pkg.version); assert.equal(archived.name, pkg.name);
  const sources = fs.readdirSync(path.join(root, 'electron'))
    .filter(name => /\.(cjs|css|html)$/.test(name)).map(name => 'electron/' + name)
    .concat('platforms.json', 'storage-contract.json');
  for (const name of sources) {
    assert(fs.readFileSync(path.join(root, name)).equals(asar.extractFile(archive, name)), 'Bundle differs: ' + name);
  }
  const files = asar.listPackage(archive);
  assert(!files.some(name => /(?:^|[\\/])(?:settings\.json|config\.toml|node_state\.json|browser|backups|\.env)(?:$|[\\/])|\.sqlite3(?:$|-)/i.test(name)),
    'User data must not be bundled');
  assert(!files.some(name => name.includes('cdp-bridge')), 'Obsolete bridge is bundled');
  const hash = name => createHash('sha256').update(fs.readFileSync(name)).digest('hex');
  const backend = path.join(output, 'win-unpacked/resources/service/offer-service.exe');
  assert.equal(hash(backend), hash(path.join(root, 'dist/worker/offer-service.exe')));
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-release-selftest-'));
  let selfTest;
  try {
    selfTest = spawnSync(backend, ['--self-test'], { windowsHide: true, encoding: 'utf8', timeout: 90000,
      env: { ...process.env, OFFER_DESKTOP_DATA: directory, TMP: directory, TEMP: directory, PYTHONIOENCODING: 'utf-8' } });
    assert.equal(selfTest.status, 0, 'Packaged self-test failed: ' + (selfTest.stderr || selfTest.stdout || selfTest.error));
    assert(selfTest.stdout.includes('"ok": true'), 'Self-test did not confirm success');
  } finally {
    const relative = path.relative(os.tmpdir(), directory);
    if (relative.startsWith('offer-release-selftest-') && !relative.includes(path.sep)) {
      fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
    }
  }
  const executable = path.join(output, pkg.build.win.artifactName);
  const report = { version: pkg.version, app_id: contract.app_id, storage_format: contract.format_version,
    artifact: path.basename(executable), bytes: fs.statSync(executable).size, sha256: hash(executable),
    backend_sha256: hash(backend), source_files_matched: sources.length, packaged_self_test: 'passed',
    verified_at: new Date().toISOString(), live_platform_validation: 'pending', publication: 'local_only' };
  fs.writeFileSync(reportPath, JSON.stringify(report, null, 2) + '\n');
  console.log(JSON.stringify(report, null, 2));
  return report;
}

if (require.main === module) verify();
module.exports = { verify };
