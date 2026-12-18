import React, { useCallback, useEffect, useState } from 'react';
import {
  BookOpenText,
  Bot,
  DatabaseZap,
  ExternalLink,
  ShoppingBag,
  UserCheck,
} from 'lucide-react';
import { checkHealth } from './api/client';
import { IngestWorkspace } from './components/IngestWorkspace';
import { OrderChatWorkspace } from './components/OrderChatWorkspace';
import { RagWorkspace } from './components/RagWorkspace';

type ActiveTab = 'chat' | 'rag' | 'ingest';

const USER_ID_STORAGE_KEY = 'mall_agent_user_id';
const PRESET_UIDS = [1001, 1002];

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<ActiveTab>('chat');

  const [userIdInput, setUserIdInput] = useState<string>(() => {
    return localStorage.getItem(USER_ID_STORAGE_KEY) || '1001';
  });
  const [userId, setUserId] = useState<number>(() => {
    const saved = Number(localStorage.getItem(USER_ID_STORAGE_KEY));
    return Number.isInteger(saved) && saved > 0 ? saved : 1001;
  });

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
        <div className="brand-group">
          <div className="brand-mark">
            <ShoppingBag size={19} />
          </div>
          <div>
            <div className="brand-title">
              <span>商城智能体 · Mall Agent</span>
              <span className="brand-tag">v0.1</span>
            </div>
            <div className="brand-subtitle">订单智能客服 Agent 与混合检索 RAG 工作台</div>
          </div>
        </div>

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
        </nav>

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

          <button
            type="button"
            className="health-pill"
            title="点击检测 GET /healthz"
            onClick={() => void probeHealth()}
          >
            <span className={`status-dot ${healthState.status}`} />
            <span>
              {healthState.status === 'ok'
                ? `服务在线${
                    typeof healthState.latencyMs === 'number'
                      ? ` · ${healthState.latencyMs}ms`
                      : ''
                  }`
                : healthState.status === 'checking'
                ? '检测中...'
                : '服务离线'}
            </span>
          </button>

          <a
            href="/docs"
            target="_blank"
            rel="noreferrer"
            className="docs-link"
            title="打开 FastAPI OpenAPI 文档"
          >
            <span>API 文档</span>
            <ExternalLink size={12} />
          </a>
        </div>
      </header>

      {activeTab === 'chat' && <OrderChatWorkspace userId={userId} />}
      {activeTab === 'rag' && (
        <RagWorkspace onNavigateIngest={() => setActiveTab('ingest')} />
      )}
      {activeTab === 'ingest' && (
        <IngestWorkspace onNavigateRag={() => setActiveTab('rag')} />
      )}
    </div>
  );
};
