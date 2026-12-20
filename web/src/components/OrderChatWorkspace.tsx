import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowUpRight,
  Bot,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Copy,
  Database,
  FileText,
  FolderPlus,
  History,
  Link2,
  Loader2,
  MessageSquare,
  PackageSearch,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  Truck,
  User,
  Wrench,
  Zap,
} from 'lucide-react';
import {
  createChatSession,
  deleteChatSession,
  getChatSessionDetail,
  listChatSessions,
  sendChatMessage,
} from '../api/client';
import {
  ApiClientError,
  ChatTurnMessage,
  ProtocolMessage,
  SessionDetailData,
  SessionListItem,
  ToolExecutionStep,
} from '../types/api';
import { RichMessageContent } from './RichMessageContent';

const PAGE_SIZE = 20;
const TOKEN_BUDGET_REF = 6000;

const ORDER_QUICK_PROMPTS = [
  {
    tag: '订单状态核验',
    icon: PackageSearch,
    text: '帮我查一下订单 NO202612010001 的订单状态和总金额',
  },
  {
    tag: '物流轨迹查询',
    icon: Truck,
    text: '帮我查询订单 NO202612010001 到哪了？物流公司和运单号是什么？',
  },
  {
    tag: '七天无理由政策',
    icon: RotateCcw,
    text: '签收后几天内支持无理由退货？需要满足什么条件？',
  },
  {
    tag: '换货与退款时效',
    icon: ShieldCheck,
    text: '质量问题换货有什么要求？审核通过后退款多久原路返回？',
  },
];

function formatJsonPretty(raw: string | null | undefined): string {
  if (!raw) return '';
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    const now = new Date();
    const sameDay =
      d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    if (sameDay) {
      return d.toLocaleTimeString('zh-CN', {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      });
    }
    return d.toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return iso;
  }
}

