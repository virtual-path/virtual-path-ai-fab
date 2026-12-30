// Unified settings modal with four tabs: 通用 (workpiece/seed prefs), 外观
// (theme + display prefs, applied & persisted immediately), 模型 (LLM config)
// and 关于 (runtime info). Shared modal chrome: role=dialog, Esc/backdrop close.
import { useEffect, useState } from 'react';
import { allDiagnosticsExportUrl } from '../api/client';
import {
  DEFAULT_PREFS,
  MAX_SEED,
  type Prefs,
  type RenderQuality,
  type ThemeMode,
} from '../prefs';
import type { HealthResponse } from '../types';
import LlmSettingsPanel from './LlmSettingsPanel';
import { IconAlert, IconCheck, IconDownload, IconSettings, IconX } from './icons';
import { IconMoon, IconSun } from './workbenchIcons';

export type SettingsTab = 'general' | 'appearance' | 'model' | 'about';

const TABS: { id: SettingsTab; label: string; title: string }[] = [
  { id: 'general', label: '通用', title: '通用设置' },
  { id: 'appearance', label: '外观', title: '外观与显示' },
  { id: 'model', label: '模型', title: '模型设置（LLM）' },
  { id: 'about', label: '关于', title: '关于本应用' },
];

const THEME_CARDS: { id: ThemeMode; label: string; desc: string }[] = [
  { id: 'light', label: '浅色主题', desc: '冷瓷银蓝 · 白色磨砂玻璃' },
  { id: 'dark', label: '深色主题', desc: '深墨海军蓝 · 暗色磨砂玻璃' },
];

const QUALITY_OPTIONS: { id: RenderQuality; label: string; desc: string }[] = [
  { id: 'low', label: '流畅', desc: '低像素比、关闭阴影，适合集成显卡与远程桌面' },
  { id: 'medium', label: '标准', desc: '均衡画质与性能，适合多数笔记本' },
  { id: 'high', label: '高', desc: '高像素比 + 阴影 + 环境光，默认推荐' },
  { id: 'ultra', label: '极致', desc: '最高像素比与柔和阴影，适合独立显卡' },
];

type SwitchKey = 'showEdges' | 'autoRotate' | 'showGrid' | 'reduceMotion';

