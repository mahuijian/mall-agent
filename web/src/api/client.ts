import {
  AfterSalesErrorEvent,
  AfterSalesStepProgressEvent,
  AfterSalesStreamEndEvent,
  AfterSalesStreamRequest,
  AfterSalesTokenDeltaEvent,
  ApiCallResult,
  ApiClientError,
  ApiResponse,
  CreateSessionData,
  CreateSessionRequest,
  DeleteSessionData,
  GraphDoneEvent,
  GraphInterruptEvent,
  GraphPendingApprovalRow,
  GraphResumeRunRequest,
  GraphRunStatusData,
  GraphStreamRunRequest,
  GraphToolResultEvent,
  HealthzResponse,
  HybridIngestData,
  HybridIngestRequest,
  ListSessionsParams,
  MallGraphApproveRequest,
  MallGraphChatRequest,
  MallGraphDoneEvent,
  MallGraphInterruptEvent,
  MallGraphNodeCompletedEvent,
  MallGraphTokenEvent,
  MallGraphToolResultEvent,
  McpServerCreateRequest,
  McpServerData,
  McpServerListData,
  McpServerListParams,
  McpServerTestData,
  McpServerUpdateRequest,
  RagChatRequest,
  RagCitationsEvent,
  RagDeltaEvent,
  RagDoneEvent,
  RagErrorEvent,
  RagRewriteEvent,
  SendMessageData,
  SendMessageRequest,
  SessionDetailData,
  SessionListData,
} from '../types/api';

export const AUTH_TOKEN_STORAGE_KEY = 'mall_agent_auth_token';

export function getAuthHeaders(): Record<string, string> {
  if (typeof window === 'undefined') return {};
  const raw = (localStorage.getItem(AUTH_TOKEN_STORAGE_KEY) || '').trim();
  if (!raw) return {};
  const token = raw.replace(/^Bearer\s+/i, '').trim();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function makeRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID().replace(/-/g, '');
  }
  return `${Date.now().toString(16)}${Math.random().toString(16).slice(2, 10)}`;
}

async function parseErrorFromResponse(res: Response, fallbackReqId: string): Promise<ApiClientError> {
  const headerReqId = res.headers.get('X-Request-Id') || fallbackReqId;
  let code = res.status;
  let message = `请求失败 (HTTP ${res.status})`;
  let requestId: string | null = headerReqId;
  let detail: string | null = null;

  try {
    const json = (await res.json()) as Partial<ApiResponse<unknown>> & { detail?: unknown };
    if (typeof json.code === 'number') {
      code = json.code;
    }
    if (typeof json.message === 'string' && json.message.trim()) {
      message = json.message;
    } else if (typeof json.detail === 'string' && json.detail.trim()) {
      message = json.detail;
    }
    if (json.request_id) {
      requestId = json.request_id;
    }
    if (typeof json.detail === 'string') {
      detail = json.detail;
    } else if (Array.isArray(json.detail)) {
      detail = JSON.stringify(json.detail);
    }
  } catch {
    try {
      const text = await res.text();
      if (text) detail = text.slice(0, 300);
    } catch {
      // ignore
    }
  }

  return new ApiClientError({
    message,
    code,
    httpStatus: res.status,
    requestId,
    detail,
  });
}

