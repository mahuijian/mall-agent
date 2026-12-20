/**
 * FastAPI 后端 DTO 与 SSE 事件类型定义
 * 对应 src/mall_agent/core/responses.py、schemas/chat.py、schemas/rag.py、rag/rag_generator.py
 */

export interface ApiResponse<T> {
  code: number;
  message: string;
  data: T | null;
  request_id?: string | null;
  detail?: string | null;
}

export interface ApiCallResult<T> {
  data: T;
  requestId: string | null;
  durationMs: number;
}

export class ApiClientError extends Error {
  code: number;
  httpStatus: number;
  requestId: string | null;
  detail: string | null;

  constructor(params: {
    message: string;
    code: number;
    httpStatus: number;
    requestId?: string | null;
    detail?: string | null;
  }) {
    super(params.message);
    this.name = 'ApiClientError';
    this.code = params.code;
    this.httpStatus = params.httpStatus;
    this.requestId = params.requestId ?? null;
    this.detail = params.detail ?? null;
  }
}

/* ==================== /healthz ==================== */

export interface HealthzResponse {
  status: string;
}

/* ==================== /api/v1/chat ==================== */

export interface CreateSessionRequest {
  title?: string | null;
}

export interface CreateSessionData {
  session_id: string;
}

export interface DeleteSessionData {
  session_id: string;
}

export interface ListSessionsParams {
  page?: number;
  page_size?: number;
  status?: string | null;
}

export interface SessionListItem {
  session_id: string;
  title: string | null;
  channel: string;
  status: string;
  summary_version: number;
  created_at: string;
  updated_at: string;
}

export interface SessionListData {
  total: number;
  page: number;
  page_size: number;
  items: SessionListItem[];
}

export interface SendMessageRequest {
  message: string;
}

export interface MemoryStats {
  summarized: boolean;
  dropped_turns: number;
  context_tokens_est: number;
  cached_tokens: number;
}

export interface SendMessageData {
  session_id: string;
  reply: string;
  memory: MemoryStats;
}

export interface ToolCallFunction {
  name: string;
  arguments: string;
}

export interface ToolCallItem {
  id: string;
  type?: string;
  function: ToolCallFunction;
}

export interface ProtocolMessage {
  role: 'system' | 'user' | 'assistant' | 'tool' | string;
  content: string | null;
  tool_calls?: ToolCallItem[];
  tool_call_id?: string;
  name?: string;
  created_at?: string | null;
}

export interface SessionDetailData {
  session_id: string;
  summary: string | null;
  summary_version: number;
  active_messages: number;
  active_tokens_est: number;
  recent_messages: ProtocolMessage[];
}

export interface ToolExecutionStep {
  id: string;
  name: string;
  arguments: string;
  output?: string;
}

export interface ChatTurnMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: string;
  memory?: MemoryStats;
  toolSteps?: ToolExecutionStep[];
  requestId?: string | null;
  durationMs?: number;
  isError?: boolean;
  errorCode?: number;
}

/* ==================== /api/v1/rag ==================== */

export interface HybridIngestRequest {
  tenant?: string | null;
}

export interface HybridIngestDocResult {
  doc_id: string;
  status: string;
}

export interface HybridIngestData {
  tenant: string;
  collection: string;
  docs_dir: string;
  total_docs: number;
  results: HybridIngestDocResult[];
}

export interface RagHistoryItem {
  role: 'user' | 'assistant';
  content: string;
}

export interface RagChatRequest {
  message: string;
  history: RagHistoryItem[];
  summary?: string | null;
  module?: string | null;
}

export interface Citation {
  ref_id: number;
  doc_id: string;
  title: string;
  section: string;
  score: number;
  snippet: string;
  parent_text: string;
}

/* SSE 事件帧类型 */
export interface RagRewriteEvent {
  raw_query: string;
  standalone_query: string;
}

export interface RagCitationsEvent {
  abstained: boolean;
  top1_score?: number;
  items: Citation[];
}

export interface RagDeltaEvent {
  content: string;
}

export interface RagDoneEvent {
  hard_abstained: boolean;
  valid_citations: number[];
  phantom_citations?: number[];
}

export interface RagErrorEvent {
  message: string;
}

export interface RagTurnMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: string;
  module?: string | null;
  streaming?: boolean;
  rewrite?: RagRewriteEvent;
  abstained?: boolean;
  top1Score?: number;
  citations?: Citation[];
  validCitations?: number[];
  phantomCitations?: number[];
  requestId?: string | null;
  durationMs?: number;
  error?: string;
}
