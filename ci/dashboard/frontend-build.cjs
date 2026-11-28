'use strict';

// Build-time passthrough for the pinned upstream app.js (split bundle, 0.18.0).
// Source drift stops the build.
//
// The upstream dashboard is now a loader stub (index.js) plus split chunks;
// the UI lives in app.js (Vue 3). This file ships app.js UNMODIFIED: it
// verifies the source hash and copies the bytes through. There is no local
// frontend adapter any more — the traffic RX/TX labels and the WAN DNS
// read-only guard from the earlier rebase were removed by decision
// (2026-11-29), so the dashboard behaves exactly as upstream ships it.
// The loader and the other chunks are pinned as-is by ci/dashboard.py.
// The Lua adapters (istore_backend.lua, s20p_dashboard.lua, s20p_ports.lua)
// are still installed and pinned; the upstream frontend simply does not
// consume the dashboardAdapter metadata they serve.
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const SOURCE_SHA256 = 'c55b5cff26691c597eefe43fec5b58510019181f44f6b523b18b6d056f06a2ce';
const digest = value => crypto.createHash('sha256').update(value).digest('hex');

function build(source) {
  const actualHash = digest(source);
  if (actualHash !== SOURCE_SHA256) throw new Error('source SHA256 mismatch: ' + actualHash);
  return {
    code: source,
    manifest: {
      purpose: 'Upstream QuickStart frontend shipped unmodified (reviewed pin)',
      source: { file: 'quickstart-app.js', sha256: actualHash, bytes: Buffer.byteLength(source) },
      output: { file: 'frontend-app.js', sha256: actualHash, bytes: Buffer.byteLength(source) },
      transforms: [],
    },
  };
}

module.exports = { build, SOURCE_SHA256 };

if (require.main === module) {
  const sourcePath = process.argv[2] || path.join(__dirname, 'missing-input.js');
  const outputDir = process.argv[3] || __dirname;
  const result = build(fs.readFileSync(sourcePath, 'utf8'));
  fs.mkdirSync(outputDir, { recursive: true });
  fs.writeFileSync(path.join(outputDir, 'frontend-app.js'), result.code);
  fs.writeFileSync(path.join(outputDir, 'frontend-manifest.json'), JSON.stringify(result.manifest, null, 2) + '\n');
  process.stdout.write(JSON.stringify(result.manifest, null, 2) + '\n');
}
