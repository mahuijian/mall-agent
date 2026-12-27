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

/* ==================== /api/v1/after-sales (LangGraph 多模式流式 SSE) ==================== */

export interface AfterSalesStreamRequest {
  thread_id: string;
  message: string;
}

export interface AfterSalesRefundPlan {
  rule_code: string;
  eligible: boolean;
  refund_amount: number;
  [key: string]: unknown;
}

export interface AfterSalesIntraNodeProgressEvent {
  type: 'intra_node_progress';
  thread_id: string;
  stage?: string;
  status?: string;
  detail?: string;
  [key: string]: unknown;
}

export interface AfterSalesNodeCompletedEvent {
  type: 'node_completed';
  node: string;
  title: string;
  refund_plan?: AfterSalesRefundPlan;
  [key: string]: unknown;
}

export type AfterSalesStepProgressEvent =
  | AfterSalesIntraNodeProgressEvent
  | AfterSalesNodeCompletedEvent;

export interface AfterSalesTokenDeltaEvent {
  node: string;
  delta: string;
}

export interface AfterSalesStreamEndEvent {
  thread_id: string;
  checkpoint_id: string | null;
}

export interface AfterSalesErrorEvent {
  code?: string;
  message: string;
}

export interface AfterSalesTimelineEntry {
  id: string;
  offsetMs: number;
  mode: 'custom' | 'updates' | 'messages' | 'end' | 'error';
  title: string;
  detail?: string;
  node?: string;
  stage?: string;
}

export interface AfterSalesTurnMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: string;
  streaming?: boolean;
  currentStageDetail?: string;
  completedNodes?: { node: string; title: string }[];
  intraStages?: { stage: string; detail: string; status: string }[];
  refundPlan?: AfterSalesRefundPlan;
  checkpointId?: string | null;
  requestId?: string | null;
  durationMs?: number;
  timeline?: AfterSalesTimelineEntry[];
  error?: string;
}

export interface AfterSalesThreadRecord {
  threadId: string;
  title: string;
  createdAt: string;
  updatedAt: string;
  latestCheckpointId?: string | null;
  turns: AfterSalesTurnMessage[];
}

/* ==================== /api/v1/graph/runs (LangGraph HITL 人工审批闭环) ==================== */

export interface GraphStreamRunRequest {
  thread_id?: string | null;
  message: string;
}

export interface GraphApprovalAction {
  tool_call_id: string;
  tool_name: string;
  args: Record<string, unknown>;
  risk?: {
    level?: string;
    category?: string;
    [key: string]: unknown;
  };
  allowed_decisions: Array<'approve' | 'edit' | 'reject'>;
}

export interface GraphInterruptPayload {
  kind?: string;
  agent_message?: string;
  actions: GraphApprovalAction[];
  [key: string]: unknown;
}

export interface GraphPendingInterruptItem {
  interrupt_id: string;
  payload: GraphInterruptPayload;
}

export interface GraphRunStatusData {
  thread_id: string;
  status: 'interrupted' | 'running' | 'idle' | string;
  pending: GraphPendingInterruptItem[];
  last_message: string | null;
}

export interface GraphPendingApprovalRow {
  thread_id: string;
  interrupt_id: string;
  user_id: string;
  payload: GraphInterruptPayload;
  status: string;
  created_at: string;
}

export type GraphDecision =
  | { type: 'approve'; tool_call_id: string }
  | { type: 'edit'; tool_call_id: string; args: Record<string, unknown> }
  | { type: 'reject'; tool_call_id: string; feedback: string };

export interface GraphResumeRunRequest {
  thread_id: string;
  interrupt_id: string;
  decisions: GraphDecision[];
}

export interface GraphToolResultEvent {
  tool: string;
  tool_call_id: string;
  status: string;
  content: string;
}

export interface GraphInterruptEvent {
  thread_id: string;
  interrupt_id: string;
  payload: GraphInterruptPayload;
}

export interface GraphDoneEvent {
  thread_id: string;
  status: 'interrupted' | 'completed' | string;
}

export interface GraphEventLogEntry {
  id: string;
  offsetMs: number;
  event: 'run_started' | 'token' | 'progress' | 'tool_result' | 'interrupt' | 'done' | 'error';
  summary: string;
}

export interface GraphTurnMessage {
  id: string;
  role: 'user' | 'assistant' | 'system_resume';
  content: string;
  timestamp: string;
  streaming?: boolean;
  toolResults?: GraphToolResultEvent[];
  interrupt?: GraphInterruptEvent;
  interruptResolved?: boolean;
  resolvedSummary?: string;
  doneStatus?: string;
  durationMs?: number;
  requestId?: string | null;
  error?: string;
}

export interface GraphThreadRecord {
  threadId: string;
  userId: string;
  title: string;
  status: string;
  createdAt: string;
  updatedAt: string;
  turns: GraphTurnMessage[];
  eventLogs: GraphEventLogEntry[];
}

