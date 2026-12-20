import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  BookOpen,
  BookOpenCheck,
  ChevronDown,
  ChevronUp,
  Compass,
  Filter,
  GitBranch,
  Layers,
  PanelRightClose,
  PanelRightOpen,
  RotateCcw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  User,
} from 'lucide-react';
import { streamRagAsk } from '../api/client';
import {
  ApiClientError,
  Citation,
  RagHistoryItem,
  RagTurnMessage,
} from '../types/api';
import { RichMessageContent } from './RichMessageContent';

const RAG_QUICK_PROMPTS = [
  {
    label: '退款到账时效对比',
    text: '退款审核通过后多久到账？微信支付、支付宝和银联卡分别需要多久？',
  },
  {
    label: '七天无理由退货条件',
    text: '申请七天无理由退货需要满足哪些条件？怎么计算是否超期？',
  },
  {
    label: '优惠券类型与规则',
    text: '商城支持哪些类型的优惠券？满减券和品类券有什么区别？',
  },
  {
    label: '现货发货时效',
    text: '现货商品付款后预计多久发货？大促期间会延迟吗？',
  },
  {
    label: '商城下单与支付方式',
    text: '商城支持哪些支付方式？基本下单流程是什么？',
  },
  {
    label: '测试低分硬拒答门控',
    text: '请问商城支持预订国际机票和酒店签证代办吗？',
  },
];

const MODULE_OPTIONS = [
  { value: '', label: '全部模块 (自动检索)' },
  { value: 'general', label: 'general · 通用规则' },
  { value: 'order', label: 'order · 订单与物流' },
  { value: 'refund', label: 'refund · 退款规则' },
  { value: 'return', label: 'return · 退换货政策' },
  { value: 'payment', label: 'payment · 支付与发票' },
  { value: 'coupon', label: 'coupon · 优惠券会员' },
];

interface RagWorkspaceProps {
  onNavigateIngest: () => void;
}

