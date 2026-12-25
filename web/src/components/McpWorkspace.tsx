import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  KeyRound,
  Loader2,
  PanelRightClose,
  PanelRightOpen,
  Pencil,
  Plug,
  PlugZap,
  Plus,
  RefreshCw,
  Search,
  Server,
  Terminal,
  Trash2,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import {
  createMcpServer,
  deleteMcpServer,
  getMcpServer,
  listMcpServers,
  setMcpServerStatus,
  testMcpServer,
  updateMcpServer,
} from '../api/client';
import {
  ApiClientError,
  McpServerCreateRequest,
  McpServerData,
  McpServerTestData,
  McpServerUpdateRequest,
  McpTransport,
} from '../types/api';

const PAGE_LIMIT = 12;

interface FormState {
  name: string;
  display_name: string;
  transport: McpTransport;
  url: string;
  command: string;
  argsText: string;
  headersText: string;
  envText: string;
  timeout_seconds: string;
  enabled: boolean;
  description: string;
}

const DEFAULT_FORM: FormState = {
  name: '',
  display_name: '',
  transport: 'streamable_http',
  url: 'http://127.0.0.1:8090/mcp',
  command: '',
  argsText: '',
  headersText: '',
  envText: '',
  timeout_seconds: '15',
  enabled: true,
  description: '',
};

