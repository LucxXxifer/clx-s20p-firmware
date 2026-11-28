'use strict';

// Tests for the passthrough frontend builder (ship upstream as-is).
//
// The builder has one job: verify the reviewed app.js source hash and copy
// the bytes through unchanged. There is no transform any more, so there are
// no label/DNS/metadata tests here. The happy path (real app.js in, identical
// bytes out, manifest correct) is covered by the end-to-end prepare() check
// against the reviewed upstream files and by every CI build run, which runs
// prepare() on the real feed files.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { test } = require('node:test');

const builderPath = path.join(__dirname, 'frontend-build.cjs');
const builder = require(builderPath);

// The reviewed upstream app.js hash (kenzok8/small-package master f24f036).
const REVIEWED_APP_SHA256 = 'c55b5cff26691c597eefe43fec5b58510019181f44f6b523b18b6d056f06a2ce';

const drifted = '// upstream app.js candidate (hash does not match the pin)\n';

test('the pin is the reviewed upstream app.js hash', () => {
  assert.equal(builder.SOURCE_SHA256, REVIEWED_APP_SHA256);
});

test('build exposes no transform step', () => {
  assert.equal(typeof builder.transform, 'undefined');
  assert.deepEqual(Object.keys(builder).sort(), ['SOURCE_SHA256', 'build']);
});

test('build rejects any drifted source before writing anything', () => {
  assert.throws(() => builder.build(drifted), /source SHA256 mismatch/);
  assert.throws(() => builder.build(drifted + ' '), /source SHA256 mismatch/);
  assert.throws(() => builder.build(''), /source SHA256 mismatch/);
  assert.throws(() => builder.build(drifted.replace('candidate', 'Candidate')), /source SHA256 mismatch/);
});

test('CLI rejects a drifted file with a non-zero exit', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'frontend-passthrough-'));
  const input = path.join(dir, 'app.js');
  const outDir = path.join(dir, 'out');
  fs.writeFileSync(input, drifted);
  const result = spawnSync(process.execPath, [builderPath, input, outDir], { encoding: 'utf8' });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /source SHA256 mismatch/);
  assert.equal(fs.existsSync(path.join(outDir, 'frontend-app.js')), false);
});
