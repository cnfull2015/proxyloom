'use strict';

/**
 * Zero-dependency Node.js thin SDK for the local ProxyLoom Tool HTTP API.
 * Requires Node.js >= 18 (global fetch/AbortController).
 */

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const DEFAULT_API_URL = 'http://127.0.0.1:18788';

class ToolError extends Error {
  constructor(code, message, details) {
    super(message || code);
    this.name = 'ToolError';
    this.code = String(code || 'tool_error');
    if (details !== undefined && details !== null) this.details = details;
  }

  toJSON() {
    const error = { code: this.code, message: this.message };
    if (this.details !== undefined && this.details !== null) error.details = this.details;
    return { error };
  }
}

function camelToSnake(name) {
  return name.replace(/[A-Z]/g, (ch) => '_' + ch.toLowerCase());
}

function option(options, name, fallback) {
  if (options && options[name] !== undefined) return options[name];
  const snake = camelToSnake(name);
  if (options && options[snake] !== undefined) return options[snake];
  return fallback;
}

function compact(payload) {
  const result = {};
  for (const [key, value] of Object.entries(payload || {})) {
    if (value !== undefined && value !== null) result[key] = value;
  }
  return result;
}

function absPath(value) {
  if (value === undefined || value === null) return undefined;
  return path.resolve(expandHome(String(value)));
}

function expandHome(value) {
  if (value === '~') return os.homedir();
  if (value.startsWith('~/') || value.startsWith('~\\')) return path.join(os.homedir(), value.slice(2));
  return value;
}

function parseDotEnv(file, required) {
  if (!fs.existsSync(file)) {
    if (required) throw new ToolError('config_error', `env file not found: ${file}`);
    return {};
  }
  let text;
  try {
    text = fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '');
  } catch (err) {
    throw new ToolError('config_error', `could not read env file ${file}: ${err.message}`);
  }
  const values = {};
  for (const rawLine of text.split(/\r?\n/)) {
    let line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    if (line.startsWith('export ')) line = line.slice(7).trimStart();
    const equals = line.indexOf('=');
    if (equals <= 0) continue;
    const key = line.slice(0, equals).trim();
    let value = line.slice(equals + 1).trim();
    if (!key) continue;
    if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
      const quote = value[0];
      value = value.slice(1, -1);
      if (quote === '"') value = value.replace(/\\n/g, '\n').replace(/\\r/g, '\r').replace(/\\t/g, '\t').replace(/\\"/g, '"').replace(/\\\\/g, '\\');
    } else {
      const hash = value.search(/\s#/);
      if (hash >= 0) value = value.slice(0, hash).trimEnd();
    }
    values[key] = value;
  }
  return values;
}

function normalizeApiUrl(value) {
  const normalized = String(value).trim().replace(/\/+$/, '');
  let parsed;
  try {
    parsed = new URL(normalized);
  } catch {
    throw new ToolError('config_error', `invalid ProxyLoom API URL: ${value}`);
  }
  if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.hostname) {
    throw new ToolError('config_error', `invalid ProxyLoom API URL: ${value}`);
  }
  return normalized;
}