function formatDateTime(iso: string | null): string {
  if (!iso) return '未检测';
  try {
    return new Date(iso).toLocaleString('zh-CN', {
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

function healthBadgeClass(status: string): string {
  if (status === 'HEALTHY') return 'badge-success';
  if (status === 'UNHEALTHY') return 'badge-danger';
  return '';
}

function healthLabel(status: string): string {
  if (status === 'HEALTHY') return '健康';
  if (status === 'UNHEALTHY') return '异常';
  return '未探测';
}

export const McpWorkspace: React.FC = () => {
  const [servers, setServers] = useState<McpServerData[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);

  const [enabledFilter, setEnabledFilter] = useState<'all' | 'true' | 'false'>('all');
  const [keywordInput, setKeywordInput] = useState('');
  const [keywordQuery, setKeywordQuery] = useState('');

  const [loading, setLoading] = useState(false);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [bannerOk, setBannerOk] = useState<string | null>(null);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<McpServerData | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, McpServerTestData>>({});
  const [expandedSchemas, setExpandedSchemas] = useState<Record<string, boolean>>({});

  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const [rightCollapsed, setRightCollapsed] = useState<boolean>(
    () => localStorage.getItem('mall_agent_mcp_right_collapsed') === '1',
  );

  // Modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [editingServer, setEditingServer] = useState<McpServerData | null>(null);
  const [form, setForm] = useState<FormState>(DEFAULT_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const showToastOk = (msg: string) => {
    setBannerOk(msg);
    setTimeout(() => setBannerOk((cur) => (cur === msg ? null : cur)), 3200);
  };

  const fetchList = useCallback(
    async (opts: { targetOffset?: number; silent?: boolean } = {}) => {
      const resolvedOffset = opts.targetOffset ?? offset;
      if (!opts.silent) setLoading(true);
      setBannerError(null);
      try {
        const res = await listMcpServers({
          enabled:
            enabledFilter === 'all' ? null : enabledFilter === 'true',
          keyword: keywordQuery || null,
          offset: resolvedOffset,
          limit: PAGE_LIMIT,
        });
        setServers(res.data.items);
        setTotal(res.data.total);
        if (res.data.items.length > 0) {
          setSelectedId((prev) =>
            prev && res.data.items.some((s) => s.id === prev)
              ? prev
              : res.data.items[0].id,
          );
        } else {
          setSelectedId(null);
          setSelectedDetail(null);
        }
      } catch (err) {
        setBannerError(
          err instanceof ApiClientError
            ? `[${err.code}] ${err.message}`
            : '获取 MCP 服务列表失败',
        );
      } finally {
        if (!opts.silent) setLoading(false);
      }
    },
    [enabledFilter, keywordQuery, offset],
  );

  useEffect(() => {
    void fetchList();
  }, [fetchList]);

  const fetchDetail = useCallback(async (id: string) => {
    setLoadingDetail(true);
    try {
      const res = await getMcpServer(id);
      setSelectedDetail(res.data);
    } catch {
      setSelectedDetail(null);
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    if (selectedId) {
      void fetchDetail(selectedId);
    } else {
      setSelectedDetail(null);
    }
  }, [selectedId, fetchDetail]);

  const stats = useMemo(() => {
    const enabledCount = servers.filter((s) => s.enabled).length;
    const healthyCount = servers.filter((s) => s.last_health_status === 'HEALTHY').length;
    const unhealthyCount = servers.filter((s) => s.last_health_status === 'UNHEALTHY').length;
    return { enabledCount, healthyCount, unhealthyCount };
  }, [servers]);

  const activeServer = selectedDetail && selectedDetail.id === selectedId
    ? selectedDetail
    : servers.find((s) => s.id === selectedId) || null;
  const activeTestResult = selectedId ? testResults[selectedId] || null : null;

  const openCreateModal = () => {
    setEditingServer(null);
    setForm(DEFAULT_FORM);
    setFormError(null);
    setModalOpen(true);
  };

  const openEditModal = (server: McpServerData, e?: React.MouseEvent) => {
    e?.stopPropagation();
    setEditingServer(server);
    setForm({
      name: server.name,
      display_name: server.display_name || '',
      transport: server.transport,
      url: server.url || '',
      command: server.command || '',
      argsText: server.args ? server.args.join(' ') : '',
      headersText: '',
      envText: '',
      timeout_seconds: String(server.timeout_seconds),
      enabled: server.enabled,
      description: server.description || '',
    });
    setFormError(null);
    setModalOpen(true);
  };

  const parseOptionalJsonMap = (
    raw: string,
    label: string,
  ): { ok: true; value: Record<string, string> | undefined } | { ok: false; error: string } => {
    const trimmed = raw.trim();
    if (!trimmed) return { ok: true, value: undefined };
    try {
      const parsed = JSON.parse(trimmed);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return { ok: false, error: `${label} 必须是 JSON 对象，例如 {"Authorization": "Bearer xxx"}` };
      }
      const out: Record<string, string> = {};
      for (const [k, v] of Object.entries(parsed)) {
        out[k] = String(v);
      }
      return { ok: true, value: out };
    } catch {
      return { ok: false, error: `${label} 不是合法的 JSON 格式` };
    }
  };

  const handleSubmitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);

    if (!editingServer && !/^[a-zA-Z0-9_-]+$/.test(form.name.trim())) {
      setFormError('服务标识 name 仅支持字母、数字、下划线和短横线');
      return;
    }

    if (form.transport === 'streamable_http' || form.transport === 'sse') {
      const u = form.url.trim();
      if (!u.startsWith('http://') && !u.startsWith('https://')) {
        setFormError('streamable_http / sse 协议必须提供以 http:// 或 https:// 开头的 URL');
        return;
      }
    } else if (!form.command.trim()) {
      setFormError('stdio 协议必须提供 command 启动命令');
      return;
    }

    const timeoutNum = Number(form.timeout_seconds);
    if (!Number.isInteger(timeoutNum) || timeoutNum < 1 || timeoutNum > 300) {
      setFormError('超时时间必须为 1 ~ 300 之间的整数');
      return;
    }

    const headersParsed = parseOptionalJsonMap(form.headersText, 'Headers');
    if (!headersParsed.ok) {
      setFormError(headersParsed.error);
      return;
    }
    const envParsed = parseOptionalJsonMap(form.envText, 'Env');
    if (!envParsed.ok) {
      setFormError(envParsed.error);
      return;
    }

    const parsedArgs = form.argsText
      .split(/\s+/)
      .map((s) => s.trim())
      .filter(Boolean);

    setSubmitting(true);
    try {
      if (!editingServer) {
        const payload: McpServerCreateRequest = {
          name: form.name.trim(),
          display_name: form.display_name.trim() || null,
          transport: form.transport,
          url: form.transport === 'stdio' ? null : form.url.trim(),
          command: form.transport === 'stdio' ? form.command.trim() : null,
          args: form.transport === 'stdio' ? parsedArgs : null,
          headers: form.transport === 'stdio' ? null : headersParsed.value ?? null,
          env: form.transport === 'stdio' ? envParsed.value ?? null : null,
          timeout_seconds: timeoutNum,
          enabled: form.enabled,
          description: form.description.trim() || null,
        };
        const res = await createMcpServer(payload);
        setModalOpen(false);
        setOffset(0);
        setSelectedId(res.data.id);
        await fetchList({ targetOffset: 0, silent: true });
        showToastOk(`已注册 MCP 服务「${res.data.display_name || res.data.name}」`);
      } else {
        const payload: McpServerUpdateRequest = {
          display_name: form.display_name.trim() || null,
          transport: form.transport,
          url: form.transport === 'stdio' ? null : form.url.trim(),
          command: form.transport === 'stdio' ? form.command.trim() : null,
          args: form.transport === 'stdio' ? parsedArgs : null,
          timeout_seconds: timeoutNum,
          enabled: form.enabled,
          description: form.description.trim() || null,
        };
        if (headersParsed.value !== undefined) payload.headers = headersParsed.value;
        if (envParsed.value !== undefined) payload.env = envParsed.value;

        const res = await updateMcpServer(editingServer.id, payload);
        setModalOpen(false);
        setSelectedDetail(res.data);
        await fetchList({ silent: true });
        showToastOk(`已更新 MCP 服务「${res.data.display_name || res.data.name}」`);
      }
    } catch (err) {
      setFormError(
        err instanceof ApiClientError
          ? `[${err.code}] ${err.message}`
          : '保存 MCP 服务失败',
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleStatus = async (server: McpServerData, e: React.MouseEvent) => {
    e.stopPropagation();
    if (togglingId) return;
    setTogglingId(server.id);
    setBannerError(null);
    try {
      const res = await setMcpServerStatus(server.id, !server.enabled);
      setServers((prev) => prev.map((s) => (s.id === server.id ? res.data : s)));
      if (selectedId === server.id) setSelectedDetail(res.data);
      showToastOk(`已${res.data.enabled ? '启用' : '停用'}服务「${server.name}」`);
    } catch (err) {
      setBannerError(
        err instanceof ApiClientError ? `[${err.code}] ${err.message}` : '更新启用状态失败',
      );
    } finally {
      setTogglingId(null);
    }
  };

  const handleTest = async (server: McpServerData, e?: React.MouseEvent) => {
    e?.stopPropagation();
    if (testingId) return;
    setSelectedId(server.id);
    setTestingId(server.id);
    setBannerError(null);
    if (rightCollapsed) {
      setRightCollapsed(false);
      localStorage.setItem('mall_agent_mcp_right_collapsed', '0');
    }
    try {
      const res = await testMcpServer(server.id);
      setTestResults((prev) => ({ ...prev, [server.id]: res.data }));
      await Promise.all([fetchList({ silent: true }), fetchDetail(server.id)]);
      if (res.data.healthy) {
        showToastOk(`探测成功：${res.data.name} 在线 (${res.data.latency_ms}ms)，发现 ${res.data.tools_count} 个工具`);
      } else {
        setBannerError(`探测失败（${res.data.name}）：${res.data.error || '无法连接'}`);
      }
    } catch (err) {
      setBannerError(
        err instanceof ApiClientError ? `[${err.code}] ${err.message}` : '探测连通性失败',
      );
    } finally {
      setTestingId(null);
    }
  };

  const handleDelete = async (server: McpServerData, e: React.MouseEvent) => {
    e.stopPropagation();
    if (deletingId) return;
    if (confirmDeleteId !== server.id) {
      setConfirmDeleteId(server.id);
      return;
    }
    setConfirmDeleteId(null);
    setDeletingId(server.id);
    setBannerError(null);
    try {
      await deleteMcpServer(server.id);
      const nextOffset = servers.length === 1 && offset >= PAGE_LIMIT ? offset - PAGE_LIMIT : offset;
      setOffset(nextOffset);
      if (selectedId === server.id) {
        setSelectedId(null);
        setSelectedDetail(null);
      }
      await fetchList({ targetOffset: nextOffset, silent: true });
      showToastOk(`已删除 MCP 服务「${server.name}」`);
    } catch (err) {
      setBannerError(
        err instanceof ApiClientError ? `[${err.code}] ${err.message}` : '删除 MCP 服务失败',
      );
    } finally {
      setDeletingId(null);
    }
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setOffset(0);
    setKeywordQuery(keywordInput.trim());
  };

  const totalPages = Math.max(1, Math.ceil(total / PAGE_LIMIT));
  const currentPage = Math.floor(offset / PAGE_LIMIT) + 1;

  return (
    <div className="workspace-main">
      {/* 主列表区 */}
      <section className="center-pane">
        <div className="chat-header-bar">
          <div>
            <div style={{ fontWeight: 680, fontSize: 14.5, color: 'var(--text-primary)', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span>MCP 服务管理与工具发现</span>
              <span className="badge badge-accent mono">/api/v1/mcp/servers</span>
            </div>
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
              支持 streamable_http / sse / stdio 协议注册、敏感凭证脱敏存储、健康探测与工具 Schema 发现
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={openCreateModal}
            >
              <Plus size={14} />
              <span>注册 MCP 服务</span>
            </button>

            {rightCollapsed && (
              <button
                type="button"
                className="sidebar-toggle-btn"
                onClick={() => {
                  setRightCollapsed(false);
                  localStorage.setItem('mall_agent_mcp_right_collapsed', '0');
                }}
              >
                <PanelRightOpen size={15} />
                <span>工具与详情</span>
              </button>
            )}
          </div>
        </div>

        <div className="pane-body-scroll" style={{ padding: '18px 22px' }}>
          {bannerError && (
            <div className="alert-banner error">
              <AlertCircle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
              <div style={{ flex: 1 }}>{bannerError}</div>
            </div>
          )}

          {bannerOk && (
            <div
              className="alert-banner"
              style={{
                background: 'var(--emerald-bg)',
                border: '1px solid var(--emerald-border)',
                color: 'var(--emerald-text)',
              }}
            >
              <CheckCircle2 size={16} style={{ flexShrink: 0, marginTop: 2 }} />
              <div style={{ flex: 1 }}>{bannerOk}</div>
            </div>
          )}

          {/* KPI 概览 */}
          <div className="mcp-kpi-grid">
            <div className="stat-card">
              <div className="stat-label">已注册服务总数</div>
              <div className="stat-value">{total}</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">当前页已启用</div>
              <div className="stat-value" style={{ color: 'var(--brand-600)' }}>
                {stats.enabledCount}
              </div>
            </div>
            <div className="stat-card">
              <div className="stat-label">健康 (HEALTHY)</div>
              <div className="stat-value" style={{ color: 'var(--emerald-text)' }}>
                {stats.healthyCount}
              </div>
            </div>
            <div className="stat-card">
              <div className="stat-label">异常 (UNHEALTHY)</div>
              <div className="stat-value" style={{ color: 'var(--rose-text)' }}>
                {stats.unhealthyCount}
              </div>
            </div>
          </div>

          {/* 筛选工具栏 */}
          <div className="mcp-toolbar">
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <div className="filter-pills">
                <button
                  type="button"
                  className={`filter-pill ${enabledFilter === 'all' ? 'active' : ''}`}
                  onClick={() => {
                    setOffset(0);
                    setEnabledFilter('all');
                  }}
                >
                  全部
                </button>
                <button
                  type="button"
                  className={`filter-pill ${enabledFilter === 'true' ? 'active' : ''}`}
                  onClick={() => {
                    setOffset(0);
                    setEnabledFilter('true');
                  }}
                >
                  已启用
                </button>
                <button
                  type="button"
                  className={`filter-pill ${enabledFilter === 'false' ? 'active' : ''}`}
                  onClick={() => {
                    setOffset(0);
                    setEnabledFilter('false');
                  }}
                >
                  已停用
                </button>
              </div>

              <form onSubmit={handleSearchSubmit} style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                <div style={{ position: 'relative', width: 220 }}>
                  <Search
                    size={13}
                    color="var(--text-faint)"
                    style={{ position: 'absolute', left: 9, top: '50%', transform: 'translateY(-50%)' }}
                  />
                  <input
                    type="text"
                    className="input-text"
                    style={{ padding: '5px 10px 5px 28px', fontSize: 12.5 }}
                    placeholder="按名称或描述模糊搜索..."
                    value={keywordInput}
                    onChange={(e) => setKeywordInput(e.target.value)}
                  />
                </div>
                <button type="submit" className="btn btn-secondary btn-sm">
                  搜索
                </button>
                {keywordQuery && (
                  <button
                    type="button"
                    className="btn-icon"
                    title="清空搜索"
                    onClick={() => {
                      setKeywordInput('');
                      setKeywordQuery('');
                      setOffset(0);
                    }}
                  >
                    <X size={14} />
                  </button>
                )}
              </form>
            </div>

            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={loading}
              onClick={() => void fetchList()}
            >
              <RefreshCw size={12} className={loading ? 'spin' : ''} />
              <span>刷新列表</span>
            </button>
          </div>

          {/* 服务卡片网格 */}
          {loading && servers.length === 0 ? (
            <div className="mcp-server-grid">
              <div className="skeleton-card" style={{ height: 150 }} />
              <div className="skeleton-card" style={{ height: 150 }} />
              <div className="skeleton-card" style={{ height: 150 }} />
            </div>
          ) : servers.length === 0 ? (
            <div className="empty-hero" style={{ marginTop: 28 }}>
              <div className="hero-top-row">
                <div>
                  <h2>尚未注册 MCP 服务</h2>
                  <p>
                    通过 <code className="md-inline-code">POST /api/v1/mcp/servers</code> 注册外部工具服务（如订单中心 MCP、物流 MCP 或本地 stdio 工具），注册后即可一键探测连通性并查看发现的工具列表与 Schema。
                  </p>
                </div>
                <div className="hero-orb">
                  <PlugZap size={23} />
                </div>
              </div>
              <button type="button" className="btn btn-primary" onClick={openCreateModal}>
                <Plus size={14} />
                <span>注册第一个 MCP 服务</span>
              </button>
            </div>
          ) : (
            <div className="mcp-server-grid">
              {servers.map((srv) => {
                const isSelected = srv.id === selectedId;
                const isTesting = testingId === srv.id;
                const isConfirmDel = confirmDeleteId === srv.id;
                return (
                  <div
                    key={srv.id}
                    className={`mcp-server-card ${isSelected ? 'selected' : ''}`}
                    onClick={() => setSelectedId(srv.id)}
                  >
                    <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 8 }}>
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontWeight: 700, fontSize: 14, color: 'var(--text-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {srv.display_name || srv.name}
                        </div>
                        <div className="mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                          {srv.name}
                        </div>
                      </div>
                      <span className={`badge ${healthBadgeClass(srv.last_health_status)}`}>
                        {srv.last_health_status === 'HEALTHY' && <CheckCircle2 size={11} />}
                        {srv.last_health_status === 'UNHEALTHY' && <XCircle size={11} />}
                        <span>{healthLabel(srv.last_health_status)}</span>
                      </span>
                    </div>

                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                      <span className="badge badge-tool mono">
                        {srv.transport === 'stdio' ? <Terminal size={11} /> : <Plug size={11} />}
                        {srv.transport}
                      </span>
                      <span className="badge mono">
                        <Clock size={11} /> {srv.timeout_seconds}s
                      </span>
                      {srv.header_keys.length > 0 && (
                        <span className="badge mono" title={`已配置 Header 键: ${srv.header_keys.join(', ')}`}>
                          <KeyRound size={11} /> {srv.header_keys.length} headers
                        </span>
                      )}
                      {srv.env_keys.length > 0 && (
                        <span className="badge mono" title={`已配置 Env 键: ${srv.env_keys.join(', ')}`}>
                          <KeyRound size={11} /> {srv.env_keys.length} env
                        </span>
                      )}
                    </div>

                    <div className="mcp-endpoint-box">
                      {srv.transport === 'stdio'
                        ? `${srv.command || ''} ${(srv.args || []).join(' ')}`.trim()
                        : srv.url || '-'}
                    </div>

                    {srv.description && (
                      <div style={{ fontSize: 12.2, color: 'var(--text-muted)', lineHeight: 1.5 }}>
                        {srv.description}
                      </div>
                    )}

                    {srv.last_error && srv.last_health_status === 'UNHEALTHY' && (
                      <div style={{ fontSize: 11.5, color: 'var(--rose-text)', background: 'var(--rose-bg)', border: '1px solid var(--rose-border)', padding: '6px 9px', borderRadius: 7, wordBreak: 'break-all' }}>
                        {srv.last_error}
                      </div>
                    )}

                    <div className="mcp-card-actions">
                      <button
                        type="button"
                        className="mcp-switch"
                        disabled={togglingId === srv.id}
                        onClick={(e) => void handleToggleStatus(srv, e)}
                      >
                        <span className={`mcp-switch-track ${srv.enabled ? 'on' : ''}`}>
                          <span className="mcp-switch-thumb" />
                        </span>
                        <span>{srv.enabled ? '已启用' : '已停用'}</span>
                      </button>

                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          disabled={isTesting}
                          onClick={(e) => void handleTest(srv, e)}
                        >
                          {isTesting ? <Loader2 size={12} className="spin" /> : <Activity size={12} />}
                          <span>探测</span>
                        </button>
                        <button
                          type="button"
                          className="btn-icon"
                          title="编辑配置"
                          onClick={(e) => openEditModal(srv, e)}
                        >
                          <Pencil size={13} />
                        </button>
                        <button
                          type="button"
                          className={`session-delete-btn ${isConfirmDel ? 'confirming' : ''}`}
                          style={{ opacity: 1 }}
                          disabled={deletingId === srv.id}
                          onMouseLeave={() => {
                            if (isConfirmDel) setConfirmDeleteId(null);
                          }}
                          onClick={(e) => void handleDelete(srv, e)}
                        >
                          {deletingId === srv.id ? <Loader2 size={12} className="spin" /> : <Trash2 size={12} />}
                          {isConfirmDel && <span>确认?</span>}
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* 分页 */}
        <div className="pagination-bar" style={{ padding: '10px 22px' }}>
          <span>
            共 <strong className="mono">{total}</strong> 个服务 · 第{' '}
            <span className="mono">
              {currentPage}/{totalPages}
            </span>{' '}
            页
          </span>
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <button
              type="button"
              className="btn-icon"
              disabled={offset <= 0 || loading}
              onClick={() => setOffset((o) => Math.max(0, o - PAGE_LIMIT))}
            >
              <ChevronLeft size={15} />
            </button>
            <button
              type="button"
              className="btn-icon"
              disabled={offset + PAGE_LIMIT >= total || loading}
              onClick={() => setOffset((o) => o + PAGE_LIMIT)}
            >
              <ChevronRight size={15} />
            </button>
          </div>
        </div>
      </section>

      {/* 右侧详情与工具发现面板 */}
      {!rightCollapsed && (
        <aside className="inspector-right" style={{ width: 396 }}>
          <div className="pane-header">
            <div className="pane-title">
              <span className="pane-title-icon">
                <Wrench size={14} />
              </span>
              <span>服务详情与工具发现</span>
            </div>
            <button
              type="button"
              className="btn-icon"
              onClick={() => {
                setRightCollapsed(true);
                localStorage.setItem('mall_agent_mcp_right_collapsed', '1');
              }}
            >
              <PanelRightClose size={15} />
            </button>
          </div>

          <div className="pane-body-scroll">
            {!activeServer ? (
              <div style={{ color: 'var(--text-muted)', fontSize: 12.5, textAlign: 'center', padding: '36px 14px', lineHeight: 1.7 }}>
                从左侧选择任意 MCP 服务，点击 <strong>探测</strong> 即可实时调用
                <div className="mono" style={{ marginTop: 6, color: 'var(--brand-600)' }}>
                  POST /api/v1/mcp/servers/&#123;id&#125;/test
                </div>
                验证连通性并发现其暴露的工具与参数 Schema。
              </div>
            ) : (
              <>
                <div className="inspector-section">
                  <div className="inspector-section-title">
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                      <Server size={13} color="var(--brand-600)" /> 服务元信息
                    </span>
                    {loadingDetail && <Loader2 size={12} className="spin" />}
                  </div>

                  <div className="summary-card" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <div style={{ fontWeight: 700, color: 'var(--text-primary)', fontSize: 13.5 }}>
                      {activeServer.display_name || activeServer.name}
                    </div>
                    <div className="mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                      ID: {activeServer.id}
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
                      最近检测：<span className="mono">{formatDateTime(activeServer.last_checked_at)}</span>
                    </div>
                    {activeServer.header_keys.length > 0 && (
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center' }}>
                        <span style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>Headers 键：</span>
                        {activeServer.header_keys.map((k) => (
                          <span key={k} className="badge mono" style={{ fontSize: 10.5 }}>{k}</span>
                        ))}
                      </div>
                    )}
                    {activeServer.env_keys.length > 0 && (
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center' }}>
                        <span style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>Env 键：</span>
                        {activeServer.env_keys.map((k) => (
                          <span key={k} className="badge mono" style={{ fontSize: 10.5 }}>{k}</span>
                        ))}
                      </div>
                    )}
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      style={{ marginTop: 6 }}
                      disabled={testingId === activeServer.id}
                      onClick={() => void handleTest(activeServer)}
                    >
                      {testingId === activeServer.id ? (
                        <Loader2 size={13} className="spin" />
                      ) : (
                        <PlugZap size={13} />
                      )}
                      <span>探测连通性并拉取工具</span>
                    </button>
                  </div>
                </div>

                {/* 工具发现结果 */}
                <div className="inspector-section">
                  <div className="inspector-section-title">
                    <span>发现的 MCP 工具</span>
                    {activeTestResult && (
                      <span className={`badge mono ${activeTestResult.healthy ? 'badge-success' : 'badge-danger'}`}>
                        {activeTestResult.healthy
                          ? `${activeTestResult.tools_count} tools · ${activeTestResult.latency_ms}ms`
                          : 'UNHEALTHY'}
                      </span>
                    )}
                  </div>

                  {!activeTestResult ? (
                    <div className="summary-card" style={{ color: 'var(--text-faint)' }}>
                      尚未在当前会话执行探测，点击上方按钮即可实时拉取工具列表。
                    </div>
                  ) : !activeTestResult.healthy ? (
                    <div className="alert-banner error" style={{ marginBottom: 0 }}>
                      <XCircle size={15} style={{ flexShrink: 0, marginTop: 2 }} />
                      <div style={{ wordBreak: 'break-all' }}>{activeTestResult.error || '探测失败'}</div>
                    </div>
                  ) : activeTestResult.tools.length === 0 ? (
                    <div className="summary-card" style={{ color: 'var(--text-faint)' }}>
                      连通成功（{activeTestResult.latency_ms}ms），但该服务暂未暴露任何工具。
                    </div>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      {activeTestResult.tools.map((t) => {
                        const key = `${activeServer.id}:${t.name}`;
                        const open = !!expandedSchemas[key];
                        return (
                          <div key={t.name} className="mcp-tool-card">
                            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                              <span className="mono" style={{ fontWeight: 700, fontSize: 12.5, color: 'var(--brand-700)' }}>
                                {t.name}
                              </span>
                              <button
                                type="button"
                                className="btn btn-secondary btn-sm"
                                style={{ padding: '2px 7px', fontSize: 11 }}
                                onClick={() => setExpandedSchemas((prev) => ({ ...prev, [key]: !prev[key] }))}
                              >
                                <span>Schema</span>
                                {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                              </button>
                            </div>
                            {t.description && (
                              <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.5 }}>
                                {t.description}
                              </div>
                            )}
                            {open && (
                              <pre className="code-snippet" style={{ marginTop: 2 }}>
                                {JSON.stringify(t.input_schema, null, 2)}
                              </pre>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </>
            )}
          </div>
        </aside>
      )}

      {/* 注册 / 编辑 MCP 服务弹窗 */}
      {modalOpen && (
        <div className="modal-backdrop" onClick={() => setModalOpen(false)}>
          <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div style={{ fontWeight: 700, fontSize: 15, display: 'flex', alignItems: 'center', gap: 8 }}>
                <PlugZap size={17} color="var(--brand-600)" />
                <span>{editingServer ? `编辑 MCP 服务 · ${editingServer.name}` : '注册新的 MCP 服务'}</span>
              </div>
              <button type="button" className="btn-icon" onClick={() => setModalOpen(false)}>
                <X size={16} />
              </button>
            </div>

            <form onSubmit={handleSubmitForm} style={{ display: 'flex', flexDirection: 'column', minHeight: 0, flex: 1 }}>
              <div className="modal-body">
                {formError && (
                  <div className="alert-banner error" style={{ marginBottom: 0 }}>
                    <AlertCircle size={15} style={{ flexShrink: 0, marginTop: 2 }} />
                    <div>{formError}</div>
                  </div>
                )}

                <div className="form-grid-2">
                  <div className="form-field">
                    <label>服务标识 (name) *</label>
                    <input
                      type="text"
                      className="input-text mono"
                      placeholder="mall-mcp-server"
                      value={form.name}
                      disabled={!!editingServer}
                      onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                      required
                    />
                    <span className="form-hint">仅限字母、数字、_ 和 -（创建后不可改）</span>
                  </div>

                  <div className="form-field">
                    <label>展示名称 (display_name)</label>
                    <input
                      type="text"
                      className="input-text"
                      placeholder="商城订单 MCP 服务"
                      value={form.display_name}
                      onChange={(e) => setForm((f) => ({ ...f, display_name: e.target.value }))}
                    />
                  </div>
                </div>

                <div className="form-grid-2">
                  <div className="form-field">
                    <label>传输协议 (transport) *</label>
                    <select
                      className="input-text mono"
                      value={form.transport}
                      onChange={(e) => setForm((f) => ({ ...f, transport: e.target.value as McpTransport }))}
                    >
                      <option value="streamable_http">streamable_http</option>
                      <option value="sse">sse</option>
                      <option value="stdio">stdio</option>
                    </select>
                  </div>

                  <div className="form-field">
                    <label>探测超时秒数 (timeout_seconds)</label>
                    <input
                      type="number"
                      min={1}
                      max={300}
                      className="input-text mono"
                      value={form.timeout_seconds}
                      onChange={(e) => setForm((f) => ({ ...f, timeout_seconds: e.target.value }))}
                    />
                  </div>
                </div>

                {form.transport === 'stdio' ? (
                  <>
                    <div className="form-grid-2">
                      <div className="form-field">
                        <label>启动命令 (command) *</label>
                        <input
                          type="text"
                          className="input-text mono"
                          placeholder="uvx"
                          value={form.command}
                          onChange={(e) => setForm((f) => ({ ...f, command: e.target.value }))}
                          required
                        />
                      </div>
                      <div className="form-field">
                        <label>命令参数 (args，空格分隔)</label>
                        <input
                          type="text"
                          className="input-text mono"
                          placeholder="mcp-server-sqlite --db-path data.db"
                          value={form.argsText}
                          onChange={(e) => setForm((f) => ({ ...f, argsText: e.target.value }))}
                        />
                      </div>
                    </div>

                    <div className="form-field">
                      <label>
                        环境变量 (env JSON，可选{editingServer ? ' · 留空保持原配置' : ''})
                      </label>
                      <textarea
                        className="hitl-args-textarea"
                        placeholder='{"API_KEY": "xxx"}'
                        value={form.envText}
                        onChange={(e) => setForm((f) => ({ ...f, envText: e.target.value }))}
                      />
                    </div>
                  </>
                ) : (
                  <>
                    <div className="form-field">
                      <label>服务地址 (url) *</label>
                      <input
                        type="text"
                        className="input-text mono"
                        placeholder="http://127.0.0.1:8090/mcp"
                        value={form.url}
                        onChange={(e) => setForm((f) => ({ ...f, url: e.target.value }))}
                        required
                      />
                    </div>

                    <div className="form-field">
                      <label>
                        请求头 (headers JSON，可选{editingServer ? ' · 留空保持原凭证' : ''})
                      </label>
                      <textarea
                        className="hitl-args-textarea"
                        placeholder='{"Authorization": "Bearer your-token"}'
                        value={form.headersText}
                        onChange={(e) => setForm((f) => ({ ...f, headersText: e.target.value }))}
                      />
                    </div>
                  </>
                )}

                <div className="form-field">
                  <label>描述 (description)</label>
                  <input
                    type="text"
                    className="input-text"
                    placeholder="用于订单查询、库存核验的外部 MCP 工具集"
                    value={form.description}
                    onChange={(e) => setForm((f) => ({ ...f, description: e.target.value }))}
                  />
                </div>

                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13 }}>
                  <input
                    type="checkbox"
                    checked={form.enabled}
                    onChange={(e) => setForm((f) => ({ ...f, enabled: e.target.checked }))}
                  />
                  <span>注册后立即启用 (enabled)</span>
                </label>
              </div>

              <div className="modal-footer">
                <button type="button" className="btn btn-secondary" onClick={() => setModalOpen(false)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={submitting}>
                  {submitting && <Loader2 size={14} className="spin" />}
                  <span>{editingServer ? '保存修改' : '确认注册'}</span>
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
