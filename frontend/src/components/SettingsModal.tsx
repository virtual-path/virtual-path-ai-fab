// Unified settings modal: 通用 (workpiece/seed prefs), 外观 (theme + accent +
// display prefs, applied & persisted immediately), 模型 (LLM config) and 关于
// (runtime info, native exports). Built on the shared Modal primitive.
import { useEffect, useState, type ReactNode } from 'react';
import {
  DEFAULT_PREFS,
  MAX_SEED,
  type Prefs,
  type RenderQuality,
} from '../prefs';
import {
  ACCENTS,
  ACCENT_IDS,
  THEMES,
  THEME_IDS,
} from '../theme';
import { copyText } from '../format';
import type { HealthResponse } from '../types';
import LlmSettingsPanel from './LlmSettingsPanel';
import { IconAlert, IconCheck, IconCopy, IconSettings } from './icons';
import { IconExport, IconFolderOpen, IconMoon, IconSun } from './workbenchIcons';
import { ExportButton, Modal, OptionCard, SwitchRow } from './ui';

export type SettingsTab = 'general' | 'appearance' | 'model' | 'about';

const TABS: { id: SettingsTab; label: string; title: string }[] = [
  { id: 'general', label: '通用', title: '通用设置' },
  { id: 'appearance', label: '外观', title: '外观与显示' },
  { id: 'model', label: '模型', title: '模型设置（LLM）' },
  { id: 'about', label: '关于', title: '关于本应用' },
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
  /** Ask the desktop host to open `<data>/exports` in Explorer. */
  onOpenExports?: () => void;
  /** True when the native "open exports folder" bridge is available. */
  canOpenExports?: boolean;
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
  onOpenExports,
  canOpenExports = false,
}: SettingsModalProps) {
  const [wpText, setWpText] = useState(String(prefs.defaultWorkpieces));
  const [seedText, setSeedText] = useState(String(prefs.seed));
  const [repoCopied, setRepoCopied] = useState(false);

  // Resync local fields whenever the persisted prefs change (save / restore defaults).
  useEffect(() => {
    setWpText(String(prefs.defaultWorkpieces));
    setSeedText(String(prefs.seed));
  }, [prefs.defaultWorkpieces, prefs.seed]);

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
      accent: DEFAULT_PREFS.accent,
      renderQuality: DEFAULT_PREFS.renderQuality,
      showEdges: DEFAULT_PREFS.showEdges,
      autoRotate: DEFAULT_PREFS.autoRotate,
      showGrid: DEFAULT_PREFS.showGrid,
      reduceMotion: DEFAULT_PREFS.reduceMotion,
    });
    notify('ok', '已恢复默认外观设置');
  };

  const copyRepo = async () => {
    const ok = await copyText(`https://${REPO_LABEL}`);
    if (ok) {
      setRepoCopied(true);
      window.setTimeout(() => setRepoCopied(false), 1800);
    } else {
      notify('error', '复制失败，请手动选择仓库地址文本');
    }
  };

  // --- Footer (model tab renders its own footer inside LlmSettingsPanel) --------
  let footer: ReactNode;
  if (tab === 'general') {
    footer = (
      <>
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
      </>
    );
  } else if (tab === 'appearance') {
    footer = (
      <>
        <button
          type="button"
          className="btn btn-ghost appearance-reset"
          onClick={resetAppearance}
          title="恢复默认外观：浅色主题 · 钢蓝强调色 · 高画质 · 显示边线与网格"
        >
          恢复默认外观
        </button>
        <button type="button" className="btn btn-primary" onClick={onClose} title="完成并关闭设置">
          <IconCheck size={14} /> 完成
        </button>
      </>
    );
  } else if (tab === 'about') {
    footer = (
      <button type="button" className="btn btn-ghost" onClick={onClose} title="关闭设置">
        关闭
      </button>
    );
  } else {
    footer = undefined;
  }

  const themeCards = THEME_IDS.map((id) => THEMES[id]);
  const currentQuality = QUALITY_OPTIONS.find((q) => q.id === prefs.renderQuality);

  return (
    <Modal
      onClose={onClose}
      className="settings-modal"
      labelledBy="settings-title"
      eyebrow="SETTINGS"
      title="设置"
      titleId="settings-title"
      titleIcon={<IconSettings size={18} />}
      closeLabel="关闭"
      closeTitle="关闭设置"
      footer={footer}
    >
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
      ) : null}

      {tab === 'appearance' ? (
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
              {themeCards.map((t) => {
                const active = prefs.theme === t.id;
                return (
                  <OptionCard
                    key={t.id}
                    active={active}
                    onSelect={() => applyAppearance({ theme: t.id })}
                    className={`theme-option theme-option-${t.id}`}
                    dataAttrs={{ 'data-theme-option': t.id }}
                    title={`切换到${t.label}（${t.description}）`}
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
                      <span className="theme-option-desc">{t.description}</span>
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
                  </OptionCard>
                );
              })}
            </div>
          </section>

          <section className="appearance-section" aria-label="强调色">
            <div className="appearance-head">
              <div className="appearance-head-text">
                <div className="appearance-title">强调色</div>
                <div className="appearance-desc">
                  统一驱动按钮、选中态、焦点环与高亮；由主题 Token 注册表实时切换，为后续自定义主题预留。
                </div>
              </div>
            </div>
            <div className="accent-options" role="radiogroup" aria-label="强调色">
              {ACCENT_IDS.map((id) => {
                const a = ACCENTS[id];
                const active = prefs.accent === id;
                const scale = prefs.theme === 'dark' ? a.dark : a.light;
                return (
                  <OptionCard
                    key={id}
                    active={active}
                    onSelect={() => applyAppearance({ accent: id })}
                    className="accent-option"
                    dataAttrs={{ 'data-accent-option': id }}
                    title={`${a.label}：${a.description}`}
                  >
                    <span
                      className="accent-swatch"
                      aria-hidden="true"
                      style={{ background: `linear-gradient(135deg, ${scale.base}, ${scale.strong})` }}
                    />
                    <span className="accent-option-text">
                      <span className="accent-option-name">
                        {a.label}
                        {active ? <IconCheck size={11} aria-hidden="true" /> : null}
                      </span>
                      <span className="accent-option-desc">{a.description}</span>
                    </span>
                  </OptionCard>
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
                  <OptionCard
                    key={q.id}
                    active={active}
                    onSelect={() => applyAppearance({ renderQuality: q.id })}
                    className="quality-option"
                    dataAttrs={{ 'data-quality': q.id }}
                    title={`${q.label}：${q.desc}`}
                  >
                    <span className="quality-name">{q.label}</span>
                    <span className="quality-id mono">{q.id}</span>
                    {active ? (
                      <span className="quality-check" aria-hidden="true">
                        <IconCheck size={12} />
                      </span>
                    ) : null}
                  </OptionCard>
                );
              })}
            </div>
            <p className="field-help">
              当前：{currentQuality?.label} · {currentQuality?.desc}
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
              {SWITCH_ROWS.map((row) => (
                <SwitchRow
                  key={row.key}
                  id={row.key}
                  label={row.label}
                  description={row.desc}
                  checked={prefs[row.key]}
                  onChange={(next) => setSwitchPref(row.key, next)}
                />
              ))}
            </div>
          </section>
        </div>
      ) : null}

      {tab === 'model' ? (
        <LlmSettingsPanel onClose={onClose} onSaved={onSaved} notify={notify} />
      ) : null}

      {tab === 'about' ? (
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
                <span className="v">Ctrl+Enter 生成 · Space 播放/暂停（产线回放）· Esc 关闭弹层 · F 切换场景全屏</span>
              </div>
              <div className="meta-row">
                <span className="k">仓库</span>
                <span className="v about-repo">
                  <span className="about-repo-text mono">{REPO_LABEL}</span>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost about-copy-repo"
                    onClick={() => void copyRepo()}
                    title="复制仓库地址到剪贴板（不会打开浏览器）"
                  >
                    {repoCopied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                    {repoCopied ? '已复制' : '复制地址'}
                  </button>
                </span>
              </div>
            </div>
          </div>
          <div className="about-card diag-export-card">
            <div className="diag-export-title">导出与诊断日志</div>
            <p className="diag-export-desc">
              导出文件会保存到 data\exports（不会弹出浏览器下载或文件夹选择）。单个任务的日志可在生成结果卡片、失败提示或「记录」标签页中导出；全部 AI 日志会打包为 ZIP 保存到 data\exports。
            </p>
            <div className="diag-export-actions">
              <ExportButton
                className="btn btn-sm diag-export-link"
                artifact="ai_log_all.zip"
                label="导出全部 AI 日志 (ZIP)"
                title="导出全部任务的 AI 生成日志（ZIP）到 data\exports"
                icon={<IconExport size={13} />}
              />
              <button
                type="button"
                className="btn btn-sm open-exports-btn"
                onClick={() => onOpenExports?.()}
                disabled={!canOpenExports || !onOpenExports}
                aria-label="打开导出文件夹"
                title={
                  canOpenExports
                    ? '在资源管理器中打开导出文件夹 data\\exports'
                    : '仅桌面版可直接打开导出文件夹；浏览器中请前往数据目录 data\\exports'
                }
              >
                <IconFolderOpen size={13} /> 打开导出文件夹
              </button>
            </div>
            <p className="diag-export-note">
              {canOpenExports
                ? '导出完成后可通过「打开导出文件夹」在资源管理器中查看（data\\exports）。'
                : '当前为浏览器环境：文件由后端写入数据目录 data\\exports；桌面版可直接一键打开该文件夹。'}
            </p>
          </div>
          <p className="about-note">设置与历史记录保存在本机（SQLite / localStorage）。</p>
        </div>
      ) : null}
    </Modal>
  );
}