const SWITCH_ROWS: { key: SwitchKey; label: string; desc: string }[] = [
  { key: 'showEdges', label: '显示轮廓边线', desc: '在零件预览中描绘模型轮廓边线，结构更清晰' },
  { key: 'autoRotate', label: '自动旋转零件预览', desc: '零件预览视图缓慢自动旋转（减少动效开启时不会旋转）' },
  { key: 'showGrid', label: '显示网格地面', desc: '在 3D 场景中显示网格地面，便于判断比例与方位' },
  { key: 'reduceMotion', label: '减少动效', desc: '关闭自动旋转、流光、扫描等非必要动画，降低视觉干扰' },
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

  // --- Appearance tab: live settings (persisted immediately on every change) ---
  const applyAppearance = (patch: Partial<Prefs>) => {
    onSavePrefs({ ...prefs, ...patch });
  };

  const setSwitchPref = (key: SwitchKey, value: boolean) => {
    const next: Prefs = { ...prefs };
    next[key] = value;
    onSavePrefs(next);
  };

  const resetAppearance = () => {
    applyAppearance({
      theme: DEFAULT_PREFS.theme,
      renderQuality: DEFAULT_PREFS.renderQuality,
      showEdges: DEFAULT_PREFS.showEdges,
      autoRotate: DEFAULT_PREFS.autoRotate,
      showGrid: DEFAULT_PREFS.showGrid,
      reduceMotion: DEFAULT_PREFS.reduceMotion,
    });
    notify('ok', '已恢复默认外观设置');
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

        {tab === 'appearance' ? (
          <>
            <div
              className="modal-body appearance-body"
              role="tabpanel"
              id="settings-panel-appearance"
              aria-labelledby="settings-tab-appearance"
            >
              <section className="appearance-section" aria-label="主题外观">
                <div className="appearance-head">
                  <div className="appearance-head-text">
                    <div className="appearance-title">主题外观</div>
                    <div className="appearance-desc">
                      冷瓷银蓝的浅色玻璃，或深墨海军蓝的暗色玻璃；点击立即生效并自动保存。
                    </div>
                  </div>
                  <span className="appearance-live" title="外观设置即时应用并写入本机偏好">
                    <IconCheck size={12} /> 即时应用
                  </span>
                </div>
                <div className="theme-options" role="radiogroup" aria-label="主题外观">
                  {THEME_CARDS.map((t) => {
                    const active = prefs.theme === t.id;
                    return (
                      <button
                        key={t.id}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        aria-pressed={active}
                        className={`theme-option theme-option-${t.id}${active ? ' is-active' : ''}`}
                        data-theme-option={t.id}
                        onClick={() => applyAppearance({ theme: t.id })}
                        title={`切换到${t.label}（${t.desc}）`}
                      >
                        <span className="theme-preview" aria-hidden="true">
                          <span className="theme-preview-top" />
                          <span className="theme-preview-side" />
                          <span className="theme-preview-card">
                            <i />
                            <i />
                          </span>
                          <span className="theme-preview-accent" />
                        </span>
                        <span className="theme-option-text">
                          <span className="theme-option-name">
                            {t.id === 'light' ? <IconSun size={15} /> : <IconMoon size={15} />}
                            {t.label}
                          </span>
                          <span className="theme-option-desc">{t.desc}</span>
                        </span>
                        <span className="theme-option-state" aria-hidden={!active}>
                          {active ? (
                            <>
                              <IconCheck size={11} /> 已应用
                            </>
                          ) : (
                            '点击切换'
                          )}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </section>

              <section className="appearance-section" aria-label="3D 渲染质量">
                <div className="appearance-head">
                  <div className="appearance-head-text">
                    <div className="appearance-title">3D 渲染质量</div>
                    <div className="appearance-desc">
                      影响零件预览的像素比、阴影与环境光照；越高越清晰，也越考验显卡性能。
                    </div>
                  </div>
                </div>
                <div className="quality-options" role="radiogroup" aria-label="3D 渲染质量">
                  {QUALITY_OPTIONS.map((q) => {
                    const active = prefs.renderQuality === q.id;
                    return (
                      <button
                        key={q.id}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        aria-pressed={active}
                        className={`quality-option${active ? ' is-active' : ''}`}
                        data-quality={q.id}
                        onClick={() => applyAppearance({ renderQuality: q.id })}
                        title={`${q.label}：${q.desc}`}
                      >
                        <span className="quality-name">{q.label}</span>
                        <span className="quality-id mono">{q.id}</span>
                        {active ? (
                          <span className="quality-check" aria-hidden="true">
                            <IconCheck size={12} />
                          </span>
                        ) : null}
                      </button>
                    );
                  })}
                </div>
                <p className="field-help">
                  当前：{QUALITY_OPTIONS.find((q) => q.id === prefs.renderQuality)?.label} ·{' '}
                  {QUALITY_OPTIONS.find((q) => q.id === prefs.renderQuality)?.desc}
                </p>
              </section>

              <section className="appearance-section" aria-label="视图与显示">
                <div className="appearance-head">
                  <div className="appearance-head-text">
                    <div className="appearance-title">视图与显示</div>
                    <div className="appearance-desc">控制 3D 场景的辅助显示与动效，更改即时生效并自动保存。</div>
                  </div>
                </div>
                <div className="switch-list">
                  {SWITCH_ROWS.map((row) => {
                    const on = prefs[row.key];
                    return (
                      <label
                        key={row.key}
                        className={`pref-switch${on ? ' is-on' : ''}`}
                        htmlFor={`pref-switch-${row.key}`}
                        title={row.desc}
                      >
                        <span className="pref-switch-text">
                          <span className="pref-switch-label">{row.label}</span>
                          <span className="pref-switch-desc">{row.desc}</span>
                        </span>
                        <input
                          id={`pref-switch-${row.key}`}
                          type="checkbox"
                          className="switch-input"
                          checked={on}
                          onChange={(e) => setSwitchPref(row.key, e.target.checked)}
                          aria-label={row.label}
                        />
                        <span className="switch-track" aria-hidden="true">
                          <span className="switch-thumb" />
                        </span>
                      </label>
                    );
                  })}
                </div>
              </section>
            </div>
            <div className="modal-footer">
              <button
                type="button"
                className="btn btn-ghost appearance-reset"
                onClick={resetAppearance}
                title="恢复默认外观：浅色主题 · 高画质 · 显示边线与网格 · 关闭自动旋转与减少动效"
              >
                恢复默认外观
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={onClose}
                title="完成并关闭设置"
              >
                <IconCheck size={14} /> 完成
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