/* ==================== /api/v1/mcp/servers (MCP 服务管理) ==================== */

export type McpTransport = 'streamable_http' | 'sse' | 'stdio';
export type McpHealthStatus = 'UNKNOWN' | 'HEALTHY' | 'UNHEALTHY' | string;

export interface McpServerCreateRequest {
  name: string;
  display_name?: string | null;
  transport: McpTransport;
  url?: string | null;
  command?: string | null;
  args?: string[] | null;
  headers?: Record<string, string> | null;
  env?: Record<string, string> | null;
  timeout_seconds?: number;
  enabled?: boolean;
  description?: string | null;
}

export interface McpServerUpdateRequest {
  display_name?: string | null;
  transport?: McpTransport | null;
  url?: string | null;
  command?: string | null;
  args?: string[] | null;
  headers?: Record<string, string> | null;
  env?: Record<string, string> | null;
  timeout_seconds?: number | null;
  enabled?: boolean | null;
  description?: string | null;
}

export interface McpServerStatusRequest {
  enabled: boolean;
}

export interface McpServerData {
  id: string;
  name: string;
  display_name: string | null;
  transport: McpTransport;
  url: string | null;
  command: string | null;
  args: string[] | null;
  header_keys: string[];
  env_keys: string[];
  timeout_seconds: number;
  enabled: boolean;
  description: string | null;
  last_health_status: McpHealthStatus;
  last_checked_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface McpServerListParams {
  enabled?: boolean | null;
  keyword?: string | null;
  offset?: number;
  limit?: number;
}

export interface McpServerListData {
  items: McpServerData[];
  total: number;
  offset: number;
  limit: number;
}

export interface McpToolInfo {
  name: string;
  description: string;
  input_schema: Record<string, unknown>;
}

export interface McpServerTestData {
  server_id: string;
  name: string;
  healthy: boolean;
  latency_ms: number;
  tools_count: number;
  tools: McpToolInfo[];
  error: string | null;
}

/* ==================== /api/v1/agent/graph (商城排障智能体 mall_graph) ==================== */

export interface MallGraphChatRequest {
  thread_id: string;
  user_id: string;
  message: string;
}

export interface MallGraphApprovalDecision {
  tool_call_id: string;
  type: 'approve' | 'edit' | 'reject';
  args?: Record<string, unknown> | null;
  feedback?: string | null;
}

export interface MallGraphApproveRequest {
  thread_id: string;
  reviewer_id: string;
  decisions: MallGraphApprovalDecision[];
}

export interface MallGraphPendingAction {
  tool_call_id: string;
  tool_name: string;
  args: Record<string, unknown>;
  risk?: {
    level?: string;
    category?: string;
    hint?: string;
    [key: string]: unknown;
  };
  allowed_decisions: Array<'approve' | 'edit' | 'reject'>;
}

export interface MallGraphInterruptPayload {
  kind?: string;
  agent_plan?: string;
  order_context?: Record<string, unknown>;
  pending_actions: MallGraphPendingAction[];
  [key: string]: unknown;
}

export interface MallGraphInterruptEvent {
  thread_id: string;
  interrupt_id: string;
  payload: MallGraphInterruptPayload;
}

export interface MallGraphNodeCompletedEvent {
  node: string;
  title: string;
}

export interface MallGraphTokenEvent {
  node: string;
  text: string;
}

export interface MallGraphToolResultEvent {
  tool: string;
  tool_call_id: string;
  status: string;
  content: string;
}

export interface MallGraphDoneEvent {
  thread_id: string;
  status: 'WAITING_APPROVAL' | 'COMPLETED' | string;
  checkpoint_id?: string | null;
}

export interface MallGraphEventLogEntry {
  id: string;
  offsetMs: number;
  event:
    | 'run_started'
    | 'node_completed'
    | 'progress'
    | 'tool_result'
    | 'interrupt'
    | 'token'
    | 'done'
    | 'error';
  summary: string;
}

export interface MallGraphTurnMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: string;
  streaming?: boolean;
  replyNode?: string;
  completedNodes?: MallGraphNodeCompletedEvent[];
  toolResults?: MallGraphToolResultEvent[];
  interrupt?: MallGraphInterruptEvent;
  interruptResolved?: boolean;
  resolvedRejected?: boolean;
  resolvedSummary?: string;
  doneStatus?: string;
  checkpointId?: string | null;
  durationMs?: number;
  requestId?: string | null;
  error?: string;
}

export interface MallGraphThreadRecord {
  threadId: string;
  userId: string;
  title: string;
  status: string;
  latestCheckpointId?: string | null;
  createdAt: string;
  updatedAt: string;
  turns: MallGraphTurnMessage[];
  eventLogs: MallGraphEventLogEntry[];
}




