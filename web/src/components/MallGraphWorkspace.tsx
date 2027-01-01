import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertCircle,
  ArrowUpRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  CircleDot,
  ClipboardCheck,
  Copy,
  Edit3,
  FilePlus2,
  GitCommitHorizontal,
  Link2,
  Loader2,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Radar,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
  User,
  Wrench,
  XCircle,
} from 'lucide-react';
import { streamMallGraphApprove, streamMallGraphChat } from '../api/client';
import {
  ApiClientError,
  MallGraphApprovalDecision,
  MallGraphEventLogEntry,
  MallGraphInterruptEvent,
  MallGraphThreadRecord,
  MallGraphTurnMessage,
} from '../types/api';
import { RichMessageContent } from './RichMessageContent';

const STORAGE_KEY = 'mall_agent_mall_graph_threads_v1';
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const CACHE_MAX_ITEMS = 20;

const MALL_GRAPH_NODES = [
  // mall_graph
  { id: 'router', label: 'router', cn: '意图分流与单号/错误码提取' },
  { id: 'fast_qa', label: 'fast_qa', cn: '快速售后规则问答分支' },
  { id: 'rag_manual_worker', label: 'rag_manual_worker', cn: '并行分支 A · 排障手册检索' },
  { id: 'mcp_data_worker', label: 'mcp_data_worker', cn: '并行分支 B · 订单/网关流水' },
  { id: 'synthesize_and_plan', label: 'synthesize_and_plan', cn: '综合排障分析与方案生成' },
  { id: 'guardrail', label: 'guardrail', cn: '确定性安全护栏校验' },
  { id: 'human_review', label: 'human_review', cn: '高危操作 HITL 人工审批' },
  { id: 'mcp_tools', label: 'mcp_tools', cn: '远端 MCP 工具执行器' },
  { id: 'handoff', label: 'handoff', cn: '熔断兜底转接人工客服' },
  // mall_multi_graph
  { id: 'intake', label: 'intake', cn: '会话要素提取' },
  { id: 'supervisor', label: 'supervisor', cn: '主管调度' },
  { id: 'knowledge_agent', label: 'knowledge_agent', cn: '知识专员查询' },
  { id: 'data_agent', label: 'data_agent', cn: '数据专员核查' },
  { id: 'order_agent', label: 'order_agent', cn: '订单专员执行' },
  { id: 'respond', label: 'respond', cn: '客服回复生成' },
  { id: 'handoff_human', label: 'handoff_human', cn: '已转接人工专员' },
  { id: 'skill_loader', label: 'skill_loader', cn: '技能 SOP 加载' },
];

const QUICK_PROMPTS = [
  {
    tag: '支付状态补偿排障',
    icon: Radar,
    text: '订单 NO202612010001 报错 ERR_PAY_4002，网关显示支付成功但订单还是待支付，请帮我排查并处理',
  },
  {
    tag: '售后规则快速咨询',
    icon: Sparkles,
    text: '签收后几天内可以申请无理由退货？生鲜类商品支持吗？',
  },
  {
    tag: '订单告警诊断',
    icon: ShieldAlert,
    text: '[ALERT] 订单 NO202612010002 出现 ERR_PAY_4002，请拉取排障手册和网关日志核实',
  },
  {
    tag: '高危退款申请 (触发审批)',
    icon: ShieldCheck,
    text: '帮我核查订单 NO202612010001 的实付金额并提交部分退款申请',
  },
];

function makeThreadId(): string {
  const short = Math.random().toString(36).slice(2, 10);
  return `mg_${Date.now().toString(36)}_${short}`;
}

function pruneThreads(list: MallGraphThreadRecord[]): MallGraphThreadRecord[] {
  const cutoff = Date.now() - CACHE_TTL_MS;
  return list
    .filter((item) => {
      const ts = Date.parse(item.updatedAt || item.createdAt || '');
      return Number.isFinite(ts) && ts >= cutoff;
    })
    .slice(0, CACHE_MAX_ITEMS);
}

function loadThreads(): MallGraphThreadRecord[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const pruned = pruneThreads(parsed);
    if (pruned.length !== parsed.length) {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(pruned));
    }
    return pruned;
  } catch {
    return [];
  }
}

function saveThreads(list: MallGraphThreadRecord[]) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(pruneThreads(list)));
  } catch {
    // ignore storage quota errors
  }
}

function formatTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString('zh-CN', {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return iso;
  }
}

interface ActionDraft {
  type: 'approve' | 'edit' | 'reject';
  argsText: string;
  feedback: string;
}

interface MallGraphWorkspaceProps {
  defaultUserId: number;
}

