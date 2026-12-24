import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertCircle,
  ArrowUpRight,
  BadgeCheck,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  CircleDot,
  Coins,
  Copy,
  FilePlus2,
  GitCommitHorizontal,
  GitGraph,
  Link2,
  Loader2,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Send,
  ShieldCheck,
  Sparkles,
  Square,
  Ticket,
  Trash2,
  Truck,
  User,
  Workflow,
} from 'lucide-react';
import { streamAfterSalesChat } from '../api/client';
import {
  AfterSalesThreadRecord,
  AfterSalesTimelineEntry,
  AfterSalesTurnMessage,
  ApiClientError,
} from '../types/api';
import { RichMessageContent } from './RichMessageContent';

const THREADS_STORAGE_KEY = 'mall_agent_after_sales_threads_v1';

const GRAPH_NODES = [
  {
    id: 'classify_intent',
    label: 'classify_intent',
    cn: '售后意图解析与单号提取',
    stages: ['intent_recognition'],
  },
  {
    id: 'query_order',
    label: 'query_order',
    cn: '订单快照与冷链签收核验',
    stages: ['order_lookup', 'logistics_check'],
  },
  {
    id: 'match_policy',
    label: 'match_policy',
    cn: '生鲜坏单包赔规则匹配',
    stages: ['policy_matching'],
  },
  {
    id: 'generate_reply',
    label: 'generate_reply',
    cn: '诊断方案逐字流式生成',
    stages: ['reply_generation'],
  },
];

const AFTER_SALES_PROMPTS = [
  {
    tag: '生鲜坏单定损闪赔',
    icon: Coins,
    text: '我刚签收的智利车厘子订单 ORD-20261223 有一半果肉压坏出水了，怎么申请理赔？',
  },
  {
    tag: '冷链签收时效核验',
    icon: Truck,
    text: '帮我核实订单 ORD-20268801 的冷链物流签收时间，符合 24 小时坏单包赔吗？',
  },
  {
    tag: '多轮追问 (Checkpoint 记忆)',
    icon: GitCommitHorizontal,
    text: '刚才核准的赔付金额多久原路退回？损坏的车厘子还需要寄回吗？',
  },
  {
    tag: '外包装破损赔付方案',
    icon: ShieldCheck,
    text: '订单 ORD-20269912 收到时冷链冰袋化了导致果品变质，请帮我生成售后处理方案',
  },
];

function makeDefaultTicketId(): string {
  const num = Math.floor(10000 + Math.random() * 89999);
  return `ticket_${num}`;
}

const THREAD_CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const THREAD_CACHE_MAX_ITEMS = 20;

function pruneThreads(list: AfterSalesThreadRecord[]): AfterSalesThreadRecord[] {
  const cutoff = Date.now() - THREAD_CACHE_TTL_MS;
  return list
    .filter((item) => {
      const ts = Date.parse(item.updatedAt || item.createdAt || '');
      return Number.isFinite(ts) && ts >= cutoff;
    })
    .slice(0, THREAD_CACHE_MAX_ITEMS);
}

