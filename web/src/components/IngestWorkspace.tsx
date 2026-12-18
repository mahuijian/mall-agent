import React, { useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Database,
  FileCode2,
  FolderOpen,
  Layers,
  Loader2,
  Play,
  Server,
  Sparkles,
} from 'lucide-react';
import { triggerHybridIngest } from '../api/client';
import { ApiClientError, HybridIngestData } from '../types/api';

interface IngestWorkspaceProps {
  onNavigateRag: () => void;
}

export const IngestWorkspace: React.FC<IngestWorkspaceProps> = ({ onNavigateRag }) => {
  const [tenantInput, setTenantInput] = useState('8888');
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<HybridIngestData | null>(null);
  const [meta, setMeta] = useState<{ requestId: string | null; durationMs: number } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleRunIngest = async (e: React.FormEvent) => {
    e.preventDefault();
    if (running) return;

    setRunning(true);
    setError(null);

    try {
      const resolvedTenant = tenantInput.trim() || '8888';
      if (!tenantInput.trim()) {
        setTenantInput('8888');
      }
      const res = await triggerHybridIngest({
        tenant: resolvedTenant,
      });
      setResult(res.data);
      setMeta({ requestId: res.requestId, durationMs: res.durationMs });
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `入库失败 [错误码 ${err.code} / HTTP ${err.httpStatus}]：${err.message}${
              err.detail ? ` (${err.detail})` : ''
            }${err.requestId ? ` · ReqID: ${err.requestId}` : ''}`
          : '触发混合检索入库失败，请检查 Qdrant 与后端服务状态';
      setError(msg);
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="ingest-container">
      <div className="panel-card panel-card-accent">
        <div className="hero-badge-row">
          <span className="badge badge-accent">
            <Sparkles size={11} /> BAAI/bge-m3 稠密向量
          </span>
          <span className="badge badge-tool">
            <Layers size={11} /> BM25 稀疏向量 + RRF
          </span>
          <span className="badge badge-success">
            <Database size={11} /> Qdrant 幂等 Upsert
          </span>
        </div>

        <h2 style={{ margin: '0 0 8px 0', fontSize: 19, fontWeight: 700 }}>
          混合检索知识库入库管线
        </h2>
        <p style={{ margin: 0, color: 'var(--text-muted)', fontSize: 13.5, maxWidth: 680 }}>
          对接 <code className="md-inline-code">POST /api/v1/rag/hybrid-ingest</code>。服务端自动扫描{' '}
          <code className="md-inline-code">corpus/*.md</code> 语料，解析 Front Matter 元数据、构建父子双层切片并写入向量集合。
        </p>

        <form
          onSubmit={handleRunIngest}
          style={{
            marginTop: 22,
            paddingTop: 18,
            borderTop: '1px solid var(--border-hairline)',
            display: 'flex',
            alignItems: 'flex-end',
            gap: 12,
            flexWrap: 'wrap',
          }}
        >
          <div style={{ flex: '1 1 280px', maxWidth: 400 }}>
            <label
              htmlFor="tenant-input"
              style={{
                display: 'block',
                fontSize: 12.5,
                fontWeight: 620,
                color: 'var(--text-secondary)',
                marginBottom: 6,
              }}
            >
              目标租户 ID (tenant，默认 8888)
            </label>
            <input
              id="tenant-input"
              type="text"
              className="input-text mono"
              maxLength={128}
              placeholder="默认租户 ID: 8888"
              value={tenantInput}
              disabled={running}
              onChange={(e) => setTenantInput(e.target.value)}
            />
          </div>

          <button
            type="submit"
            className="btn btn-primary"
            disabled={running}
            style={{ height: 36 }}
          >
            {running ? <Loader2 size={14} className="spin" /> : <Play size={14} />}
            <span>{running ? '正在编码向量并写入 Qdrant...' : '一键触发混合入库'}</span>
          </button>
        </form>

        {running && (
          <div className="alert-banner info" style={{ marginTop: 16, marginBottom: 0 }}>
            <Loader2 size={16} className="spin" style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              正在服务端互斥锁保护下执行双路向量编码与索引构建，首次加载本地 Embedding 模型可能耗时数秒，请稍候...
            </div>
          </div>
        )}

        {error && (
          <div className="alert-banner error" style={{ marginTop: 16, marginBottom: 0 }}>
            <AlertCircle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
            <div>{error}</div>
          </div>
        )}
      </div>

      {result && (
        <div className="panel-card">
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              marginBottom: 18,
              flexWrap: 'wrap',
              gap: 10,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <CheckCircle2 size={19} color="#059669" />
              <span style={{ fontWeight: 700, fontSize: 15.5 }}>入库完成报告</span>
              {meta && <span className="badge mono">耗时 {meta.durationMs} ms</span>}
              {meta?.requestId && (
                <span className="badge mono">ReqID: {meta.requestId.slice(0, 10)}</span>
              )}
            </div>

            <button
              type="button"
              className="btn btn-primary btn-sm"
              style={{ padding: '6px 12px' }}
              onClick={onNavigateRag}
            >
              <span>前往流式 RAG 问答测试</span>
              <ArrowRight size={13} />
            </button>
          </div>

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
              gap: 12,
              marginBottom: 18,
            }}
          >
            <div className="stat-card">
              <div className="stat-label" style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <Server size={12} color="var(--brand-600)" /> 目标租户 (tenant)
              </div>
              <div className="stat-value" style={{ fontSize: 14.5 }}>
                {result.tenant}
              </div>
            </div>

            <div className="stat-card">
              <div className="stat-label" style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <Database size={12} color="var(--brand-600)" /> 向量集合 (collection)
              </div>
              <div className="stat-value" style={{ fontSize: 14.5 }}>
                {result.collection}
              </div>
            </div>

            <div className="stat-card">
              <div className="stat-label" style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <FileCode2 size={12} color="var(--brand-600)" /> 入库文档总数 (total_docs)
              </div>
              <div className="stat-value" style={{ fontSize: 16 }}>
                {result.total_docs}
              </div>
            </div>
          </div>

          <div
            style={{
              padding: '9px 13px',
              borderRadius: 9,
              background: 'var(--bg-subtle)',
              border: '1px solid var(--border-hairline)',
              fontSize: 12,
              color: 'var(--text-secondary)',
              marginBottom: 16,
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              wordBreak: 'break-all',
            }}
          >
            <FolderOpen size={14} color="var(--brand-600)" style={{ flexShrink: 0 }} />
            <span style={{ color: 'var(--text-muted)', flexShrink: 0 }}>语料扫描路径：</span>
            <span className="mono">{result.docs_dir}</span>
          </div>

          <div
            style={{
              border: '1px solid var(--border-hairline)',
              borderRadius: 10,
              overflow: 'hidden',
            }}
          >
            <table className="data-table">
              <thead>
                <tr>
                  <th style={{ width: 70 }}>序号</th>
                  <th>语料文档 ID (doc_id)</th>
                  <th>切片与入库状态 (status)</th>
                </tr>
              </thead>
              <tbody>
                {result.results.length === 0 ? (
                  <tr>
                    <td
                      colSpan={3}
                      style={{
                        textAlign: 'center',
                        color: 'var(--text-muted)',
                        padding: 28,
                      }}
                    >
                      语料目录为空，未发现 Markdown 文档
                    </td>
                  </tr>
                ) : (
                  result.results.map((item, index) => {
                    const isOk = item.status.startsWith('ok');
                    return (
                      <tr key={item.doc_id}>
                        <td className="mono" style={{ color: 'var(--text-muted)' }}>
                          #{index + 1}
                        </td>
                        <td className="mono" style={{ fontWeight: 600 }}>
                          {item.doc_id}
                        </td>
                        <td>
                          <span
                            className={`badge mono ${
                              isOk ? 'badge-success' : 'badge-warn'
                            }`}
                          >
                            {item.status}
                          </span>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
};