export const MallGraphWorkspace: React.FC<MallGraphWorkspaceProps> = ({ defaultUserId }) => {
  const [userIdInput, setUserIdInput] = useState<string>(
    () => localStorage.getItem('mall_agent_mg_uid') || String(defaultUserId),
  );
  const [reviewerId, setReviewerId] = useState<string>(
    () => localStorage.getItem('mall_agent_mg_rid') || 'supervisor_01',
  );

  const [threads, setThreads] = useState<MallGraphThreadRecord[]>(() => loadThreads());
  const [activeThreadId, setActiveThreadId] = useState<string | null>(() => {
    const list = loadThreads();
    return list[0]?.threadId || null;
  });

  const [attachInput, setAttachInput] = useState('');
  const [inputText, setInputText] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [collapsedNodesBox, setCollapsedNodesBox] = useState<Record<string, boolean>>({});
  const [decisionDrafts, setDecisionDrafts] = useState<Record<string, ActionDraft>>({});
  const [inspectedTurnId, setInspectedTurnId] = useState<string | null>(null);

  const [leftCollapsed, setLeftCollapsed] = useState<boolean>(
    () => localStorage.getItem('mall_agent_mg_left_collapsed') === '1',
  );
  const [rightCollapsed, setRightCollapsed] = useState<boolean>(
    () => localStorage.getItem('mall_agent_mg_right_collapsed') === '1',
  );

  const abortRef = useRef<AbortController | null>(null);
  const streamEndRef = useRef<HTMLDivElement | null>(null);

  const updateThreads = useCallback(
    (updater: (prev: MallGraphThreadRecord[]) => MallGraphThreadRecord[]) => {
      setThreads((prev) => {
        const next = updater(prev);
        saveThreads(next);
        return next;
      });
    },
    [],
  );

  const activeThread = useMemo(
    () => threads.find((t) => t.threadId === activeThreadId) || null,
    [threads, activeThreadId],
  );

  const inspectedTurn = useMemo(() => {
    const assistantTurns = (activeThread?.turns || []).filter((t) => t.role === 'assistant');
    if (assistantTurns.length === 0) return null;
    if (inspectedTurnId) {
      const hit = assistantTurns.find((t) => t.id === inspectedTurnId);
      if (hit) return hit;
    }
    return assistantTurns[assistantTurns.length - 1];
  }, [activeThread, inspectedTurnId]);

  useEffect(() => {
    streamEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [activeThread?.turns.length, isStreaming]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const initDraftsForInterrupt = (intr: MallGraphInterruptEvent) => {
    setDecisionDrafts((prev) => {
      const next = { ...prev };
      for (const act of intr.payload.pending_actions || []) {
        const k = `${intr.interrupt_id}:${act.tool_call_id}`;
        if (!next[k]) {
          next[k] = {
            type: 'approve',
            argsText: JSON.stringify(act.args ?? {}, null, 2),
            feedback: '参数或操作不符合售后排障 SOP，请修正后重试',
          };
        }
      }
      return next;
    });
  };

  const getDraft = (
    interruptId: string,
    toolCallId: string,
    defaultArgs: Record<string, unknown>,
  ): ActionDraft => {
    const k = `${interruptId}:${toolCallId}`;
    return (
      decisionDrafts[k] || {
        type: 'approve',
        argsText: JSON.stringify(defaultArgs ?? {}, null, 2),
        feedback: '参数或操作不符合售后排障 SOP，请修正后重试',
      }
    );
  };

  const setDraft = (
    interruptId: string,
    toolCallId: string,
    patch: Partial<ActionDraft>,
    defaultArgs: Record<string, unknown>,
  ) => {
    const k = `${interruptId}:${toolCallId}`;
    setDecisionDrafts((prev) => {
      const cur = prev[k] || {
        type: 'approve',
        argsText: JSON.stringify(defaultArgs ?? {}, null, 2),
        feedback: '参数或操作不符合售后排障 SOP，请修正后重试',
      };
      return { ...prev, [k]: { ...cur, ...patch } };
    });
  };

  const createThread = (customId?: string, title?: string): string => {
    const tid = (customId || '').trim() || makeThreadId();
    const now = new Date().toISOString();
    updateThreads((prev) => {
      if (prev.some((t) => t.threadId === tid)) return prev;
      return [
        {
          threadId: tid,
          userId: userIdInput.trim() || String(defaultUserId),
          title: title || `排障工单 ${tid.slice(0, 12)}`,
          status: 'IDLE',
          createdAt: now,
          updatedAt: now,
          turns: [],
          eventLogs: [],
        },
        ...prev,
      ];
    });
    setActiveThreadId(tid);
    setInspectedTurnId(null);
    setBannerError(null);
    return tid;
  };

  const handleAttachThread = (e: React.FormEvent) => {
    e.preventDefault();
    const tid = attachInput.trim();
    if (!tid) return;
    createThread(tid, `续接会话 ${tid.slice(0, 12)}`);
    setAttachInput('');
  };

  const handleDeleteThread = (tid: string, e: React.MouseEvent) => {
    e.stopPropagation();
    if (confirmDeleteId !== tid) {
      setConfirmDeleteId(tid);
      return;
    }
    setConfirmDeleteId(null);
    updateThreads((prev) => {
      const next = prev.filter((t) => t.threadId !== tid);
      if (activeThreadId === tid) {
        setActiveThreadId(next[0]?.threadId || null);
      }
      return next;
    });
  };

  const handleStopStream = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setIsStreaming(false);
    if (!activeThreadId) return;
    updateThreads((prev) =>
      prev.map((th) =>
        th.threadId === activeThreadId
          ? {
              ...th,
              turns: th.turns.map((t) => (t.streaming ? { ...t, streaming: false } : t)),
            }
          : th,
      ),
    );
  };

  const makeHandlers = (tid: string, assistantTurnId: string) => {
    let firstTokenLogged = false;

    const appendLog = (
      event: MallGraphEventLogEntry['event'],
      offsetMs: number,
      summary: string,
    ) => {
      updateThreads((prev) =>
        prev.map((th) =>
          th.threadId === tid
            ? {
                ...th,
                eventLogs: [
                  ...th.eventLogs,
                  { id: `mg-ev-${Date.now()}-${Math.random()}`, offsetMs, event, summary },
                ].slice(-60),
              }
            : th,
        ),
      );
    };

    const patchTurn = (
      updater: (cur: MallGraphTurnMessage) => MallGraphTurnMessage,
      threadPatch?: Partial<MallGraphThreadRecord>,
    ) => {
      updateThreads((prev) =>
        prev.map((th) =>
          th.threadId === tid
            ? {
                ...th,
                updatedAt: new Date().toISOString(),
                ...threadPatch,
                turns: th.turns.map((t) => (t.id === assistantTurnId ? updater(t) : t)),
              }
            : th,
        ),
      );
    };

    return {
      onOpen: ({ requestId }: { requestId: string | null }) => {
        patchTurn((cur) => ({ ...cur, requestId }));
      },
      onRunStarted: (ev: { thread_id: string }, offsetMs: number) => {
        appendLog('run_started', offsetMs, `启动 mall_graph thread=${ev.thread_id}`);
      },
      onNodeCompleted: (ev: { node: string; title: string }, offsetMs: number) => {
        appendLog('node_completed', offsetMs, `${ev.node} · ${ev.title}`);
        patchTurn((cur) => {
          const list = cur.completedNodes || [];
          if (list.some((n) => n.node === ev.node)) return cur;
          return { ...cur, completedNodes: [...list, ev] };
        });
      },
      onProgress: (ev: Record<string, unknown>, offsetMs: number) => {
        appendLog('progress', offsetMs, JSON.stringify(ev));
      },
      onToolResult: (ev: { tool: string; tool_call_id: string; status: string; content: string }, offsetMs: number) => {
        appendLog('tool_result', offsetMs, `${ev.tool} [${ev.status}]`);
        patchTurn((cur) => ({
          ...cur,
          toolResults: [...(cur.toolResults || []), ev],
        }));
      },
      onInterrupt: (ev: MallGraphInterruptEvent, offsetMs: number) => {
        initDraftsForInterrupt(ev);
        const names = (ev.payload.pending_actions || []).map((a) => a.tool_name).join(', ');
        appendLog('interrupt', offsetMs, `高危 MCP 操作挂起待审批 (${names})`);
        patchTurn((cur) => ({ ...cur, interrupt: ev }), { status: 'WAITING_APPROVAL' });
      },
      onToken: (ev: { node: string; text: string }, offsetMs: number) => {
        if (!firstTokenLogged) {
          firstTokenLogged = true;
          appendLog('token', offsetMs, `节点 ${ev.node} 开始逐字流式输出`);
        }
        patchTurn((cur) => ({
          ...cur,
          replyNode: ev.node,
          content: cur.content + (ev.text || ''),
        }));
      },
      onDone: (ev: { thread_id: string; status: string; checkpoint_id?: string | null }, durationMs: number) => {
        appendLog('done', durationMs, `结束 status=${ev.status}`);
        patchTurn(
          (cur) => ({
            ...cur,
            streaming: false,
            doneStatus: ev.status,
            checkpointId: ev.checkpoint_id ?? cur.checkpointId,
            durationMs,
          }),
          {
            status: ev.status,
            ...(ev.checkpoint_id ? { latestCheckpointId: ev.checkpoint_id } : {}),
          },
        );
      },
      onError: (
        ev: { thread_id?: string; code?: number; message: string; request_id?: string | null },
        offsetMs: number,
      ) => {
        const displayMsg = [
          ev.code !== undefined ? `[${ev.code}]` : '',
          ev.message,
          ev.request_id ? `(request_id: ${ev.request_id})` : '',
        ]
          .filter(Boolean)
          .join(' ');
        appendLog('error', offsetMs, displayMsg);
        patchTurn((cur) => ({
          ...cur,
          streaming: false,
          error: displayMsg,
          ...(ev.request_id ? { requestId: ev.request_id } : {}),
        }));
      },
    };
  };

  // POST /api/v1/agent/graph/chat
  const handleSend = async (overrideMsg?: string) => {
    const msg = (overrideMsg ?? inputText).trim();
    if (!msg || isStreaming) return;

    const uid = userIdInput.trim();
    if (!/^\d+$/.test(uid) || Number(uid) <= 0) {
      setBannerError('user_id 必须为正整数（后端 parse_user_id 强校验）');
      return;
    }

    setBannerError(null);
    if (!overrideMsg) setInputText('');

    const tid = activeThreadId || createThread(undefined, msg.slice(0, 22));
    const now = new Date().toISOString();
    const assistantId = `mga-${Date.now() + 1}`;

    updateThreads((prev) =>
      prev.map((th) =>
        th.threadId === tid
          ? {
              ...th,
              userId: uid,
              status: 'RUNNING',
              updatedAt: now,
              turns: [
                ...th.turns,
                { id: `mgu-${Date.now()}`, role: 'user', content: msg, timestamp: now },
                {
                  id: assistantId,
                  role: 'assistant',
                  content: '',
                  timestamp: now,
                  streaming: true,
                  completedNodes: [],
                  toolResults: [],
                },
              ],
            }
          : th,
      ),
    );
    setInspectedTurnId(assistantId);
    setIsStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamMallGraphChat(
        { thread_id: tid, user_id: uid, message: msg },
        makeHandlers(tid, assistantId),
        controller.signal,
      );
    } catch (err) {
      const errText =
        err instanceof ApiClientError ? `[${err.code}] ${err.message}` : '调用 mall_graph 接口失败';
      setBannerError(errText);
      updateThreads((prev) =>
        prev.map((th) =>
          th.threadId === tid
            ? {
                ...th,
                status: 'ERROR',
                turns: th.turns.map((t) =>
                  t.id === assistantId ? { ...t, streaming: false, error: errText } : t,
                ),
              }
            : th,
        ),
      );
    } finally {
      setIsStreaming(false);
      abortRef.current = null;
    }
  };

  // POST /api/v1/agent/graph/approve
  const handleSubmitApprove = async (
    tid: string,
    turnId: string,
    intr: MallGraphInterruptEvent,
  ) => {
    if (isStreaming) return;
    if (!reviewerId.trim()) {
      setBannerError('请先填写审批人 reviewer_id');
      return;
    }

    const decisions: MallGraphApprovalDecision[] = [];
    for (const act of intr.payload.pending_actions || []) {
      const draft = getDraft(intr.interrupt_id, act.tool_call_id, act.args);
      if (draft.type === 'approve') {
        decisions.push({ tool_call_id: act.tool_call_id, type: 'approve' });
      } else if (draft.type === 'edit') {
        let parsed: Record<string, unknown>;
        try {
          parsed = JSON.parse(draft.argsText);
        } catch {
          setBannerError(`工具 ${act.tool_name} 修改后的参数不是合法 JSON`);
          return;
        }
        decisions.push({ tool_call_id: act.tool_call_id, type: 'edit', args: parsed });
      } else {
        const fb = draft.feedback.trim();
        if (!fb) {
          setBannerError('请填写驳回原因');
          return;
        }
        decisions.push({ tool_call_id: act.tool_call_id, type: 'reject', feedback: fb });
      }
    }

    setBannerError(null);
    const hasReject = decisions.some((d) => d.type === 'reject');
    const summary = decisions
      .map((d) =>
        d.type === 'approve'
          ? '通过 (approve)'
          : d.type === 'edit'
          ? '改参放行 (edit)'
          : `驳回 (reject: ${d.feedback})`,
      )
      .join('；');

    const now = new Date().toISOString();
    const resumeAssistantId = `mgr-${Date.now() + 1}`;

    updateThreads((prev) =>
      prev.map((th) =>
        th.threadId === tid
          ? {
              ...th,
              status: 'RUNNING',
              updatedAt: now,
              turns: [
                ...th.turns.map((t) =>
                  t.id === turnId
                    ? {
                        ...t,
                        interruptResolved: true,
                        resolvedRejected: hasReject,
                        resolvedSummary: `审批人 ${reviewerId} 已提交：${summary}`,
                      }
                    : t,
                ),
                {
                  id: resumeAssistantId,
                  role: 'assistant',
                  content: '',
                  timestamp: now,
                  streaming: true,
                  completedNodes: [],
                  toolResults: [],
                },
              ],
            }
          : th,
      ),
    );
    setInspectedTurnId(resumeAssistantId);
    setIsStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamMallGraphApprove(
        {
          thread_id: tid,
          reviewer_id: reviewerId.trim(),
          decisions,
        },
        makeHandlers(tid, resumeAssistantId),
        controller.signal,
      );
    } catch (err) {
      const errText =
        err instanceof ApiClientError ? `[${err.code}] ${err.message}` : '提交审批恢复执行失败';
      setBannerError(errText);
      // 恢复失败时允许重新提交审批卡片
      updateThreads((prev) =>
        prev.map((th) =>
          th.threadId === tid
            ? {
                ...th,
                status: 'WAITING_APPROVAL',
                turns: th.turns.map((t) => {
                  if (t.id === turnId) return { ...t, interruptResolved: false };
                  if (t.id === resumeAssistantId) return { ...t, streaming: false, error: errText };
                  return t;
                }),
              }
            : th,
        ),
      );
    } finally {
      setIsStreaming(false);
      abortRef.current = null;
    }
  };

  const handleCopy = async (key: string, val: string) => {
    try {
      await navigator.clipboard.writeText(val);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1500);
    } catch {
      // ignore
    }
  };

  const completedSet = useMemo(() => {
    return new Set((inspectedTurn?.completedNodes || []).map((n) => n.node));
  }, [inspectedTurn]);

  return (
    <div className="workspace-main">
      {/* 左侧排障会话列表 */}
      {!leftCollapsed && (
        <aside className="sidebar-left">
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <Radar size={14} />
              </span>
              <span>排障会话线程</span>
              <span className="badge badge-accent mono">{threads.length}</span>
            </div>
            <button
              type="button"
              className="btn-icon"
              title="收起左侧栏"
              onClick={() => {
                setLeftCollapsed(true);
                localStorage.setItem('mall_agent_mg_left_collapsed', '1');
              }}
            >
              <PanelLeftClose size={15} />
            </button>
          </div>

          <div className="hitl-identity-box">
            <div className="hitl-identity-field">
              <label htmlFor="mg-uid">user_id (正整数)</label>
              <input
                id="mg-uid"
                type="text"
                className="input-text mono"
                style={{ padding: '4px 8px', fontSize: 12 }}
                value={userIdInput}
                onChange={(e) => {
                  setUserIdInput(e.target.value);
                  localStorage.setItem('mall_agent_mg_uid', e.target.value);
                }}
              />
            </div>
            <div className="hitl-identity-field">
              <label htmlFor="mg-rid">reviewer_id (主管)</label>
              <input
                id="mg-rid"
                type="text"
                className="input-text mono"
                style={{ padding: '4px 8px', fontSize: 12 }}
                value={reviewerId}
                onChange={(e) => {
                  setReviewerId(e.target.value);
                  localStorage.setItem('mall_agent_mg_rid', e.target.value);
                }}
              />
            </div>
          </div>

          <div className="new-session-box" style={{ padding: '10px 12px' }}>
            <button
              type="button"
              className="btn btn-primary"
              disabled={isStreaming}
              onClick={() => createThread()}
            >
              <FilePlus2 size={14} />
              <span>新建排障会话</span>
            </button>
          </div>

          <div className="session-list">
            {threads.length === 0 ? (
              <div style={{ padding: '26px 14px', textAlign: 'center', fontSize: 12, color: 'var(--text-muted)' }}>
                点击上方新建或直接发送问题即可开始 <code className="md-inline-code">mall_graph</code> 并发排障。
              </div>
            ) : (
              threads.map((th) => {
                const isActive = th.threadId === activeThreadId;
                const isConfirmDel = confirmDeleteId === th.threadId;
                return (
                  <div
                    key={th.threadId}
                    role="button"
                    tabIndex={0}
                    className={`session-item ${isActive ? 'active' : ''}`}
                    onClick={() => {
                      setActiveThreadId(th.threadId);
                      setInspectedTurnId(null);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        setActiveThreadId(th.threadId);
                        setInspectedTurnId(null);
                      }
                    }}
                  >
                    <div className="session-item-top">
                      <span className="session-item-title">{th.title}</span>
                      <span style={{ fontSize: 11, color: 'var(--text-faint)' }}>
                        {formatTime(th.updatedAt)}
                      </span>
                    </div>
                    <div className="session-item-tags">
                      <span
                        className={`mini-tag ${
                          th.status === 'WAITING_APPROVAL'
                            ? 'badge-warn'
                            : th.status === 'COMPLETED'
                            ? 'status-active'
                            : ''
                        }`}
                      >
                        {th.status}
                      </span>
                      <span className="mini-tag mono">UID:{th.userId}</span>
                    </div>
                    <div className="session-item-meta">
                      <span className="mono">{th.threadId.slice(0, 14)}…</span>
                      <button
                        type="button"
                        className={`session-delete-btn ${isConfirmDel ? 'confirming' : ''}`}
                        onMouseLeave={() => {
                          if (isConfirmDel) setConfirmDeleteId(null);
                        }}
                        onClick={(e) => handleDeleteThread(th.threadId, e)}
                      >
                        <Trash2 size={11} />
                        {isConfirmDel && <span>移除?</span>}
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>

          <form className="attach-session-footer" onSubmit={handleAttachThread}>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <Link2 size={13} color="var(--text-faint)" style={{ flexShrink: 0 }} />
              <input
                type="text"
                className="input-text mono"
                style={{ fontSize: 11.5, padding: '5px 8px' }}
                placeholder="输入指定 thread_id 续接..."
                value={attachInput}
                onChange={(e) => setAttachInput(e.target.value)}
              />
              <button type="submit" className="btn btn-secondary btn-sm" disabled={!attachInput.trim()}>
                挂载
              </button>
            </div>
          </form>
        </aside>
      )}

      {/* 中间对话与审批主窗口 */}
      <section className="center-pane">
        <div className="chat-header-bar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0 }}>
            {leftCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                onClick={() => {
                  setLeftCollapsed(false);
                  localStorage.setItem('mall_agent_mg_left_collapsed', '0');
                }}
              >
                <PanelLeftOpen size={15} />
                <span>会话 ({threads.length})</span>
              </button>
            )}
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 680, fontSize: 14.5, color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <span>{activeThread?.title || '商城排障智能体 (mall_graph)'}</span>
                <span className="badge badge-accent mono">/api/v1/agent/graph</span>
                {activeThread && (
                  <span
                    className={`badge ${
                      activeThread.status === 'WAITING_APPROVAL'
                        ? 'badge-warn'
                        : activeThread.status === 'COMPLETED'
                        ? 'badge-success'
                        : ''
                    }`}
                  >
                    {activeThread.status}
                  </span>
                )}
              </div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: 6 }}>
                <span className="mono">
                  {activeThreadId ? `thread_id: ${activeThreadId}` : 'POST /chat & POST /approve'}
                </span>
                {activeThreadId && (
                  <button
                    type="button"
                    className="btn-icon"
                    style={{ padding: 2 }}
                    onClick={() => void handleCopy('tid', activeThreadId)}
                  >
                    {copiedKey === 'tid' ? <Check size={12} color="#10b981" /> : <Copy size={12} />}
                  </button>
                )}
              </div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span className="badge badge-tool mono">
              user:{userIdInput} · reviewer:{reviewerId}
            </span>
            {rightCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                onClick={() => {
                  setRightCollapsed(false);
                  localStorage.setItem('mall_agent_mg_right_collapsed', '0');
                }}
              >
                <PanelRightOpen size={15} />
                <span>图拓扑</span>
              </button>
            )}
          </div>
        </div>

        <div className="chat-stream">
          {bannerError && (
            <div className="alert-banner error" style={{ maxWidth: 840, margin: '0 auto', width: '100%' }}>
              <AlertCircle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
              <div style={{ flex: 1 }}>{bannerError}</div>
            </div>
          )}

          {!activeThread || activeThread.turns.length === 0 ? (
            <div className="empty-hero">
              <div className="hero-top-row">
                <div>
                  <div className="hero-badge-row">
                    <span className="badge badge-accent">
                      <Sparkles size={11} /> Send API 双路并发扇出
                    </span>
                    <span className="badge badge-tool">
                      <Wrench size={11} /> 动态 MCP 工具绑定
                    </span>
                    <span className="badge badge-success">
                      <ShieldCheck size={11} /> 护栏 + HITL 人工审批
                    </span>
                  </div>
                  <h2>商城智能排障与线上补偿中枢</h2>
                  <p>
                    对接 <code className="md-inline-code">POST /api/v1/agent/graph/chat</code> 与{' '}
                    <code className="md-inline-code">/approve</code>。自动识别简单咨询或线上故障，并发拉取排障手册与订单/支付网关日志，高危操作经护栏与主管审批后通过远端 MCP 工具执行。
                  </p>
                </div>
                <div className="hero-orb">
                  <Radar size={23} />
                </div>
              </div>

              <div className="pipeline-strip">
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 01</span>
                  <span className="pipeline-step-label">router 意图与单号分流</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 02</span>
                  <span className="pipeline-step-label">SOP 手册 + 网关日志并发</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 03</span>
                  <span className="pipeline-step-label">护栏校验 + HITL 审批</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 04</span>
                  <span className="pipeline-step-label">MCP 执行与会话落库</span>
                </div>
              </div>

              <div className="prompt-grid">
                {QUICK_PROMPTS.map((item) => {
                  const IconComp = item.icon;
                  return (
                    <button
                      key={item.text}
                      type="button"
                      className="prompt-chip"
                      disabled={isStreaming}
                      onClick={() => void handleSend(item.text)}
                    >
                      <span className="prompt-chip-tag">
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                          <IconComp size={12} />
                          {item.tag}
                        </span>
                        <ArrowUpRight size={13} />
                      </span>
                      <span>{item.text}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : (
            activeThread.turns.map((turn) => {
              const nodeBoxCollapsed = !!collapsedNodesBox[turn.id];
              const nodeCount = turn.completedNodes?.length || 0;
              return (
                <div
                  key={turn.id}
                  className={`msg-turn ${turn.role}`}
                  onClick={() => {
                    if (turn.role === 'assistant') setInspectedTurnId(turn.id);
                  }}
                >
                  <div className={`msg-avatar ${turn.role}`}>
                    {turn.role === 'assistant' ? <Radar size={17} /> : <User size={16} />}
                  </div>

                  <div className="msg-content-col">
                    <div className="msg-role-label">
                      <span>{turn.role === 'user' ? `用户 #${activeThread.userId}` : '商城排障智能体'}</span>
                      {turn.replyNode && (
                        <span className="badge mono" style={{ padding: '0 6px', fontSize: 10.5 }}>
                          {turn.replyNode}
                        </span>
                      )}
                      <span>·</span>
                      <span className="mono">{formatTime(turn.timestamp)}</span>
                    </div>

                    {/* 节点完成进度条 */}
                    {turn.role === 'assistant' && nodeCount > 0 && (
                      <div className="lg-progress-box">
                        <button
                          type="button"
                          className="lg-progress-header"
                          onClick={(e) => {
                            e.stopPropagation();
                            setCollapsedNodesBox((p) => ({ ...p, [turn.id]: !p[turn.id] }));
                          }}
                        >
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                            <CheckCircle2 size={13} color="var(--emerald-text)" />
                            <span>已执行完成 {nodeCount} 个排障图节点</span>
                          </span>
                          {nodeBoxCollapsed ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
                        </button>
                        {!nodeBoxCollapsed && (
                          <div className="lg-progress-body">
                            <div className="lg-node-pills">
                              {turn.completedNodes!.map((n) => (
                                <span key={n.node} className="badge badge-success">
                                  <Check size={11} />
                                  <span>{n.title}</span>
                                </span>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    )}

                    {/* MCP 工具执行结果 */}
                    {turn.toolResults && turn.toolResults.length > 0 && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, width: '100%' }}>
                        {turn.toolResults.map((tr, idx) => (
                          <div key={`${tr.tool_call_id}-${idx}`} className="inline-tool-trace">
                            <div className="inline-tool-header" style={{ cursor: 'default' }}>
                              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                                <Wrench size={12} />
                                <span className="mono">
                                  {tr.tool} → status={tr.status}
                                </span>
                              </span>
                              <span className="mono" style={{ fontSize: 11 }}>{tr.tool_call_id.slice(0, 12)}</span>
                            </div>
                            <div className="inline-tool-body">
                              <pre className="code-snippet" style={{ margin: 0 }}>{tr.content}</pre>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    {/* 文本回复 */}
                    {(turn.role === 'user' || turn.content || turn.streaming || turn.error) && (
                      <div className={`msg-bubble ${turn.error ? 'error-bubble' : ''}`}>
                        {turn.error ? (
                          turn.error
                        ) : turn.role === 'assistant' ? (
                          turn.content ? (
                            <RichMessageContent content={turn.content} streaming={turn.streaming} />
                          ) : (
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, color: 'var(--text-muted)', fontSize: 13 }}>
                              <Loader2 size={14} className="spin" color="var(--brand-600)" />
                              <span>正在并发检索排障手册与订单网关数据...</span>
                            </span>
                          )
                        ) : (
                          turn.content
                        )}
                      </div>
                    )}

                    {/* 高对比度实色横幅 HITL 审批卡片 */}
                    {turn.interrupt && (() => {
                      const stateKind = !turn.interruptResolved
                        ? 'pending'
                        : turn.resolvedRejected
                        ? 'rejected'
                        : 'approved';
                      const actions = turn.interrupt.payload.pending_actions || [];
                      return (
                        <div className={`hitl-interrupt-card ${turn.interruptResolved ? 'resolved' : ''} ${turn.resolvedRejected ? 'rejected' : ''}`}>
                          <div className={`hitl-card-banner ${stateKind}`}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                              {stateKind === 'pending' ? (
                                <ShieldAlert size={20} />
                              ) : stateKind === 'rejected' ? (
                                <XCircle size={20} />
                              ) : (
                                <CheckCircle2 size={20} />
                              )}
                              <div style={{ fontWeight: 750, fontSize: 14.5, display: 'flex', alignItems: 'center', gap: 8 }}>
                                <span>
                                  {stateKind === 'pending'
                                    ? '高危 MCP 操作已挂起 · 等待主管审批'
                                    : stateKind === 'rejected'
                                    ? '高危 MCP 操作已被人工驳回'
                                    : '高危 MCP 操作已人工审批放行'}
                                </span>
                                <span className="hitl-banner-pill mono">
                                  {stateKind === 'pending' ? 'WAITING_APPROVAL' : stateKind === 'rejected' ? 'REJECTED' : 'APPROVED'}
                                </span>
                              </div>
                            </div>
                            <span className="hitl-banner-pill mono" style={{ fontSize: 10.5 }}>
                              ID: {turn.interrupt.interrupt_id.slice(0, 12)}…
                            </span>
                          </div>

                          <div className="hitl-card-body">
                            {turn.interruptResolved ? (
                              <>
                                <div className={`hitl-resolved-bar ${turn.resolvedRejected ? 'rejected' : ''}`}>
                                  <span style={{ fontWeight: 700, color: turn.resolvedRejected ? 'var(--rose-text)' : 'var(--emerald-text)' }}>
                                    {turn.resolvedSummary}
                                  </span>
                                </div>
                                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                                  {actions.map((act) => (
                                    <span key={act.tool_call_id} className="badge mono" style={{ fontSize: 11.5 }}>
                                      {act.tool_name}({JSON.stringify(act.args)})
                                    </span>
                                  ))}
                                </div>
                              </>
                            ) : (
                              <>
                                {turn.interrupt.payload.order_context &&
                                  Object.keys(turn.interrupt.payload.order_context).length > 0 && (
                                    <div className="summary-card" style={{ padding: '8px 11px' }}>
                                      <div style={{ fontSize: 11, fontWeight: 650, color: 'var(--text-muted)', marginBottom: 4 }}>
                                        关联订单快照 (order_context)
                                      </div>
                                      <pre className="code-snippet" style={{ margin: 0 }}>
                                        {JSON.stringify(turn.interrupt.payload.order_context, null, 2)}
                                      </pre>
                                    </div>
                                  )}

                                {actions.map((act) => {
                                  const draft = getDraft(turn.interrupt!.interrupt_id, act.tool_call_id, act.args);
                                  return (
                                    <div key={act.tool_call_id} className="hitl-action-item">
                                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                                        <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                                          <span className="badge badge-danger mono">
                                            {act.risk?.level || 'P0'} · {act.risk?.category || '高危 MCP 工具'}
                                          </span>
                                          <strong className="mono" style={{ fontSize: 13 }}>{act.tool_name}</strong>
                                        </div>
                                        <span className="mono" style={{ fontSize: 11, color: 'var(--text-faint)' }}>
                                          {act.tool_call_id}
                                        </span>
                                      </div>

                                      <div className="hitl-decision-tabs">
                                        {act.allowed_decisions.includes('approve') && (
                                          <button
                                            type="button"
                                            className={`hitl-decision-btn ${draft.type === 'approve' ? 'active-approve' : ''}`}
                                            onClick={() => setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { type: 'approve' }, act.args)}
                                          >
                                            <CheckCircle2 size={13} />
                                            <span>通过 (Approve)</span>
                                          </button>
                                        )}
                                        {act.allowed_decisions.includes('edit') && (
                                          <button
                                            type="button"
                                            className={`hitl-decision-btn ${draft.type === 'edit' ? 'active-edit' : ''}`}
                                            onClick={() => setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { type: 'edit' }, act.args)}
                                          >
                                            <Edit3 size={13} />
                                            <span>改参放行 (Edit)</span>
                                          </button>
                                        )}
                                        {act.allowed_decisions.includes('reject') && (
                                          <button
                                            type="button"
                                            className={`hitl-decision-btn ${draft.type === 'reject' ? 'active-reject' : ''}`}
                                            onClick={() => setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { type: 'reject' }, act.args)}
                                          >
                                            <XCircle size={13} />
                                            <span>驳回 (Reject)</span>
                                          </button>
                                        )}
                                      </div>

                                      {draft.type === 'approve' && (
                                        <pre className="code-snippet" style={{ margin: 0 }}>
                                          {JSON.stringify(act.args, null, 2)}
                                        </pre>
                                      )}

                                      {draft.type === 'edit' && (
                                        <div>
                                          <div style={{ fontSize: 11.5, color: 'var(--sky-text)', marginBottom: 4 }}>
                                            编辑工具入参 JSON：
                                          </div>
                                          <textarea
                                            className="hitl-args-textarea"
                                            value={draft.argsText}
                                            onChange={(e) => setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { argsText: e.target.value }, act.args)}
                                          />
                                        </div>
                                      )}

                                      {draft.type === 'reject' && (
                                        <div>
                                          <div style={{ fontSize: 11.5, color: 'var(--rose-text)', marginBottom: 4 }}>
                                            驳回理由（将反馈给模型调整方案）：
                                          </div>
                                          <input
                                            type="text"
                                            className="input-text"
                                            value={draft.feedback}
                                            onChange={(e) => setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { feedback: e.target.value }, act.args)}
                                          />
                                        </div>
                                      )}
                                    </div>
                                  );
                                })}

                                <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                                  <button
                                    type="button"
                                    className="btn btn-primary"
                                    disabled={isStreaming}
                                    onClick={() => void handleSubmitApprove(activeThread.threadId, turn.id, turn.interrupt!)}
                                  >
                                    <ClipboardCheck size={14} />
                                    <span>提交审批并恢复执行 (/approve)</span>
                                  </button>
                                </div>
                              </>
                            )}
                          </div>
                        </div>
                      );
                    })()}

                    {turn.role === 'assistant' && !turn.streaming && (turn.checkpointId || turn.durationMs || turn.doneStatus) && (
                      <div className="msg-telemetry-bar">
                        {turn.doneStatus && (
                          <span className={`badge ${turn.doneStatus === 'WAITING_APPROVAL' ? 'badge-warn' : 'badge-success'}`}>
                            {turn.doneStatus}
                          </span>
                        )}
                        {turn.checkpointId && (
                          <button
                            type="button"
                            className="badge badge-accent mono"
                            style={{ cursor: 'pointer' }}
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleCopy(`ck-${turn.id}`, turn.checkpointId!);
                            }}
                          >
                            <GitCommitHorizontal size={11} />
                            <span>
                              {copiedKey === `ck-${turn.id}` ? '已复制' : `ckpt:${turn.checkpointId.slice(0, 10)}…`}
                            </span>
                          </button>
                        )}
                        {typeof turn.durationMs === 'number' && (
                          <span className="badge mono">{turn.durationMs} ms</span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              );
            })
          )}
          <div ref={streamEndRef} />
        </div>

        <div className="composer-wrap">
          <div className="composer-box">
            <textarea
              className="composer-textarea"
              placeholder={
                activeThread?.status === 'WAITING_APPROVAL'
                  ? '当前会话正在等待主管审批，请先在上方卡片提交审批决策...'
                  : '输入排障问题、订单号或错误码（如 ERR_PAY_4002），支持基于同一 thread_id 多轮排障...'
              }
              maxLength={4000}
              value={inputText}
              disabled={isStreaming || activeThread?.status === 'WAITING_APPROVAL'}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  void handleSend();
                }
              }}
            />
            <div className="composer-footer">
              <div className="composer-hint">
                <span className="mono">{inputText.trim().length} / 4000</span>
                <span>·</span>
                <span className="mono">thread={activeThreadId ? activeThreadId.slice(0, 14) : 'auto'}</span>
              </div>
              {isStreaming ? (
                <button type="button" className="btn btn-danger-soft" onClick={handleStopStream}>
                  <Square size={13} />
                  <span>停止</span>
                </button>
              ) : (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={!inputText.trim() || activeThread?.status === 'WAITING_APPROVAL'}
                  onClick={() => void handleSend()}
                >
                  <Send size={14} />
                  <span>发起排障</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* 右侧拓扑图与事件时间轴 */}
      {!rightCollapsed && (
        <aside className="inspector-right" style={{ width: 386 }}>
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <Activity size={14} />
              </span>
              <span>mall_graph 拓扑与事件流</span>
            </div>
            <button
              type="button"
              className="btn-icon"
              onClick={() => {
                setRightCollapsed(true);
                localStorage.setItem('mall_agent_mg_right_collapsed', '1');
              }}
            >
              <PanelRightClose size={15} />
            </button>
          </div>

          <div className="pane-body-scroll">
            <div className="inspector-section">
              <div className="inspector-section-title">
                <span>执行节点拓扑 ({MALL_GRAPH_NODES.length} Nodes)</span>
                <span className="badge mono">{completedSet.size} / {MALL_GRAPH_NODES.length}</span>
              </div>
              <div className="dag-node-list">
                {MALL_GRAPH_NODES.map((node) => {
                  const done = completedSet.has(node.id);
                  return (
                    <div key={node.id} className={`dag-node-item ${done ? 'completed' : ''}`}>
                      <div style={{ minWidth: 0 }}>
                        <div className="mono" style={{ fontSize: 11.5, fontWeight: 680, color: done ? 'var(--emerald-text)' : 'var(--text-secondary)' }}>
                          {node.label}
                        </div>
                        <div style={{ fontSize: 11.2, color: 'var(--text-muted)' }}>{node.cn}</div>
                      </div>
                      {done ? <CheckCircle2 size={15} color="var(--emerald-text)" /> : <CircleDot size={14} color="var(--text-faint)" />}
                    </div>
                  );
                })}
              </div>
            </div>

            {activeThread?.latestCheckpointId && (
              <div className="inspector-section">
                <div className="inspector-section-title">
                  <span>最新 Checkpoint</span>
                  <button
                    type="button"
                    className="btn-icon"
                    style={{ padding: 2 }}
                    onClick={() => void handleCopy('insp-ck', activeThread.latestCheckpointId!)}
                  >
                    {copiedKey === 'insp-ck' ? <Check size={12} color="#10b981" /> : <Copy size={12} />}
                  </button>
                </div>
                <div className="summary-card mono" style={{ fontSize: 11.2, wordBreak: 'break-all' }}>
                  {activeThread.latestCheckpointId}
                </div>
              </div>
            )}

            <div className="inspector-section">
              <div className="inspector-section-title">
                <span>实时 SSE 事件帧日志</span>
                <span className="badge mono">{activeThread?.eventLogs.length || 0}</span>
              </div>
              {!activeThread || activeThread.eventLogs.length === 0 ? (
                <div className="summary-card" style={{ color: 'var(--text-faint)' }}>
                  发起排障对话后，实时展示 <code className="md-inline-code">node_completed</code>、
                  <code className="md-inline-code">tool_result</code>、
                  <code className="md-inline-code">interrupt</code> 与{' '}
                  <code className="md-inline-code">done</code> 事件帧。
                </div>
              ) : (
                <div className="timeline-list">
                  {activeThread.eventLogs.map((ev) => (
                    <div key={ev.id} className="timeline-row">
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                        <span
                          className={`badge mono ${
                            ev.event === 'node_completed' || ev.event === 'done'
                              ? 'badge-success'
                              : ev.event === 'interrupt'
                              ? 'badge-warn'
                              : ev.event === 'tool_result'
                              ? 'badge-tool'
                              : ev.event === 'error'
                              ? 'badge-danger'
                              : 'badge-accent'
                          }`}
                          style={{ fontSize: 10.5, padding: '1px 6px' }}
                        >
                          {ev.event}
                        </span>
                        <span className="mono" style={{ fontSize: 10.5, color: 'var(--text-faint)' }}>
                          +{ev.offsetMs}ms
                        </span>
                      </div>
                      <div style={{ fontSize: 11.2, color: 'var(--text-muted)', wordBreak: 'break-all' }}>
                        {ev.summary}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </aside>
      )}
    </div>
  );
};