async function requestEnvelope<T>(
  path: string,
  options: RequestInit & { userId?: number; allowNullData?: boolean } = {},
): Promise<ApiCallResult<T>> {
  const { userId, allowNullData = false, headers: customHeaders, ...rest } = options;
  const clientReqId = makeRequestId();
  const headers = new Headers(customHeaders);

  headers.set('Accept', 'application/json');
  headers.set('X-Request-Id', clientReqId);
  const authHeaders = getAuthHeaders();
  if (authHeaders.Authorization && !headers.has('Authorization')) {
    headers.set('Authorization', authHeaders.Authorization);
  }
  if (rest.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  if (typeof userId === 'number') {
    headers.set('X-User-Id', String(userId));
  }

  const t0 = performance.now();
  let res: Response;
  try {
    res = await fetch(path, {
      ...rest,
      headers,
    });
  } catch (err) {
    throw new ApiClientError({
      message: '无法连接 FastAPI 后端服务，请确认 uvicorn 已启动',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }
  const durationMs = Math.round(performance.now() - t0);

  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }

  const headerReqId = res.headers.get('X-Request-Id') || clientReqId;
  const payload = (await res.json()) as ApiResponse<T>;

  if (payload.code !== 0 || (!allowNullData && (payload.data === null || payload.data === undefined))) {
    throw new ApiClientError({
      message: payload.message || '业务返回异常',
      code: payload.code ?? -1,
      httpStatus: res.status,
      requestId: payload.request_id || headerReqId,
      detail: payload.detail ?? null,
    });
  }

  return {
    data: payload.data as T,
    requestId: payload.request_id || headerReqId,
    durationMs,
  };
}

/* ==================== 运维健康检查 ==================== */

export async function checkHealth(): Promise<ApiCallResult<HealthzResponse>> {
  const clientReqId = makeRequestId();
  const t0 = performance.now();
  let res: Response;
  try {
    res = await fetch('/healthz', {
      method: 'GET',
      headers: {
        Accept: 'application/json',
        'X-Request-Id': clientReqId,
      },
    });
  } catch (err) {
    throw new ApiClientError({
      message: '服务离线',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }
  const durationMs = Math.round(performance.now() - t0);
  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }
  const data = (await res.json()) as HealthzResponse;
  return {
    data,
    requestId: res.headers.get('X-Request-Id') || clientReqId,
    durationMs,
  };
}

/* ==================== 订单智能客服 (/api/v1/chat) ==================== */

export async function createChatSession(
  userId: number,
  body: CreateSessionRequest,
): Promise<ApiCallResult<CreateSessionData>> {
  return requestEnvelope<CreateSessionData>('/api/v1/chat/sessions', {
    method: 'POST',
    userId,
    body: JSON.stringify(body),
  });
}

export async function listChatSessions(
  userId: number,
  params: ListSessionsParams = {},
): Promise<ApiCallResult<SessionListData>> {
  const qs = new URLSearchParams();
  if (typeof params.page === 'number') {
    qs.set('page', String(params.page));
  }
  if (typeof params.page_size === 'number') {
    qs.set('page_size', String(params.page_size));
  }
  if (params.status && params.status.trim()) {
    qs.set('status', params.status.trim());
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return requestEnvelope<SessionListData>(`/api/v1/chat/sessions${suffix}`, {
    method: 'GET',
    userId,
  });
}

export async function sendChatMessage(
  userId: number,
  sessionId: string,
  body: SendMessageRequest,
): Promise<ApiCallResult<SendMessageData>> {
  return requestEnvelope<SendMessageData>(
    `/api/v1/chat/sessions/${encodeURIComponent(sessionId)}/messages`,
    {
      method: 'POST',
      userId,
      body: JSON.stringify(body),
    },
  );
}

export async function getChatSessionDetail(
  userId: number,
  sessionId: string,
): Promise<ApiCallResult<SessionDetailData>> {
  return requestEnvelope<SessionDetailData>(
    `/api/v1/chat/sessions/${encodeURIComponent(sessionId)}`,
    {
      method: 'GET',
      userId,
    },
  );
}

export async function deleteChatSession(
  userId: number,
  sessionId: string,
): Promise<ApiCallResult<DeleteSessionData>> {
  return requestEnvelope<DeleteSessionData>(
    `/api/v1/chat/sessions/${encodeURIComponent(sessionId)}`,
    {
      method: 'DELETE',
      userId,
    },
  );
}

/* ==================== 知识库管理与流式 RAG (/api/v1/rag) ==================== */

export async function triggerHybridIngest(
  body?: HybridIngestRequest,
): Promise<ApiCallResult<HybridIngestData>> {
  const tenant = body?.tenant?.trim() || '8888';
  return requestEnvelope<HybridIngestData>('/api/v1/rag/hybrid-ingest', {
    method: 'POST',
    body: JSON.stringify({ tenant }),
  });
}

export interface RagStreamHandlers {
  onOpen?: (meta: { requestId: string | null }) => void;
  onRewrite?: (ev: RagRewriteEvent) => void;
  onCitations?: (ev: RagCitationsEvent) => void;
  onDelta?: (ev: RagDeltaEvent) => void;
  onDone?: (ev: RagDoneEvent, durationMs: number) => void;
  onError?: (ev: RagErrorEvent) => void;
}

export async function streamRagAsk(
  body: RagChatRequest,
  handlers: RagStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const clientReqId = makeRequestId();
  const t0 = performance.now();

  let res: Response;
  try {
    res = await fetch('/api/v1/rag/ask/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        'X-Request-Id': clientReqId,
        ...getAuthHeaders(),
      },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (signal?.aborted) return;
    throw new ApiClientError({
      message: '无法连接到流式 RAG 接口，请确认后端服务已启动',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }

  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }

  const requestId = res.headers.get('X-Request-Id') || clientReqId;
  handlers.onOpen?.({ requestId });

  if (!res.body) {
    throw new ApiClientError({
      message: '浏览器不支持 ReadableStream 流式读取',
      code: -1,
      httpStatus: 500,
      requestId,
    });
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchFrame = (rawFrame: string) => {
    const lines = rawFrame.split(/\r?\n/);
    let eventName = 'message';
    const dataLines: string[] = [];

    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return;
    const rawData = dataLines.join('\n');

    try {
      const parsed = JSON.parse(rawData);
      switch (eventName) {
        case 'rewrite':
          handlers.onRewrite?.(parsed as RagRewriteEvent);
          break;
        case 'citations':
          handlers.onCitations?.(parsed as RagCitationsEvent);
          break;
        case 'delta':
          handlers.onDelta?.(parsed as RagDeltaEvent);
          break;
        case 'done':
          handlers.onDone?.(parsed as RagDoneEvent, Math.round(performance.now() - t0));
          break;
        case 'error':
          handlers.onError?.(parsed as RagErrorEvent);
          break;
        default:
          break;
      }
    } catch {
      // ignore malformed JSON frame
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let sepMatch = buffer.match(/\r?\n\r?\n/);
      while (sepMatch && sepMatch.index !== undefined) {
        const frame = buffer.slice(0, sepMatch.index);
        buffer = buffer.slice(sepMatch.index + sepMatch[0].length);
        if (frame.trim()) {
          dispatchFrame(frame);
        }
        sepMatch = buffer.match(/\r?\n\r?\n/);
      }
    }

    buffer += decoder.decode();
    if (buffer.trim()) {
      dispatchFrame(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}

/* ==================== 售后工单 LangGraph 多模式流式 SSE (/api/v1/after-sales) ==================== */

export interface AfterSalesStreamHandlers {
  onOpen?: (meta: { requestId: string | null }) => void;
  onStepProgress?: (ev: AfterSalesStepProgressEvent, offsetMs: number) => void;
  onTokenDelta?: (ev: AfterSalesTokenDeltaEvent, offsetMs: number) => void;
  onStreamEnd?: (ev: AfterSalesStreamEndEvent, durationMs: number) => void;
  onError?: (ev: AfterSalesErrorEvent, offsetMs: number) => void;
}

export async function streamAfterSalesChat(
  body: AfterSalesStreamRequest,
  handlers: AfterSalesStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const clientReqId = makeRequestId();
  const t0 = performance.now();

  let res: Response;
  try {
    res = await fetch('/api/v1/after-sales/chat/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        'X-Request-Id': clientReqId,
        ...getAuthHeaders(),
      },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (signal?.aborted) return;
    throw new ApiClientError({
      message: '无法连接 LangGraph 售后流式接口，请确认后端服务已启动',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }

  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }

  const requestId = res.headers.get('X-Request-Id') || clientReqId;
  handlers.onOpen?.({ requestId });

  if (!res.body) {
    throw new ApiClientError({
      message: '浏览器不支持 ReadableStream 流式读取',
      code: -1,
      httpStatus: 500,
      requestId,
    });
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchFrame = (rawFrame: string) => {
    const lines = rawFrame.split(/\r?\n/);
    let eventName = 'message';
    const dataLines: string[] = [];

    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return;
    const rawData = dataLines.join('\n');
    const offsetMs = Math.round(performance.now() - t0);

    try {
      const parsed = JSON.parse(rawData);
      switch (eventName) {
        case 'step_progress':
          handlers.onStepProgress?.(parsed as AfterSalesStepProgressEvent, offsetMs);
          break;
        case 'token_delta':
          handlers.onTokenDelta?.(parsed as AfterSalesTokenDeltaEvent, offsetMs);
          break;
        case 'stream_end':
          handlers.onStreamEnd?.(parsed as AfterSalesStreamEndEvent, offsetMs);
          break;
        case 'error':
          handlers.onError?.(parsed as AfterSalesErrorEvent, offsetMs);
          break;
        default:
          break;
      }
    } catch {
      // ignore malformed JSON frame
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let sepMatch = buffer.match(/\r?\n\r?\n/);
      while (sepMatch && sepMatch.index !== undefined) {
        const frame = buffer.slice(0, sepMatch.index);
        buffer = buffer.slice(sepMatch.index + sepMatch[0].length);
        if (frame.trim()) {
          dispatchFrame(frame);
        }
        sepMatch = buffer.match(/\r?\n\r?\n/);
      }
    }

    buffer += decoder.decode();
    if (buffer.trim()) {
      dispatchFrame(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}

/* ==================== 人机协同审批闭环 (/api/v1/graph/runs) ==================== */

export interface GraphRunStreamHandlers {
  onOpen?: (meta: { requestId: string | null }) => void;
  onRunStarted?: (ev: { thread_id: string }, offsetMs: number) => void;
  onToken?: (ev: { text: string }, offsetMs: number) => void;
  onProgress?: (ev: Record<string, unknown>, offsetMs: number) => void;
  onToolResult?: (ev: GraphToolResultEvent, offsetMs: number) => void;
  onInterrupt?: (ev: GraphInterruptEvent, offsetMs: number) => void;
  onDone?: (ev: GraphDoneEvent, durationMs: number) => void;
  onError?: (
    ev: { thread_id?: string; code?: number; message: string; request_id?: string | null },
    offsetMs: number,
  ) => void;
}

async function consumeGraphRunStream(
  url: string,
  headers: Record<string, string>,
  body: unknown,
  handlers: GraphRunStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const clientReqId = makeRequestId();
  const t0 = performance.now();

  let res: Response;
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        'X-Request-Id': clientReqId,
        ...getAuthHeaders(),
        ...headers,
      },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (signal?.aborted) return;
    throw new ApiClientError({
      message: '无法连接 Graph 审批流接口，请确认后端服务已启动',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }

  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }

  const requestId = res.headers.get('X-Request-Id') || clientReqId;
  handlers.onOpen?.({ requestId });

  if (!res.body) {
    throw new ApiClientError({
      message: '浏览器不支持 ReadableStream 流式读取',
      code: -1,
      httpStatus: 500,
      requestId,
    });
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchFrame = (rawFrame: string) => {
    const lines = rawFrame.split(/\r?\n/);
    let eventName = 'message';
    const dataLines: string[] = [];

    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return;
    const rawData = dataLines.join('\n');
    const offsetMs = Math.round(performance.now() - t0);

    try {
      const parsed = JSON.parse(rawData);
      switch (eventName) {
        case 'run_started':
          handlers.onRunStarted?.(parsed as { thread_id: string }, offsetMs);
          break;
        case 'token':
          handlers.onToken?.(parsed as { text: string }, offsetMs);
          break;
        case 'progress':
          handlers.onProgress?.(parsed as Record<string, unknown>, offsetMs);
          break;
        case 'tool_result':
          handlers.onToolResult?.(parsed as GraphToolResultEvent, offsetMs);
          break;
        case 'interrupt':
          handlers.onInterrupt?.(parsed as GraphInterruptEvent, offsetMs);
          break;
        case 'done':
          handlers.onDone?.(parsed as GraphDoneEvent, offsetMs);
          break;
        case 'error':
          handlers.onError?.(
            parsed as {
              thread_id?: string;
              code?: number;
              message: string;
              request_id?: string | null;
            },
            offsetMs,
          );
          break;
        default:
          break;
      }
    } catch {
      // ignore malformed JSON frame
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let sepMatch = buffer.match(/\r?\n\r?\n/);
      while (sepMatch && sepMatch.index !== undefined) {
        const frame = buffer.slice(0, sepMatch.index);
        buffer = buffer.slice(sepMatch.index + sepMatch[0].length);
        if (frame.trim()) {
          dispatchFrame(frame);
        }
        sepMatch = buffer.match(/\r?\n\r?\n/);
      }
    }

    buffer += decoder.decode();
    if (buffer.trim()) {
      dispatchFrame(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}

export async function streamGraphRun(
  userId: string,
  body: GraphStreamRunRequest,
  handlers: GraphRunStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  return consumeGraphRunStream(
    '/api/v1/graph/runs/stream',
    { 'X-User-Id': userId },
    body,
    handlers,
    signal,
  );
}

export async function resumeGraphRun(
  reviewerId: string,
  body: GraphResumeRunRequest,
  handlers: GraphRunStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  return consumeGraphRunStream(
    '/api/v1/graph/runs/resume',
    { 'X-Reviewer-Id': reviewerId },
    body,
    handlers,
    signal,
  );
}

export async function getGraphRunStatus(
  threadId: string,
): Promise<ApiCallResult<GraphRunStatusData>> {
  const clientReqId = makeRequestId();
  const t0 = performance.now();
  let res: Response;
  try {
    res = await fetch(`/api/v1/graph/runs/${encodeURIComponent(threadId)}`, {
      method: 'GET',
      headers: { Accept: 'application/json', 'X-Request-Id': clientReqId, ...getAuthHeaders() },
    });
  } catch (err) {
    throw new ApiClientError({
      message: '无法连接 Graph 会话查询接口',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }
  const durationMs = Math.round(performance.now() - t0);
  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }
  const data = (await res.json()) as GraphRunStatusData;
  return {
    data,
    requestId: res.headers.get('X-Request-Id') || clientReqId,
    durationMs,
  };
}

export async function listPendingApprovals(): Promise<ApiCallResult<GraphPendingApprovalRow[]>> {
  const clientReqId = makeRequestId();
  const t0 = performance.now();
  let res: Response;
  try {
    res = await fetch('/api/v1/graph/runs/approvals/pending', {
      method: 'GET',
      headers: { Accept: 'application/json', 'X-Request-Id': clientReqId, ...getAuthHeaders() },
    });
  } catch (err) {
    throw new ApiClientError({
      message: '无法连接待办审批列表接口',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }
  const durationMs = Math.round(performance.now() - t0);
  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }
  const data = (await res.json()) as GraphPendingApprovalRow[];
  return {
    data,
    requestId: res.headers.get('X-Request-Id') || clientReqId,
    durationMs,
  };
}

/* ==================== MCP 服务管理 (/api/v1/mcp/servers) ==================== */

export async function createMcpServer(
  body: McpServerCreateRequest,
): Promise<ApiCallResult<McpServerData>> {
  return requestEnvelope<McpServerData>('/api/v1/mcp/servers', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export async function listMcpServers(
  params: McpServerListParams = {},
): Promise<ApiCallResult<McpServerListData>> {
  const qs = new URLSearchParams();
  if (typeof params.enabled === 'boolean') {
    qs.set('enabled', String(params.enabled));
  }
  if (params.keyword && params.keyword.trim()) {
    qs.set('keyword', params.keyword.trim());
  }
  if (typeof params.offset === 'number') {
    qs.set('offset', String(params.offset));
  }
  if (typeof params.limit === 'number') {
    qs.set('limit', String(params.limit));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return requestEnvelope<McpServerListData>(`/api/v1/mcp/servers${suffix}`, {
    method: 'GET',
  });
}

export async function getMcpServer(
  serverId: string,
): Promise<ApiCallResult<McpServerData>> {
  return requestEnvelope<McpServerData>(
    `/api/v1/mcp/servers/${encodeURIComponent(serverId)}`,
    { method: 'GET' },
  );
}

export async function updateMcpServer(
  serverId: string,
  body: McpServerUpdateRequest,
): Promise<ApiCallResult<McpServerData>> {
  return requestEnvelope<McpServerData>(
    `/api/v1/mcp/servers/${encodeURIComponent(serverId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(body),
    },
  );
}

export async function setMcpServerStatus(
  serverId: string,
  enabled: boolean,
): Promise<ApiCallResult<McpServerData>> {
  return requestEnvelope<McpServerData>(
    `/api/v1/mcp/servers/${encodeURIComponent(serverId)}/status`,
    {
      method: 'PATCH',
      body: JSON.stringify({ enabled }),
    },
  );
}

export async function deleteMcpServer(
  serverId: string,
): Promise<ApiCallResult<null>> {
  return requestEnvelope<null>(
    `/api/v1/mcp/servers/${encodeURIComponent(serverId)}`,
    {
      method: 'DELETE',
      allowNullData: true,
    },
  );
}

export async function testMcpServer(
  serverId: string,
): Promise<ApiCallResult<McpServerTestData>> {
  return requestEnvelope<McpServerTestData>(
    `/api/v1/mcp/servers/${encodeURIComponent(serverId)}/test`,
    { method: 'POST' },
  );
}

/* ==================== 商城排障智能体 (/api/v1/agent/graph) ==================== */

export interface MallGraphStreamHandlers {
  onOpen?: (meta: { requestId: string | null }) => void;
  onRunStarted?: (ev: { thread_id: string }, offsetMs: number) => void;
  onNodeCompleted?: (ev: MallGraphNodeCompletedEvent, offsetMs: number) => void;
  onProgress?: (ev: Record<string, unknown>, offsetMs: number) => void;
  onToolResult?: (ev: MallGraphToolResultEvent, offsetMs: number) => void;
  onInterrupt?: (ev: MallGraphInterruptEvent, offsetMs: number) => void;
  onToken?: (ev: MallGraphTokenEvent, offsetMs: number) => void;
  onDone?: (ev: MallGraphDoneEvent, durationMs: number) => void;
  onError?: (
    ev: { thread_id?: string; code?: number; message: string; request_id?: string | null },
    offsetMs: number,
  ) => void;
}

async function consumeMallGraphStream(
  url: string,
  body: unknown,
  handlers: MallGraphStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const clientReqId = makeRequestId();
  const t0 = performance.now();

  let res: Response;
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        'X-Request-Id': clientReqId,
        ...getAuthHeaders(),
      },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (signal?.aborted) return;
    throw new ApiClientError({
      message: '无法连接商城排障智能体接口，请确认后端服务已启动',
      code: 0,
      httpStatus: 0,
      requestId: clientReqId,
      detail: err instanceof Error ? err.message : String(err),
    });
  }

  if (!res.ok) {
    throw await parseErrorFromResponse(res, clientReqId);
  }

  const requestId = res.headers.get('X-Request-Id') || clientReqId;
  handlers.onOpen?.({ requestId });

  if (!res.body) {
    throw new ApiClientError({
      message: '浏览器不支持 ReadableStream 流式读取',
      code: -1,
      httpStatus: 500,
      requestId,
    });
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchFrame = (rawFrame: string) => {
    const lines = rawFrame.split(/\r?\n/);
    let eventName = 'message';
    const dataLines: string[] = [];

    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return;
    const rawData = dataLines.join('\n');
    const offsetMs = Math.round(performance.now() - t0);

    try {
      const parsed = JSON.parse(rawData);
      switch (eventName) {
        case 'run_started':
          handlers.onRunStarted?.(parsed as { thread_id: string }, offsetMs);
          break;
        case 'node_completed':
          handlers.onNodeCompleted?.(parsed as MallGraphNodeCompletedEvent, offsetMs);
          break;
        case 'progress':
          handlers.onProgress?.(parsed as Record<string, unknown>, offsetMs);
          break;
        case 'tool_result':
          handlers.onToolResult?.(parsed as MallGraphToolResultEvent, offsetMs);
          break;
        case 'interrupt':
          handlers.onInterrupt?.(parsed as MallGraphInterruptEvent, offsetMs);
          break;
        case 'token':
          handlers.onToken?.(parsed as MallGraphTokenEvent, offsetMs);
          break;
        case 'done':
          handlers.onDone?.(parsed as MallGraphDoneEvent, offsetMs);
          break;
        case 'error':
          handlers.onError?.(
            parsed as {
              thread_id?: string;
              code?: number;
              message: string;
              request_id?: string | null;
            },
            offsetMs,
          );
          break;
        default:
          break;
      }
    } catch {
      // ignore malformed JSON frame
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let sepMatch = buffer.match(/\r?\n\r?\n/);
      while (sepMatch && sepMatch.index !== undefined) {
        const frame = buffer.slice(0, sepMatch.index);
        buffer = buffer.slice(sepMatch.index + sepMatch[0].length);
        if (frame.trim()) {
          dispatchFrame(frame);
        }
        sepMatch = buffer.match(/\r?\n\r?\n/);
      }
    }

    buffer += decoder.decode();
    if (buffer.trim()) {
      dispatchFrame(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}

export async function streamMallGraphChat(
  body: MallGraphChatRequest,
  handlers: MallGraphStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  return consumeMallGraphStream('/api/v1/agent/graph/chat', body, handlers, signal);
}

export async function streamMallGraphApprove(
  body: MallGraphApproveRequest,
  handlers: MallGraphStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  return consumeMallGraphStream('/api/v1/agent/graph/approve', body, handlers, signal);
}
