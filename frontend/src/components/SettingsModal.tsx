// Unified settings modal with three tabs: 通用 (local prefs), 模型 (LLM config)
// and 关于 (runtime info). Shared modal chrome: role=dialog, Esc/backdrop close.
import { useEffect, useState } from 'react';
import { allDiagnosticsExportUrl } from '../api/client';
import { DEFAULT_PREFS, MAX_SEED, type Prefs } from '../prefs';
import type { HealthResponse } from '../types';
import LlmSettingsPanel from './LlmSettingsPanel';
import { IconAlert, IconCheck, IconDownload, IconSettings, IconX } from './icons';

export type SettingsTab = 'general' | 'model' | 'about';

const TABS: { id: SettingsTab; label: string; title: string }[] = [
  { id: 'general', label: '通用', title: '通用设置' },
  { id: 'model', label: '模型', title: '模型设置（LLM）' },
  { id: 'about', label: '关于', title: '关于本应用' },
];

const REPO_URL = 'https://github.com/Virtual-Path/virtual-path-ai-fab';
const REPO_LABEL = 'github.com/Virtual-Path/virtual-path-ai-fab';

export interface SettingsModalProps {
  tab: SettingsTab;
  onTabChange: (tab: SettingsTab) => void;
  onClose: () => void;
  prefs: Prefs;
  onSavePrefs: (next: Prefs) => void;
  health: HealthResponse | null;
  onSaved: () => void | Promise<void>;
  notify: (kind: 'ok' | 'error' | 'info', text: string) => void;
}

