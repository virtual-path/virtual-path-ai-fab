// LLM settings modal: read via GET /api/settings/llm, save via PUT then refresh
// from GET, and ask the app to re-fetch /api/health so status pills update.
// The stored API key is never displayed — only `api_key_hint`.
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api } from '../api/client';
import { errorMessage } from '../format';
import type { LlmMode, LlmSettingsResponse, LlmSettingsUpdate } from '../types';
import {
  IconAlert,
  IconCheck,
  IconRefresh,
  IconSettings,
  IconX,
} from './icons';

interface LlmSettingsProps {
  onClose: () => void;
  onSaved: () => void | Promise<void>;
  notify: (kind: 'ok' | 'error' | 'info', text: string) => void;
}

const MODE_OPTIONS: { value: LlmMode; title: string; desc: string }[] = [
  {
    value: 'auto',
    title: 'auto · 自动',
    desc: '已配置 base_url + model + Key 时调用 LLM，否则使用兜底缓存。',
  },
  {
    value: 'live',
    title: 'live · 实时',
    desc: '始终优先调用 LLM；失败或未配置时自动回退到兜底缓存。',
  },
  {
    value: 'cache',
    title: 'cache · 缓存',
    desc: '从不调用 LLM，完全离线、确定性演示。',
  },
];

function sourceLabel(source: string | undefined): string {
  switch (source) {
    case 'db':
      return '本机数据库（SQLite）';
    case 'env':
      return '环境变量';
    case 'default':
      return '默认值';
    default:
      return source || '—';
  }
}

