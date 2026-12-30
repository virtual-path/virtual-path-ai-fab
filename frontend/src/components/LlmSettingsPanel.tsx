// LLM settings panel (rendered inside the 模型 tab of SettingsModal):
// read via GET /api/settings/llm, save via PUT then refresh from GET, and ask
// the app to re-fetch /api/health so status pills update. The stored API key is
// never displayed — only `api_key_hint`. Provider presets only fill the form
// and "测试连接" probes POST /api/settings/llm/test without persisting anything.
//
// Round 7: "已保存的模型" — every configuration saved through the form is remembered as a
// saved profile (auto-saved by the backend, matched by endpoint + model). The list lets the
// user switch back to a previous model with one click ("使用"), edit a profile's name /
// Base URL / model / API key, probe a non-active profile with its own Key, or delete it.
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api } from '../api/client';
import { LLM_PROVIDER_PRESETS, type LlmProviderPreset } from '../constants';
import { errorMessage } from '../format';
import type {
  LlmModelUpdate,
  LlmMode,
  LlmSettingsResponse,
  LlmSettingsUpdate,
  SavedLlmModel,
} from '../types';
import {
  IconAlert,
  IconCheck,
  IconPencil,
  IconRefresh,
  IconTrash,
} from './icons';

export interface LlmSettingsPanelProps {
  onClose: () => void;
  onSaved: () => void | Promise<void>;
  notify: (kind: 'ok' | 'error' | 'info', text: string) => void;
}

const MODE_OPTIONS: { value: LlmMode; title: string; desc: string }[] = [
  { value: 'auto', title: 'auto · 自动', desc: '已配置时调用 LLM，否则兜底缓存' },
  { value: 'live', title: 'live · 实时', desc: '始终调用 LLM，失败直接报错并提示' },
  { value: 'cache', title: 'cache · 缓存', desc: '不调用 LLM，纯离线确定性演示' },
];

/** Compare Base URLs ignoring surrounding whitespace and trailing slashes. */
function normalizeBaseUrl(value: string): string {
  return value.trim().replace(/\/+$/, '');
}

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

