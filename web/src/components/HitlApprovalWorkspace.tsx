import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertCircle,
  ArrowUpRight,
  BellRing,
  Bot,
  Check,
  CheckCircle2,
  ClipboardCheck,
  Copy,
  Edit3,
  FolderPlus,
  Link2,
  Loader2,
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  PauseCircle,
  RefreshCw,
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
import {
  getGraphRunStatus,
  listPendingApprovals,
  resumeGraphRun,
  streamGraphRun,
} from '../api/client';
import {
  ApiClientError,
  GraphDecision,
  GraphEventLogEntry,
  GraphInterruptEvent,
  GraphPendingApprovalRow,
  GraphRunStatusData,
  GraphThreadRecord,
  GraphToolResultEvent,
  GraphTurnMessage,
} from '../types/api';
import { RichMessageContent } from './RichMessageContent';

const THREADS_STORAGE_KEY = 'mall_agent_hitl_threads_v1';

const HITL_QUICK_PROMPTS = [
  {
    tag: '低风险只读查询',
    icon: Wrench,
    text: '帮我查一下订单 ORD-1001 的商品详情和冷链物流状态',
  },
  {
    tag: '高危退款 (触发审批挂起)',
    icon: ShieldAlert,
    text: '我的车厘子订单 ORD-1001 有部分坏果，帮我申请退款 99 元',
  },
  {
    tag: '大额数码订单查询',
    icon: MessageSquare,
    text: '查一下我的订单 ORD-1002 到哪了？',
  },
  {
    tag: '高危退款 (测试人工修改/驳回)',
    icon: Edit3,
    text: '帮我给订单 ORD-1001 申请全额退款 198 元，原因是果子全部坏了',
  },
];

const THREAD_CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const THREAD_CACHE_MAX_ITEMS = 20;

function pruneThreads(list: GraphThreadRecord[]): GraphThreadRecord[] {
  const cutoff = Date.now() - THREAD_CACHE_TTL_MS;
  return list
    .filter((item) => {
      const ts = Date.parse(item.updatedAt || item.createdAt || '');
      return Number.isFinite(ts) && ts >= cutoff;
    })
    .slice(0, THREAD_CACHE_MAX_ITEMS);
}