function formatSessionUpdated(iso: string): string {
  try {
    const d = new Date(iso);
    const now = new Date();
    const diffSec = Math.floor((now.getTime() - d.getTime()) / 1000);
    if (diffSec >= 0 && diffSec < 60) return '刚刚';
    const sameDay =
      d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    if (sameDay) {
      return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    }
    return d.toLocaleDateString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

function reconstructTurnsFromProtocol(
  sessionId: string,
  protocolMsgs: ProtocolMessage[],
  fallbackIso: string,
): ChatTurnMessage[] {
  const turns: ChatTurnMessage[] = [];
  let pendingTools: ToolExecutionStep[] = [];
  const toolMap = new Map<string, ToolExecutionStep>();

  protocolMsgs.forEach((m, idx) => {
    if (m.role === 'user' && m.content) {
      pendingTools = [];
      toolMap.clear();
      turns.push({
        id: `srv-${sessionId}-u-${idx}`,
        role: 'user',
        content: m.content,
        timestamp: m.created_at || fallbackIso,
      });
      return;
    }

    if (m.role === 'assistant' && Array.isArray(m.tool_calls) && m.tool_calls.length > 0) {
      for (const tc of m.tool_calls) {
        const step: ToolExecutionStep = {
          id: tc.id,
          name: tc.function.name,
          arguments: tc.function.arguments,
        };
        pendingTools.push(step);
        toolMap.set(tc.id, step);
      }
      if (m.content && m.content.trim()) {
        turns.push({
          id: `srv-${sessionId}-a-${idx}`,
          role: 'assistant',
          content: m.content,
          timestamp: m.created_at || fallbackIso,
          toolSteps: pendingTools.length > 0 ? [...pendingTools] : undefined,
        });
        pendingTools = [];
        toolMap.clear();
      }
      return;
    }

    if (m.role === 'tool' && m.tool_call_id) {
      const target = toolMap.get(m.tool_call_id);
      if (target) {
        target.output = m.content ?? '';
      }
      return;
    }

    if (m.role === 'assistant' && m.content) {
      turns.push({
        id: `srv-${sessionId}-a-${idx}`,
        role: 'assistant',
        content: m.content,
        timestamp: m.created_at || fallbackIso,
        toolSteps: pendingTools.length > 0 ? [...pendingTools] : undefined,
      });
      pendingTools = [];
      toolMap.clear();
    }
  });

  return turns;
}

function extractLatestTurnToolSteps(protocolMsgs: ProtocolMessage[]): ToolExecutionStep[] {
  let lastUserIdx = -1;
  for (let i = protocolMsgs.length - 1; i >= 0; i--) {
    if (protocolMsgs[i].role === 'user') {
      lastUserIdx = i;
      break;
    }
  }
  const slice = lastUserIdx >= 0 ? protocolMsgs.slice(lastUserIdx) : protocolMsgs;
  const steps: ToolExecutionStep[] = [];
  const map = new Map<string, ToolExecutionStep>();

  for (const m of slice) {
    if (m.role === 'assistant' && Array.isArray(m.tool_calls)) {
      for (const tc of m.tool_calls) {
        const step: ToolExecutionStep = {
          id: tc.id,
          name: tc.function.name,
          arguments: tc.function.arguments,
        };
        steps.push(step);
        map.set(tc.id, step);
      }
    } else if (m.role === 'tool' && m.tool_call_id) {
      const hit = map.get(m.tool_call_id);
      if (hit) hit.output = m.content ?? '';
    }
  }
  return steps;
}

interface OrderChatWorkspaceProps {
  userId: number;
}

export const OrderChatWorkspace: React.FC<OrderChatWorkspaceProps> = ({ userId }) => {
  const [sessions, setSessions] = useState<SessionListItem[]>([]);
  const [totalSessions, setTotalSessions] = useState(0);
  const [page, setPage] = useState(1);
  const [statusFilter, setStatusFilter] = useState<'' | 'ACTIVE'>('');
  const [keyword, setKeyword] = useState('');
  const [loadingList, setLoadingList] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messagesBySession, setMessagesBySession] = useState<Record<string, ChatTurnMessage[]>>({});
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});

  // 删除确认与执行状态 (DELETE /api/v1/chat/sessions/{session_id})
  const [confirmDeleteKey, setConfirmDeleteKey] = useState<string | null>(null);
  const [deletingSessionId, setDeletingSessionId] = useState<string | null>(null);

  const [newTitle, setNewTitle] = useState('');
  const [attachUuid, setAttachUuid] = useState('');
  const [creatingSession, setCreatingSession] = useState(false);

  const [inputText, setInputText] = useState('');
  const [sending, setSending] = useState(false);
  const [detail, setDetail] = useState<SessionDetailData | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState(false);
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);

  const [leftCollapsed, setLeftCollapsed] = useState<boolean>(() => {
    return localStorage.getItem('mall_agent_chat_left_collapsed') === '1';
  });
  const [rightCollapsed, setRightCollapsed] = useState<boolean>(() => {
    return localStorage.getItem('mall_agent_chat_right_collapsed') === '1';
  });

  const toggleLeftSidebar = (collapsed: boolean) => {
    setLeftCollapsed(collapsed);
    localStorage.setItem('mall_agent_chat_left_collapsed', collapsed ? '1' : '0');
  };

  const toggleRightSidebar = (collapsed: boolean) => {
    setRightCollapsed(collapsed);
    localStorage.setItem('mall_agent_chat_right_collapsed', collapsed ? '1' : '0');
  };

  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  const fetchSessionList = useCallback(
    async (
      opts: {
        targetPage?: number;
        silent?: boolean;
        autoSelectFirst?: boolean;
      } = {},
    ) => {
      const resolvedPage = opts.targetPage ?? page;
      if (!opts.silent) {
        setLoadingList(true);
      }
      setListError(null);
      try {
        const res = await listChatSessions(userId, {
          page: resolvedPage,
          page_size: PAGE_SIZE,
          status: statusFilter || null,
        });
        setSessions(res.data.items);
        setTotalSessions(res.data.total);

        if (opts.autoSelectFirst) {
          if (res.data.items.length > 0) {
            setActiveSessionId((prev) =>
              prev && res.data.items.some((it) => it.session_id === prev)
                ? prev
                : res.data.items[0].session_id,
            );
          } else {
            setActiveSessionId(null);
            setDetail(null);
          }
        }
        return res.data;
      } catch (err) {
        const msg =
          err instanceof ApiClientError
            ? `[${err.code}] ${err.message}`
            : '获取会话列表失败';
        setListError(msg);
        return null;
      } finally {
        if (!opts.silent) {
          setLoadingList(false);
        }
      }
    },
    [userId, page, statusFilter],
  );

  useEffect(() => {
    setPage(1);
    setActiveSessionId(null);
    setDetail(null);
    setMessagesBySession({});
    setBannerError(null);
    setConfirmDeleteKey(null);
  }, [userId]);

  useEffect(() => {
    void fetchSessionList({ autoSelectFirst: true });
  }, [fetchSessionList]);

  const refreshSessionDetail = useCallback(
    async (targetSessionId: string, opts: { enrichLatestTurn?: boolean } = {}) => {
      setLoadingDetail(true);
      setDetailError(null);
      try {
        const res = await getChatSessionDetail(userId, targetSessionId);
        setDetail(res.data);

        const matchedMeta = sessions.find((s) => s.session_id === targetSessionId);
        const fallbackTime = matchedMeta?.updated_at || new Date().toISOString();

        setMessagesBySession((prev) => {
          const existing = prev[targetSessionId];
          if (!existing || existing.length === 0) {
            const restored = reconstructTurnsFromProtocol(
              targetSessionId,
              res.data.recent_messages,
              fallbackTime,
            );
            return { ...prev, [targetSessionId]: restored };
          }
          if (opts.enrichLatestTurn) {
            const latestTools = extractLatestTurnToolSteps(res.data.recent_messages);
            if (latestTools.length > 0) {
              const updated = [...existing];
              for (let i = updated.length - 1; i >= 0; i--) {
                if (updated[i].role === 'assistant' && !updated[i].isError) {
                  updated[i] = { ...updated[i], toolSteps: latestTools };
                  break;
                }
              }
              return { ...prev, [targetSessionId]: updated };
            }
          }
          return prev;
        });
      } catch (err) {
        const msg =
          err instanceof ApiClientError
            ? `[${err.code}] ${err.message}`
            : '拉取会话详情失败';
        setDetailError(msg);
        setDetail(null);
      } finally {
        setLoadingDetail(false);
      }
    },
    [userId, sessions],
  );

  useEffect(() => {
    if (activeSessionId) {
      void refreshSessionDetail(activeSessionId);
    } else {
      setDetail(null);
      setDetailError(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSessionId, userId]);

  const activeSessionMeta = useMemo(
    () => sessions.find((s) => s.session_id === activeSessionId) || null,
    [sessions, activeSessionId],
  );

  const activeMessages = useMemo(
    () => (activeSessionId ? messagesBySession[activeSessionId] || [] : []),
    [messagesBySession, activeSessionId],
  );

  const filteredSessions = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter(
      (s) =>
        (s.title || '').toLowerCase().includes(q) ||
        s.session_id.toLowerCase().includes(q),
    );
  }, [sessions, keyword]);

  const totalPages = Math.max(1, Math.ceil(totalSessions / PAGE_SIZE));

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [activeMessages.length, sending]);

  // POST /api/v1/chat/sessions
  const handleCreateSession = async (customTitle?: string): Promise<string | null> => {
    setCreatingSession(true);
    setBannerError(null);
    const resolvedTitle = (customTitle ?? newTitle).trim() || '订单与售后咨询';
    try {
      const res = await createChatSession(userId, { title: resolvedTitle });
      const sid = res.data.session_id;
      setNewTitle('');
      setPage(1);
      setMessagesBySession((prev) => ({ ...prev, [sid]: [] }));
      setActiveSessionId(sid);
      await fetchSessionList({ targetPage: 1, silent: true });
      return sid;
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `创建会话失败 [${err.code}]: ${err.message}${
              err.requestId ? ` (ReqID: ${err.requestId})` : ''
            }`
          : '创建会话失败';
      setBannerError(msg);
      return null;
    } finally {
      setCreatingSession(false);
    }
  };

  // DELETE /api/v1/chat/sessions/{session_id}
  const handleDeleteSession = async (
    targetSid: string,
    sourceKey: string,
    e?: React.MouseEvent,
  ) => {
    e?.stopPropagation();
    if (deletingSessionId) return;

    if (confirmDeleteKey !== sourceKey) {
      setConfirmDeleteKey(sourceKey);
      return;
    }

    setConfirmDeleteKey(null);
    setDeletingSessionId(targetSid);
    setBannerError(null);

    try {
      await deleteChatSession(userId, targetSid);

      setMessagesBySession((prev) => {
        const next = { ...prev };
        delete next[targetSid];
        return next;
      });

      const wasActive = activeSessionId === targetSid;
      const isLastOnPage = sessions.length === 1 && page > 1;
      const nextPage = isLastOnPage ? page - 1 : page;
      if (isLastOnPage) {
        setPage(nextPage);
      }

      if (wasActive) {
        setActiveSessionId(null);
        setDetail(null);
      }

      const listData = await fetchSessionList({
        targetPage: nextPage,
        silent: true,
        autoSelectFirst: false,
      });

      if (wasActive && listData && listData.items.length > 0) {
        setActiveSessionId(listData.items[0].session_id);
      }
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `删除会话失败 [${err.code}]: ${err.message}${
              err.requestId ? ` (ReqID: ${err.requestId})` : ''
            }`
          : '删除会话失败';
      setBannerError(msg);
    } finally {
      setDeletingSessionId(null);
    }
  };

  const handleAttachExistingSession = async (e: React.FormEvent) => {
    e.preventDefault();
    const sid = attachUuid.trim();
    if (!sid) return;
    setBannerError(null);
    setLoadingDetail(true);
    try {
      const res = await getChatSessionDetail(userId, sid);
      const restored = reconstructTurnsFromProtocol(
        sid,
        res.data.recent_messages,
        new Date().toISOString(),
      );
      setMessagesBySession((prev) => ({ ...prev, [sid]: restored }));
      setActiveSessionId(sid);
      setDetail(res.data);
      setAttachUuid('');
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `查询会话失败 [${err.code}]: ${err.message}`
          : '查询会话失败，请核对 UUID 格式及当前 X-User-Id 归属';
      setBannerError(msg);
    } finally {
      setLoadingDetail(false);
    }
  };

  // POST /api/v1/chat/sessions/{session_id}/messages
  const handleSendMessage = async (overrideText?: string) => {
    const trimmed = (overrideText ?? inputText).trim();
    if (!trimmed || sending) return;
    if (trimmed.length > 2000) {
      setBannerError('消息长度不能超过 2000 字符');
      return;
    }

    setBannerError(null);
    let sid = activeSessionId;
    if (!sid) {
      const autoTitle = trimmed.slice(0, 22);
      sid = await handleCreateSession(autoTitle);
      if (!sid) return;
    }

    if (!overrideText) {
      setInputText('');
    }

    const userMsg: ChatTurnMessage = {
      id: `u-${Date.now()}`,
      role: 'user',
      content: trimmed,
      timestamp: new Date().toISOString(),
    };

    const targetSid = sid;
    setMessagesBySession((prev) => ({
      ...prev,
      [targetSid]: [...(prev[targetSid] || []), userMsg],
    }));

    setSending(true);
    try {
      const res = await sendChatMessage(userId, targetSid, { message: trimmed });
      const assistantMsg: ChatTurnMessage = {
        id: `a-${Date.now()}`,
        role: 'assistant',
        content: res.data.reply,
        timestamp: new Date().toISOString(),
        memory: res.data.memory,
        requestId: res.requestId,
        durationMs: res.durationMs,
      };
      setMessagesBySession((prev) => ({
        ...prev,
        [targetSid]: [...(prev[targetSid] || []), assistantMsg],
      }));

      await Promise.all([
        refreshSessionDetail(targetSid, { enrichLatestTurn: true }),
        fetchSessionList({ silent: true }),
      ]);
    } catch (err) {
      const errMsg: ChatTurnMessage = {
        id: `err-${Date.now()}`,
        role: 'assistant',
        content:
          err instanceof ApiClientError
            ? `请求异常 [错误码 ${err.code} / HTTP ${err.httpStatus}]：${err.message}${
                err.detail ? `\n详情：${err.detail}` : ''
              }`
            : '发送消息异常，请检查后端连接',
        timestamp: new Date().toISOString(),
        requestId: err instanceof ApiClientError ? err.requestId : null,
        isError: true,
        errorCode: err instanceof ApiClientError ? err.code : -1,
      };
      setMessagesBySession((prev) => ({
        ...prev,
        [targetSid]: [...(prev[targetSid] || []), errMsg],
      }));
    } finally {
      setSending(false);
    }
  };

  const handleCopySessionId = async () => {
    if (!activeSessionId) return;
    try {
      await navigator.clipboard.writeText(activeSessionId);
      setCopiedId(true);
      setTimeout(() => setCopiedId(false), 1500);
    } catch {
      // ignore
    }
  };

  const handleCopyReply = async (msgId: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedMsgId(msgId);
      setTimeout(() => setCopiedMsgId(null), 1500);
    } catch {
      // ignore
    }
  };

  const renderProtocolMessage = (m: ProtocolMessage, idx: number) => {
    const hasTools = Array.isArray(m.tool_calls) && m.tool_calls.length > 0;
    const isToolResult = m.role === 'tool';
    return (
      <div
        key={idx}
        className={`protocol-card ${isToolResult ? 'role-tool' : ''} ${
          hasTools ? 'has-tool-calls' : ''
        }`}
      >
        <div className="protocol-head">
          <span
            className={`badge mono ${
              isToolResult || hasTools
                ? 'badge-tool'
                : m.role === 'user'
                ? 'badge-accent'
                : ''
            }`}
          >
            {isToolResult ? (
              <>
                <Wrench size={11} /> tool 输出
              </>
            ) : hasTools ? (
              <>
                <Wrench size={11} /> tool_calls
              </>
            ) : (
              m.role
            )}
          </span>
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            {m.tool_call_id && (
              <span className="mono" style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {m.tool_call_id.slice(0, 10)}
              </span>
            )}
            {m.created_at && (
              <span className="mono" style={{ fontSize: 10.5, color: 'var(--text-faint)' }}>
                {formatTime(m.created_at)}
              </span>
            )}
          </div>
        </div>

        {hasTools &&
          m.tool_calls!.map((tc) => (
            <div key={tc.id} style={{ marginTop: 4 }}>
              <div style={{ fontSize: 12, fontWeight: 650, color: 'var(--sky-text)' }}>
                函数：<span className="mono">{tc.function.name}</span>
              </div>
              <pre className="code-snippet">{formatJsonPretty(tc.function.arguments)}</pre>
            </div>
          ))}

        {isToolResult && m.content && (
          <pre className="code-snippet">{formatJsonPretty(m.content)}</pre>
        )}

        {!isToolResult && m.content && (
          <div style={{ color: 'var(--text-secondary)', whiteSpace: 'pre-wrap', lineHeight: 1.55 }}>
            {m.content}
          </div>
        )}
      </div>
    );
  };

  const tokenRatio = detail
    ? Math.min(100, Math.round((detail.active_tokens_est / TOKEN_BUDGET_REF) * 100))
    : 0;

  return (
    <div className="workspace-main">
      {/* 左侧服务端会话列表 (GET /api/v1/chat/sessions) */}
      {!leftCollapsed && (
        <aside className="sidebar-left">
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <MessageSquare size={14} />
              </span>
              <span>会话列表</span>
              <span className="badge badge-accent mono">{totalSessions}</span>
            </div>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 2 }}>
              <button
                type="button"
                className="btn-icon"
                title="刷新 GET /api/v1/chat/sessions"
                disabled={loadingList}
                onClick={() => void fetchSessionList()}
              >
                <RefreshCw size={14} className={loadingList ? 'spin' : ''} />
              </button>
              <button
                type="button"
                className="btn-icon"
                title="收起左侧会话列表"
                onClick={() => toggleLeftSidebar(true)}
              >
                <PanelLeftClose size={15} />
              </button>
            </div>
          </div>

        <div className="new-session-box">
          <input
            type="text"
            className="input-text"
            placeholder="新建会话标题（如：订单与物流咨询）"
            maxLength={128}
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                void handleCreateSession();
              }
            }}
          />
          <button
            type="button"
            className="btn btn-primary"
            disabled={creatingSession}
            onClick={() => void handleCreateSession()}
          >
            {creatingSession ? <Loader2 size={14} className="spin" /> : <FolderPlus size={14} />}
            <span>新建客服会话</span>
          </button>
        </div>

        <div className="session-filter-bar">
          <div className="filter-pills">
            <button
              type="button"
              className={`filter-pill ${statusFilter === '' ? 'active' : ''}`}
              onClick={() => {
                setPage(1);
                setStatusFilter('');
              }}
            >
              全部
            </button>
            <button
              type="button"
              className={`filter-pill ${statusFilter === 'ACTIVE' ? 'active' : ''}`}
              onClick={() => {
                setPage(1);
                setStatusFilter('ACTIVE');
              }}
            >
              活跃中
            </button>
          </div>

          <div style={{ position: 'relative', flex: 1, maxWidth: 145 }}>
            <Search
              size={12}
              color="var(--text-faint)"
              style={{ position: 'absolute', left: 8, top: '50%', transform: 'translateY(-50%)' }}
            />
            <input
              type="text"
              className="input-text"
              style={{ padding: '4px 8px 4px 24px', fontSize: 11.5, borderRadius: 6 }}
              placeholder="筛选标题/ID"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
            />
          </div>
        </div>

        <div className="session-list">
          {listError ? (
            <div className="alert-banner error" style={{ margin: 6 }}>
              <AlertCircle size={15} style={{ flexShrink: 0, marginTop: 2 }} />
              <div style={{ fontSize: 12 }}>{listError}</div>
            </div>
          ) : loadingList && sessions.length === 0 ? (
            <>
              <div className="skeleton-card" />
              <div className="skeleton-card" />
              <div className="skeleton-card" />
            </>
          ) : filteredSessions.length === 0 ? (
            <div
              style={{
                padding: '32px 14px',
                textAlign: 'center',
                color: 'var(--text-muted)',
                fontSize: 12.5,
                lineHeight: 1.6,
              }}
            >
              {sessions.length === 0
                ? `用户 #${userId} 暂无服务端会话记录，点击上方「新建客服会话」或直接发送消息即可创建。`
                : '当前筛选条件下没有匹配的会话'}
            </div>
          ) : (
            filteredSessions.map((item) => {
              const isActive = item.session_id === activeSessionId;
              const deleteKey = `list-${item.session_id}`;
              const isConfirming = confirmDeleteKey === deleteKey;
              const isDeleting = deletingSessionId === item.session_id;

              return (
                <div
                  key={item.session_id}
                  role="button"
                  tabIndex={0}
                  className={`session-item ${isActive ? 'active' : ''}`}
                  onClick={() => setActiveSessionId(item.session_id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') setActiveSessionId(item.session_id);
                  }}
                >
                  <div className="session-item-top">
                    <span className="session-item-title">
                      {item.title?.trim() || '未命名客服咨询'}
                    </span>
                    <span style={{ fontSize: 11, color: 'var(--text-faint)', flexShrink: 0 }}>
                      {formatSessionUpdated(item.updated_at)}
                    </span>
                  </div>

                  <div className="session-item-tags">
                    <span
                      className={`mini-tag ${
                        item.status === 'ACTIVE' ? 'status-active' : ''
                      }`}
                    >
                      {item.status}
                    </span>
                    <span className="mini-tag mono">{item.channel}</span>
                    {item.summary_version > 0 && (
                      <span className="mini-tag summary-tag">
                        摘要 v{item.summary_version}
                      </span>
                    )}
                  </div>

                  <div className="session-item-meta">
                    <span className="mono">ID: {item.session_id.slice(0, 12)}…</span>
                    <button
                      type="button"
                      className={`session-delete-btn ${isConfirming ? 'confirming' : ''}`}
                      disabled={isDeleting}
                      title={
                        isConfirming
                          ? '再次点击确认物理删除该会话'
                          : '删除会话 (DELETE /api/v1/chat/sessions/{id})'
                      }
                      onMouseLeave={() => {
                        if (isConfirming) {
                          setConfirmDeleteKey(null);
                        }
                      }}
                      onClick={(e) =>
                        void handleDeleteSession(item.session_id, deleteKey, e)
                      }
                    >
                      {isDeleting ? (
                        <Loader2 size={11} className="spin" />
                      ) : (
                        <Trash2 size={11} />
                      )}
                      {isConfirming && <span>确认删除?</span>}
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>

        <div className="pagination-bar">
          <span>
            共 <strong className="mono">{totalSessions}</strong> 条 · 第{' '}
            <span className="mono">
              {page}/{totalPages}
            </span>{' '}
            页
          </span>
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <button
              type="button"
              className="btn-icon"
              disabled={page <= 1 || loadingList}
              title="上一页"
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              <ChevronLeft size={15} />
            </button>
            <button
              type="button"
              className="btn-icon"
              disabled={page >= totalPages || loadingList}
              title="下一页"
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            >
              <ChevronRight size={15} />
            </button>
          </div>
        </div>

        <form className="attach-session-footer" onSubmit={handleAttachExistingSession}>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <Link2 size={13} color="var(--text-faint)" style={{ flexShrink: 0 }} />
            <input
              type="text"
              className="input-text mono"
              style={{ fontSize: 11.5, padding: '5px 8px' }}
              placeholder="输入已有 session_id 直达..."
              value={attachUuid}
              onChange={(e) => setAttachUuid(e.target.value)}
            />
            <button
              type="submit"
              className="btn btn-secondary btn-sm"
              disabled={!attachUuid.trim()}
            >
              跳转
            </button>
          </div>
        </form>
      </aside>
      )}

      {/* 中间主对话窗口 */}
      <section className="center-pane">
        <div className="chat-header-bar">
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0 }}>
            {leftCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                title="展开左侧会话列表"
                onClick={() => toggleLeftSidebar(false)}
              >
                <PanelLeftOpen size={15} />
                <span>会话 ({totalSessions})</span>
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
              }}
            >
              <span>
                {activeSessionMeta?.title?.trim() ||
                  (activeSessionId ? '客服对话详情' : '智能订单客服 Agent')}
              </span>
              {activeSessionMeta && (
                <span className="badge badge-success" style={{ fontSize: 10.5 }}>
                  {activeSessionMeta.status}
                </span>
              )}
            </div>
            <div
              style={{
                fontSize: 12,
                color: 'var(--text-muted)',
                display: 'flex',
                alignItems: 'center',
                gap: 6,
              }}
            >
              {activeSessionId ? (
                <>
                  <span className="mono">session_id: {activeSessionId}</span>
                  <button
                    type="button"
                    className="btn-icon"
                    style={{ padding: 2 }}
                    title="复制 session_id"
                    onClick={() => void handleCopySessionId()}
                  >
                    {copiedId ? <Check size={13} color="#10b981" /> : <Copy size={13} />}
                  </button>
                </>
              ) : (
                <span>多轮记忆上下文 · 自动调用订单与物流工具核验事实</span>
              )}
            </div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
            <span className="badge badge-tool">
              <ShieldCheck size={12} /> 归属隔离 X-User-Id={userId}
            </span>

            {activeSessionId && (
              <button
                type="button"
                className={`btn btn-sm ${
                  confirmDeleteKey === `header-${activeSessionId}`
                    ? 'btn-danger-soft'
                    : 'btn-secondary'
                }`}
                disabled={deletingSessionId === activeSessionId}
                onMouseLeave={() => {
                  if (confirmDeleteKey === `header-${activeSessionId}`) {
                    setConfirmDeleteKey(null);
                  }
                }}
                onClick={(e) =>
                  void handleDeleteSession(
                    activeSessionId,
                    `header-${activeSessionId}`,
                    e,
                  )
                }
              >
                {deletingSessionId === activeSessionId ? (
                  <Loader2 size={12} className="spin" />
                ) : (
                  <Trash2 size={12} />
                )}
                <span>
                  {confirmDeleteKey === `header-${activeSessionId}`
                    ? '确认删除?'
                    : '删除会话'}
                </span>
              </button>
            )}

            {rightCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                title="展开右侧会话记忆与工具透视面板"
                onClick={() => toggleRightSidebar(false)}
              >
                <PanelRightOpen size={15} />
                <span>记忆透视</span>
              </button>
            )}
          </div>
        </div>

        <div className="chat-stream">
          {bannerError && (
            <div
              className="alert-banner error"
              style={{ maxWidth: 820, margin: '0 auto', width: '100%' }}
            >
              <AlertCircle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
              <div style={{ flex: 1 }}>{bannerError}</div>
            </div>
          )}

          {activeMessages.length === 0 ? (
            <div className="empty-hero">
              <div className="hero-top-row">
                <div>
                  <div className="hero-badge-row">
                    <span className="badge badge-accent">
                      <Sparkles size={11} /> ReAct 工具编排引擎
                    </span>
                    <span className="badge badge-tool">
                      <Wrench size={11} /> 订单 & 物流实时核验
                    </span>
                    <span className="badge badge-success">
                      <Zap size={11} /> Prefix Cache 前缀加速
                    </span>
                  </div>
                  <h2>商城智能订单客服中枢</h2>
                  <p>
                    当前鉴权身份 <code className="md-inline-code">X-User-Id: {userId}</code>。
                    支持多轮订单与物流事实核验、滚动摘要记忆压缩及会话级行锁并发保护。
                  </p>
                </div>
                <div className="hero-orb">
                  <Bot size={23} />
                </div>
              </div>

              <div className="pipeline-strip">
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 01</span>
                  <span className="pipeline-step-label">行锁与归属鉴权</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 02</span>
                  <span className="pipeline-step-label">滚动摘要与滑窗裁剪</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 03</span>
                  <span className="pipeline-step-label">工具调用与数据库核验</span>
                </div>
                <div className="pipeline-step">
                  <span className="pipeline-step-num">STAGE 04</span>
                  <span className="pipeline-step-label">前缀缓存与事实回复</span>
                </div>
              </div>

              <div className="prompt-grid">
                {ORDER_QUICK_PROMPTS.map((item) => {
                  const IconComp = item.icon;
                  return (
                    <button
                      key={item.text}
                      type="button"
                      className="prompt-chip"
                      disabled={sending}
                      onClick={() => void handleSendMessage(item.text)}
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
            activeMessages.map((msg) => {
              const hasToolSteps = msg.toolSteps && msg.toolSteps.length > 0;
              const isToolOpen = !!expandedTools[msg.id];
              return (
                <div key={msg.id} className={`msg-turn ${msg.role}`}>
                  <div className={`msg-avatar ${msg.role}`}>
                    {msg.role === 'assistant' ? <Bot size={17} /> : <User size={16} />}
                  </div>

                  <div className="msg-content-col">
                    <div className="msg-role-label">
                      <span>{msg.role === 'user' ? `用户 #${userId}` : '商城客服 Agent'}</span>
                      <span>·</span>
                      <span className="mono">{formatTime(msg.timestamp)}</span>
                      {msg.role === 'assistant' && !msg.isError && (
                        <button
                          type="button"
                          className="btn-icon"
                          style={{ padding: 2 }}
                          title="复制回复内容"
                          onClick={() => void handleCopyReply(msg.id, msg.content)}
                        >
                          {copiedMsgId === msg.id ? (
                            <Check size={12} color="#10b981" />
                          ) : (
                            <Copy size={12} />
                          )}
                        </button>
                      )}
                    </div>

                    {hasToolSteps && (
                      <div className="inline-tool-trace">
                        <button
                          type="button"
                          className="inline-tool-header"
                          onClick={() =>
                            setExpandedTools((prev) => ({
                              ...prev,
                              [msg.id]: !prev[msg.id],
                            }))
                          }
                        >
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                            <Wrench size={13} />
                            <span>
                              已执行 {msg.toolSteps!.length} 次工具调用：
                              {msg.toolSteps!.map((s) => s.name).join(', ')}
                            </span>
                          </span>
                          {isToolOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                        </button>
                        {isToolOpen && (
                          <div className="inline-tool-body">
                            {msg.toolSteps!.map((step) => (
                              <div key={step.id}>
                                <div
                                  className="mono"
                                  style={{
                                    fontSize: 11.5,
                                    fontWeight: 650,
                                    color: 'var(--sky-text)',
                                  }}
                                >
                                  → {step.name}({step.arguments})
                                </div>
                                {step.output && (
                                  <pre className="code-snippet">
                                    {formatJsonPretty(step.output)}
                                  </pre>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    <div className={`msg-bubble ${msg.isError ? 'error-bubble' : ''}`}>
                      {msg.role === 'assistant' && !msg.isError ? (
                        <RichMessageContent content={msg.content} />
                      ) : (
                        msg.content
                      )}
                    </div>

                    {msg.role === 'assistant' && (msg.memory || msg.requestId) && (
                      <div className="msg-telemetry-bar">
                        {msg.memory && (
                          <>
                            <span
                              className="badge mono"
                              title="本次发送给大模型的上下文估算 Token 数"
                            >
                              <Database size={11} /> 上下文 {msg.memory.context_tokens_est} tok
                            </span>
                            <span
                              className={`badge mono ${
                                msg.memory.cached_tokens > 0 ? 'badge-success' : ''
                              }`}
                              title="本次循环累计命中的服务端前缀缓存 Token"
                            >
                              <Zap size={11} /> 缓存命中 {msg.memory.cached_tokens} tok
                            </span>
                            {msg.memory.summarized && (
                              <span className="badge badge-accent">
                                <Sparkles size={11} /> 已触发滚动摘要
                              </span>
                            )}
                            {msg.memory.dropped_turns > 0 && (
                              <span className="badge badge-warn">
                                滑动窗口裁剪 {msg.memory.dropped_turns} 轮
                              </span>
                            )}
                          </>
                        )}
                        {typeof msg.durationMs === 'number' && (
                          <span className="badge mono">{msg.durationMs} ms</span>
                        )}
                        {msg.requestId && (
                          <span className="badge mono" title={`X-Request-Id: ${msg.requestId}`}>
                            ReqID: {msg.requestId.slice(0, 8)}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              );
            })
          )}

          {sending && (
            <div className="msg-turn assistant">
              <div className="msg-avatar assistant">
                <Bot size={17} />
              </div>
              <div className="msg-content-col">
                <div className="msg-role-label">商城客服 Agent · 思考与工具调用中</div>
                <div
                  className="msg-bubble"
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 9,
                    color: 'var(--text-muted)',
                    width: 'auto',
                  }}
                >
                  <Loader2 size={15} className="spin" color="var(--brand-600)" />
                  <span>正在检索订单数据并生成回复...</span>
                </div>
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        <div className="composer-wrap">
          <div className="composer-box">
            <textarea
              className="composer-textarea"
              placeholder="输入订单号查询订单状态与物流轨迹，或咨询售后政策（Enter 发送，Shift + Enter 换行）..."
              value={inputText}
              maxLength={2000}
              disabled={sending}
              onChange={(e) => setInputText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  void handleSendMessage();
                }
              }}
            />
            <div className="composer-footer">
              <div className="composer-hint">
                <span className="mono">{inputText.trim().length} / 2000</span>
                <span>·</span>
                <span>支持多轮指代追问 · 单轮最多 5 次工具调用</span>
              </div>
              <button
                type="button"
                className="btn btn-primary"
                disabled={sending || !inputText.trim()}
                onClick={() => void handleSendMessage()}
              >
                {sending ? <Loader2 size={14} className="spin" /> : <Send size={14} />}
                <span>发送</span>
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* 右侧会话记忆与协议流透视面板 */}
      {!rightCollapsed && (
        <aside className="inspector-right">
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <History size={14} />
              </span>
              <span>会话记忆与工具透视</span>
            </div>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              {activeSessionId && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={loadingDetail}
                  onClick={() => void refreshSessionDetail(activeSessionId)}
                >
                  <RefreshCw size={12} className={loadingDetail ? 'spin' : ''} />
                  <span>同步</span>
                </button>
              )}
              <button
                type="button"
                className="btn-icon"
                title="收起右侧记忆透视面板"
                onClick={() => toggleRightSidebar(true)}
              >
                <PanelRightClose size={15} />
              </button>
            </div>
          </div>

        <div className="pane-body-scroll">
          {!activeSessionId ? (
            <div
              style={{
                color: 'var(--text-muted)',
                fontSize: 12.5,
                textAlign: 'center',
                padding: '36px 14px',
                lineHeight: 1.7,
              }}
            >
              从左侧会话列表选择或新建会话后，此处实时对接
              <div className="mono" style={{ marginTop: 6, color: 'var(--brand-600)' }}>
                GET /api/v1/chat/sessions/&#123;id&#125;
              </div>
              透视活跃 Token 水位、滚动摘要与底层 <code className="md-inline-code">tool_calls</code> 消息协议。
            </div>
          ) : detailError ? (
            <div className="alert-banner error">
              <AlertCircle size={15} style={{ flexShrink: 0, marginTop: 2 }} />
              <div>{detailError}</div>
            </div>
          ) : detail ? (
            <>
              <div className="stat-grid-2">
                <div className="stat-card">
                  <div className="stat-label">未归档活跃消息</div>
                  <div className="stat-value">{detail.active_messages}</div>
                  <div style={{ fontSize: 11, color: 'var(--text-faint)', marginTop: 3 }}>
                    含 user / assistant / tool
                  </div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">活跃上下文 Token</div>
                  <div className="stat-value">{detail.active_tokens_est}</div>
                  <div className="token-meter-bar" title={`预算参考上限 ${TOKEN_BUDGET_REF} Token`}>
                    <div
                      className="token-meter-fill"
                      style={{ width: `${tokenRatio}%` }}
                    />
                  </div>
                </div>
              </div>

              <div className="inspector-section">
                <div className="inspector-section-title">
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <FileText size={13} color="var(--brand-600)" /> 滚动摘要 (Rolling Summary)
                  </span>
                  <span className="badge badge-accent mono">v{detail.summary_version}</span>
                </div>
                <div className="summary-card">
                  {detail.summary ? (
                    detail.summary
                  ) : (
                    <span style={{ color: 'var(--text-faint)' }}>
                      尚未触发滚动摘要。当活跃历史超过阈值（默认 4000 Token）时，自动将早期轮次压缩为摘要并软归档旧消息。
                    </span>
                  )}
                </div>
              </div>

              <div className="inspector-section">
                <div className="inspector-section-title">
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <Wrench size={13} color="var(--sky-text)" /> 最近协议流 (recent_messages)
                  </span>
                  <span className="badge mono">最近 {detail.recent_messages.length} 条</span>
                </div>

                {detail.recent_messages.length === 0 ? (
                  <div className="summary-card" style={{ color: 'var(--text-faint)' }}>
                    当前会话暂无消息记录
                  </div>
                ) : (
                  <div className="protocol-list">
                    {detail.recent_messages.map((m, idx) => renderProtocolMessage(m, idx))}
                  </div>
                )}
              </div>
            </>
          ) : (
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                padding: 36,
                color: 'var(--text-muted)',
                gap: 8,
              }}
            >
              <Loader2 size={15} className="spin" />
              <span>正在同步会话记忆...</span>
            </div>
          )}
        </div>
      </aside>
      )}
    </div>
  );
};
