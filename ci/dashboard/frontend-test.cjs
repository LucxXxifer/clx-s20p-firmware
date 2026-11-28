'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const sourcePath = path.join(__dirname, 'tests', 'frontend-fixture.js');
const builderPath = path.join(__dirname, 'frontend-build.cjs');
const source = fs.readFileSync(sourcePath, 'utf8');

function candidate() {
  assert.ok(fs.existsSync(builderPath), 'frontend candidate generator must exist');
  return require(builderPath).transform(source);
}

function runGenerator(_self, _args, body) {
  const generator = body();
  let step = generator.next();
  while (!step.done) step = generator.next(step.value);
  return step.value;
}

function dnsContext(name, status) {
  const events = [];
  const { code } = candidate();
  const begin = code.indexOf('l=s,u=x(!1),c=x(l.inface),r=()=>B(');
  const end = code.indexOf(';return(v,h)=>', begin);
  assert.ok(begin >= 0 && end > begin, 'DNS form submit must remain uniquely extractable');
  const context = {
    s: {
      name,
      inface: { name },
      next: value => events.push(['next', value]),
      Close: () => events.push(['close']),
    },
    x: value => ({ value }),
    B: runGenerator,
    ne: { Loading: () => ({ Close: () => events.push(['loading-close']) }) },
    t: value => value,
    os: () => ({ status }),
    window: { alert: value => events.push(['alert', value]) },
  };
  vm.runInNewContext(code.slice(begin, end) + '; globalThis.submit = r;', context);
  return { events, submit: () => context.submit() };
}

function trafficContext() {
  const { code } = candidate();
  const begin = code.indexOf('X({__name:"NetworkFlow",setup(');
  const end = code.indexOf('}}),qu=le(zu,', begin) + 3;
  assert.ok(begin >= 0 && end > begin, 'traffic component must remain uniquely extractable');
  const component = code.slice(begin, end);
  const setupBegin = component.indexOf('const n=x(),');
  const setupEnd = component.indexOf(',l=', setupBegin);
  const loaderBegin = component.indexOf('const v=()=>B(');
  const loaderEnd = component.indexOf(',h=Fn.dateForm', loaderBegin);
  const subBegin = component.indexOf('const _=fa("traffic"');
  const subEnd = component.indexOf('function D(){', subBegin);
  assert.ok(setupBegin >= 0 && setupEnd > setupBegin && loaderEnd > loaderBegin && subEnd > subBegin);
  let subCallback = null;
  const context = {
    x: value => ({ value }),
    t: value => `translated:${value}`,
    nextResponse: null,
    we: { Network: { Statistics: { GET: () => context.nextResponse } } },
    B: runGenerator,
    fa: (_channel, cb) => { subCallback = cb; return true; },
    console: { log: err => { throw err; } },
  };
  vm.runInNewContext(
    component.slice(setupBegin, setupEnd) + ';' + component.slice(loaderBegin, loaderEnd) + ';' +
      component.slice(subBegin, subEnd) +
      '; globalThis.readFlow = v; globalThis.samples = n; globalThis.label = s20pFlowLabel;',
    context,
  );
  const load = (items, metadata, slots) => {
    context.nextResponse = { data: { result: { items, slots, ...(metadata ? { dashboardAdapter: metadata } : {}) } } };
    context.readFlow();
    return context.samples.value;
  };
  const subscribe = (items, metadata, slots) => {
    assert.ok(subCallback, 'traffic subscription must be registered');
    subCallback({ items, slots, ...(metadata ? { dashboardAdapter: metadata } : {}) });
    return context.samples.value;
  };
  return { load, subscribe, label: context.label, component };
}

const metadata = { device: 'br-lan', measurement: 'interface-rx-tx', dnsReadOnly: true };

test('build uses a pinned source with bounded transformations and checksums', () => {
  const result = candidate();
  assert.match(result.manifest.source.sha256, /^[a-f0-9]{64}$/);
  assert.match(result.manifest.output.sha256, /^[a-f0-9]{64}$/);
  assert.equal(result.manifest.transforms.reduce((sum, item) => sum + item.matches, 0), 13);
  assert.equal(result.manifest.transforms.length, 11);
  assert.throws(() => require(builderPath).build(source + ' '), /source SHA256 mismatch/);
});