function loadThreads(): GraphThreadRecord[] {
  try {
    const raw = localStorage.getItem(THREADS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const pruned = pruneThreads(parsed);
    if (pruned.length !== parsed.length) {
      localStorage.setItem(THREADS_STORAGE_KEY, JSON.stringify(pruned));
    }
    return pruned;
  } catch {
    return [];
  }
}

function saveThreads(list: GraphThreadRecord[]) {
  try {
    localStorage.setItem(THREADS_STORAGE_KEY, JSON.stringify(pruneThreads(list)));
  } catch {
    // ignore storage quota errors
  }
}

function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString('zh-CN', {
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

export const HitlApprovalWorkspace: React.FC = () => {
  const [graphUserId, setGraphUserId] = useState<string>(
    () => localStorage.getItem('mall_agent_hitl_uid') || 'u_1001',
  );
  const [reviewerId, setReviewerId] = useState<string>(
    () => localStorage.getItem('mall_agent_hitl_rid') || 'reviewer_01',
  );

  const [threads, setThreads] = useState<GraphThreadRecord[]>(() => loadThreads());
  const [activeThreadId, setActiveThreadId] = useState<string | null>(() => {
    const existing = loadThreads();
    return existing[0]?.threadId || null;
  });

  const [pendingApprovals, setPendingApprovals] = useState<GraphPendingApprovalRow[]>([]);
  const [loadingPending, setLoadingPending] = useState(false);

  const [remoteStatus, setRemoteStatus] = useState<GraphRunStatusData | null>(null);
  const [loadingStatus, setLoadingStatus] = useState(false);

  const [attachThreadInput, setAttachThreadInput] = useState('');
  const [inputText, setInputText] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  // 人工审批表单状态：key = `${interrupt_id}:${tool_call_id}`
  const [decisionDrafts, setDecisionDrafts] = useState<Record<string, ActionDraft>>({});

  const [leftCollapsed, setLeftCollapsed] = useState<boolean>(
    () => localStorage.getItem('mall_agent_hitl_left_collapsed') === '1',
  );
  const [rightCollapsed, setRightCollapsed] = useState<boolean>(
    () => localStorage.getItem('mall_agent_hitl_right_collapsed') === '1',
  );

  const abortRef = useRef<AbortController | null>(null);
  const streamEndRef = useRef<HTMLDivElement | null>(null);

  const updateThreads = useCallback(
    (updater: (prev: GraphThreadRecord[]) => GraphThreadRecord[]) => {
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

  const fetchPending = useCallback(async () => {
    setLoadingPending(true);
    try {
      const res = await listPendingApprovals();
      setPendingApprovals(res.data);
    } catch {
      // ignore initial offline error
    } finally {
      setLoadingPending(false);
    }
  }, []);

  const syncThreadStatus = useCallback(
    async (tid: string) => {
      setLoadingStatus(true);
      try {
        const res = await getGraphRunStatus(tid);
        setRemoteStatus(res.data);
        updateThreads((prev) =>
          prev.map((th) =>
            th.threadId === tid ? { ...th, status: res.data.status } : th,
          ),
        );
      } catch {
        setRemoteStatus(null);
      } finally {
        setLoadingStatus(false);
      }
    },
    [updateThreads],
  );

  useEffect(() => {
    void fetchPending();
  }, [fetchPending]);

  useEffect(() => {
    if (activeThreadId) {
      void syncThreadStatus(activeThreadId);
    } else {
      setRemoteStatus(null);
    }
  }, [activeThreadId, syncThreadStatus]);

  useEffect(() => {
    streamEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [activeThread?.turns.length, isStreaming]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const initDraftsForInterrupt = (intr: GraphInterruptEvent) => {
    setDecisionDrafts((prev) => {
      const next = { ...prev };
      for (const act of intr.payload.actions || []) {
        const k = `${intr.interrupt_id}:${act.tool_call_id}`;
        if (!next[k]) {
          next[k] = {
            type: 'approve',
            argsText: JSON.stringify(act.args ?? {}, null, 2),
            feedback: '金额或参数不符合售后规范，请核实后重新提交',
          };
        }
      }
      return next;
    });
  };

  const getDraft = (interruptId: string, toolCallId: string, defaultArgs: Record<string, unknown>): ActionDraft => {
    const k = `${interruptId}:${toolCallId}`;
    return (
      decisionDrafts[k] || {
        type: 'approve',
        argsText: JSON.stringify(defaultArgs ?? {}, null, 2),
        feedback: '金额或参数不符合售后规范，请核实后重新提交',
      }
    );
  };

  const setDraft = (interruptId: string, toolCallId: string, patch: Partial<ActionDraft>, defaultArgs: Record<string, unknown>) => {
    const k = `${interruptId}:${toolCallId}`;
    setDecisionDrafts((prev) => {
      const cur = prev[k] || {
        type: 'approve',
        argsText: JSON.stringify(defaultArgs ?? {}, null, 2),
        feedback: '金额或参数不符合售后规范，请核实后重新提交',
      };
      return { ...prev, [k]: { ...cur, ...patch } };
    });
  };

  const handleNewSession = () => {
    if (isStreaming) return;
    setActiveThreadId(null);
    setRemoteStatus(null);
    setBannerError(null);
  };

  const handleAttachThread = async (e: React.FormEvent) => {
    e.preventDefault();
    const tid = attachThreadInput.trim();
    if (!tid) return;
    setBannerError(null);
    setLoadingStatus(true);
    try {
      const res = await getGraphRunStatus(tid);
      setRemoteStatus(res.data);
      const now = new Date().toISOString();

      const pendingInterrupt: GraphInterruptEvent | undefined =
        res.data.pending && res.data.pending.length > 0
          ? {
              thread_id: tid,
              interrupt_id: res.data.pending[0].interrupt_id,
              payload: res.data.pending[0].payload,
            }
          : undefined;

      if (pendingInterrupt) {
        initDraftsForInterrupt(pendingInterrupt);
      }

      updateThreads((prev) => {
        if (prev.some((t) => t.threadId === tid)) {
          return prev.map((t) =>
            t.threadId === tid ? { ...t, status: res.data.status } : t,
          );
        }
        const turns: GraphTurnMessage[] = [];
        if (res.data.last_message || pendingInterrupt) {
          turns.push({
            id: `sync-${Date.now()}`,
            role: 'assistant',
            content: res.data.last_message || '',
            timestamp: now,
            interrupt: pendingInterrupt,
          });
        }
        return [
          {
            threadId: tid,
            userId: graphUserId,
            title: `挂载会话 ${tid.slice(0, 10)}`,
            status: res.data.status,
            createdAt: now,
            updatedAt: now,
            turns,
            eventLogs: [],
          },
          ...prev,
        ];
      });
      setActiveThreadId(tid);
      setAttachThreadInput('');
    } catch (err) {
      setBannerError(
        err instanceof ApiClientError
          ? `查询会话失败 [${err.httpStatus}]: ${err.message}`
          : '查询会话失败',
      );
    } finally {
      setLoadingStatus(false);
    }
  };

  const handleOpenPendingApproval = async (row: GraphPendingApprovalRow) => {
    const tid = row.thread_id;
    const intr: GraphInterruptEvent = {
      thread_id: tid,
      interrupt_id: row.interrupt_id,
      payload: row.payload,
    };
    initDraftsForInterrupt(intr);

    updateThreads((prev) => {
      const exists = prev.find((t) => t.threadId === tid);
      if (exists) {
        const hasInterruptTurn = exists.turns.some(
          (t) => t.interrupt?.interrupt_id === row.interrupt_id,
        );
        if (hasInterruptTurn) return prev;
        return prev.map((t) =>
          t.threadId === tid
            ? {
                ...t,
                status: 'interrupted',
                turns: [
                  ...t.turns,
                  {
                    id: `intr-${Date.now()}`,
                    role: 'assistant',
                    content: row.payload.agent_message || '',
                    timestamp: row.created_at,
                    interrupt: intr,
                  },
                ],
              }
            : t,
        );
      }
      return [
        {
          threadId: tid,
          userId: row.user_id,
          title: `待审批工单 ${tid.slice(0, 8)}`,
          status: 'interrupted',
          createdAt: row.created_at,
          updatedAt: row.created_at,
          turns: [
            {
              id: `intr-${Date.now()}`,
              role: 'assistant',
              content: row.payload.agent_message || '',
              timestamp: row.created_at,
              interrupt: intr,
            },
          ],
          eventLogs: [],
        },
        ...prev,
      ];
    });
    setActiveThreadId(tid);
    await syncThreadStatus(tid);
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
              turns: th.turns.map((t) =>
                t.streaming ? { ...t, streaming: false } : t,
              ),
            }
          : th,
      ),
    );
  };

  const createStreamHandlers = (
    initialThreadId: string | null,
    assistantTurnId: string,
    userMessageForTitle: string,
    onThreadCreated?: (newTid: string) => void,
  ) => {
    let resolvedThreadId = initialThreadId;
    let firstTokenLogged = false;

    const appendLog = (
      tid: string,
      event: GraphEventLogEntry['event'],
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
                  {
                    id: `ev-${Date.now()}-${Math.random()}`,
                    offsetMs,
                    event,
                    summary,
                  },
                ].slice(-40),
              }
            : th,
        ),
      );
    };

    const patchTurn = (
      tid: string,
      updater: (cur: GraphTurnMessage) => GraphTurnMessage,
      threadPatch?: Partial<GraphThreadRecord>,
    ) => {
      updateThreads((prev) =>
        prev.map((th) =>
          th.threadId === tid
            ? {
                ...th,
                updatedAt: new Date().toISOString(),
                ...threadPatch,
                turns: th.turns.map((t) =>
                  t.id === assistantTurnId ? updater(t) : t,
                ),
              }
            : th,
        ),
      );
    };

    return {
      onOpen: ({ requestId }: { requestId: string | null }) => {
        if (resolvedThreadId) {
          patchTurn(resolvedThreadId, (cur) => ({ ...cur, requestId }));
        }
      },
      onRunStarted: (ev: { thread_id: string }, offsetMs: number) => {
        const tid = ev.thread_id;
        if (!resolvedThreadId) {
          resolvedThreadId = tid;
          const now = new Date().toISOString();
          updateThreads((prev) => {
            if (prev.some((t) => t.threadId === tid)) return prev;
            return [
              {
                threadId: tid,
                userId: graphUserId,
                title: userMessageForTitle.slice(0, 20) || `会话 ${tid.slice(0, 8)}`,
                status: 'running',
                createdAt: now,
                updatedAt: now,
                turns: [
                  {
                    id: `hu-${Date.now()}`,
                    role: 'user',
                    content: userMessageForTitle,
                    timestamp: now,
                  },
                  {
                    id: assistantTurnId,
                    role: 'assistant',
                    content: '',
                    timestamp: now,
                    streaming: true,
                    toolResults: [],
                  },
                ],
                eventLogs: [],
              },
              ...prev,
            ];
          });
          setActiveThreadId(tid);
          onThreadCreated?.(tid);
        }
        appendLog(tid, 'run_started', offsetMs, `启动图执行 thread=${tid}`);
      },
      onToken: (ev: { text: string }, offsetMs: number) => {
        if (!resolvedThreadId) return;
        if (!firstTokenLogged) {
          firstTokenLogged = true;
          appendLog(resolvedThreadId, 'token', offsetMs, '开始流式输出 agent 回复');
        }
        patchTurn(resolvedThreadId, (cur) => ({
          ...cur,
          content: cur.content + (ev.text || ''),
        }));
      },
      onProgress: (ev: Record<string, unknown>, offsetMs: number) => {
        if (!resolvedThreadId) return;
        appendLog(resolvedThreadId, 'progress', offsetMs, JSON.stringify(ev));
      },
      onToolResult: (ev: GraphToolResultEvent, offsetMs: number) => {
        if (!resolvedThreadId) return;
        appendLog(
          resolvedThreadId,
          'tool_result',
          offsetMs,
          `工具 ${ev.tool} [${ev.status}]`,
        );
        patchTurn(resolvedThreadId, (cur) => ({
          ...cur,
          toolResults: [...(cur.toolResults || []), ev],
        }));
      },
      onInterrupt: (ev: GraphInterruptEvent, offsetMs: number) => {
        if (!resolvedThreadId) return;
        initDraftsForInterrupt(ev);
        appendLog(
          resolvedThreadId,
          'interrupt',
          offsetMs,
          `高危操作挂起待审批 (${ev.payload.actions?.map((a) => a.tool_name).join(', ')})`,
        );
        patchTurn(
          resolvedThreadId,
          (cur) => ({
            ...cur,
            interrupt: ev,
          }),
          { status: 'interrupted' },
        );
      },
      onDone: (ev: { thread_id: string; status: string }, durationMs: number) => {
        const tid = ev.thread_id || resolvedThreadId;
        if (!tid) return;
        appendLog(tid, 'done', durationMs, `运行结束 status=${ev.status}`);
        patchTurn(
          tid,
          (cur) => ({
            ...cur,
            streaming: false,
            doneStatus: ev.status,
            durationMs,
          }),
          { status: ev.status },
        );
        void fetchPending();
        void syncThreadStatus(tid);
      },
      onError: (ev: { thread_id?: string; message: string }, offsetMs: number) => {
        const tid = ev.thread_id || resolvedThreadId;
        if (!tid) return;
        appendLog(tid, 'error', offsetMs, ev.message);
        patchTurn(tid, (cur) => ({
          ...cur,
          streaming: false,
          error: ev.message,
        }));
      },
    };
  };

  // POST /api/v1/graph/runs/stream
  const handleSend = async (overrideMessage?: string) => {
    const msg = (overrideMessage ?? inputText).trim();
    if (!msg || isStreaming) return;
    if (!graphUserId.trim()) {
      setBannerError('请先填写 X-User-Id（如 u_1001）');
      return;
    }

    setBannerError(null);
    if (!overrideMessage) setInputText('');

    const now = new Date().toISOString();
    const assistantTurnId = `ha-${Date.now() + 1}`;
    const existingTid = activeThreadId;

    if (existingTid) {
      updateThreads((prev) =>
        prev.map((th) =>
          th.threadId === existingTid
            ? {
                ...th,
                status: 'running',
                updatedAt: now,
                turns: [
                  ...th.turns,
                  {
                    id: `hu-${Date.now()}`,
                    role: 'user',
                    content: msg,
                    timestamp: now,
                  },
                  {
                    id: assistantTurnId,
                    role: 'assistant',
                    content: '',
                    timestamp: now,
                    streaming: true,
                    toolResults: [],
                  },
                ],
              }
            : th,
        ),
      );
    }

    setIsStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;

    let trackedTid = existingTid;
    const handlers = createStreamHandlers(existingTid, assistantTurnId, msg, (newTid) => {
      trackedTid = newTid;
    });

    try {
      await streamGraphRun(
        graphUserId.trim(),
        {
          thread_id: existingTid,
          message: msg,
        },
        handlers,
        controller.signal,
      );
    } catch (err) {
      const errMsg =
        err instanceof ApiClientError
          ? `[HTTP ${err.httpStatus}] ${err.message}`
          : '调用审批流接口失败';
      setBannerError(errMsg);
      if (trackedTid) {
        updateThreads((prev) =>
          prev.map((th) =>
            th.threadId === trackedTid
              ? {
                  ...th,
                  turns: th.turns.map((t) =>
                    t.id === assistantTurnId
                      ? { ...t, streaming: false, error: errMsg }
                      : t,
                  ),
                }
              : th,
          ),
        );
      }
    } finally {
      setIsStreaming(false);
      abortRef.current = null;
    }
  };

  // POST /api/v1/graph/runs/resume
  const handleSubmitDecisions = async (
    threadId: string,
    turnId: string,
    intr: GraphInterruptEvent,
  ) => {
    if (isStreaming) return;
    if (!reviewerId.trim()) {
      setBannerError('请填写审批人 X-Reviewer-Id');
      return;
    }

    const decisions: GraphDecision[] = [];
    for (const act of intr.payload.actions || []) {
      const draft = getDraft(intr.interrupt_id, act.tool_call_id, act.args);
      if (draft.type === 'approve') {
        decisions.push({ type: 'approve', tool_call_id: act.tool_call_id });
      } else if (draft.type === 'edit') {
        let parsedArgs: Record<string, unknown>;
        try {
          parsedArgs = JSON.parse(draft.argsText);
        } catch {
          setBannerError(`工具 ${act.tool_name} 的修改参数不是合法 JSON`);
          return;
        }
        decisions.push({
          type: 'edit',
          tool_call_id: act.tool_call_id,
          args: parsedArgs,
        });
      } else {
        const fb = draft.feedback.trim();
        if (fb.length < 2) {
          setBannerError('驳回理由至少需要 2 个字符');
          return;
        }
        decisions.push({
          type: 'reject',
          tool_call_id: act.tool_call_id,
          feedback: fb,
        });
      }
    }

    setBannerError(null);
    const now = new Date().toISOString();
    const resumeAssistantId = `hra-${Date.now() + 1}`;
    const summaryText = decisions
      .map((d) =>
        d.type === 'approve'
          ? '通过 (approve)'
          : d.type === 'edit'
          ? '改参放行 (edit)'
          : `驳回 (reject: ${d.feedback})`,
      )
      .join('；');

    updateThreads((prev) =>
      prev.map((th) =>
        th.threadId === threadId
          ? {
              ...th,
              status: 'running',
              updatedAt: now,
              turns: [
                ...th.turns.map((t) =>
                  t.id === turnId
                    ? {
                        ...t,
                        interruptResolved: true,
                        resolvedSummary: `审批人 ${reviewerId} 已提交：${summaryText}`,
                      }
                    : t,
                ),
                {
                  id: resumeAssistantId,
                  role: 'assistant',
                  content: '',
                  timestamp: now,
                  streaming: true,
                  toolResults: [],
                },
              ],
            }
          : th,
      ),
    );

    setIsStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;

    const handlers = createStreamHandlers(threadId, resumeAssistantId, '');

    try {
      await resumeGraphRun(
        reviewerId.trim(),
        {
          thread_id: threadId,
          interrupt_id: intr.interrupt_id,
          decisions,
        },
        handlers,
        controller.signal,
      );
    } catch (err) {
      const errMsg =
        err instanceof ApiClientError
          ? `[HTTP ${err.httpStatus}] ${err.message}`
          : '提交审批决策失败';
      setBannerError(errMsg);
      updateThreads((prev) =>
        prev.map((th) =>
          th.threadId === threadId
            ? {
                ...th,
                turns: th.turns.map((t) =>
                  t.id === resumeAssistantId
                    ? { ...t, streaming: false, error: errMsg }
                    : t,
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

  const handleCopy = async (key: string, val: string) => {
    try {
      await navigator.clipboard.writeText(val);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1500);
    } catch {
      // ignore
    }
  };

  return (
    <div className="workspace-main">
      {/* 左侧审批队列与会话列表 */}
      {!leftCollapsed && (
        <aside className="sidebar-left">
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <ClipboardCheck size={14} />
              </span>
              <span>审批会话与队列</span>
            </div>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 2 }}>
              <button
                type="button"
                className="btn-icon"
                title="刷新待审批列表 GET /api/v1/graph/runs/approvals/pending"
                disabled={loadingPending}
                onClick={() => void fetchPending()}
              >
                <RefreshCw size={14} className={loadingPending ? 'spin' : ''} />
              </button>
              <button
                type="button"
                className="btn-icon"
                title="收起左侧栏"
                onClick={() => {
                  setLeftCollapsed(true);
                  localStorage.setItem('mall_agent_hitl_left_collapsed', '1');
                }}
              >
                <PanelLeftClose size={15} />
              </button>
            </div>
          </div>

          {/* 顾客 ID 与审批人 ID 双身份切换 */}
          <div className="hitl-identity-box">
            <div className="hitl-identity-field">
              <label htmlFor="hitl-uid">X-User-Id (顾客)</label>
              <input
                id="hitl-uid"
                type="text"
                className="input-text mono"
                style={{ padding: '4px 8px', fontSize: 12 }}
                value={graphUserId}
                onChange={(e) => {
                  setGraphUserId(e.target.value);
                  localStorage.setItem('mall_agent_hitl_uid', e.target.value);
                }}
              />
            </div>
            <div className="hitl-identity-field">
              <label htmlFor="hitl-rid">X-Reviewer-Id (审批)</label>
              <input
                id="hitl-rid"
                type="text"
                className="input-text mono"
                style={{ padding: '4px 8px', fontSize: 12 }}
                value={reviewerId}
                onChange={(e) => {
                  setReviewerId(e.target.value);
                  localStorage.setItem('mall_agent_hitl_rid', e.target.value);
                }}
              />
            </div>
          </div>

          <div className="new-session-box" style={{ padding: '10px 12px' }}>
            <button
              type="button"
              className="btn btn-primary"
              disabled={isStreaming}
              onClick={handleNewSession}
            >
              <FolderPlus size={14} />
              <span>新建 HITL 对话 (不传 thread_id)</span>
            </button>
          </div>

          {/* 待审批列表 (GET /api/v1/graph/runs/approvals/pending) */}
          <div className="hitl-section-divider">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
              <BellRing size={12} color="var(--amber-text)" /> 待办审批队列
            </span>
            <span className="badge badge-warn mono">{pendingApprovals.length}</span>
          </div>

          {pendingApprovals.length > 0 ? (
            <div className="hitl-pending-list">
              {pendingApprovals.map((row) => (
                <div
                  key={row.interrupt_id}
                  className="hitl-pending-card"
                  onClick={() => void handleOpenPendingApproval(row)}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11.5, fontWeight: 650 }}>
                    <span className="mono" style={{ color: 'var(--amber-text)' }}>
                      {row.payload.actions?.map((a) => a.tool_name).join(', ') || '高危操作'}
                    </span>
                    <span className="mono" style={{ color: 'var(--text-faint)' }}>
                      {formatTime(row.created_at)}
                    </span>
                  </div>
                  <div className="mono" style={{ fontSize: 11, color: 'var(--text-secondary)' }}>
                    thread: {row.thread_id.slice(0, 14)}… · user: {row.user_id}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ padding: '10px 14px', fontSize: 11.5, color: 'var(--text-faint)' }}>
              暂无待处理的高危审批单
            </div>
          )}

          {/* 本地历史会话列表 */}
          <div className="hitl-section-divider">
            <span>本地追踪会话</span>
            <span className="badge mono">{threads.length}</span>
          </div>

          <div className="session-list">
            {threads.length === 0 ? (
              <div style={{ padding: '22px 12px', textAlign: 'center', fontSize: 12, color: 'var(--text-muted)' }}>
                发送消息后将由服务端自动生成 <code className="md-inline-code">th_...</code> 会话 ID
              </div>
            ) : (
              threads.map((th) => {
                const isActive = th.threadId === activeThreadId;
                const isConfirming = confirmDeleteId === th.threadId;
                return (
                  <div
                    key={th.threadId}
                    role="button"
                    tabIndex={0}
                    className={`session-item ${isActive ? 'active' : ''}`}
                    onClick={() => setActiveThreadId(th.threadId)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') setActiveThreadId(th.threadId);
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
                          th.status === 'interrupted'
                            ? 'badge-warn'
                            : th.status === 'completed'
                            ? 'status-active'
                            : ''
                        }`}
                      >
                        {th.status}
                      </span>
                      <span className="mini-tag mono">{th.userId}</span>
                    </div>
                    <div className="session-item-meta">
                      <span className="mono">{th.threadId.slice(0, 14)}…</span>
                      <button
                        type="button"
                        className={`session-delete-btn ${isConfirming ? 'confirming' : ''}`}
                        onMouseLeave={() => {
                          if (isConfirming) setConfirmDeleteId(null);
                        }}
                        onClick={(e) => handleDeleteThread(th.threadId, e)}
                      >
                        <Trash2 size={11} />
                        {isConfirming && <span>移除?</span>}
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
                placeholder="输入 thread_id 查询状态..."
                value={attachThreadInput}
                onChange={(e) => setAttachThreadInput(e.target.value)}
              />
              <button
                type="submit"
                className="btn btn-secondary btn-sm"
                disabled={!attachThreadInput.trim()}
              >
                查询
              </button>
            </div>
          </form>
        </aside>
      )}

      {/* 中间对话与审批闭环主区 */}
      <section className="center-pane">
        <div className="chat-header-bar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0 }}>
            {leftCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                onClick={() => {
                  setLeftCollapsed(false);
                  localStorage.setItem('mall_agent_hitl_left_collapsed', '0');
                }}
              >
                <PanelLeftOpen size={15} />
                <span>审批队列 ({pendingApprovals.length})</span>
              </button>
            )}
            <div style={{ minWidth: 0 }}>
              <div
                style={{
                  fontWeight: 680,
                  fontSize: 14.5,
                  color: 'var(--text-primary)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  flexWrap: 'wrap',
                }}
              >
                <span>{activeThread?.title || '人机协同高危操作审批闭环 (HITL)'}</span>
                {activeThread && (
                  <span
                    className={`badge ${
                      activeThread.status === 'interrupted'
                        ? 'badge-warn'
                        : activeThread.status === 'completed'
                        ? 'badge-success'
                        : 'badge-accent'
                    }`}
                  >
                    {activeThread.status}
                  </span>
                )}
              </div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: 6 }}>
                <span className="mono">
                  {activeThreadId ? `thread_id: ${activeThreadId}` : 'POST /api/v1/graph/runs/stream & /resume'}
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

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
            <span className="badge badge-tool mono">
              顾客:{graphUserId} · 审批:{reviewerId}
            </span>
            {rightCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                onClick={() => {
                  setRightCollapsed(false);
                  localStorage.setItem('mall_agent_hitl_right_collapsed', '0');
                }}
              >
                <PanelRightOpen size={15} />
                <span>状态透视</span>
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
                      <Sparkles size={11} /> /graph/runs/stream
                    </span>
                    <span className="badge badge-warn">
                      <PauseCircle size={11} /> interrupt() 高危挂起
                    </span>
                    <span className="badge badge-success">
                      <ShieldCheck size={11} /> /resume CAS 幂等恢复
                    </span>
                  </div>
                  <h2>人机协同 (HITL) 高危操作审批中枢</h2>
                  <p>
                    当 Agent 发起退款、取消订单等高危工具调用时，状态机自动通过 <code className="md-inline-code">interrupt()</code> 冻结落库；
                    审批人可在页面直接执行 <strong>Approve (放行)</strong>、<strong>Edit (改参后放行)</strong> 或 <strong>Reject (驳回并反馈理由)</strong>。
                  </p>
                </div>
                <div className="hero-orb">
                  <ClipboardCheck size={23} />
                </div>
              </div>

              <div className="pipeline-strip">
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STEP 01</span>
                  <span className="pipeline-step-label">发起对话与只读查询</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STEP 02</span>
                  <span className="pipeline-step-label">高危工具触发挂起</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STEP 03</span>
                  <span className="pipeline-step-label">人工 Approve/Edit/Reject</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STEP 04</span>
                  <span className="pipeline-step-label">Command(resume) 恢复执行</span>
                </div>
              </div>

              <div className="prompt-grid">
                {HITL_QUICK_PROMPTS.map((item) => {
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
            activeThread.turns.map((turn) => (
              <div key={turn.id} className={`msg-turn ${turn.role === 'user' ? 'user' : 'assistant'}`}>
                <div className={`msg-avatar ${turn.role === 'user' ? 'user' : 'assistant'}`}>
                  {turn.role === 'user' ? <User size={16} /> : <Bot size={17} />}
                </div>

                <div className="msg-content-col">
                  <div className="msg-role-label">
                    <span>{turn.role === 'user' ? `顾客 (${activeThread.userId})` : 'HITL 售后智能体'}</span>
                    <span>·</span>
                    <span className="mono">{formatTime(turn.timestamp)}</span>
                  </div>

                  {/* 工具执行结果展示 (tool_result) */}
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

                  {/* AI 文本回复 */}
                  {(turn.content || turn.streaming || turn.error) && (
                    <div className={`msg-bubble ${turn.error ? 'error-bubble' : ''}`}>
                      {turn.error ? (
                        turn.error
                      ) : turn.role === 'user' ? (
                        turn.content
                      ) : turn.content ? (
                        <RichMessageContent content={turn.content} streaming={turn.streaming} />
                      ) : (
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, color: 'var(--text-muted)', fontSize: 13 }}>
                          <Loader2 size={14} className="spin" color="var(--brand-600)" />
                          <span>正在思考与调度工具...</span>
                        </span>
                      )}
                    </div>
                  )}

                  {/* 人工审批挂起卡片 (interrupt) */}
                  {turn.interrupt && (() => {
                    const isRejected =
                      !!turn.interruptResolved &&
                      !!turn.resolvedSummary?.includes('驳回 (reject');
                    const stateKind = !turn.interruptResolved
                      ? 'pending'
                      : isRejected
                      ? 'rejected'
                      : 'approved';
                    return (
                    <div
                      className={`hitl-interrupt-card ${
                        turn.interruptResolved ? 'resolved' : ''
                      } ${isRejected ? 'rejected' : ''}`}
                    >
                      <div className={`hitl-card-banner ${stateKind}`}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                          {stateKind === 'pending' ? (
                            <ShieldAlert size={20} />
                          ) : stateKind === 'rejected' ? (
                            <XCircle size={20} />
                          ) : (
                            <CheckCircle2 size={20} />
                          )}
                          <div>
                            <div style={{ fontWeight: 750, fontSize: 14.5, display: 'flex', alignItems: 'center', gap: 8 }}>
                              <span>
                                {stateKind === 'pending'
                                  ? '高危操作已挂起 · 等待人工审批'
                                  : stateKind === 'rejected'
                                  ? '高危操作已被人工驳回'
                                  : '高危操作已人工审批放行'}
                              </span>
                              <span className="hitl-banner-pill mono">
                                {stateKind === 'pending'
                                  ? 'PENDING'
                                  : stateKind === 'rejected'
                                  ? 'REJECTED'
                                  : 'APPROVED'}
                              </span>
                            </div>
                          </div>
                        </div>
                        <span className="hitl-banner-pill mono" style={{ fontSize: 10.5 }}>
                          ID: {turn.interrupt.interrupt_id.slice(0, 12)}…
                        </span>
                      </div>

                      <div className="hitl-card-body">
                      {turn.interruptResolved ? (
                        <>
                          <div className={`hitl-resolved-bar ${isRejected ? 'rejected' : ''}`}>
                            <span
                              style={{
                                fontWeight: 700,
                                color: isRejected ? 'var(--rose-text)' : 'var(--emerald-text)',
                              }}
                            >
                              {turn.resolvedSummary}
                            </span>
                          </div>
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                            {turn.interrupt.payload.actions?.map((act) => (
                              <span key={act.tool_call_id} className="badge mono" style={{ fontSize: 11.5 }}>
                                {act.tool_name}({JSON.stringify(act.args)})
                              </span>
                            ))}
                          </div>
                        </>
                      ) : (
                        <>
                          {turn.interrupt.payload.actions?.map((act) => {
                            const draft = getDraft(
                              turn.interrupt!.interrupt_id,
                              act.tool_call_id,
                              act.args,
                            );
                            return (
                              <div key={act.tool_call_id} className="hitl-action-item">
                                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                                  <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                                    <span className="badge badge-danger mono">
                                      {act.risk?.level || 'P0'} · {act.risk?.category || '高危操作'}
                                    </span>
                                    <strong className="mono" style={{ fontSize: 13 }}>
                                      {act.tool_name}
                                    </strong>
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
                                      onClick={() =>
                                        setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { type: 'approve' }, act.args)
                                      }
                                    >
                                      <CheckCircle2 size={13} />
                                      <span>通过 (Approve)</span>
                                    </button>
                                  )}
                                  {act.allowed_decisions.includes('edit') && (
                                    <button
                                      type="button"
                                      className={`hitl-decision-btn ${draft.type === 'edit' ? 'active-edit' : ''}`}
                                      onClick={() =>
                                        setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { type: 'edit' }, act.args)
                                      }
                                    >
                                      <Edit3 size={13} />
                                      <span>改参放行 (Edit)</span>
                                    </button>
                                  )}
                                  {act.allowed_decisions.includes('reject') && (
                                    <button
                                      type="button"
                                      className={`hitl-decision-btn ${draft.type === 'reject' ? 'active-reject' : ''}`}
                                      onClick={() =>
                                        setDraft(turn.interrupt!.interrupt_id, act.tool_call_id, { type: 'reject' }, act.args)
                                      }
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
                                      编辑工具入参 JSON（服务端会用 Pydantic Schema 强校验）：
                                    </div>
                                    <textarea
                                      className="hitl-args-textarea"
                                      value={draft.argsText}
                                      onChange={(e) =>
                                        setDraft(
                                          turn.interrupt!.interrupt_id,
                                          act.tool_call_id,
                                          { argsText: e.target.value },
                                          act.args,
                                        )
                                      }
                                    />
                                  </div>
                                )}

                                {draft.type === 'reject' && (
                                  <div>
                                    <div style={{ fontSize: 11.5, color: 'var(--rose-text)', marginBottom: 4 }}>
                                      驳回理由（将作为 ToolMessage 反馈给 Agent 调整方案，2~500 字）：
                                    </div>
                                    <input
                                      type="text"
                                      className="input-text"
                                      value={draft.feedback}
                                      onChange={(e) =>
                                        setDraft(
                                          turn.interrupt!.interrupt_id,
                                          act.tool_call_id,
                                          { feedback: e.target.value },
                                          act.args,
                                        )
                                      }
                                    />
                                  </div>
                                )}
                              </div>
                            );
                          })}

                          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                            <button
                              type="button"
                              className="btn btn-primary"
                              disabled={isStreaming}
                              onClick={() =>
                                void handleSubmitDecisions(
                                  activeThread.threadId,
                                  turn.id,
                                  turn.interrupt!,
                                )
                              }
                            >
                              <ClipboardCheck size={14} />
                              <span>提交审批并恢复执行 (/resume)</span>
                            </button>
                          </div>
                        </>
                      )}
                      </div>
                    </div>
                    );
                  })()}

                  {turn.role === 'assistant' && !turn.streaming && (turn.doneStatus || turn.durationMs) && (
                    <div className="msg-telemetry-bar">
                      {turn.doneStatus && (
                        <span className={`badge ${turn.doneStatus === 'interrupted' ? 'badge-warn' : 'badge-success'}`}>
                          status: {turn.doneStatus}
                        </span>
                      )}
                      {typeof turn.durationMs === 'number' && (
                        <span className="badge mono">{turn.durationMs} ms</span>
                      )}
                      {turn.requestId && (
                        <span className="badge mono">ReqID: {turn.requestId.slice(0, 8)}</span>
                      )}
                    </div>
                  )}
                </div>
              </div>
            ))
          )}
          <div ref={streamEndRef} />
        </div>

        {/* 底部输入区 */}
        <div className="composer-wrap">
          <div className="composer-box">
            <textarea
              className="composer-textarea"
              placeholder={
                activeThread?.status === 'interrupted'
                  ? '当前会话有待审批的高危操作，请先在上方卡片提交审批决策...'
                  : '输入售后请求（如：帮我给订单 ORD-1001 申请退款 99 元），Enter 发送...'
              }
              maxLength={2000}
              value={inputText}
              disabled={isStreaming || activeThread?.status === 'interrupted'}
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
                <span className="mono">{inputText.trim().length} / 2000</span>
                <span>·</span>
                <span className="mono">
                  {activeThreadId ? `thread=${activeThreadId.slice(0, 12)}…` : '自动创建新会话'}
                </span>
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
                  disabled={!inputText.trim() || activeThread?.status === 'interrupted'}
                  onClick={() => void handleSend()}
                >
                  <Send size={14} />
                  <span>发送运行</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* 右侧状态与 SSE 事件日志 */}
      {!rightCollapsed && (
        <aside className="inspector-right" style={{ width: 376 }}>
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <Activity size={14} />
              </span>
              <span>运行状态与事件透视</span>
            </div>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              {activeThreadId && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={loadingStatus}
                  onClick={() => void syncThreadStatus(activeThreadId)}
                >
                  <RefreshCw size={12} className={loadingStatus ? 'spin' : ''} />
                  <span>同步</span>
                </button>
              )}
              <button
                type="button"
                className="btn-icon"
                onClick={() => {
                  setRightCollapsed(true);
                  localStorage.setItem('mall_agent_hitl_right_collapsed', '1');
                }}
              >
                <PanelRightClose size={15} />
              </button>
            </div>
          </div>

          <div className="pane-body-scroll">
            {remoteStatus && (
              <div className="stat-grid-2">
                <div className="stat-card">
                  <div className="stat-label">服务端状态</div>
                  <div className="stat-value" style={{ fontSize: 15 }}>{remoteStatus.status}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">挂起审批数</div>
                  <div className="stat-value">{remoteStatus.pending.length}</div>
                </div>
              </div>
            )}

            <div className="inspector-section">
              <div className="inspector-section-title">
                <span>实时 SSE 事件帧日志</span>
                <span className="badge mono">{activeThread?.eventLogs.length || 0} events</span>
              </div>

              {!activeThread || activeThread.eventLogs.length === 0 ? (
                <div className="summary-card" style={{ color: 'var(--text-faint)' }}>
                  对接 <code className="md-inline-code">/api/v1/graph/runs/*</code>：实时追踪{' '}
                  <code className="md-inline-code">run_started</code>、
                  <code className="md-inline-code">tool_result</code>、
                  <code className="md-inline-code">interrupt</code>、
                  <code className="md-inline-code">token</code> 与{' '}
                  <code className="md-inline-code">done</code>。
                </div>
              ) : (
                <div className="timeline-list">
                  {activeThread.eventLogs.map((ev) => (
                    <div key={ev.id} className="timeline-row">
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                        <span
                          className={`badge mono ${
                            ev.event === 'interrupt'
                              ? 'badge-warn'
                              : ev.event === 'tool_result'
                              ? 'badge-tool'
                              : ev.event === 'done'
                              ? 'badge-success'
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
                      <div style={{ fontSize: 11.5, color: 'var(--text-muted)', wordBreak: 'break-all' }}>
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