function resolveClientConfig(options = {}) {
  const explicitEnvFile = options.envFile !== undefined && options.envFile !== null
    ? options.envFile
    : (process.env.PROXYLOOM_ENV_FILE || undefined);
  const dotenv = explicitEnvFile
    ? parseDotEnv(absPath(explicitEnvFile), true)
    : parseDotEnv(path.join(process.cwd(), '.env'), false);
  const setting = (name) => {
    if (process.env[name] !== undefined && process.env[name] !== '') return process.env[name];
    if (dotenv[name] !== undefined && dotenv[name] !== '') return dotenv[name];
    return undefined;
  };
  const rawHome = options.home || setting('PROXYLOOM_HOME');
  const home = rawHome ? path.resolve(expandHome(String(rawHome))) : path.resolve(os.homedir(), '.proxyloom');
  let state = {};
  try {
    const parsed = JSON.parse(fs.readFileSync(path.join(home, 'service.json'), 'utf8'));
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) state = parsed;
  } catch {
    state = {};
  }
  const envUrl = setting('PROXYLOOM_API_URL');
  const apiUrl = normalizeApiUrl(options.apiUrl || envUrl || state.api_url || DEFAULT_API_URL);
  const stateUrl = typeof state.api_url === 'string' ? normalizeApiUrl(state.api_url) : undefined;
  let token = options.token || setting('PROXYLOOM_TOKEN');
  if (!token && typeof state.token === 'string' && (!envUrl || (stateUrl && stateUrl === apiUrl))) {
    token = state.token;
  }
  if (!token) {
    try {
      const fileToken = fs.readFileSync(path.join(home, 'token'), 'utf8').trim();
      if (fileToken) token = fileToken;
    } catch {
      // Missing token is reported only for authenticated calls.
    }
  }
  let timeoutMs = 30000;
  if (typeof options.timeoutMs === 'number' && Number.isFinite(options.timeoutMs)) timeoutMs = options.timeoutMs;
  else if (typeof options.timeout === 'number' && Number.isFinite(options.timeout)) timeoutMs = options.timeout * 1000;
  return { home, apiUrl, token: token || null, timeoutMs };
}

class ServiceClient {
  constructor(options = {}) {
    this.config = resolveClientConfig(options);
    this.timeoutMs = Math.max(1, this.config.timeoutMs);
  }

  get apiUrl() {
    return this.config.apiUrl;
  }

  get home() {
    return this.config.home;
  }

  async _request(method, pathname, options = {}) {
    const auth = options.auth !== false;
    const timeoutMs = options.timeoutMs === undefined ? this.timeoutMs : Math.max(1, options.timeoutMs);
    const headers = { Accept: 'application/json' };
    if (auth) {
      if (!this.config.token) {
        throw new ToolError(
          'service_not_configured',
          'No ProxyLoom API token found. Start the local service (same home) or set PROXYLOOM_TOKEN/PROXYLOOM_API_URL in env/.env.'
        );
      }
      headers.Authorization = `Bearer ${this.config.token}`;
    }
    let body;
    if (options.body !== undefined && options.body !== null) {
      headers['Content-Type'] = 'application/json; charset=utf-8';
      body = JSON.stringify(options.body);
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    let response;
    try {
      response = await fetch(this.config.apiUrl + pathname, { method, headers, body, signal: controller.signal });
    } catch (err) {
      if (controller.signal.aborted) {
        throw new ToolError('service_unavailable', `request to ${this.config.apiUrl} timed out after ${timeoutMs} ms`);
      }
      throw new ToolError('service_unavailable', `cannot reach ProxyLoom service at ${this.config.apiUrl}: ${err && err.message ? err.message : err}`);
    } finally {
      clearTimeout(timer);
    }
    let text;
    try {
      text = await response.text();
    } catch (err) {
      throw new ToolError('service_unavailable', `could not read response from ${this.config.apiUrl}: ${err && err.message ? err.message : err}`);
    }
    let payload;
    try {
      payload = text ? JSON.parse(text) : {};
    } catch {
      throw new ToolError('invalid_response', 'ProxyLoom service returned invalid JSON');
    }
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      throw new ToolError('invalid_response', 'ProxyLoom service returned a non-object JSON response');
    }
    if (!response.ok) {
      const error = payload.error && typeof payload.error === 'object' ? payload.error : {};
      const code = error.code || (response.status === 401 ? 'unauthorized' : 'http_error');
      throw new ToolError(code, error.message || `ProxyLoom service returned HTTP ${response.status}`, error.details);
    }
    return payload;
  }

  async health(timeoutMs = 1500) {
    return this._request('GET', '/health', { auth: false, timeoutMs });
  }

  async isRunning() {
    try {
      const payload = await this.health(700);
      return payload.ok === true && payload.service === 'proxyloom';
    } catch {
      return false;
    }
  }

  async status(timeoutMs = 5000) {
    return this._request('GET', '/v1/status', { timeoutMs });
  }

