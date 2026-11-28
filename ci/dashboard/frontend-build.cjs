'use strict';

// Build-time adapter for the pinned upstream app.js (split bundle, 0.18.0).
// Source drift stops the build.
//
// The upstream dashboard is now a loader stub (index.js) plus split chunks;
// the UI lives in app.js (Vue 3). This file transforms app.js only; the
// loader and the other chunks are pinned as-is by ci/dashboard.py.
//
// The transform rewrites the NetworkFlow traffic component and the WAN/LAN
// DNS edit form submit handler. It verifies the source hash first, applies
// exact-match replacements with expected counts, and records a manifest.
// Any mismatch (upstream drift) raises before the build proceeds.
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const SOURCE_SHA256 = 'c55b5cff26691c597eefe43fec5b58510019181f44f6b523b18b6d056f06a2ce';
const digest = value => crypto.createHash('sha256').update(value).digest('hex');

function build(source) {
  const actualHash = digest(source);
  if (actualHash !== SOURCE_SHA256) throw new Error('source SHA256 mismatch: ' + actualHash);
  return transform(source);
}

function transform(source) {
  const actualHash = digest(source);
  if (source.includes('s20pFlowMeta') || source.includes('s20pDnsStatus')) {
    throw new Error('candidate identifiers already exist in source');
  }
  const transforms = [];
  function replaceExact(text, before, after, expected, name) {
    const matches = text.split(before).length - 1;
    if (matches !== expected) {
      throw new Error(`${name}: expected ${expected} matches, received ${matches}`);
    }
    transforms.push({ name, expected, matches });
    return text.split(before).join(after);
  }

  const componentStart = source.indexOf('X({__name:"NetworkFlow",setup(');
  const componentEnd = source.indexOf('}}),qu=le(zu,', componentStart);
  if (componentStart < 0 || componentEnd <= componentStart) {
    throw new Error('traffic component boundaries not found');
  }
  const end = componentEnd + 3;
  let traffic = source.slice(componentStart, end);
  traffic = replaceExact(
    traffic,
    'const n=x(),l=q=>{',
    'const n=x(),s20pFlowMeta=x(null),s20pFlowLabel=(s20pLegacy,s20pKind)=>{if(s20pFlowMeta.value&&s20pFlowMeta.value.measurement==="interface-rx-tx"){if(s20pKind==="title")return "介面流量（"+s20pFlowMeta.value.device+"）";return s20pKind==="rx"?"RX 接收":"TX 發送"}return t(s20pLegacy)},l=q=>{',
    1,
    'traffic-metadata-and-label-helper',
  );

  // Upstream real-sample loader: fills missing slots with zero samples and
  // keeps at most `slots` items. When the backend supplies reviewed adapter
  // metadata (s20p dashboard adapter), show only the real samples (last 12)
  // and never invent zero history.
  const legacySamples = 'const N=z.data.result.slots||10;if(z.data.result.items.length<N){let F=z.data.result.items;for(;F.length<N;)F=[{downloadSpeed:0,endTime:0,startTime:0,uploadSpeed:0}].concat(F);n.value=F}else z.data.result.items.length>N?n.value=z.data.result.items.slice(N-z.data.result.items.length):n.value=z.data.result.items';
  traffic = replaceExact(
    traffic,
    legacySamples,
    's20pFlowMeta.value=z.data.result.dashboardAdapter||null;if(s20pFlowMeta.value)n.value=z.data.result.items.slice(-12);else{' + legacySamples + '}',
    1,
    'adapter-real-sample-history',
  );

  // The traffic store subscription delivers the same statistics result
  // (already sliced to the last 60 by the store) and pads missing slots
  // with zero samples. Gate it the same way as the polling loader.
  const subscriptionBefore = 'const _=fa("traffic",q=>{const z=Math.max(1,Math.min(60,q.slots||10)),N=q.items.slice(-z);n.value=[...Array.from({length:Math.max(0,z-N.length)},()=>({downloadSpeed:0,uploadSpeed:0,startTime:0,endTime:0})),...N]});';
  traffic = replaceExact(
    traffic,
    subscriptionBefore,
    'const _=fa("traffic",q=>{s20pFlowMeta.value=q.dashboardAdapter||null;if(s20pFlowMeta.value){n.value=q.items.slice(-12);return}const z=Math.max(1,Math.min(60,q.slots||10)),N=q.items.slice(-z);n.value=[...Array.from({length:Math.max(0,z-N.length)},()=>({downloadSpeed:0,uploadSpeed:0,startTime:0,endTime:0})),...N]});',
    1,
    'adapter-subscription-sample-history',
  );

  const labels = [
    ['t("下载")', 's20pFlowLabel("下载","rx")', 2, 'chart-rx-series'],
    ['t("上传")', 's20pFlowLabel("上传","tx")', 2, 'chart-tx-series'],
    ['o(t)("下载")', 's20pFlowLabel("下载","rx")', 1, 'legend-rx'],
    ['o(t)("上传")', 's20pFlowLabel("上传","tx")', 1, 'legend-tx'],
    ['o(t)("下载速度")', 's20pFlowLabel("下载速度","rx")', 1, 'speed-rx'],
    ['o(t)("上传速度")', 's20pFlowLabel("上传速度","tx")', 1, 'speed-tx'],
    ['o(t)("网络流量")', 's20pFlowLabel("网络流量","title")', 1, 'interface-traffic-title'],
  ];
  for (const [before, after, expected, name] of labels) {
    traffic = replaceExact(traffic, before, after, expected, name);
  }
  let code = source.slice(0, componentStart) + traffic + source.slice(end);
  // DNS read-only guard: the WAN/LAN DNS edit form submit handler. The
  // network store status carries the reviewed adapter metadata (see
  // ci/dashboard/luci/model/s20p_dashboard.lua); when it reports
  // dnsReadOnly, a WAN save must not apply. LAN edits stay allowed.
  const dnsAnchor = 'ne.Loading(t("配置中...")).Close(),l.next(c.value),p()';
  const dnsGuard = 'const s20pDnsStatus=os().status;if(s.name==="wan"&&s20pDnsStatus&&s20pDnsStatus.dashboardAdapter&&s20pDnsStatus.dashboardAdapter.dnsReadOnly===true){window.alert("旁路由 DNS 狀態僅供檢視，請至「網路 → 介面 → LAN」修改；此按鈕不會套用 WAN DNS 設定。");return}';
  code = replaceExact(code, dnsAnchor, dnsGuard + dnsAnchor, 1, 'dns-read-only-entry-guard');

  return {
    code,
    manifest: {
      purpose: 'Local QuickStart frontend candidate for explicit interface-RX/TX adapter metadata',
      source: { file: 'quickstart-app.js', sha256: actualHash, bytes: Buffer.byteLength(source) },
      output: { file: 'frontend-app.js', sha256: digest(code), bytes: Buffer.byteLength(code) },
      transforms,
    },
  };
}

module.exports = { build, transform, SOURCE_SHA256 };

if (require.main === module) {
  const sourcePath = process.argv[2] || path.join(__dirname, 'missing-input.js');
  const outputDir = process.argv[3] || __dirname;
  const result = build(fs.readFileSync(sourcePath, 'utf8'));
  fs.mkdirSync(outputDir, { recursive: true });
  fs.writeFileSync(path.join(outputDir, 'frontend-app.js'), result.code);
  fs.writeFileSync(path.join(outputDir, 'frontend-manifest.json'), JSON.stringify(result.manifest, null, 2) + '\n');
  process.stdout.write(JSON.stringify(result.manifest, null, 2) + '\n');
}