/** Compact endpoint label for a saved-model card: host + path (no scheme). */
function hostLabel(baseUrl: string): string {
  const raw = (baseUrl || '').trim();
  if (!raw) return '—';
  try {
    const u = new URL(raw);
    const path = u.pathname && u.pathname !== '/' ? u.pathname.replace(/\/+$/, '') : '';
    return `${u.host}${path}`;
  } catch {
    return raw.replace(/^https?:\/\//i, '').replace(/\/+$/, '');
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

  // Saved-model editing / switching state.
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState('');
  const [activatingId, setActivatingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const [saving, setSaving] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedOk, setSavedOk] = useState(false);

  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  // Monotonic token: edits (or a new test) invalidate an in-flight probe result.
  const testSeqRef = useRef(0);

  // Any change to the connection fields clears the previous probe result.
  useEffect(() => {
    testSeqRef.current += 1;
    setTestResult(null);
    setTesting(false);
  }, [baseUrl, model, apiKey]);

  const applyServer = useCallback((res: LlmSettingsResponse) => {
    setInfo(res);
    setMode(res.mode === 'live' || res.mode === 'cache' ? res.mode : 'auto');
    setBaseUrl(res.base_url ?? '');
    setModel(res.model ?? '');
    setApiKey('');
    setConfirmClear(false);
    setEditingId(null);
    setEditName('');
    setConfirmDeleteId(null);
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

  const savedModels = info?.saved_models ?? [];
  const activeModelId =
    info?.active_model_id ?? savedModels.find((m) => m.active)?.id ?? null;
  const editingModel: SavedLlmModel | null = editingId
    ? savedModels.find((m) => m.id === editingId) ?? null
    : null;
  const isEditing = editingId !== null;

  /** Refresh from GET after a mutation, falling back to the mutation response if GET blips. */
  const refreshAfterMutation = async (fallback: LlmSettingsResponse): Promise<LlmSettingsResponse> => {
    try {
      return await api.getLlmSettings();
    } catch {
      return fallback;
    }
  };

  // ---- current-config save (auto-remembers the model as a saved profile on the backend)
  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    if (isEditing) {
      await handleSaveEdit();
      return;
    }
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
      const fresh = await refreshAfterMutation(putRes);
      applyServer(fresh);
      setSavedOk(true);
      notify('ok', '模型设置已保存，已记住到「已保存的模型」');
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  // ---- saved-model editing
  const startEdit = (m: SavedLlmModel) => {
    if (busy) return;
    setEditingId(m.id);
    setEditName(m.name);
    setBaseUrl(m.base_url);
    setModel(m.model);
    setApiKey('');
    setSaveError(null);
    setSavedOk(false);
    setConfirmClear(false);
    setConfirmDeleteId(null);
  };

  const cancelEdit = () => {
    if (busy) return;
    setSaveError(null);
    setConfirmClear(false);
    if (info) applyServer(info);
    else {
      setEditingId(null);
      setEditName('');
    }
  };

  const handleSaveEdit = async () => {
    if (!editingId || saving || clearing) return;
    setSaving(true);
    setSaveError(null);
    setSavedOk(false);
    try {
      const payload: LlmModelUpdate = {
        name: editName.trim(),
        base_url: baseUrl.trim(),
        model: model.trim(),
      };
      const key = apiKey.trim();
      if (key) payload.api_key = key;
      const editedName = editName.trim() || editingModel?.name || '模型';
      const res = await api.updateLlmModel(editingId, payload);
      const fresh = await refreshAfterMutation(res);
      applyServer(fresh);
      setSavedOk(true);
      notify('ok', `已保存模型：${editedName}`);
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  // ---- saved-model one-click switch / delete
  const handleActivate = async (m: SavedLlmModel) => {
    if (busy) return;
    setActivatingId(m.id);
    setSaveError(null);
    setSavedOk(false);
    try {
      const res = await api.activateLlmModel(m.id);
      const fresh = await refreshAfterMutation(res);
      applyServer(fresh);
      notify('ok', `已切换到模型：${m.name}`);
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
    } finally {
      setActivatingId(null);
    }
  };

  const handleDelete = async (m: SavedLlmModel) => {
    if (busy) return;
    setDeletingId(m.id);
    setSaveError(null);
    setSavedOk(false);
    try {
      const res = await api.deleteLlmModel(m.id);
      const fresh = await refreshAfterMutation(res);
      applyServer(fresh);
      notify('ok', `已删除模型：${m.name}`);
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
      setConfirmDeleteId(null);
    } finally {
      setDeletingId(null);
    }
  };

  const handleClearKey = async () => {
    if (busy) return;
    setClearing(true);
    setSaveError(null);
    setSavedOk(false);
    try {
      const res = await api.putLlmSettings({ api_key: '' });
      const fresh = await refreshAfterMutation(res);
      applyServer(fresh);
      notify('ok', '已清除保存的 API Key');
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
    } finally {
      setClearing(false);
    }
  };

  /** Clear the key of the profile being edited (saved via the saved-model endpoint). */
  const handleClearEditKey = async () => {
    if (!editingId || busy) return;
    setClearing(true);
    setSaveError(null);
    setSavedOk(false);
    try {
      const res = await api.updateLlmModel(editingId, { api_key: '' });
      const fresh = await refreshAfterMutation(res);
      applyServer(fresh);
      notify('ok', '已清除该模型的 API Key');
      void Promise.resolve(onSaved()).catch(() => undefined);
    } catch (err) {
      setSaveError(errorMessage(err));
    } finally {
      setClearing(false);
    }
  };

  const applyPreset = (preset: LlmProviderPreset) => {
    // Presets only fill the endpoint + model; the API key input stays untouched.
    setBaseUrl(preset.baseUrl);
    setModel(preset.model);
  };

  const handleTest = async () => {
    if (busy || testing) return;
    const seq = ++testSeqRef.current;
    setTesting(true);
    setTestResult(null);
    try {
      const key = apiKey.trim();
      const res = await api.testLlmSettings({
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: key || undefined,
        model_id: editingId || undefined,
      });
      if (seq !== testSeqRef.current) return;
      if (res && res.ok) {
        const modelText =
          (typeof res.model === 'string' && res.model.trim()) || model.trim() || '—';
        const latencyText =
          typeof res.latency_ms === 'number' && Number.isFinite(res.latency_ms)
            ? `${Math.round(res.latency_ms)} ms`
            : '— ms';
        const rawReply = typeof res.reply === 'string' ? res.reply.trim().replace(/\s+/g, ' ') : '';
        const replyText = rawReply
          ? rawReply.length > 160
            ? `${rawReply.slice(0, 160)}…`
            : rawReply
          : '—';
        setTestResult({
          ok: true,
          text: `连接成功 · 模型 ${modelText} · ${latencyText} · 回复：${replyText}`,
        });
      } else {
        const errText =
          res && typeof res.error === 'string' && res.error.trim() ? res.error.trim() : '未知错误';
        setTestResult({ ok: false, text: `连接失败：${errText}` });
      }
    } catch (err) {
      if (seq !== testSeqRef.current) return;
      setTestResult({ ok: false, text: `连接失败：${errorMessage(err)}` });
    } finally {
      if (seq === testSeqRef.current) setTesting(false);
    }
  };

  const busy = saving || clearing || activatingId !== null || deletingId !== null;
  const showForm = !loading && (info !== null || !loadError);
  const currentBase = normalizeBaseUrl(baseUrl);
  const keyConfigured = isEditing ? !!editingModel?.has_api_key : !!info?.has_api_key;
  const keyHint = (isEditing ? editingModel?.api_key_hint : info?.api_key_hint) || '';

  return (
    <form className="modal-form" onSubmit={handleSave}>
      <div className="modal-body">
        <div className="alert alert-info">
          <IconAlert size={14} />
          <div className="grow">
            任意 OpenAI 兼容端点；已兼容 DeepSeek / 智谱 GLM / 通义千问 / Kimi / OpenAI / Ollama
            等。每次保存都会自动记住模型，可随时切回之前的模型或编辑；API Key 仅保存在本机，不会回显。
          </div>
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
            <div className="field llm-saved-field">
              <span className="field-label">
                <span>已保存的模型</span>
                <span className="badge badge-slate">{savedModels.length} 个</span>
              </span>
              {savedModels.length === 0 ? (
                <div className="llm-model-empty">
                  还没有已保存的模型。填写下方配置并点「保存并刷新状态」后，会自动记住并出现在这里，下次可一键切回或编辑。
                </div>
              ) : (
                <div className="llm-model-list" role="list" aria-label="已保存的模型">
                  {savedModels.map((m) => {
                    const active = m.id === activeModelId || m.active;
                    const editing = editingId === m.id;
                    const rowBusy = busy || saving || activatingId !== null || deletingId !== null;
                    return (
                      <div
                        key={m.id}
                        className={`llm-model-card${active ? ' is-active' : ''}${editing ? ' is-editing' : ''}`}
                        role="listitem"
                        data-model-id={m.id}
                        data-active={active ? 'true' : 'false'}
                        data-editing={editing ? 'true' : 'false'}
                      >
                        <span className={`llm-model-radio${active ? ' is-on' : ''}`} aria-hidden="true">
                          {active ? <IconCheck size={12} /> : null}
                        </span>
                        <div className="llm-model-info">
                          <div className="llm-model-title">
                            <span className="llm-model-name" title={m.name}>
                              {m.name}
                            </span>
                            {active ? (
                              <span className="badge badge-green llm-model-active-badge">当前使用</span>
                            ) : null}
                            {editing ? (
                              <span className="badge badge-blue llm-model-editing-badge">编辑中</span>
                            ) : null}
                          </div>
                          <div className="llm-model-meta">
                            <span className="llm-model-model mono" title={m.model}>
                              {m.model}
                            </span>
                            <span className="llm-model-host" title={m.base_url}>
                              {hostLabel(m.base_url)}
                            </span>
                            <span className={`llm-model-key${m.has_api_key ? '' : ' is-empty'}`}>
                              {m.has_api_key ? `Key ${m.api_key_hint || '已保存'}` : '无 Key（本地/免密）'}
                            </span>
                          </div>
                        </div>
                        <div className="llm-model-actions">
                          {active ? null : (
                            <button
                              type="button"
                              className="btn btn-sm btn-primary llm-model-use"
                              onClick={() => void handleActivate(m)}
                              disabled={rowBusy || saving}
                              aria-label={`使用模型 ${m.name}`}
                              title="切换为当前使用的模型（立即生效）"
                            >
                              {activatingId === m.id ? <span className="spinner" /> : null}
                              {activatingId === m.id ? '切换中…' : '使用'}
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn btn-sm btn-ghost llm-model-edit"
                            onClick={() => startEdit(m)}
                            disabled={rowBusy || saving}
                            aria-label={`编辑模型 ${m.name}`}
                            title="编辑名称 / Base URL / 模型 / API Key"
                          >
                            <IconPencil size={12} /> 编辑
                          </button>
                          {confirmDeleteId === m.id ? (
                            <>
                              <button
                                type="button"
                                className="btn btn-sm btn-danger llm-model-delete-confirm"
                                onClick={() => void handleDelete(m)}
                                disabled={rowBusy}
                                aria-label={`确认删除模型 ${m.name}`}
                                title="再次确认删除该模型"
                              >
                                {deletingId === m.id ? '删除中…' : '确认删除'}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-ghost llm-model-delete-cancel"
                                onClick={() => setConfirmDeleteId(null)}
                                disabled={rowBusy}
                                title="取消删除"
                              >
                                取消
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              className="btn btn-sm btn-ghost llm-model-delete"
                              onClick={() => setConfirmDeleteId(m.id)}
                              disabled={rowBusy || saving}
                              aria-label={`删除模型 ${m.name}`}
                              title="删除这个已保存的模型（不影响其他模型）"
                            >
                              <IconTrash size={12} /> 删除
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
              <span className="field-help">
                点击「使用」一键切换到之前的模型；「编辑」可修改名称、Base URL、模型名称或 Key；
                「删除」只移除这条保存记录。当前使用的模型也可以编辑，保存后立即生效。
              </span>
            </div>

            {isEditing ? (
              <div className="alert alert-info llm-edit-banner">
                <IconPencil size={14} />
                <div className="grow">
                  正在编辑已保存的模型「<b>{editingModel?.name || '模型'}</b>」
                  {editingModel?.active ?? false
                    ? '（当前使用中：保存后会立即应用到当前配置）。'
                    : '（非当前使用：保存后可用「使用」切换）。'}
                </div>
              </div>
            ) : null}

            {isEditing ? (
              <label className="field">
                <span className="field-label">
                  <span>配置名称</span>
                  <span className="field-label-note">仅用于在已保存模型中识别，留空将自动命名</span>
                </span>
                <input
                  type="text"
                  className="input llm-model-name-input"
                  value={editName}
                  onChange={(e) => setEditName(e.target.value)}
                  placeholder="例如：主力豆包 / 本地 Ollama / 备用模型"
                  maxLength={80}
                  spellCheck={false}
                  autoComplete="off"
                  disabled={busy}
                  aria-label="配置名称"
                  title="给这个已保存的模型起一个好记的名字"
                />
              </label>
            ) : null}

            {!isEditing ? (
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
            ) : null}

            <div className="field">
              <span className="field-label">
                <span>服务商预设</span>
                <span className="field-label-note">点击填充 Base URL 与模型，不改变 API Key</span>
              </span>
              <div className="llm-presets" role="group" aria-label="LLM 服务商预设">
                {LLM_PROVIDER_PRESETS.map((preset) => {
                  const active =
                    currentBase !== '' && currentBase === normalizeBaseUrl(preset.baseUrl);
                  const tip = `${preset.label} · ${preset.baseUrl} · ${preset.model}${
                    preset.hint ? `（${preset.hint}）` : ''
                  }`;
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      className={`llm-preset${active ? ' is-active' : ''}`}
                      onClick={() => applyPreset(preset)}
                      disabled={busy}
                      aria-pressed={active}
                      title={tip}
                    >
                      <span className="llm-preset-name">{preset.label}</span>
                      {preset.hint ? <span className="llm-preset-hint">{preset.hint}</span> : null}
                    </button>
                  );
                })}
              </div>
              <span className="field-help">
                点击预设仅填充 Base URL 与模型名称，不会自动保存或修改 API Key。
              </span>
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
                  title="任意 OpenAI 兼容端点；可填 .../v1 或完整 .../chat/completions"
                />
                <span className="field-help">
                  Base URL 可填 .../v1 或完整 .../chat/completions；Ollama 等本地端点可免
                  Key；任意 OpenAI 兼容服务均可。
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
                  aria-label="模型名称"
                  title="例如 deepseek-chat、gpt-4o-mini、qwen-plus"
                />
                <span className="field-help">例如 deepseek-chat、qwen-plus</span>
              </label>
            </div>

            <label className="field">
              <span className="field-label">
                <span>API Key</span>
                <span className={`badge ${keyConfigured ? 'badge-green' : 'badge-slate'}`}>
                  {keyConfigured ? `已配置 ${keyHint}`.trim() : '未配置'}
                </span>
              </span>
              <input
                type="password"
                className="input"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder={
                  keyConfigured
                    ? `${keyHint || '••••'} 已配置（留空保持不变）`
                    : isEditing
                      ? '该模型未保存 Key（输入以添加；本地端点可免 Key）'
                      : '输入 API Key（如 sk-...）'
                }
                spellCheck={false}
                autoComplete="new-password"
                disabled={busy}
                aria-label="API Key"
                title="留空保持不变；保存后不会回显"
              />
              <span className="field-help">
                {isEditing
                  ? '留空保持不变；输入新值会替换该模型的 Key；仅保存到本机 SQLite，不回显。'
                  : '留空保持不变；仅保存到本机 SQLite，不回显。'}
              </span>
            </label>

            {keyConfigured ? (
              confirmClear ? (
                <div className="alert alert-warn">
                  <IconAlert size={14} />
                  <div className="grow">
                    {isEditing
                      ? `确认清除该模型保存的 API Key（${keyHint || '已配置'}）？`
                      : `确认清除已保存的 API Key（${keyHint || '已配置'}）？`}
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    onClick={() => void (isEditing ? handleClearEditKey() : handleClearKey())}
                    disabled={busy}
                    title={isEditing ? '确认清除该模型的 API Key' : '确认清除已保存的 API Key'}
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
                    title={isEditing ? '清除该模型保存的 API Key' : '清除已保存的 API Key'}
                  >
                    {isEditing ? '清除该模型的 Key' : '清除已保存的 Key'}
                  </button>
                </div>
              )
            ) : null}
          </>
        ) : null}
      </div>

      <div className="modal-footer">
        {testResult ? (
          <div
            className={`alert ${testResult.ok ? 'alert-ok' : 'alert-error'} llm-test-result`}
            role={testResult.ok ? 'status' : 'alert'}
          >
            {testResult.ok ? <IconCheck size={14} /> : <IconAlert size={14} />}
            <div className="grow">{testResult.text}</div>
          </div>
        ) : null}
        <button
          type="button"
          className="btn btn-ghost llm-test-btn"
          onClick={() => void handleTest()}
          disabled={!showForm || busy || testing}
          title="用当前填写的 Base URL / 模型 / API Key 发送一次测试请求（不会保存配置）；编辑已保存模型且 Key 留空时使用该模型保存的 Key"
        >
          {testing ? <span className="spinner" /> : <IconRefresh size={14} />}
          {testing ? '测试中…' : '测试连接'}
        </button>
        {isEditing ? (
          <>
            <button
              type="button"
              className="btn btn-ghost llm-edit-cancel"
              onClick={cancelEdit}
              disabled={busy}
              title="放弃修改并返回当前配置"
            >
              取消编辑
            </button>
            <button
              type="submit"
              className="btn btn-primary llm-model-save"
              disabled={!showForm || busy || !editingModel}
              title="保存对该已保存模型的修改"
            >
              {saving ? <span className="spinner" /> : <IconCheck size={14} />}
              {saving ? '保存中…' : '保存修改'}
            </button>
          </>
        ) : (
          <>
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
          </>
        )}
      </div>
    </form>
  );
}