export default function LlmSettings({ onClose, onSaved, notify }: LlmSettingsProps) {
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [info, setInfo] = useState<LlmSettingsResponse | null>(null);

  const [mode, setMode] = useState<LlmMode>('auto');
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');

  const [saving, setSaving] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedOk, setSavedOk] = useState(false);

  const applyServer = useCallback((res: LlmSettingsResponse) => {
    setInfo(res);
    setMode(res.mode === 'live' || res.mode === 'cache' ? res.mode : 'auto');
    setBaseUrl(res.base_url ?? '');
    setModel(res.model ?? '');
    setApiKey('');
    setConfirmClear(false);
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const res = await api.getLlmSettings();
      applyServer(res);
    } catch (err) {
      setLoadError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [applyServer]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (saving || clearing) return;
    setSaving(true);
    setSaveError(null);
    setSavedOk(false);
    try {
      const payload: LlmSettingsUpdate = {
        mode,
        base_url: baseUrl.trim(),
        model: model.trim(),
      };
      const key = apiKey.trim();
      if (key) payload.api_key = key;

      const putRes = await api.putLlmSettings(payload);
      // Always refresh from GET after saving; fall back to the PUT echo if GET blips.
      let fresh = putRes;
      try {
        fresh = await api.getLlmSettings();
      } catch {
        /* keep PUT response */
      }
      applyServer(fresh);
      setSavedOk(true);
      notify('ok', 'LLM 设置已保存，状态已刷新');
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const handleClearKey = async () => {
    if (saving || clearing) return;
    setClearing(true);
    setSaveError(null);
    setSavedOk(false);
    try {
      await api.putLlmSettings({ api_key: '' });
      let fresh: LlmSettingsResponse | null = null;
      try {
        fresh = await api.getLlmSettings();
      } catch {
        fresh = null;
      }
      if (fresh) applyServer(fresh);
      else setConfirmClear(false);
      notify('ok', '已清除保存的 API Key');
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
    } finally {
      setClearing(false);
    }
  };

  const busy = saving || clearing;
  const showForm = !loading && (info !== null || !loadError);

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="llm-settings-title">
        <div className="modal-header">
          <div className="modal-title-wrap">
            <div className="eyebrow">LLM SETTINGS</div>
            <div className="modal-title" id="llm-settings-title">
              <IconSettings size={18} /> LLM 设置
            </div>
          </div>
          <button
            type="button"
            className="icon-btn modal-close"
            onClick={onClose}
            disabled={busy}
            aria-label="关闭"
          >
            <IconX size={16} />
          </button>
        </div>

        <form className="modal-form" onSubmit={handleSave}>
          <div className="modal-body">
            <div className="alert alert-info">
              <IconAlert size={14} />
              <div>
                支持任意 OpenAI 兼容的 <code>/chat/completions</code> 端点（OpenAI、DeepSeek、智谱 GLM、
                Moonshot、通义千问、Ollama、vLLM 等）。API Key 仅保存在本机 SQLite，不会通过接口回传。
              </div>
            </div>

            {savedOk ? (
              <div className="alert alert-ok">
                <IconCheck size={14} />
                <div>已保存并从服务端刷新状态。新配置将在下次「生成模型」时生效。</div>
              </div>
            ) : null}

            {saveError ? (
              <div className="alert alert-error">
                <IconAlert size={14} />
                <div>
                  <b>保存失败：</b>
                  {saveError}
                </div>
              </div>
            ) : null}

            {loading ? (
              <div className="modal-loading">
                <span className="spinner spinner-dark" />
                正在读取当前 LLM 配置…
              </div>
            ) : null}

            {!loading && loadError && !info ? (
              <div className="alert alert-error">
                <IconAlert size={14} />
                <div className="grow">
                  <b>无法读取 LLM 设置：</b>
                  {loadError}
                </div>
                <button type="button" className="btn btn-sm" onClick={() => void load()}>
                  <IconRefresh size={12} /> 重试
                </button>
              </div>
            ) : null}

            {!loading && loadError && info ? (
              <div className="alert alert-warn">
                <IconAlert size={14} />
                <div className="grow">刷新状态失败：{loadError}</div>
                <button type="button" className="btn btn-sm" onClick={() => void load()}>
                  <IconRefresh size={12} /> 重试
                </button>
              </div>
            ) : null}

            {showForm ? (
              <>
                <div className="field">
                  <span className="field-label">
                    <span>调用模式</span>
                    <span className="badge badge-slate">当前来源：{sourceLabel(info?.source)}</span>
                  </span>
                  <div className="mode-options" role="radiogroup" aria-label="LLM 调用模式">
                    {MODE_OPTIONS.map((opt) => (
                      <label
                        key={opt.value}
                        className={`mode-option ${mode === opt.value ? 'active' : ''}`}
                      >
                        <input
                          type="radio"
                          name="llm-mode"
                          value={opt.value}
                          checked={mode === opt.value}
                          onChange={() => setMode(opt.value)}
                          disabled={busy}
                        />
                        <span className="mode-option-text">
                          <span className="mode-name">{opt.title}</span>
                          <span className="mode-desc">{opt.desc}</span>
                        </span>
                      </label>
                    ))}
                  </div>
                </div>

                <div className="field-grid">
                  <label className="field">
                    <span className="field-label">Base URL</span>
                    <input
                      type="url"
                      className="input"
                      value={baseUrl}
                      onChange={(e) => setBaseUrl(e.target.value)}
                      placeholder="https://api.deepseek.com/v1"
                      spellCheck={false}
                      autoComplete="off"
                      disabled={busy}
                    />
                    <span className="field-help">
                      任意 OpenAI 兼容端点的基础地址（通常以 /v1 结尾）。本地 Ollama 示例：
                      http://localhost:11434/v1
                    </span>
                  </label>

                  <label className="field">
                    <span className="field-label">模型名称</span>
                    <input
                      type="text"
                      className="input"
                      value={model}
                      onChange={(e) => setModel(e.target.value)}
                      placeholder="deepseek-chat"
                      spellCheck={false}
                      autoComplete="off"
                      disabled={busy}
                    />
                    <span className="field-help">例如 deepseek-chat、gpt-4o-mini、qwen-plus、glm-4-flash 等。</span>
                  </label>
                </div>

                <label className="field">
                  <span className="field-label">
                    <span>API Key</span>
                    <span className={`badge ${info?.has_api_key ? 'badge-green' : 'badge-slate'}`}>
                      {info?.has_api_key
                        ? `已配置 ${info.api_key_hint || ''}`.trim()
                        : '未配置'}
                    </span>
                  </span>
                  <input
                    type="password"
                    className="input"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder={
                      info?.has_api_key
                        ? `${info.api_key_hint || '••••'} 已配置（留空保持不变）`
                        : '输入 API Key（如 sk-...）'
                    }
                    spellCheck={false}
                    autoComplete="new-password"
                    disabled={busy}
                  />
                  <span className="field-help">
                    留空表示保持现有 Key 不变；填写新值将覆盖保存。Key 仅保存在本机 SQLite，不会回显。
                    Ollama 等本地端点可填任意非空占位 Key。
                  </span>
                </label>

                {info?.has_api_key ? (
                  confirmClear ? (
                    <div className="alert alert-warn">
                      <IconAlert size={14} />
                      <div className="grow">
                        确认清除已保存的 API Key（{info.api_key_hint || '已配置'}）？清除后需重新填写才能调用 LLM。
                      </div>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        onClick={() => void handleClearKey()}
                        disabled={busy}
                      >
                        {clearing ? '清除中…' : '确认清除'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() => setConfirmClear(false)}
                        disabled={busy}
                      >
                        取消
                      </button>
                    </div>
                  ) : (
                    <div className="key-row">
                      <button
                        type="button"
                        className="link-btn danger"
                        onClick={() => setConfirmClear(true)}
                        disabled={busy}
                      >
                        清除已保存的 Key
                      </button>
                    </div>
                  )
                ) : null}
              </>
            ) : null}
          </div>

          <div className="modal-footer">
            <button type="button" className="btn btn-ghost" onClick={onClose} disabled={busy}>
              取消
            </button>
            <button type="submit" className="btn btn-primary" disabled={!showForm || busy}>
              {saving ? <span className="spinner" /> : <IconCheck size={14} />}
              {saving ? '保存中…' : '保存并刷新状态'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
