// TypeScript declarations for proxyloom (Node.js >= 18, zero dependencies).

export type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: any };

export interface ServiceClientOptions {
  /** ProxyLoom state directory (default: PROXYLOOM_HOME, dotenv, then ~/.proxyloom). */
  home?: string;
  /** Tool HTTP API URL (default: PROXYLOOM_API_URL, service.json, then http://127.0.0.1:18788). */
  apiUrl?: string;
  /** Bearer token. Prefer env/.env/service.json; never commit tokens. */
  token?: string;
  /** Explicit dotenv file. Missing explicit file raises ToolError(config_error). */
  envFile?: string;
  /** HTTP timeout in milliseconds (default 30000). */
  timeoutMs?: number;
  /** HTTP timeout in seconds (alternative to timeoutMs). */
  timeout?: number;
}

export interface ServiceConfig {
  home: string;
  apiUrl: string;
  token: string | null;
  timeoutMs: number;
}

export class ToolError extends Error {
  code: string;
  details?: any;
  constructor(code: string, message?: string, details?: any);
  toJSON(): { error: { code: string; message: string; details?: any } };
}

export class ServiceClient {
  constructor(options?: ServiceClientOptions);
  readonly config: ServiceConfig;
  readonly timeoutMs: number;
  readonly apiUrl: string;
  readonly home: string;
  health(timeoutMs?: number): Promise<JsonObject>;
  isRunning(): Promise<boolean>;
  status(timeoutMs?: number): Promise<JsonObject>;
  listTools(timeoutMs?: number): Promise<JsonObject[]>;
  callTool(name: string, args?: JsonObject): Promise<JsonObject>;
  shutdown(timeoutMs?: number): Promise<JsonObject>;
}

export function resolveClientConfig(options?: ServiceClientOptions): ServiceConfig;
export function encodeSunnyArgs(value: any): any;

export type SessionInfo = JsonObject & {
  session_id: string;
  proxy_url: string;
  port: number;
};

export type SunnySessionInfo = JsonObject & {
  session_id: string;
  proxy_url: string;
  port: number;
  running: boolean;
  sdk_version: string;
  engine_version: string;
  script_supported: boolean;
  journal_path: string;
};

export type Flow = JsonObject & {
  id: string;
  kind?: 'http' | 'tunnel';
  status?: number | null;
  url?: string;
  method?: string;
  request?: JsonObject | null;
  response?: JsonObject | null;
};

export type SunnyEvent = JsonObject & {
  id: string;
  protocol: 'http' | 'websocket' | 'wss' | 'tcp' | 'udp' | 'script';
  event_type: string;
  event_code?: number;
  timestamp: string;
  held?: boolean;
  released?: boolean | null;
  hold_expired?: boolean;
};

export interface StartProxyOptions {
  host?: string;
  port?: number;
  https?: boolean;
  upstreamCaFile?: string;
  insecureUpstream?: boolean;
  maxBodyBytes?: number;
  maxMessageBytes?: number;
  maxFlows?: number;
  timeout?: number;
}

export interface FlowQueryOptions {
  sessionId?: string;
  file?: string;
  kind?: 'http' | 'tunnel';
  method?: string;
  host?: string;
  status?: number;
  path?: string;
  search?: string;
  replayOf?: string;
}

export interface ListFlowsOptions extends FlowQueryOptions {
  limit?: number;
}

export interface FlowsPageOptions extends FlowQueryOptions {
  limit?: number;
  full?: boolean;
}

export interface WaitForFlowOptions extends FlowQueryOptions {
  afterId?: string;
  timeout?: number;
}

export interface ReplayFlowOptions {
  sessionId?: string;
  file?: string;
  headers?: Record<string, string | null>;
  body?: string | Buffer | Uint8Array;
  timeout?: number;
}

export interface ExportFlowsOptions extends FlowQueryOptions {
  format?: 'json' | 'ndjson' | 'har';
  outputPath?: string;
  sessionId?: string;
  file?: string;
  limit?: number;
}

export interface StartSunnyOptions {
  port?: number;
  installCert?: boolean;
  setIeProxy?: boolean;
  randomJa3?: boolean;
  processNames?: string[];
  processPids?: number[];
  processAll?: boolean;
  driverMode?: 0 | 1 | 2;
  scriptCode?: string;
  proxyUrl?: string;
  proxyTimeout?: number;
  dnsServer?: string;
  outRouterIp?: string;
  mustTcp?: boolean;
  disableTcp?: boolean;
  disableUdp?: boolean;
  holdProtocols?: Array<'http' | 'websocket' | 'wss' | 'tcp' | 'udp'>;
  holdTimeoutMs?: number;
  maxEvents?: number;
  maxBodyBytes?: number;
}