export const RagWorkspace: React.FC<RagWorkspaceProps> = ({ onNavigateIngest }) => {
  const [turns, setTurns] = useState<RagTurnMessage[]>([]);
  const [inputText, setInputText] = useState('');
  const [selectedModule, setSelectedModule] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);

  const [inspectedTurnId, setInspectedTurnId] = useState<string | null>(null);
  const [selectedRefId, setSelectedRefId] = useState<number | null>(null);
  const [expandedParents, setExpandedParents] = useState<Record<string, boolean>>({});
  const [rightCollapsed, setRightCollapsed] = useState<boolean>(() => {
    return localStorage.getItem('mall_agent_rag_right_collapsed') === '1';
  });

  const toggleRightSidebar = (collapsed: boolean) => {
    setRightCollapsed(collapsed);
    localStorage.setItem('mall_agent_rag_right_collapsed', collapsed ? '1' : '0');
  };

  const abortRef = useRef<AbortController | null>(null);
  const streamEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    streamEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [turns]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const inspectedTurn = useMemo(() => {
    const assistantTurns = turns.filter((t) => t.role === 'assistant');
    if (assistantTurns.length === 0) return null;
    if (inspectedTurnId) {
      const found = assistantTurns.find((t) => t.id === inspectedTurnId);
      if (found) return found;
    }
    return assistantTurns[assistantTurns.length - 1];
  }, [turns, inspectedTurnId]);

  const buildHistoryPayload = (): RagHistoryItem[] => {
    return turns
      .filter((t) => !t.error && t.content.trim().length > 0)
      .map((t) => ({
        role: t.role,
        content: t.content,
      }));
  };

  const handleStopStream = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setIsStreaming(false);
    setTurns((prev) =>
      prev.map((t) => (t.streaming ? { ...t, streaming: false } : t)),
    );
  };

  const handleAsk = async (overrideQuery?: string) => {
    const query = (overrideQuery ?? inputText).trim();
    if (!query || isStreaming) return;
    if (query.length > 1000) return;

    const history = buildHistoryPayload();
    if (!overrideQuery) {
      setInputText('');
    }

    const now = new Date().toISOString();
    const userTurnId = `ru-${Date.now()}`;
    const assistantTurnId = `ra-${Date.now() + 1}`;
    const activeModule = selectedModule.trim() || null;

    const userTurn: RagTurnMessage = {
      id: userTurnId,
      role: 'user',
      content: query,
      timestamp: now,
      module: activeModule,
    };

    const assistantTurn: RagTurnMessage = {
      id: assistantTurnId,
      role: 'assistant',
      content: '',
      timestamp: now,
      module: activeModule,
      streaming: true,
      citations: [],
    };

    setTurns((prev) => [...prev, userTurn, assistantTurn]);
    setInspectedTurnId(assistantTurnId);
    setSelectedRefId(null);
    setIsStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    const patchAssistant = (updater: (cur: RagTurnMessage) => RagTurnMessage) => {
      setTurns((prev) =>
        prev.map((t) => (t.id === assistantTurnId ? updater(t) : t)),
      );
    };

    try {
      await streamRagAsk(
        {
          message: query,
          history,
          module: activeModule,
        },
        {
          onOpen: ({ requestId }) => {
            patchAssistant((cur) => ({ ...cur, requestId }));
          },
          onRewrite: (ev) => {
            patchAssistant((cur) => ({ ...cur, rewrite: ev }));
          },
          onCitations: (ev) => {
            patchAssistant((cur) => ({
              ...cur,
              abstained: ev.abstained,
              top1Score: ev.top1_score,
              citations: ev.items || [],
            }));
          },
          onDelta: (ev) => {
            patchAssistant((cur) => ({
              ...cur,
              content: cur.content + (ev.content || ''),
            }));
          },
          onDone: (ev, durationMs) => {
            patchAssistant((cur) => ({
              ...cur,
              streaming: false,
              abstained: ev.hard_abstained || cur.abstained,
              validCitations: ev.valid_citations,
              phantomCitations: ev.phantom_citations || [],
              durationMs,
            }));
          },
          onError: (ev) => {
            patchAssistant((cur) => ({
              ...cur,
              streaming: false,
              error: ev.message || '流式生成失败',
            }));
          },
        },
        controller.signal,
      );
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `[${err.code}] ${err.message}${err.detail ? ` (${err.detail})` : ''}`
          : '流式 RAG 请求失败';
      patchAssistant((cur) => ({
        ...cur,
        streaming: false,
        error: msg,
      }));
    } finally {
      patchAssistant((cur) => (cur.streaming ? { ...cur, streaming: false } : cur));
      setIsStreaming(false);
      abortRef.current = null;
    }
  };

  const handleResetConversation = () => {
    if (isStreaming) handleStopStream();
    setTurns([]);
    setInspectedTurnId(null);
    setSelectedRefId(null);
  };

  const handleCitationClick = (turnId: string, refId: number) => {
    if (rightCollapsed) {
      toggleRightSidebar(false);
    }
    setInspectedTurnId(turnId);
    setSelectedRefId(refId);
    setTimeout(() => {
      const el = document.getElementById(`citation-card-${turnId}-${refId}`);
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    }, 50);
  };

  const toggleExpandParent = (key: string) => {
    setExpandedParents((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <div className="workspace-main">
      <section className="center-pane">
        <div className="chat-header-bar">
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
              <span>知识库流式混合检索问答 (Hybrid RAG)</span>
              <span className="badge badge-accent mono" title="当前检索租户 ID（默认 8888）">
                Tenant: 8888
              </span>
            </div>
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
              Dense (<span className="mono">bge-m3</span>) + Sparse (<span className="mono">BM25</span>) + Cross-Encoder Rerank · 支持多轮改写与段落级引用溯源
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
            <div
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                background: 'var(--bg-subtle)',
                border: '1px solid var(--border-hairline)',
                borderRadius: 8,
                padding: '5px 10px',
                fontSize: 12,
              }}
            >
              <Filter size={12} color="var(--brand-600)" />
              <select
                value={selectedModule}
                onChange={(e) => setSelectedModule(e.target.value)}
                style={{
                  border: 'none',
                  background: 'transparent',
                  outline: 'none',
                  color: 'var(--text-secondary)',
                  fontSize: 12,
                  fontWeight: 550,
                  cursor: 'pointer',
                }}
              >
                {MODULE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={turns.length === 0 && !isStreaming}
              onClick={handleResetConversation}
            >
              <RotateCcw size={12} />
              <span>新对话</span>
            </button>

            {rightCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                title="展开右侧检索溯源面板"
                onClick={() => toggleRightSidebar(false)}
              >
                <PanelRightOpen size={15} />
                <span>
                  检索溯源
                  {inspectedTurn?.citations && inspectedTurn.citations.length > 0
                    ? ` (${inspectedTurn.citations.length})`
                    : ''}
                </span>
              </button>
            )}
          </div>
        </div>

        <div className="chat-stream">
          {turns.length === 0 ? (
            <div className="empty-hero">
              <div className="hero-top-row">
                <div>
                  <div className="hero-badge-row">
                    <span className="badge badge-accent">
                      <Sparkles size={11} /> 多轮指代消解改写
                    </span>
                    <span className="badge badge-success">
                      <ShieldCheck size={11} /> 0.30 阈值低分硬拒答
                    </span>
                    <span className="badge badge-tool">
                      <Layers size={11} /> Small-to-Big 父子块还原
                    </span>
                  </div>
                  <h2>商城规则知识库 · 混合检索溯源引擎</h2>
                  <p>
                    严格依据命中语料生成流式回答并标注 <code className="md-inline-code">[1][2]</code> 角标。
                    首次启动若尚未构建索引，请先前往{' '}
                    <button
                      type="button"
                      onClick={onNavigateIngest}
                      style={{
                        border: 'none',
                        background: 'none',
                        padding: 0,
                        color: 'var(--brand-600)',
                        fontWeight: 650,
                        cursor: 'pointer',
                        textDecoration: 'underline',
                      }}
                    >
                      知识库入库管理
                    </button>{' '}
                    一键入库。
                  </p>
                </div>
                <div className="hero-orb">
                  <BookOpenCheck size={22} />
                </div>
              </div>

              <div className="pipeline-strip">
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 01</span>
                  <span className="pipeline-step-label">多轮指代独立改写</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 02</span>
                  <span className="pipeline-step-label">Dense + BM25 RRF 融合</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 03</span>
                  <span className="pipeline-step-label">Cross-Encoder 精排门控</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 04</span>
                  <span className="pipeline-step-label">父块还原与角标溯源</span>
                </div>
              </div>

              <div className="prompt-grid">
                {RAG_QUICK_PROMPTS.map((item) => (
                  <button
                    key={item.label}
                    type="button"
                    className="prompt-chip"
                    onClick={() => void handleAsk(item.text)}
                  >
                    <span className="prompt-chip-tag">
                      <span>{item.label}</span>
                      <ArrowUpRight size={13} />
                    </span>
                    <span>{item.text}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            turns.map((turn) => (
              <div
                key={turn.id}
                className={`msg-turn ${turn.role}`}
                onClick={() => {
                  if (turn.role === 'assistant') setInspectedTurnId(turn.id);
                }}
              >
                <div className={`msg-avatar ${turn.role}`}>
                  {turn.role === 'assistant' ? (
                    <BookOpenCheck size={16} />
                  ) : (
                    <User size={16} />
                  )}
                </div>

                <div className="msg-content-col">
                  <div className="msg-role-label">
                    <span>{turn.role === 'user' ? '用户提问' : '商城知识库助手'}</span>
                    {turn.module && (
                      <span className="badge mono" style={{ padding: '0 6px', fontSize: 10.5 }}>
                        module={turn.module}
                      </span>
                    )}
                  </div>

                  {turn.role === 'assistant' && turn.rewrite && (
                    <div className="rewrite-banner">
                      <GitBranch size={12} color="var(--brand-600)" />
                      <span style={{ color: 'var(--text-muted)' }}>独立检索词改写：</span>
                      <span style={{ fontWeight: 650, color: 'var(--brand-700)' }}>
                        {turn.rewrite.standalone_query}
                      </span>
                    </div>
                  )}

                  <div className={`msg-bubble ${turn.error ? 'error-bubble' : ''}`}>
                    {turn.error ? (
                      turn.error
                    ) : turn.role === 'assistant' ? (
                      <RichMessageContent
                        content={turn.content}
                        enableCitations
                        maxCitationCount={turn.citations?.length || 0}
                        phantomCitations={turn.phantomCitations}
                        selectedRefId={inspectedTurn?.id === turn.id ? selectedRefId : null}
                        onSelectCitation={(refNum) => handleCitationClick(turn.id, refNum)}
                        streaming={turn.streaming}
                      />
                    ) : (
                      turn.content
                    )}
                  </div>

                  {turn.role === 'assistant' && !turn.streaming && !turn.error && (
                    <div className="msg-telemetry-bar">
                      {turn.abstained ? (
                        <span className="badge badge-warn">
                          <ShieldAlert size={11} /> 低分硬拒答门控已拦截
                          {typeof turn.top1Score === 'number'
                            ? ` (top1=${turn.top1Score.toFixed(4)})`
                            : ''}
                        </span>
                      ) : (
                        <span
                          className="badge badge-success"
                          style={{ cursor: 'pointer' }}
                          onClick={() => setInspectedTurnId(turn.id)}
                        >
                          <ShieldCheck size={11} /> 召回 {turn.citations?.length || 0} 篇父块 · 已引用{' '}
                          {turn.validCitations?.length
                            ? turn.validCitations.map((n) => `[${n}]`).join('')
                            : '无角标'}
                        </span>
                      )}

                      {turn.phantomCitations && turn.phantomCitations.length > 0 && (
                        <span className="badge badge-danger">
                          <AlertTriangle size={11} /> 越界引用告警:{' '}
                          {turn.phantomCitations.map((n) => `[${n}]`).join(',')}
                        </span>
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
            ))
          )}
          <div ref={streamEndRef} />
        </div>

        <div className="composer-wrap">
          <div className="composer-box">
            <textarea
              className="composer-textarea"
              placeholder="输入商城业务问题（支持多轮指代追问，例如先问微信退款多久到账，再追问“那银联卡呢？”）..."
              maxLength={1000}
              value={inputText}
              disabled={isStreaming}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  void handleAsk();
                }
              }}
            />
            <div className="composer-footer">
              <div className="composer-hint">
                <span className="mono">{inputText.trim().length} / 1000</span>
                <span>·</span>
                <span>已携带多轮历史 {buildHistoryPayload().length} 条</span>
              </div>

              {isStreaming ? (
                <button
                  type="button"
                  className="btn btn-danger-soft"
                  onClick={handleStopStream}
                >
                  <Square size={13} />
                  <span>停止生成</span>
                </button>
              ) : (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={!inputText.trim()}
                  onClick={() => void handleAsk()}
                >
                  <Send size={14} />
                  <span>流式提问</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {!rightCollapsed && (
        <aside className="inspector-right" style={{ width: 396 }}>
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <BookOpen size={14} />
              </span>
              <span>检索命中与原文溯源</span>
            </div>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              {inspectedTurn?.citations && inspectedTurn.citations.length > 0 && (
                <span className="badge badge-accent mono">
                  {inspectedTurn.citations.length} 篇命中
                </span>
              )}
              <button
                type="button"
                className="btn-icon"
                title="收起右侧检索溯源面板"
                onClick={() => toggleRightSidebar(true)}
              >
                <PanelRightClose size={15} />
              </button>
            </div>
          </div>

        <div className="pane-body-scroll">
          {!inspectedTurn ? (
            <div
              style={{
                color: 'var(--text-muted)',
                fontSize: 12.5,
                textAlign: 'center',
                padding: '38px 16px',
                lineHeight: 1.75,
              }}
            >
              发起提问或点击回答中的 <span className="cite-sup">1</span> 角标后，此处将实时展示：
              <div style={{ marginTop: 10 }}>
                · Cross-Encoder Rerank 精排得分<br />
                · 语料文档名与章节面包屑<br />
                · 命中子块 (<span className="mono">snippet</span>) 高亮定位<br />
                · 完整父块 (<span className="mono">parent_text</span>) 上下文全文
              </div>
            </div>
          ) : inspectedTurn.abstained ? (
            <div
              className="panel-card"
              style={{
                padding: 16,
                background: 'var(--amber-bg)',
                borderColor: 'var(--amber-border)',
              }}
            >
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 7,
                  fontWeight: 650,
                  color: 'var(--amber-text)',
                  marginBottom: 6,
                }}
              >
                <ShieldAlert size={16} />
                <span>已触发低分硬拒答门控</span>
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--text-secondary)', lineHeight: 1.65 }}>
                Top-1 Rerank 得分{' '}
                <strong className="mono">
                  {typeof inspectedTurn.top1Score === 'number'
                    ? inspectedTurn.top1Score.toFixed(4)
                    : '0.0000'}
                </strong>{' '}
                低于设定阈值 <code className="md-inline-code">0.30</code>，服务端已短路拦截，未发起大模型推理。
              </div>
            </div>
          ) : !inspectedTurn.citations || inspectedTurn.citations.length === 0 ? (
            <div
              style={{
                color: 'var(--text-muted)',
                fontSize: 12.5,
                textAlign: 'center',
                padding: 32,
              }}
            >
              {inspectedTurn.streaming ? '正在执行双路召回与 Cross-Encoder 精排...' : '本轮暂无引用资料'}
            </div>
          ) : (
            inspectedTurn.citations.map((cite: Citation) => {
              const cardKey = `${inspectedTurn.id}-${cite.ref_id}`;
              const isHighlighted = selectedRefId === cite.ref_id;
              const isCitedInAnswer = inspectedTurn.validCitations?.includes(cite.ref_id);
              const isExpanded = !!expandedParents[cardKey];

              return (
                <div
                  key={cardKey}
                  id={`citation-card-${cardKey}`}
                  className={`citation-card ${isHighlighted ? 'highlighted' : ''}`}
                  onClick={() => setSelectedRefId(cite.ref_id)}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 6,
                      marginBottom: 7,
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: 7,
                        minWidth: 0,
                      }}
                    >
                      <span className={`cite-sup ${isHighlighted ? 'selected' : ''}`}>
                        {cite.ref_id}
                      </span>
                      <span
                        style={{
                          fontWeight: 650,
                          fontSize: 13.2,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {cite.title}
                      </span>
                    </div>
                    <span className="badge badge-accent mono" title="Rerank 相关性得分">
                      {cite.score.toFixed(4)}
                    </span>
                  </div>

                  <div
                    style={{
                      display: 'flex',
                      flexWrap: 'wrap',
                      alignItems: 'center',
                      gap: 6,
                      fontSize: 11.5,
                      color: 'var(--text-muted)',
                    }}
                  >
                    <span className="mono">{cite.doc_id}</span>
                    {isCitedInAnswer && (
                      <span
                        className="badge badge-success"
                        style={{ fontSize: 10.5, padding: '1px 6px' }}
                      >
                        正文已引用
                      </span>
                    )}
                  </div>

                  {cite.section && (
                    <div
                      style={{
                        marginTop: 5,
                        fontSize: 11.5,
                        color: 'var(--text-muted)',
                        display: 'flex',
                        alignItems: 'center',
                        gap: 4,
                      }}
                    >
                      <Compass size={11} />
                      <span>{cite.section}</span>
                    </div>
                  )}

                  <div className="citation-snippet">
                    <div
                      style={{
                        fontSize: 11,
                        fontWeight: 650,
                        color: 'var(--amber-text)',
                        marginBottom: 3,
                      }}
                    >
                      命中子块 (Child Snippet)
                    </div>
                    {cite.snippet}
                  </div>

                  <div style={{ marginTop: 9 }}>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      style={{ width: '100%', justifyContent: 'space-between' }}
                      onClick={(e) => {
                        e.stopPropagation();
                        toggleExpandParent(cardKey);
                      }}
                    >
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                        <Layers size={12} />
                        <span>
                          {isExpanded ? '收起完整父块上下文' : '展开完整父块原文 (parent_text)'}
                        </span>
                      </span>
                      {isExpanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                    </button>

                    {isExpanded && <div className="citation-parent">{cite.parent_text}</div>}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </aside>
      )}
    </div>
  );
};
