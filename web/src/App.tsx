import React, { useCallback, useEffect, useState } from 'react';
import {
  BookOpenText,
  Bot,
  ClipboardCheck,
  DatabaseZap,
  ExternalLink,
  KeyRound,
  MoonStar,
  PlugZap,
  Radar,
  Sparkles,
  Sun,
  UserCheck,
  Workflow,
} from 'lucide-react';
import { AUTH_TOKEN_STORAGE_KEY, checkHealth } from './api/client';
import { AfterSalesWorkspace } from './components/AfterSalesWorkspace';
import { HitlApprovalWorkspace } from './components/HitlApprovalWorkspace';
import { IngestWorkspace } from './components/IngestWorkspace';
import { MallGraphWorkspace } from './components/MallGraphWorkspace';
import { McpWorkspace } from './components/McpWorkspace';
import { OrderChatWorkspace } from './components/OrderChatWorkspace';
import { RagWorkspace } from './components/RagWorkspace';

type ActiveTab = 'chat' | 'mall-graph' | 'after-sales' | 'hitl' | 'rag' | 'ingest' | 'mcp';
type ThemeMode = 'dark' | 'light';

const USER_ID_STORAGE_KEY = 'mall_agent_user_id';
const THEME_STORAGE_KEY = 'mall_agent_theme';
const PRESET_UIDS = [1001, 1002];

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<ActiveTab>('chat');

  const [theme, setTheme] = useState<ThemeMode>(() => {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    return saved === 'light' ? 'light' : 'dark';
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem(THEME_STORAGE_KEY, theme);
  }, [theme]);

  const [userIdInput, setUserIdInput] = useState<string>(() => {
    return localStorage.getItem(USER_ID_STORAGE_KEY) || '1001';
  });
  const [userId, setUserId] = useState<number>(() => {
    const saved = Number(localStorage.getItem(USER_ID_STORAGE_KEY));
    return Number.isInteger(saved) && saved > 0 ? saved : 1001;
  });
  const [authToken, setAuthToken] = useState<string>(() => {
    return localStorage.getItem(AUTH_TOKEN_STORAGE_KEY) || '';
  });

  const updateAuthToken = (val: string) => {
    setAuthToken(val);
    const trimmed = val.trim();
    if (trimmed) {
      localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, trimmed);
    } else {
      localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    }
  };

  const [healthState, setHealthState] = useState<{
    status: 'checking' | 'ok' | 'err';
    latencyMs?: number;
  }>({ status: 'checking' });

  const probeHealth = useCallback(async () => {
    setHealthState((prev) => ({ ...prev, status: 'checking' }));
    try {
      const res = await checkHealth();
      setHealthState({
        status: res.data.status === 'ok' ? 'ok' : 'err',
        latencyMs: res.durationMs,
      });
    } catch {
      setHealthState({ status: 'err' });
    }
  }, []);

  useEffect(() => {
    void probeHealth();
    const timer = window.setInterval(() => {
      void probeHealth();
    }, 30000);
    return () => window.clearInterval(timer);
  }, [probeHealth]);

  const commitUserId = (raw: string | number) => {
    const parsed = typeof raw === 'number' ? raw : parseInt(raw, 10);
    if (Number.isInteger(parsed) && parsed > 0) {
      setUserId(parsed);
      setUserIdInput(String(parsed));
      localStorage.setItem(USER_ID_STORAGE_KEY, String(parsed));
    } else {
      setUserIdInput(String(userId));
    }
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-main">
          <div className="brand-group">
            <div className="brand-mark">
              <Sparkles size={18} />
            </div>
            <div>
              <div className="brand-title">
                <span>商城智能体 · Mall Agent</span>
                <span className="brand-tag">ENTERPRISE</span>
              </div>
              <div className="brand-subtitle">订单智能客服 Agent 与混合检索 RAG 中枢控制台</div>
            </div>
          </div>

          <div className="topbar-controls">
          <div
            className="user-switcher"
            title="对应 FastAPI 请求头 X-User-Id（正整数，切换后自动重新加载该用户的会话列表）"
          >
            <label htmlFor="x-user-id-input">
              <UserCheck size={13} color="var(--brand-600)" />
              <span>X-User-Id</span>
            </label>
            <input
              id="x-user-id-input"
              type="number"
              min={1}
              step={1}
              value={userIdInput}
              onChange={(e) => setUserIdInput(e.target.value)}
              onBlur={(e) => commitUserId(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  commitUserId((e.target as HTMLInputElement).value);
                }
              }}
            />
            <div className="user-preset-pills">
              {PRESET_UIDS.map((uid) => (
                <button
                  key={uid}
                  type="button"
                  className={`user-preset-btn ${userId === uid ? 'active' : ''}`}
                  onClick={() => commitUserId(uid)}
                  title={`快速切换至用户 ${uid}`}
                >
                  #{uid}
                </button>
              ))}
            </div>
          </div>

          <div
            className="user-switcher"
            title="填写后端生成的 JWT Token，前端请求时会自动附带请求头 Authorization: Bearer <token>"
          >
            <label htmlFor="auth-token-input">
              <KeyRound size={13} color={authToken.trim() ? '#10b981' : 'var(--brand-600)'} />
              <span>Token</span>
            </label>
            <input
              id="auth-token-input"
              type="password"
              placeholder="粘贴 Bearer Token"
              value={authToken}
              onChange={(e) => updateAuthToken(e.target.value)}
              style={{ width: 132 }}
            />
            {authToken.trim() && (
              <button
                type="button"
                className="user-preset-btn"
                onClick={() => updateAuthToken('')}
                title="清空 Token"
              >
                清空
              </button>
            )}
          </div>

          <button
            type="button"
            className="theme-toggle-btn"
            title={theme === 'dark' ? '当前：曜石极光深色 · 点击切换流光浅色' : '当前：流光浅色 · 点击切换曜石极光深色'}
            onClick={() => setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'))}
          >
            {theme === 'dark' ? <MoonStar size={13} /> : <Sun size={13} />}
            <span>{theme === 'dark' ? '曜石深色' : '流光浅色'}</span>
          </button>

          <button
            type="button"
            className="health-pill"
            title="点击检测 GET /healthz"
            onClick={() => void probeHealth()}
          >
            <span className={`status-dot ${healthState.status}`} />
            <span>
              {healthState.status === 'ok'
                ? `在线${
                    typeof healthState.latencyMs === 'number'
                      ? ` · ${healthState.latencyMs}ms`
                      : ''
                  }`
                : healthState.status === 'checking'
                ? '检测中...'
                : '离线'}
            </span>
          </button>

          <a
            href="/docs"
            target="_blank"
            rel="noreferrer"
            className="docs-link"
            title="打开 FastAPI OpenAPI 文档"
          >
            <span>OpenAPI</span>
            <ExternalLink size={12} />
          </a>
          </div>
        </div>

        <div className="topbar-nav-row">
          <nav className="nav-tabs" aria-label="功能模块切换">
            <button
              type="button"
              className={`nav-tab ${activeTab === 'chat' ? 'active' : ''}`}
              onClick={() => setActiveTab('chat')}
            >
              <Bot size={15} />
              <span>订单客服 Agent</span>
            </button>

            <button
              type="button"
              className={`nav-tab ${activeTab === 'mall-graph' ? 'active' : ''}`}
              onClick={() => setActiveTab('mall-graph')}
            >
              <Radar size={15} />
              <span>商城排障智能体</span>
            </button>

            <button
              type="button"
              className={`nav-tab ${activeTab === 'after-sales' ? 'active' : ''}`}
              onClick={() => setActiveTab('after-sales')}
            >
              <Workflow size={15} />
              <span>售后诊断工单</span>
            </button>

            <button
              type="button"
              className={`nav-tab ${activeTab === 'hitl' ? 'active' : ''}`}
              onClick={() => setActiveTab('hitl')}
            >
              <ClipboardCheck size={15} />
              <span>人机协同审批</span>
            </button>

            <button
              type="button"
              className={`nav-tab ${activeTab === 'rag' ? 'active' : ''}`}
              onClick={() => setActiveTab('rag')}
            >
              <BookOpenText size={15} />
              <span>知识库流式问答</span>
            </button>

            <button
              type="button"
              className={`nav-tab ${activeTab === 'ingest' ? 'active' : ''}`}
              onClick={() => setActiveTab('ingest')}
            >
              <DatabaseZap size={15} />
              <span>知识库入库管理</span>
            </button>

            <button
              type="button"
              className={`nav-tab ${activeTab === 'mcp' ? 'active' : ''}`}
              onClick={() => setActiveTab('mcp')}
            >
              <PlugZap size={15} />
              <span>MCP 管理</span>
            </button>
          </nav>
        </div>
      </header>

      {activeTab === 'chat' && <OrderChatWorkspace userId={userId} />}
      {activeTab === 'mall-graph' && <MallGraphWorkspace defaultUserId={userId} />}
      {activeTab === 'after-sales' && <AfterSalesWorkspace />}
      {activeTab === 'hitl' && <HitlApprovalWorkspace />}
      {activeTab === 'rag' && (
        <RagWorkspace onNavigateIngest={() => setActiveTab('ingest')} />
      )}
      {activeTab === 'ingest' && (
        <IngestWorkspace onNavigateRag={() => setActiveTab('rag')} />
      )}
      {activeTab === 'mcp' && <McpWorkspace />}
    </div>
  );
};
