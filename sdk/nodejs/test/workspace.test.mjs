import assert from 'node:assert/strict';
import http from 'node:http';
import { createRequire } from 'node:module';
import { Workspace, ServiceClient, ToolError } from '../index.js';

const home = process.env.PROXYLOOM_HOME;
const upstream = process.env.PROXYLOOM_TEST_UPSTREAM;
assert.ok(home, 'PROXYLOOM_HOME is required');
assert.ok(upstream, 'PROXYLOOM_TEST_UPSTREAM is required');
const expectSunny = process.env.PROXYLOOM_EXPECT_SUNNY === '1';

const require = createRequire(import.meta.url);
const cjs = require('../index.cjs');
assert.equal(cjs.Workspace, Workspace, 'ESM and CommonJS exports must share the same class');

function httpViaProxy(proxyUrl, targetUrl, { method = 'GET', body } = {}) {
  const proxy = new URL(proxyUrl);
  const target = new URL(targetUrl);
  return new Promise((resolve, reject) => {
    const headers = { Host: target.host };
    let payload;
    if (body !== undefined) {
      payload = Buffer.from(body);
      headers['Content-Type'] = 'text/plain';
      headers['Content-Length'] = String(payload.length);
    }
    const request = http.request({
      hostname: proxy.hostname,
      port: Number(proxy.port),
      path: target.href,
      method,
      headers,
    }, (response) => {
      const chunks = [];
      response.on('data', (chunk) => chunks.push(chunk));
      response.on('end', () => resolve({ status: response.statusCode, headers: response.headers, body: Buffer.concat(chunks) }));
    });
    request.on('error', reject);
    request.end(payload);
  });
}

const ws = new Workspace({ home });
assert.equal(ws.home, require('node:path').resolve(home));
assert.equal(typeof ws.apiUrl, 'string');
assert.equal(await ws.service.isRunning(), true, 'service must be running');
const health = await ws.service.health();
assert.equal(health.ok, true);
assert.equal(health.service, 'proxyloom');
const tools = await ws.listTools();
assert.equal(tools.length, 25);
assert.ok(tools.some((tool) => tool.name === 'sunny_call'));
await assert.rejects(() => ws.callTool('not_a_real_tool', {}), (err) => err instanceof ToolError && err.code === 'unknown_tool');

let proxy;
try {
  proxy = await ws.startProxy({ port: 0 });
  assert.ok(proxy.session_id.startsWith('ps_'));
  const got = await httpViaProxy(proxy.proxy_url, upstream, { method: 'POST', body: 'node-body' });
  assert.equal(got.status, 200);
  assert.equal(JSON.parse(got.body.toString()).body_text, 'node-body');
  const flow = await ws.waitForFlow({ sessionId: proxy.session_id, afterId: 'f_000000', method: 'POST', timeout: 5 });
  assert.equal(flow.method, 'POST');
  assert.equal(flow.status, 200);
  assert.equal(flow.request.body_text, 'node-body');
  assert.equal(flow.response.body_json.body_text, 'node-body');
  const fetched = await ws.getFlow(flow.id, { sessionId: proxy.session_id });
  assert.equal(fetched.id, flow.id);
  const page = await ws.flowsPage({ sessionId: proxy.session_id, limit: 10 });
  assert.equal(page.total, 1);
  const replayed = await ws.replayFlow(flow.id, { sessionId: proxy.session_id, body: 'node-replay' });
  assert.equal(replayed.replay_of, flow.id);
  assert.equal(replayed.status, 200);
  assert.equal(replayed.response.body_json.body_text, 'node-replay');
  const exported = await ws.exportFlows({ sessionId: proxy.session_id, format: 'json', limit: 10 });
  assert.equal(exported.count, 2);
  assert.equal(JSON.parse(exported.content).flows.length, 2);
  await ws.caInit();
  assert.equal((await ws.caShow()).exists, true);
} finally {
  if (proxy) await ws.stopProxy(proxy.session_id);
}

let sunny;
const catalog = await ws.sunnyCatalog();
if (!catalog.available) {
  if (expectSunny) assert.fail('SunnyNet Full should be available on this platform');
  console.log('SUNNY_SKIPPED');
} else {
  try {
    sunny = await ws.startSunny({ port: 0, maxEvents: 100 });
    assert.ok(sunny.session_id.startsWith('ss_'));
    assert.equal(sunny.sdk_version, '1.5.2');
    assert.equal(sunny.script_supported, true);
    const got = await httpViaProxy(sunny.proxy_url, upstream, { method: 'GET' });
    assert.equal(got.status, 200);
    const event = await ws.waitForSunnyEvent({ sessionId: sunny.session_id, eventType: 'response', afterId: 'se_000000', timeout: 5 });
    assert.equal(event.protocol, 'http');
    assert.equal(event.event_type, 'response');
    assert.equal(event.status, 200);
    const fetchedEvent = await ws.getSunnyEvent(event.id, { sessionId: sunny.session_id });
    assert.equal(fetchedEvent.id, event.id);
    const all = await ws.listSunnyEvents({ sessionId: sunny.session_id, protocol: 'http', limit: 20 });
    assert.ok(all.length >= 2);
    const page = await ws.sunnyEventsPage({ sessionId: sunny.session_id, eventType: 'request', full: false });
    assert.equal(page.events[0].protocol, 'http');
    const exported = await ws.exportSunnyEvents({ sessionId: sunny.session_id, format: 'json', limit: 20 });
    assert.equal(JSON.parse(exported.content).sdk_version, '1.5.2');
    assert.equal(JSON.parse(exported.content).events.length, all.length);
    const liveCatalog = await ws.sunnyCatalog(sunny.session_id);
    assert.equal(liveCatalog.classes.session.methods.length, 38);
    assert.equal(liveCatalog.script_supported, true);
    const script = await ws.setSunnyScript('// node SDK script test\n', { sessionId: sunny.session_id });
    assert.equal(script.supported, true);
    const compressed = await ws.callSunny('tools', 'GzipCompress', [Buffer.from('node gzip')], { sessionId: sunny.session_id });
    assert.equal(typeof compressed.$bytes_base64, 'string');
    const restored = await ws.callSunny({
      target: 'tools', method: 'GzipUnCompress', args: [compressed], sessionId: sunny.session_id,
    });
    assert.equal(restored.text, 'node gzip');
    const cert = await ws.createSunnyObject('cert_manager', { sessionId: sunny.session_id });
    assert.ok(cert.object_id.startsWith('so_'));
    assert.equal(await ws.callSunny('object', 'context', [], { sessionId: sunny.session_id, objectId: cert.object_id }) > 0, true);
    assert.equal((await ws.releaseSunnyObject(cert.object_id, { sessionId: sunny.session_id })).released, true);
    await ws.releaseSunnyEvent('se_999999', { sessionId: sunny.session_id }).catch((err) => {
      assert.ok(err instanceof ToolError && err.code === 'event_not_found');
    });
  } finally {
    if (sunny) {
      const stopped = await ws.stopSunny(sunny.session_id);
      assert.equal(stopped.running, false);
    }
  }
  console.log('SUNNY_OK');
}

assert.ok(new ServiceClient({ home }).apiUrl);
console.log('NODE_SDK_OK');