  async listTools(timeoutMs = 5000) {
    const payload = await this._request('GET', '/v1/tools', { timeoutMs });
    if (!Array.isArray(payload.tools)) throw new ToolError('invalid_response', 'tools response is missing a tools array');
    return payload.tools;
  }

  async callTool(name, args = {}) {
    if (!args || typeof args !== 'object' || Array.isArray(args)) {
      throw new ToolError('invalid_arguments', 'tool arguments must be a JSON object');
    }
    let timeoutMs = this.timeoutMs;
    if (name === 'flows_wait' || name === 'flows_replay' || name === 'sunny_events_wait') {
      const defaultWait = name === 'flows_replay' ? this.timeoutMs / 1000 : 10;
      const expected = typeof args.timeout === 'number' && Number.isFinite(args.timeout) ? args.timeout : defaultWait;
      timeoutMs = Math.max(timeoutMs, expected * 1000 + 15000);
    }
    const payload = await this._request('POST', '/v1/tools/' + encodeURIComponent(name), { body: args, timeoutMs });
    if (payload.ok === true && payload.result && typeof payload.result === 'object' && !Array.isArray(payload.result)) {
      return payload.result;
    }
    if (payload.ok === false) {
      const error = payload.error && typeof payload.error === 'object' ? payload.error : {};
      throw new ToolError(error.code || 'tool_error', error.message || 'tool execution failed', error.details);
    }
    throw new ToolError('invalid_response', 'tool response is missing ok/result fields');
  }

  async shutdown(timeoutMs = 5000) {
    return this._request('POST', '/v1/shutdown', { body: {}, timeoutMs });
  }
}

function encodeSunnyArgs(value) {
  if (value === undefined || value === null) return value;
  if (typeof Buffer !== 'undefined' && Buffer.isBuffer(value)) {
    return { $bytes_base64: value.toString('base64') };
  }
  if (value instanceof ArrayBuffer) {
    return { $bytes_base64: Buffer.from(value).toString('base64') };
  }
  if (ArrayBuffer.isView(value)) {
    return { $bytes_base64: Buffer.from(value.buffer, value.byteOffset, value.byteLength).toString('base64') };
  }
  if (Array.isArray(value)) return value.map(encodeSunnyArgs);
  if (typeof value === 'object') {
    const result = {};
    for (const [key, item] of Object.entries(value)) {
      if (item !== undefined) result[key] = encodeSunnyArgs(item);
    }
    return result;
  }
  return value;
}

function sunnyFilters(options = {}) {
  return compact({
    protocol: option(options, 'protocol'),
    event_type: option(options, 'eventType'),
    url: option(options, 'url'),
    method: option(options, 'method'),
    pid: option(options, 'pid'),
    message_type: option(options, 'messageType'),
    search: option(options, 'search'),
    after_id: option(options, 'afterId'),
  });
}

function flowFilters(options = {}) {
  return compact({
    kind: option(options, 'kind'),
    method: option(options, 'method'),
    host: option(options, 'host'),
    status: option(options, 'status'),
    path: option(options, 'path'),
    search: option(options, 'search'),
    replay_of: option(options, 'replayOf'),
  });
}

class Workspace {
  constructor(options = {}) {
    this.service = new ServiceClient(options);
  }

  get apiUrl() {
    return this.service.apiUrl;
  }

  get home() {
    return this.service.home;
  }

  // Generic layer -----------------------------------------------------
  async callTool(name, args = {}) {
    return this.service.callTool(name, args);
  }

  async listTools() {
    return this.service.listTools();
  }

  async status() {
    return this.service.status();
  }

  // Proxy sessions -----------------------------------------------------
  async startProxy(options = {}) {
    const args = compact({
      host: option(options, 'host', '127.0.0.1'),
      port: option(options, 'port', 0),
      https: option(options, 'https', false),
      upstream_ca_file: absPath(option(options, 'upstreamCaFile')),
      insecure_upstream: option(options, 'insecureUpstream'),
      max_body_bytes: option(options, 'maxBodyBytes'),
      max_message_bytes: option(options, 'maxMessageBytes'),
      max_flows: option(options, 'maxFlows'),
      timeout: option(options, 'timeout'),
    });
    return (await this.callTool('proxy_start', args)).session;
  }

