// LLM settings panel (rendered inside the 模型 tab of SettingsModal):
// read via GET /api/settings/llm, save via PUT then refresh from GET, and ask
// the app to re-fetch /api/health so status pills update. The stored API key is
// never displayed — only `api_key_hint`.
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api } from '../api/client';
import { errorMessage } from '../format';
import type { LlmMode, LlmSettingsResponse, LlmSettingsUpdate } from '../types';
import {
  IconAlert,
  IconCheck,
  IconRefresh,
} from './icons';

export interface LlmSettingsPanelProps {
  onClose: () => void;
  onSaved: () => void | Promise<void>;
  notify: (kind: 'ok' | 'error' | 'info', text: string) => void;
}

const MODE_OPTIONS: { value: LlmMode; title: string; desc: string }[] = [
  { value: 'auto', title: 'auto · 自动', desc: '已配置时调用 LLM，否则兜底缓存' },
  { value: 'live', title: 'live · 实时', desc: '始终调用 LLM，失败时回退缓存' },
  { value: 'cache', title: 'cache · 缓存', desc: '不调用 LLM，纯离线确定性演示' },
];

function sourceLabel(source: string | undefined): string {
  switch (source) {
    case 'db':
      return '本机 SQLite';
    case 'env':
      return '环境变量';
    case 'default':
      return '默认值';
    default:
      return source || '—';
  }
}

export default function LlmSettingsPanel({ onClose, onSaved, notify }: LlmSettingsPanelProps) {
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
      notify('ok', '模型设置已保存，状态已刷新');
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
    <form className="modal-form" onSubmit={handleSave}>
      <div className="modal-body">
        <div className="alert alert-info">
          <IconAlert size={14} />
          <div className="grow">任意 OpenAI 兼容端点；API Key 仅保存在本机，不会回显。</div>
        </div>

        {savedOk ? (
          <div className="alert alert-ok">
            <IconCheck size={14} />
            <div className="grow">已保存并刷新状态，下次「生成模型」生效。</div>
          </div>
        ) : null}

        {saveError ? (
          <div className="alert alert-error">
            <IconAlert size={14} />
            <div className="grow">
              <b>保存失败：</b>
              {saveError}
            </div>
          </div>
        ) : null}

        {loading ? (
          <div className="modal-loading">
            <span className="spinner spinner-dark" />
            正在读取 LLM 配置…
          </div>
        ) : null}

        {!loading && loadError && !info ? (
          <div className="alert alert-error">
            <IconAlert size={14} />
            <div className="grow">
              <b>无法读取 LLM 设置：</b>
              {loadError}
            </div>
            <button type="button" className="btn btn-sm" onClick={() => void load()} title="重新读取 LLM 设置">
              <IconRefresh size={12} /> 重试
            </button>
          </div>
        ) : null}

        {!loading && loadError && info ? (
          <div className="alert alert-warn">
            <IconAlert size={14} />
            <div className="grow">刷新状态失败：{loadError}</div>
            <button type="button" className="btn btn-sm" onClick={() => void load()} title="重新读取 LLM 设置">
              <IconRefresh size={12} /> 重试
            </button>
          </div>
        ) : null}

        {showForm ? (
          <>
            <div className="field">
              <span className="field-label">
                <span>调用模式</span>
                <span className="badge badge-slate">来源：{sourceLabel(info?.source)}</span>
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
                  aria-label="Base URL"
                  title="任意 OpenAI 兼容端点"
                />
                <span className="field-help">任意 OpenAI 兼容端点，如 https://api.deepseek.com/v1</span>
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
                  aria-label="模型名称"
                  title="例如 deepseek-chat、gpt-4o-mini、qwen-plus"
                />
                <span className="field-help">例如 deepseek-chat、qwen-plus</span>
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
                aria-label="API Key"
                title="留空保持不变；保存后不会回显"
              />
              <span className="field-help">留空保持不变；仅保存到本机 SQLite，不回显。</span>
            </label>

            {info?.has_api_key ? (
              confirmClear ? (
                <div className="alert alert-warn">
                  <IconAlert size={14} />
                  <div className="grow">
                    确认清除已保存的 API Key（{info.api_key_hint || '已配置'}）？
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    onClick={() => void handleClearKey()}
                    disabled={busy}
                    title="确认清除已保存的 API Key"
                  >
                    {clearing ? '清除中…' : '确认清除'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => setConfirmClear(false)}
                    disabled={busy}
                    title="取消清除"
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
                    title="清除已保存的 API Key"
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
        <button type="button" className="btn btn-ghost" onClick={onClose} disabled={busy} title="取消并关闭">
          取消
        </button>
        <button
          type="submit"
          className="btn btn-primary"
          disabled={!showForm || busy}
          title="保存 LLM 设置并刷新状态"
        >
          {saving ? <span className="spinner" /> : <IconCheck size={14} />}
          {saving ? '保存中…' : '保存并刷新状态'}
        </button>
      </div>
    </form>
  );
}