export interface SunnyFilterOptions {
  sessionId?: string;
  protocol?: 'http' | 'websocket' | 'wss' | 'tcp' | 'udp' | 'script';
  eventType?: string;
  url?: string;
  method?: string;
  pid?: number;
  messageType?: string;
  search?: string;
  afterId?: string;
}

export interface SunnyEventsListOptions extends SunnyFilterOptions {
  limit?: number;
  full?: boolean;
}

export interface SunnyEventsWaitOptions extends SunnyFilterOptions {
  timeout?: number;
}

export interface SunnyEventsExportOptions extends SunnyFilterOptions {
  format?: 'json' | 'ndjson';
  outputPath?: string;
  limit?: number;
}

export interface SunnyObjectOptions {
  sessionId?: string;
  identifier?: string;
}

export interface SunnyCallOptions {
  sessionId?: string;
  eventId?: string;
  /** Object to operate on for event calls: event, request, or response. */
  objectName?: 'event' | 'request' | 'response';
  objectId?: string;
}

export interface SunnyCallSpec extends SunnyCallOptions {
  target: 'session' | 'event' | 'object' | 'tcp_tools' | 'udp_tools' | 'websocket_tools' | 'tools';
  method: string;
  args?: any[];
}

export class Workspace {
  constructor(options?: ServiceClientOptions);
  readonly service: ServiceClient;
  readonly apiUrl: string;
  readonly home: string;

  callTool(name: string, args?: JsonObject): Promise<JsonObject>;
  listTools(): Promise<JsonObject[]>;
  status(): Promise<JsonObject>;

  startProxy(options?: StartProxyOptions): Promise<SessionInfo>;
  listProxies(sessionId?: string): Promise<JsonObject>;
  stopProxy(sessionId?: string): Promise<SessionInfo>;

  listFlows(options?: ListFlowsOptions): Promise<Flow[]>;
  flowsPage(options?: FlowsPageOptions): Promise<JsonObject>;
  getFlow(flowId: string, options?: { sessionId?: string; file?: string }): Promise<Flow>;
  waitForFlow(options?: WaitForFlowOptions): Promise<Flow>;
  clearFlows(sessionId?: string): Promise<JsonObject>;
  replayFlow(flowId: string, options?: ReplayFlowOptions): Promise<Flow>;
  exportFlows(options?: ExportFlowsOptions): Promise<JsonObject>;
  caShow(): Promise<JsonObject>;
  caInit(): Promise<JsonObject>;

  startSunny(options?: StartSunnyOptions): Promise<SunnySessionInfo>;
  listSunny(sessionId?: string): Promise<JsonObject>;
  stopSunny(sessionId?: string): Promise<SunnySessionInfo>;
  sunnyCatalog(sessionId?: string): Promise<JsonObject>;
  sunnyEventsPage(options?: SunnyEventsListOptions): Promise<JsonObject>;
  listSunnyEvents(options?: SunnyEventsListOptions): Promise<SunnyEvent[]>;
  getSunnyEvent(eventId: string, options?: { sessionId?: string }): Promise<SunnyEvent>;
  waitForSunnyEvent(options?: SunnyEventsWaitOptions): Promise<SunnyEvent>;
  clearSunnyEvents(sessionId?: string): Promise<JsonObject>;
  exportSunnyEvents(options?: SunnyEventsExportOptions): Promise<JsonObject>;
  setSunnyScript(code: string, options?: { sessionId?: string; page?: string }): Promise<JsonObject>;
  releaseSunnyEvent(eventId: string, options?: { sessionId?: string }): Promise<JsonObject>;
  createSunnyObject(kind: 'cert_manager' | 'http_client' | 'queue', options?: SunnyObjectOptions): Promise<JsonObject>;
  releaseSunnyObject(objectId: string, options?: { sessionId?: string }): Promise<JsonObject>;
  callSunny(target: string, method: string, args?: any[], options?: SunnyCallOptions): Promise<any>;
  callSunny(spec: SunnyCallSpec): Promise<any>;
}

export default Workspace;