export default function SettingsModal({
  tab,
  onTabChange,
  onClose,
  prefs,
  onSavePrefs,
  health,
  onSaved,
  notify,
}: SettingsModalProps) {
  const [wpText, setWpText] = useState(String(prefs.defaultWorkpieces));
  const [seedText, setSeedText] = useState(String(prefs.seed));

  // Resync local fields whenever the persisted prefs change (save / restore defaults).
  useEffect(() => {
    setWpText(String(prefs.defaultWorkpieces));
    setSeedText(String(prefs.seed));
  }, [prefs.defaultWorkpieces, prefs.seed]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const wpNum = Number(wpText);
  const wpValid =
    wpText.trim() !== '' && Number.isInteger(wpNum) && wpNum >= 1 && wpNum <= 100;
  const seedNum = Number(seedText);
  const seedValid =
    seedText.trim() !== '' && Number.isInteger(seedNum) && seedNum >= 0 && seedNum <= MAX_SEED;

  const saveGeneral = () => {
    if (!wpValid || !seedValid) return;
    onSavePrefs({ ...prefs, defaultWorkpieces: wpNum, seed: seedNum });
    notify('ok', '通用设置已保存');
  };

  const restoreDefaults = () => {
    setWpText(String(DEFAULT_PREFS.defaultWorkpieces));
    setSeedText(String(DEFAULT_PREFS.seed));
    onSavePrefs({
      ...prefs,
      defaultWorkpieces: DEFAULT_PREFS.defaultWorkpieces,
      seed: DEFAULT_PREFS.seed,
    });
    notify('ok', '已恢复默认设置');
  };

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="modal settings-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-title"
      >
        <div className="modal-header">
          <div className="modal-title-wrap">
            <div className="eyebrow">SETTINGS</div>
            <div className="modal-title" id="settings-title">
              <IconSettings size={18} /> 设置
            </div>
          </div>
          <button
            type="button"
            className="icon-btn modal-close"
            onClick={onClose}
            aria-label="关闭"
            title="关闭设置"
          >
            <IconX size={16} />
          </button>
        </div>

        <div className="settings-tabs" role="tablist" aria-label="设置分类">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`settings-tab-${t.id}`}
              aria-selected={tab === t.id}
              aria-controls={`settings-panel-${t.id}`}
              className={tab === t.id ? 'active' : ''}
              onClick={() => onTabChange(t.id)}
              title={t.title}
            >
              {t.label}
            </button>
          ))}
        </div>

        {tab === 'general' ? (
          <>
            <div
              className="modal-body"
              role="tabpanel"
              id="settings-panel-general"
              aria-labelledby="settings-tab-general"
            >
              <div className="pref-grid">
                <label className="field">
                  <span className="field-label">默认工件数量</span>
                  <span className="input-wrap">
                    <input
                      type="number"
                      className={`input ${!wpValid ? 'is-invalid' : ''}`}
                      min={1}
                      max={100}
                      step={1}
                      inputMode="numeric"
                      value={wpText}
                      onChange={(e) => setWpText(e.target.value)}
                      aria-label="默认工件数量（1 到 100）"
                      title="默认工件数量（1 到 100）"
                    />
                    <span className="muted">件</span>
                  </span>
                </label>
                <label className="field">
                  <span className="field-label">仿真种子</span>
                  <span className="input-wrap">
                    <input
                      type="number"
                      className={`input ${!seedValid ? 'is-invalid' : ''}`}
                      min={0}
                      step={1}
                      inputMode="numeric"
                      value={seedText}
                      onChange={(e) => setSeedText(e.target.value)}
                      aria-label="仿真种子（非负整数）"
                      title={`仿真种子（0–${MAX_SEED} 的整数）`}
                    />
                  </span>
                </label>
              </div>
              <p className="field-help">新任务生效：默认工件数量用于新任务，种子用于下一次仿真。</p>
              {!wpValid ? (
                <div className="alert alert-warn">
                  <IconAlert size={14} />
                  <div className="grow">默认工件数量需为 1–100 的整数。</div>
                </div>
              ) : null}
              {!seedValid ? (
                <div className="alert alert-warn">
                  <IconAlert size={14} />
                  <div className="grow">仿真种子需为 0–{MAX_SEED} 的整数。</div>
                </div>
              ) : null}
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn btn-ghost"
                onClick={restoreDefaults}
                title="恢复默认的工件数量与种子"
              >
                恢复默认
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={saveGeneral}
                disabled={!wpValid || !seedValid}
                title="保存通用设置"
              >
                <IconCheck size={14} /> 保存
              </button>
            </div>
          </>
        ) : null}

        {tab === 'model' ? (
          <LlmSettingsPanel onClose={onClose} onSaved={onSaved} notify={notify} />
        ) : null}

        {tab === 'about' ? (
          <>
            <div
              className="modal-body"
              role="tabpanel"
              id="settings-panel-about"
              aria-labelledby="settings-tab-about"
            >
              <div className="about-card">
                <div className="meta-list">
                  <div className="meta-row">
                    <span className="k">版本</span>
                    <span className="v mono">{health?.version ?? '—'}</span>
                  </div>
                  <div className="meta-row">
                    <span className="k">服务</span>
                    <span className="v">{health ? `${health.service} · 在线` : '后端未连接'}</span>
                  </div>
                  <div className="meta-row">
                    <span className="k">仿真服务地址</span>
                    <span className="v mono">{health?.sim_url || '—'}</span>
                  </div>
                  <div className="meta-row">
                    <span className="k">界面</span>
                    <span className="v">React 19 · Three.js · WebView2 desktop</span>
                  </div>
                  <div className="meta-row">
                    <span className="k">快捷键</span>
                    <span className="v">Ctrl+Enter 生成 · Space 播放/暂停 · Esc 关闭弹层</span>
                  </div>
                  <div className="meta-row">
                    <span className="k">仓库</span>
                    <span className="v">
                      <a
                        className="about-link mono"
                        href={REPO_URL}
                        target="_blank"
                        rel="noopener noreferrer"
                        title="在浏览器中打开仓库"
                      >
                        {REPO_LABEL}
                      </a>
                    </span>
                  </div>
                </div>
              </div>
              <div className="about-card diag-export-card">
                <div className="diag-export-title">诊断日志</div>
                <p className="diag-export-desc">
                  包含每次生成的提示词、LLM 原始回复、重试脚本与报错、CAD/QA 日志；API Key 已脱敏。单个任务的日志可在生成结果卡片、失败提示或「记录」标签页中导出。
                </p>
                <div className="diag-export-actions">
                  <a
                    className="btn btn-sm diag-export-link"
                    href={allDiagnosticsExportUrl()}
                    download
                    target="_blank"
                    rel="noreferrer"
                    title="打包下载全部任务的 AI 生成日志（ZIP）"
                  >
                    <IconDownload size={13} /> 导出全部 AI 日志 (ZIP)
                  </a>
                </div>
              </div>
              <p className="about-note">设置与历史记录保存在本机（SQLite / localStorage）。</p>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn btn-ghost" onClick={onClose} title="关闭设置">
                关闭
              </button>
            </div>
          </>
        ) : null}
      </div>
    </div>
  );
}