function loadThreads(): AfterSalesThreadRecord[] {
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

function saveThreads(list: AfterSalesThreadRecord[]) {
  try {
    localStorage.setItem(THREADS_STORAGE_KEY, JSON.stringify(pruneThreads(list)));
  } catch {
    // ignore quota error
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

export const AfterSalesWorkspace: React.FC = () => {
  const [threads, setThreads] = useState<AfterSalesThreadRecord[]>(() => {
    const existing = loadThreads();
    if (existing.length > 0) return existing;
    const now = new Date().toISOString();
    const initial: AfterSalesThreadRecord = {
      threadId: 'ticket_10086',
      title: '生鲜坏单快速理赔工单',
      createdAt: now,
      updatedAt: now,
      turns: [],
    };
    saveThreads([initial]);
    return [initial];
  });

  const [activeThreadId, setActiveThreadId] = useState<string | null>(() => {
    const existing = loadThreads();
    return existing[0]?.threadId || 'ticket_10086';
  });

  const [newTitle, setNewTitle] = useState('');
  const [customThreadInput, setCustomThreadInput] = useState('');
  const [inputText, setInputText] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);

  const [inspectedTurnId, setInspectedTurnId] = useState<string | null>(null);
  const [collapsedSteps, setCollapsedSteps] = useState<Record<string, boolean>>({});
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const [leftCollapsed, setLeftCollapsed] = useState<boolean>(() => {
    return localStorage.getItem('mall_agent_lg_left_collapsed') === '1';
  });
  const [rightCollapsed, setRightCollapsed] = useState<boolean>(() => {
    return localStorage.getItem('mall_agent_lg_right_collapsed') === '1';
  });

  const abortRef = useRef<AbortController | null>(null);
  const streamEndRef = useRef<HTMLDivElement | null>(null);

  const toggleLeft = (collapsed: boolean) => {
    setLeftCollapsed(collapsed);
    localStorage.setItem('mall_agent_lg_left_collapsed', collapsed ? '1' : '0');
  };

  const toggleRight = (collapsed: boolean) => {
    setRightCollapsed(collapsed);
    localStorage.setItem('mall_agent_lg_right_collapsed', collapsed ? '1' : '0');
  };

  const updateThreads = (
    updater: (prev: AfterSalesThreadRecord[]) => AfterSalesThreadRecord[],
  ) => {
    setThreads((prev) => {
      const next = updater(prev);
      saveThreads(next);
      return next;
    });
  };

  const activeThread = useMemo(
    () => threads.find((t) => t.threadId === activeThreadId) || null,
    [threads, activeThreadId],
  );

  const activeTurns = useMemo(() => activeThread?.turns || [], [activeThread]);

  const inspectedTurn = useMemo(() => {
    const assistantTurns = activeTurns.filter((t) => t.role === 'assistant');
    if (assistantTurns.length === 0) return null;
    if (inspectedTurnId) {
      const hit = assistantTurns.find((t) => t.id === inspectedTurnId);
      if (hit) return hit;
    }
    return assistantTurns[assistantTurns.length - 1];
  }, [activeTurns, inspectedTurnId]);

  useEffect(() => {
    streamEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [activeTurns]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const handleCreateThread = (overrideTitle?: string, overrideId?: string): string => {
    const tid = (overrideId || '').trim() || makeDefaultTicketId();
    const title = (overrideTitle ?? newTitle).trim() || `售后诊断工单 ${tid}`;
    const now = new Date().toISOString();

    updateThreads((prev) => {
      const existing = prev.find((p) => p.threadId === tid);
      if (existing) return prev;
      return [
        {
          threadId: tid,
          title,
          createdAt: now,
          updatedAt: now,
          turns: [],
        },
        ...prev,
      ];
    });
    setActiveThreadId(tid);
    setInspectedTurnId(null);
    setNewTitle('');
    return tid;
  };

  const handleAttachThreadId = (e: React.FormEvent) => {
    e.preventDefault();
    const tid = customThreadInput.trim();
    if (!tid) return;
    handleCreateThread(`挂载工单 ${tid}`, tid);
    setCustomThreadInput('');
  };

  const handleDeleteThread = (tid: string, e: React.MouseEvent) => {
    e.stopPropagation();
    if (confirmDeleteId !== tid) {
      setConfirmDeleteId(tid);
      return;
    }
    setConfirmDeleteId(null);
    updateThreads((prev) => {
      const next = prev.filter((p) => p.threadId !== tid);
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

  const handleSend = async (overrideMessage?: string) => {
    const msg = (overrideMessage ?? inputText).trim();
    if (!msg || isStreaming) return;

    const targetThreadId =
      activeThreadId || handleCreateThread(msg.slice(0, 18));

    if (!overrideMessage) {
      setInputText('');
    }

    const now = new Date().toISOString();
    const userTurnId = `asu-${Date.now()}`;
    const assistantTurnId = `asa-${Date.now() + 1}`;

    const userTurn: AfterSalesTurnMessage = {
      id: userTurnId,
      role: 'user',
      content: msg,
      timestamp: now,
    };

    const assistantTurn: AfterSalesTurnMessage = {
      id: assistantTurnId,
      role: 'assistant',
      content: '',
      timestamp: now,
      streaming: true,
      completedNodes: [],
      intraStages: [],
      timeline: [],
    };

    updateThreads((prev) =>
      prev.map((th) =>
        th.threadId === targetThreadId
          ? {
              ...th,
              updatedAt: now,
              turns: [...th.turns, userTurn, assistantTurn],
            }
          : th,
      ),
    );
    setInspectedTurnId(assistantTurnId);
    setIsStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    let firstTokenRecorded = false;

    const patchAssistant = (
      updater: (cur: AfterSalesTurnMessage) => AfterSalesTurnMessage,
      latestCheckpointId?: string | null,
    ) => {
      updateThreads((prev) =>
        prev.map((th) => {
          if (th.threadId !== targetThreadId) return th;
          return {
            ...th,
            updatedAt: new Date().toISOString(),
            ...(latestCheckpointId !== undefined
              ? { latestCheckpointId }
              : {}),
            turns: th.turns.map((t) =>
              t.id === assistantTurnId ? updater(t) : t,
            ),
          };
        }),
      );
    };

    try {
      await streamAfterSalesChat(
        {
          thread_id: targetThreadId,
          message: msg,
        },
        {
          onOpen: ({ requestId }) => {
            patchAssistant((cur) => ({ ...cur, requestId }));
          },
          onStepProgress: (ev, offsetMs) => {
            if (ev.type === 'intra_node_progress') {
              const stage = String(ev.stage || 'custom');
              const detail = String(ev.detail || '执行中...');
              const status = String(ev.status || 'running');
              const entry: AfterSalesTimelineEntry = {
                id: `tl-${Date.now()}-${Math.random()}`,
                offsetMs,
                mode: 'custom',
                stage,
                title: `[custom] ${stage}`,
                detail,
              };
              patchAssistant((cur) => {
                const stages = [...(cur.intraStages || [])];
                const idx = stages.findIndex((s) => s.stage === stage);
                if (idx >= 0) {
                  stages[idx] = { stage, detail, status };
                } else {
                  stages.push({ stage, detail, status });
                }
                return {
                  ...cur,
                  currentStageDetail: detail,
                  intraStages: stages,
                  timeline: [...(cur.timeline || []), entry],
                };
              });
            } else if (ev.type === 'node_completed') {
              const entry: AfterSalesTimelineEntry = {
                id: `tl-${Date.now()}-${Math.random()}`,
                offsetMs,
                mode: 'updates',
                node: ev.node,
                title: `[updates] ${ev.title}`,
                detail: ev.refund_plan
                  ? `产出赔付方案 ${ev.refund_plan.rule_code} -> ¥${ev.refund_plan.refund_amount}`
                  : `节点 ${ev.node} 执行完毕并写入 Checkpoint`,
              };
              patchAssistant((cur) => {
                const existing = cur.completedNodes || [];
                const already = existing.some((n) => n.node === ev.node);
                return {
                  ...cur,
                  completedNodes: already
                    ? existing
                    : [...existing, { node: ev.node, title: ev.title }],
                  refundPlan: ev.refund_plan || cur.refundPlan,
                  timeline: [...(cur.timeline || []), entry],
                };
              });
            }
          },
          onTokenDelta: (ev, offsetMs) => {
            const shouldLogFirst = !firstTokenRecorded;
            if (shouldLogFirst) {
              firstTokenRecorded = true;
            }
            patchAssistant((cur) => ({
              ...cur,
              content: cur.content + (ev.delta || ''),
              timeline: shouldLogFirst
                ? [
                    ...(cur.timeline || []),
                    {
                      id: `tl-msg-${Date.now()}`,
                      offsetMs,
                      mode: 'messages',
                      node: ev.node,
                      title: `[messages] ${ev.node} 首 Token 到达`,
                      detail: '开始逐字推送最终回复流 (已隔离前序节点内部 LLM 输出)',
                    },
                  ]
                : cur.timeline,
            }));
          },
          onStreamEnd: (ev, durationMs) => {
            const entry: AfterSalesTimelineEntry = {
              id: `tl-end-${Date.now()}`,
              offsetMs: durationMs,
              mode: 'end',
              title: '[stream_end] 状态快照落库完成',
              detail: ev.checkpoint_id
                ? `checkpoint_id: ${ev.checkpoint_id}`
                : undefined,
            };
            patchAssistant(
              (cur) => ({
                ...cur,
                streaming: false,
                currentStageDetail: undefined,
                checkpointId: ev.checkpoint_id,
                durationMs,
                timeline: [...(cur.timeline || []), entry],
              }),
              ev.checkpoint_id,
            );
          },
          onError: (ev, offsetMs) => {
            const entry: AfterSalesTimelineEntry = {
              id: `tl-err-${Date.now()}`,
              offsetMs,
              mode: 'error',
              title: `[error] ${ev.code || 'AGENT_ERROR'}`,
              detail: ev.message,
            };
            patchAssistant((cur) => ({
              ...cur,
              streaming: false,
              error: `${ev.code ? `[${ev.code}] ` : ''}${ev.message}`,
              timeline: [...(cur.timeline || []), entry],
            }));
          },
        },
        controller.signal,
      );
    } catch (err) {
      const errText =
        err instanceof ApiClientError
          ? `[${err.code}] ${err.message}${err.detail ? ` (${err.detail})` : ''}`
          : '请求售后流式接口异常';
      patchAssistant((cur) => ({
        ...cur,
        streaming: false,
        error: errText,
      }));
    } finally {
      patchAssistant((cur) =>
        cur.streaming ? { ...cur, streaming: false } : cur,
      );
      setIsStreaming(false);
      abortRef.current = null;
    }
  };

  const handleCopy = async (key: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1500);
    } catch {
      // ignore
    }
  };

  /** 判断右侧 DAG 拓扑图中某个节点当前的状态 */
  const getDagNodeState = (
    nodeDef: (typeof GRAPH_NODES)[number],
  ): 'completed' | 'running' | 'idle' => {
    if (!inspectedTurn) return 'idle';
    const done = inspectedTurn.completedNodes?.some((n) => n.node === nodeDef.id);
    if (done) return 'completed';
    if (inspectedTurn.streaming) {
      const hasStageStarted = inspectedTurn.intraStages?.some((s) =>
        nodeDef.stages.includes(s.stage),
      );
      if (hasStageStarted) return 'running';
    }
    return 'idle';
  };

  return (
    <div className="workspace-main">
      {/* 左侧工单线程侧栏 (thread_id) */}
      {!leftCollapsed && (
        <aside className="sidebar-left">
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <Ticket size={14} />
              </span>
              <span>售后工单线程</span>
              <span className="badge badge-accent mono">{threads.length}</span>
            </div>
            <button
              type="button"
              className="btn-icon"
              title="收起工单侧栏"
              onClick={() => toggleLeft(true)}
            >
              <PanelLeftClose size={15} />
            </button>
          </div>

          <div className="new-session-box">
            <input
              type="text"
              className="input-text"
              placeholder="工单备注（如：车厘子坏单理赔）"
              maxLength={80}
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleCreateThread();
              }}
            />
            <button
              type="button"
              className="btn btn-primary"
              disabled={isStreaming}
              onClick={() => handleCreateThread()}
            >
              <FilePlus2 size={14} />
              <span>新建售后工单 (thread_id)</span>
            </button>
          </div>

          <div className="session-list">
            {threads.map((th) => {
              const isActive = th.threadId === activeThreadId;
              const isConfirming = confirmDeleteId === th.threadId;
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
                    <span style={{ fontSize: 11, color: 'var(--text-faint)', flexShrink: 0 }}>
                      {formatTime(th.updatedAt)}
                    </span>
                  </div>

                  <div className="session-item-tags">
                    <span className="mini-tag status-active mono">{th.threadId}</span>
                    {th.latestCheckpointId && (
                      <span className="mini-tag summary-tag mono">
                        ckpt:{th.latestCheckpointId.slice(0, 6)}
                      </span>
                    )}
                  </div>

                  <div className="session-item-meta">
                    <span>{Math.floor(th.turns.length / 2)} 轮诊断记录</span>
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
            })}
          </div>

          <form className="attach-session-footer" onSubmit={handleAttachThreadId}>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <Link2 size={13} color="var(--text-faint)" style={{ flexShrink: 0 }} />
              <input
                type="text"
                className="input-text mono"
                style={{ fontSize: 11.5, padding: '5px 8px' }}
                placeholder="输入指定 thread_id 续接快照..."
                value={customThreadInput}
                onChange={(e) => setCustomThreadInput(e.target.value)}
              />
              <button
                type="submit"
                className="btn btn-secondary btn-sm"
                disabled={!customThreadInput.trim()}
              >
                挂载
              </button>
            </div>
          </form>
        </aside>
      )}

      {/* 中间多模式流式诊断主窗口 */}
      <section className="center-pane">
        <div className="chat-header-bar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0 }}>
            {leftCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                onClick={() => toggleLeft(false)}
              >
                <PanelLeftOpen size={15} />
                <span>工单 ({threads.length})</span>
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
                <span>{activeThread?.title || 'LangGraph 售后诊断与自动定损'}</span>
                <span className="badge badge-accent mono">
                  POST /api/v1/after-sales/chat/stream
                </span>
              </div>
              <div
                style={{
                  fontSize: 12,
                  color: 'var(--text-muted)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 7,
                }}
              >
                <span className="mono">
                  thread_id: {activeThreadId || '未选择'}
                </span>
                {activeThreadId && (
                  <button
                    type="button"
                    className="btn-icon"
                    style={{ padding: 2 }}
                    title="复制 thread_id"
                    onClick={() => void handleCopy('tid', activeThreadId)}
                  >
                    {copiedKey === 'tid' ? (
                      <Check size={12} color="#10b981" />
                    ) : (
                      <Copy size={12} />
                    )}
                  </button>
                )}
                {activeThread?.latestCheckpointId && (
                  <>
                    <span>·</span>
                    <span className="mono">
                      最新快照: {activeThread.latestCheckpointId.slice(0, 12)}…
                    </span>
                  </>
                )}
              </div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
            <span className="badge badge-tool">
              <Workflow size={12} /> updates + messages + custom 三模并发流
            </span>

            {rightCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                onClick={() => toggleRight(false)}
              >
                <PanelRightOpen size={15} />
                <span>状态机透视</span>
              </button>
            )}
          </div>
        </div>

        <div className="chat-stream">
          {activeTurns.length === 0 ? (
            <div className="empty-hero">
              <div className="hero-top-row">
                <div>
                  <div className="hero-badge-row">
                    <span className="badge badge-accent">
                      <Sparkles size={11} /> LangGraph StateGraph
                    </span>
                    <span className="badge badge-tool">
                      <Activity size={11} /> custom + updates + messages 三流合一
                    </span>
                    <span className="badge badge-success">
                      <GitCommitHorizontal size={11} /> AsyncPostgresSaver 快照持久化
                    </span>
                  </div>
                  <h2>售后智能定损与坏单闪赔工作台</h2>
                  <p>
                    对接 <code className="md-inline-code">stream_after_sales_chat</code>。
                    实时订阅节点内细粒度进度、Checkpoint 里程碑与赔付方案卡片，并严格隔离中间节点 LLM 输出，仅流式推送最终回复。
                  </p>
                </div>
                <div className="hero-orb">
                  <GitGraph size={23} />
                </div>
              </div>

              <div className="pipeline-strip">
                <div className="pipeline-step">
                  <span className="pipeline-step-num">NODE 01</span>
                  <span className="pipeline-step-label">classify_intent 意图解析</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">NODE 02</span>
                  <span className="pipeline-step-label">query_order 冷链履约核验</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">NODE 03</span>
                  <span className="pipeline-step-label">match_policy 赔付规则计算</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">NODE 04</span>
                  <span className="pipeline-step-label">generate_reply 方案流式输出</span>
                </div>
              </div>

              <div className="prompt-grid">
                {AFTER_SALES_PROMPTS.map((item) => {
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
            activeTurns.map((turn) => {
              const stepBoxCollapsed = !!collapsedSteps[turn.id];
              const completedCount = turn.completedNodes?.length || 0;

              return (
                <div
                  key={turn.id}
                  className={`msg-turn ${turn.role}`}
                  onClick={() => {
                    if (turn.role === 'assistant') setInspectedTurnId(turn.id);
                  }}
                >
                  <div className={`msg-avatar ${turn.role}`}>
                    {turn.role === 'assistant' ? (
                      <Workflow size={17} />
                    ) : (
                      <User size={16} />
                    )}
                  </div>

                  <div className="msg-content-col">
                    <div className="msg-role-label">
                      <span>
                        {turn.role === 'user'
                          ? `工单诉求 (${activeThreadId})`
                          : '金牌售后定损 Agent'}
                      </span>
                      <span>·</span>
                      <span className="mono">{formatTime(turn.timestamp)}</span>
                      {turn.role === 'assistant' && turn.content && !turn.error && (
                        <button
                          type="button"
                          className="btn-icon"
                          style={{ padding: 2 }}
                          title="复制方案内容"
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleCopy(turn.id, turn.content);
                          }}
                        >
                          {copiedKey === turn.id ? (
                            <Check size={12} color="#10b981" />
                          ) : (
                            <Copy size={12} />
                          )}
                        </button>
                      )}
                    </div>

                    {/* 1. LangGraph 节点进度流卡片 (custom + updates) */}
                    {turn.role === 'assistant' &&
                      ((turn.intraStages && turn.intraStages.length > 0) ||
                        completedCount > 0) && (
                        <div className="lg-progress-box">
                          <button
                            type="button"
                            className="lg-progress-header"
                            onClick={(e) => {
                              e.stopPropagation();
                              setCollapsedSteps((prev) => ({
                                ...prev,
                                [turn.id]: !prev[turn.id],
                              }));
                            }}
                          >
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
                              {turn.streaming ? (
                                <Loader2 size={13} className="spin" color="var(--brand-600)" />
                              ) : (
                                <CheckCircle2 size={13} color="var(--emerald-text)" />
                              )}
                              <span>
                                {turn.streaming
                                  ? turn.currentStageDetail || '正在执行状态机节点...'
                                  : `已完成 ${completedCount} 个状态机节点并落库 Checkpoint`}
                              </span>
                            </span>
                            {stepBoxCollapsed ? (
                              <ChevronDown size={14} />
                            ) : (
                              <ChevronUp size={14} />
                            )}
                          </button>

                          {!stepBoxCollapsed && (
                            <div className="lg-progress-body">
                              {turn.completedNodes && turn.completedNodes.length > 0 && (
                                <div className="lg-node-pills">
                                  {turn.completedNodes.map((n) => (
                                    <span key={n.node} className="badge badge-success">
                                      <Check size={11} />
                                      <span>{n.title}</span>
                                    </span>
                                  ))}
                                </div>
                              )}

                              {turn.intraStages && turn.intraStages.length > 0 && (
                                <div
                                  style={{
                                    display: 'flex',
                                    flexDirection: 'column',
                                    gap: 4,
                                    fontSize: 11.8,
                                    color: 'var(--text-muted)',
                                  }}
                                >
                                  {turn.intraStages.map((st) => (
                                    <div
                                      key={st.stage}
                                      style={{
                                        display: 'flex',
                                        alignItems: 'center',
                                        gap: 6,
                                      }}
                                    >
                                      <span className="mono" style={{ color: 'var(--brand-600)' }}>
                                        [{st.stage}]
                                      </span>
                                      <span>{st.detail}</span>
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      )}

                    {/* 2. 系统核准赔付方案预览卡片 (updates -> refund_plan) */}
                    {turn.role === 'assistant' && turn.refundPlan && (
                      <div className="refund-plan-card">
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <div
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              gap: 7,
                              fontWeight: 680,
                              fontSize: 13.2,
                              color: 'var(--text-primary)',
                            }}
                          >
                            <BadgeCheck size={16} color="var(--emerald-text)" />
                            <span>系统自动核准赔付方案</span>
                            <span className="badge badge-success">
                              {turn.refundPlan.eligible ? '符合闪赔资格' : '需人工复核'}
                            </span>
                          </div>
                          <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                            命中风控规则编码：
                            <code className="md-inline-code">
                              {turn.refundPlan.rule_code}
                            </code>
                          </div>
                        </div>

                        <div style={{ textAlign: 'right' }}>
                          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                            核准赔付金额
                          </div>
                          <div className="refund-amount-num">
                            ¥{Number(turn.refundPlan.refund_amount).toFixed(2)}
                          </div>
                        </div>
                      </div>
                    )}

                    {/* 3. 最终回复正文 (messages -> token_delta) */}
                    {(turn.role === 'user' ||
                      turn.content ||
                      turn.streaming ||
                      turn.error) && (
                      <div className={`msg-bubble ${turn.error ? 'error-bubble' : ''}`}>
                        {turn.error ? (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                            <AlertCircle size={16} />
                            <span>{turn.error}</span>
                          </div>
                        ) : turn.role === 'assistant' ? (
                          turn.content ? (
                            <RichMessageContent
                              content={turn.content}
                              streaming={turn.streaming}
                            />
                          ) : (
                            <span
                              style={{
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: 8,
                                color: 'var(--text-muted)',
                                fontSize: 13,
                              }}
                            >
                              <Loader2 size={14} className="spin" color="var(--brand-600)" />
                              <span>
                                {turn.currentStageDetail || '等待 generate_reply 节点输出回复...'}
                              </span>
                            </span>
                          )
                        ) : (
                          turn.content
                        )}
                      </div>
                    )}

                    {/* 4. Checkpoint 快照与耗时指标栏 (stream_end) */}
                    {turn.role === 'assistant' && !turn.streaming && (
                      <div className="msg-telemetry-bar">
                        {turn.checkpointId && (
                          <button
                            type="button"
                            className="badge badge-accent mono"
                            style={{ cursor: 'pointer' }}
                            title={`点击复制完整 checkpoint_id: ${turn.checkpointId}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleCopy(`ckpt-${turn.id}`, turn.checkpointId!);
                            }}
                          >
                            <GitCommitHorizontal size={11} />
                            <span>
                              {copiedKey === `ckpt-${turn.id}`
                                ? '已复制 Checkpoint ID'
                                : `checkpoint: ${turn.checkpointId.slice(0, 12)}…`}
                            </span>
                          </button>
                        )}
                        {typeof turn.durationMs === 'number' && (
                          <span className="badge mono">{turn.durationMs} ms</span>
                        )}
                        {turn.requestId && (
                          <span className="badge mono" title={`X-Request-Id: ${turn.requestId}`}>
                            ReqID: {turn.requestId.slice(0, 8)}
                          </span>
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

        {/* 底部输入区 */}
        <div className="composer-wrap">
          <div className="composer-box">
            <textarea
              className="composer-textarea"
              placeholder="描述商品售后问题并附带订单号（如 ORD-20261223 车厘子坏果理赔），支持基于同一 thread_id 多轮追问..."
              maxLength={2000}
              value={inputText}
              disabled={isStreaming}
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
                <span className="mono">thread_id={activeThreadId || 'auto'}</span>
              </div>

              {isStreaming ? (
                <button
                  type="button"
                  className="btn btn-danger-soft"
                  onClick={handleStopStream}
                >
                  <Square size={13} />
                  <span>中断推理</span>
                </button>
              ) : (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={!inputText.trim()}
                  onClick={() => void handleSend()}
                >
                  <Send size={14} />
                  <span>提交售后诊断</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* 右侧 LangGraph 状态机拓扑与三模事件时间轴 */}
      {!rightCollapsed && (
        <aside className="inspector-right" style={{ width: 386 }}>
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <GitGraph size={14} />
              </span>
              <span>StateGraph 拓扑与事件流</span>
            </div>
            <button
              type="button"
              className="btn-icon"
              title="收起右侧状态机面板"
              onClick={() => toggleRight(true)}
            >
              <PanelRightClose size={15} />
            </button>
          </div>

          <div className="pane-body-scroll">
            <div className="inspector-section">
              <div className="inspector-section-title">
                <span>有向图节点拓扑 (DAG Nodes)</span>
                <span className="badge mono">
                  {inspectedTurn?.completedNodes?.length || 0} / {GRAPH_NODES.length}
                </span>
              </div>

              <div className="dag-node-list">
                {GRAPH_NODES.map((node, index) => {
                  const st = getDagNodeState(node);
                  return (
                    <div key={node.id} className={`dag-node-item ${st}`}>
                      <div style={{ minWidth: 0 }}>
                        <div
                          className="mono"
                          style={{
                            fontSize: 11.5,
                            fontWeight: 680,
                            color:
                              st === 'completed'
                                ? 'var(--emerald-text)'
                                : st === 'running'
                                ? 'var(--brand-700)'
                                : 'var(--text-secondary)',
                          }}
                        >
                          0{index + 1}. {node.label}
                        </div>
                        <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                          {node.cn}
                        </div>
                      </div>

                      {st === 'completed' ? (
                        <CheckCircle2 size={16} color="var(--emerald-text)" />
                      ) : st === 'running' ? (
                        <Loader2 size={16} className="spin" color="var(--brand-600)" />
                      ) : (
                        <CircleDot size={15} color="var(--text-faint)" />
                      )}
                    </div>
                  );
                })}
              </div>
            </div>

            {inspectedTurn?.checkpointId && (
              <div className="inspector-section">
                <div className="inspector-section-title">
                  <span>最新 Postgres 快照 (Checkpoint)</span>
                  <button
                    type="button"
                    className="btn-icon"
                    style={{ padding: 2 }}
                    title="复制 checkpoint_id"
                    onClick={() =>
                      void handleCopy('insp-ckpt', inspectedTurn.checkpointId!)
                    }
                  >
                    {copiedKey === 'insp-ckpt' ? (
                      <Check size={12} color="#10b981" />
                    ) : (
                      <Copy size={12} />
                    )}
                  </button>
                </div>
                <div className="summary-card mono" style={{ fontSize: 11.5, wordBreak: 'break-all' }}>
                  {inspectedTurn.checkpointId}
                </div>
              </div>
            )}

            <div className="inspector-section">
              <div className="inspector-section-title">
                <span>三模式 SSE 实时帧时间线</span>
                <span className="badge mono">
                  {inspectedTurn?.timeline?.length || 0} frames
                </span>
              </div>

              {!inspectedTurn ||
              !inspectedTurn.timeline ||
              inspectedTurn.timeline.length === 0 ? (
                <div className="summary-card" style={{ color: 'var(--text-faint)' }}>
                  发起售后咨询后，此处将按毫秒级时间轴记录服务端下发的{' '}
                  <code className="md-inline-code">custom</code>、
                  <code className="md-inline-code">updates</code>、
                  <code className="md-inline-code">messages</code> 与{' '}
                  <code className="md-inline-code">stream_end</code> 事件帧。
                </div>
              ) : (
                <div className="timeline-list">
                  {inspectedTurn.timeline.map((item) => (
                    <div key={item.id} className="timeline-row">
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 6,
                        }}
                      >
                        <span
                          className={`badge mono ${
                            item.mode === 'updates'
                              ? 'badge-success'
                              : item.mode === 'custom'
                              ? 'badge-tool'
                              : item.mode === 'messages'
                              ? 'badge-accent'
                              : item.mode === 'error'
                              ? 'badge-danger'
                              : ''
                          }`}
                          style={{ fontSize: 10.5, padding: '1px 6px' }}
                        >
                          {item.title}
                        </span>
                        <span className="mono" style={{ fontSize: 10.5, color: 'var(--text-faint)' }}>
                          +{item.offsetMs}ms
                        </span>
                      </div>
                      {item.detail && (
                        <div
                          style={{
                            color: 'var(--text-muted)',
                            fontSize: 11.5,
                            wordBreak: 'break-all',
                          }}
                        >
                          {item.detail}
                        </div>
                      )}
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