test('DNS read-only adapter blocks the WAN save before any apply', () => {
  const { events, submit } = dnsContext('wan', { dashboardAdapter: metadata });
  submit();
  assert.deepEqual(events.map(event => event[0]), ['alert']);
  assert.match(events[0][1], /LAN/);
});

test('DNS legacy backend still applies its WAN save', () => {
  const { events, submit } = dnsContext('wan', {});
  submit();
  assert.deepEqual(events.map(event => event[0]), ['loading-close', 'next', 'close']);
});

test('DNS explicit false does not block a normal writable backend', () => {
  const { events, submit } = dnsContext('wan', { dashboardAdapter: { dnsReadOnly: false } });
  submit();
  assert.equal(events.some(event => event[0] === 'next'), true);
  assert.equal(events.some(event => event[0] === 'alert'), false);
});

test('DNS read-only adapter does not block a LAN save', () => {
  const { events, submit } = dnsContext('lan', { dashboardAdapter: metadata });
  submit();
  assert.equal(events.some(event => event[0] === 'next'), true);
  assert.equal(events.some(event => event[0] === 'alert'), false);
});

test('adapter keeps one real sample without invented zero history', () => {
  const { load, label } = trafficContext();
  const item = { downloadSpeed: 9, uploadSpeed: 4, startTime: 10, endTime: 11 };
  const samples = load([item], metadata, 10);
  assert.equal(samples.length, 1);
  assert.equal(samples[0], item);
  assert.equal(label('網絡流量', 'title'), '介面流量（br-lan）');
  assert.equal(label('下載', 'rx'), 'RX 接收');
  assert.equal(label('上傳', 'tx'), 'TX 發送');
});

test('adapter retains last twelve actual samples and supports an empty history', () => {
  const { load } = trafficContext();
  const items = Array.from({ length: 20 }, (_, index) => ({ startTime: index + 1 }));
  const samples = load(items, metadata, 999);
  assert.equal(samples.length, 12);
  assert.equal(samples[0], items[8]);
  assert.equal(samples[11], items[19]);
  assert.equal(load([], metadata, 10).length, 0);
});

test('legacy statistics keep original padding and translated labels', () => {
  const { load, label } = trafficContext();
  const item = { downloadSpeed: 9, uploadSpeed: 4, startTime: 10, endTime: 11 };
  const samples = load([item], null, 10);
  assert.equal(samples.length, 10);
  assert.equal(samples[0].startTime, 0);
  assert.equal(samples[9], item);
  assert.equal(label('網絡流量', 'title'), 'translated:網絡流量');
  assert.equal(label('下載', 'rx'), 'translated:下載');
});

test('adapter metadata is reset when a later response comes from a normal backend', () => {
  const { load, label } = trafficContext();
  load([{ startTime: 1 }], metadata, 10);
  assert.equal(label('下載', 'rx'), 'RX 接收');
  load([{ startTime: 2 }], null, 3);
  assert.equal(label('下載', 'rx'), 'translated:下載');
});

test('traffic subscription keeps real samples without invented zero history', () => {
  const { subscribe, label } = trafficContext();
  const item = { downloadSpeed: 9, uploadSpeed: 4, startTime: 10, endTime: 11 };
  const samples = subscribe([item], metadata, 10);
  assert.equal(samples.length, 1);
  assert.equal(samples[0], item);
  assert.equal(label('下載', 'rx'), 'RX 接收');
});

test('traffic subscription pads legacy statistics and resets metadata', () => {
  const { subscribe, label } = trafficContext();
  const item = { downloadSpeed: 9, uploadSpeed: 4, startTime: 10, endTime: 11 };
  const samples = subscribe([item], null, 10);
  assert.equal(samples.length, 10);
  assert.equal(samples[0].startTime, 0);
  assert.equal(samples[9], item);
  subscribe([{ startTime: 1 }], metadata, 10);
  assert.equal(label('下載', 'rx'), 'RX 接收');
  subscribe([{ startTime: 2 }], null, 3);
  assert.equal(label('下載', 'rx'), 'translated:下載');
});

test('all chart, legend and speed labels use metadata-gated RX/TX wording', () => {
  const { component } = trafficContext();
  assert.equal((component.match(/s20pFlowLabel\([^)]*,"rx"\)/g) || []).length, 4);
  assert.equal((component.match(/s20pFlowLabel\([^)]*,"tx"\)/g) || []).length, 4);
  assert.equal((component.match(/s20pFlowLabel\([^)]*,"title"\)/g) || []).length, 1);
});