  async listProxies(sessionId) {
    return this.callTool('proxy_list', compact({ session_id: sessionId }));
  }

  async stopProxy(sessionId) {
    return (await this.callTool('proxy_stop', compact({ session_id: sessionId }))).session;
  }

  // Flows --------------------------------------------------------------
  async listFlows(options = {}) {
    const page = await this.flowsPage({ ...options, limit: option(options, 'limit', 1000), full: true });
    return page.flows;
  }

  async flowsPage(options = {}) {
    const args = compact({
      session_id: option(options, 'sessionId'),
      file: absPath(option(options, 'file')),
      limit: option(options, 'limit', 20),
      full: option(options, 'full', false),
      ...flowFilters(options),
    });
    return this.callTool('flows_list', args);
  }

  async getFlow(flowId, options = {}) {
    const args = compact({
      flow_id: flowId,
      session_id: option(options, 'sessionId'),
      file: absPath(option(options, 'file')),
    });
    return (await this.callTool('flows_get', args)).flow;
  }

  async waitForFlow(options = {}) {
    const args = compact({
      session_id: option(options, 'sessionId'),
      after_id: option(options, 'afterId'),
      timeout: option(options, 'timeout', 10),
      ...flowFilters(options),
    });
    return (await this.callTool('flows_wait', args)).flow;
  }

  async clearFlows(sessionId) {
    return this.callTool('flows_clear', compact({ session_id: sessionId }));
  }

  async replayFlow(flowId, options = {}) {
    const args = compact({
      flow_id: flowId,
      session_id: option(options, 'sessionId'),
      file: absPath(option(options, 'file')),
      headers: option(options, 'headers'),
      timeout: option(options, 'timeout'),
    });
    const body = options.body;
    if (body !== undefined && body !== null) {
      if (typeof body === 'string') args.body_text = body;
      else if (typeof Buffer !== 'undefined' && Buffer.isBuffer(body)) args.body_base64 = body.toString('base64');
      else if (body instanceof Uint8Array) args.body_base64 = Buffer.from(body).toString('base64');
      else throw new TypeError('body must be a string, Buffer, Uint8Array, or undefined');
    }
    return (await this.callTool('flows_replay', args)).flow;
  }

  async exportFlows(options = {}) {
    const args = compact({
      session_id: option(options, 'sessionId'),
      file: absPath(option(options, 'file')),
      format: option(options, 'format', 'json'),
      output_path: absPath(option(options, 'outputPath')),
      limit: option(options, 'limit', 5000),
      ...flowFilters(options),
    });
    return this.callTool('flows_export', args);
  }

  async caShow() {
    return this.callTool('ca_show', {});
  }

  async caInit() {
    return this.callTool('ca_init', {});
  }

  // SunnyNet Full ------------------------------------------------------
  async startSunny(options = {}) {
    const args = compact({
      port: option(options, 'port', 0),
      install_cert: option(options, 'installCert', false),
      set_ie_proxy: option(options, 'setIeProxy', false),
      random_ja3: option(options, 'randomJa3', false),
      process_names: option(options, 'processNames'),
      process_pids: option(options, 'processPids'),
      process_all: option(options, 'processAll', false),
      driver_mode: option(options, 'driverMode'),
      script_code: option(options, 'scriptCode'),
      proxy_url: option(options, 'proxyUrl'),
      proxy_timeout: option(options, 'proxyTimeout', 30),
      dns_server: option(options, 'dnsServer'),
      out_router_ip: option(options, 'outRouterIp'),
      must_tcp: option(options, 'mustTcp'),
      disable_tcp: option(options, 'disableTcp', false),
      disable_udp: option(options, 'disableUdp', false),
      hold_protocols: option(options, 'holdProtocols'),
      hold_timeout_ms: option(options, 'holdTimeoutMs', 5000),
      max_events: option(options, 'maxEvents', 5000),
      max_body_bytes: option(options, 'maxBodyBytes'),
    });
    return (await this.callTool('sunny_start', args)).session;
  }

  async listSunny(sessionId) {
    return this.callTool('sunny_list', compact({ session_id: sessionId }));
  }

  async stopSunny(sessionId) {
    return (await this.callTool('sunny_stop', compact({ session_id: sessionId }))).session;
  }

  async sunnyCatalog(sessionId) {
    return this.callTool('sunny_catalog', compact({ session_id: sessionId }));
  }

  async sunnyEventsPage(options = {}) {
    const args = compact({
      session_id: option(options, 'sessionId'),
      limit: option(options, 'limit', 50),
      full: option(options, 'full', false),
      ...sunnyFilters(options),
    });
    return this.callTool('sunny_events_list', args);
  }

  async listSunnyEvents(options = {}) {
    const page = await this.sunnyEventsPage({ ...options, limit: option(options, 'limit', 1000), full: true });
    return page.events;
  }

  async getSunnyEvent(eventId, options = {}) {
    return (await this.callTool('sunny_event_get', compact({ session_id: option(options, 'sessionId'), event_id: eventId }))).event;
  }

  async waitForSunnyEvent(options = {}) {
    const args = compact({
      session_id: option(options, 'sessionId'),
      timeout: option(options, 'timeout', 10),
      ...sunnyFilters(options),
    });
    return (await this.callTool('sunny_events_wait', args)).event;
  }

  async clearSunnyEvents(sessionId) {
    return this.callTool('sunny_events_clear', compact({ session_id: sessionId }));
  }

  async exportSunnyEvents(options = {}) {
    const args = compact({
      session_id: option(options, 'sessionId'),
      format: option(options, 'format', 'json'),
      output_path: absPath(option(options, 'outputPath')),
      limit: option(options, 'limit', 5000),
      ...sunnyFilters(options),
    });
    return this.callTool('sunny_events_export', args);
  }

  async setSunnyScript(code, options = {}) {
    if (typeof code !== 'string') throw new TypeError('code must be a string');
    return this.callTool('sunny_script_set', compact({
      session_id: option(options, 'sessionId'),
      code,
      page: option(options, 'page'),
    }));
  }

  async releaseSunnyEvent(eventId, options = {}) {
    return this.callTool('sunny_event_release', compact({ session_id: option(options, 'sessionId'), event_id: eventId }));
  }

  async createSunnyObject(kind, options = {}) {
    return this.callTool('sunny_object_create', compact({
      session_id: option(options, 'sessionId'),
      kind,
      identifier: option(options, 'identifier'),
    }));
  }

  async releaseSunnyObject(objectId, options = {}) {
    return this.callTool('sunny_object_release', compact({ session_id: option(options, 'sessionId'), object_id: objectId }));
  }

  /**
   * Call any public official SunnyNet Python SDK method through sunny_call.
   * Signatures:
   *   callSunny(target, method, args?, options?)
   *   callSunny({ target, method, args?, sessionId?, eventId?, objectName?, objectId? })
   * Buffer/Uint8Array/ArrayBuffer arguments are automatically tagged as $bytes_base64.
   */
  async callSunny(target, method, args = [], options = {}) {
    if (target && typeof target === 'object') {
      const spec = target;
      target = spec.target;
      method = spec.method;
      args = spec.args === undefined ? [] : spec.args;
      options = spec;
    }
    if (!Array.isArray(args)) throw new TypeError('args must be an array of positional arguments');
    const payload = compact({
      session_id: option(options, 'sessionId'),
      target,
      method,
      args: encodeSunnyArgs(args),
      event_id: option(options, 'eventId'),
      object: option(options, 'objectName', 'event'),
      object_id: option(options, 'objectId'),
    });
    return (await this.callTool('sunny_call', payload)).result;
  }
}

module.exports = {
  Workspace,
  ServiceClient,
  ToolError,
  encodeSunnyArgs,
  resolveClientConfig,
};
