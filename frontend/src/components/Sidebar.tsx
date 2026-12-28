// Dark navy sidebar: brand, new task, task history, project files (.aifab.json)
// and settings / service status footer. Collapses to an icon rail.
import { useRef, type ChangeEvent } from 'react';
import { formatDateTime, formatShortTime } from '../format';
import type { TaskSummary } from '../types';
import {
  IconBolt,
  IconDownload,
  IconFolder,
  IconHistory,
  IconPlus,
  IconSettings,
  IconTrash,
  IconUpload,
} from './icons';

type ChipTone = 'ok' | 'warn' | 'blue' | 'slate';

interface ChipInfo {
  label: string;
  tone: ChipTone;
}

function taskChip(t: TaskSummary): ChipInfo {
  if (t.verdict === 'FEASIBLE') return { label: t.verdict_label || '可行', tone: 'ok' };
  if (t.verdict === 'CONDITIONAL') return { label: t.verdict_label || '有条件可行', tone: 'warn' };
  if (t.verdict_label) return { label: t.verdict_label, tone: 'warn' };
  if (t.has_simulate || t.status === 'simulated' || t.sim_source) {
    return { label: '已仿真', tone: 'blue' };
  }
  if (t.has_process || t.status === 'processed') return { label: '已生成工序', tone: 'blue' };
  if (t.has_generate || t.status === 'generated') return { label: '已生成', tone: 'slate' };
  return { label: '草稿', tone: 'slate' };
}

function taskTitle(t: TaskSummary): string {
  const when = formatDateTime(t.updated_at || t.created_at);
  return `${t.prompt || '（无描述）'}\n${when}`;
}

export interface SidebarProps {
  collapsed: boolean;
  tasks: TaskSummary[];
  activeTaskId: string | null;
  onNewTask: () => void;
  onOpenTask: (id: string) => void;
  onDeleteTask: (id: string) => void;
  onImportFile: (file: File) => void;
  onExport: () => void;
  canExport: boolean;
  onOpenSettings: () => void;
  online: boolean;
  llmText: string;
  llmTone: 'ok' | 'warn' | 'idle';
}

export default function Sidebar({
  collapsed,
  tasks,
  activeTaskId,
  onNewTask,
  onOpenTask,
  onDeleteTask,
  onImportFile,
  onExport,
  canExport,
  onOpenSettings,
  online,
  llmText,
  llmTone,
}: SidebarProps) {
  const fileRef = useRef<HTMLInputElement>(null);

  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files && e.target.files[0];
    // Reset so picking the same file again still fires onChange.
    e.target.value = '';
    if (file) onImportFile(file);
  };

  const statusTitle = `${online ? '服务在线' : '后端未连接'} · ${llmText}`;

  return (
    <aside className="sidebar" id="app-sidebar" aria-label="任务与工程">
      <div className="sb-brand" title="Virtual Path AI-Fab">
        <div className="sb-mark" aria-hidden="true">
          <IconBolt size={18} />
        </div>
        {!collapsed ? (
          <div className="sb-brand-text">
            <div className="sb-brand-name">Virtual Path</div>
            <div className="sb-tag">AI-Fab</div>
          </div>
        ) : null}
      </div>

      <button
        type="button"
        className="sb-new"
        onClick={onNewTask}
        title="新任务：清空当前工作区"
      >
        <IconPlus size={16} />
        <span className={collapsed ? 'sr-only' : undefined}>新任务</span>
      </button>

      <div className="sb-history">
        {!collapsed ? (
          <div className="sb-label">
            <IconHistory size={12} />
            <span>历史记录</span>
            {tasks.length > 0 ? <span className="sb-count">{tasks.length}</span> : null}
          </div>
        ) : (
          <div className="sb-divider" aria-hidden="true" />
        )}

        <div className="hist-scroll">
          {tasks.length === 0 ? (
            collapsed ? (
              <div className="sb-empty-mini" title="暂无记录">
                <IconHistory size={15} />
              </div>
            ) : (
              <div className="sb-empty">暂无记录</div>
            )
          ) : collapsed ? (
            <ul className="hist-mini-list">
              {tasks.map((t) => {
                const chip = taskChip(t);
                const active = t.id === activeTaskId;
                return (
                  <li key={t.id}>
                    <button
                      type="button"
                      className={`hist-mini ${active ? 'active' : ''}`}
                      onClick={() => onOpenTask(t.id)}
                      title={taskTitle(t)}
                      aria-label={`打开记录：${t.prompt || '（无描述）'}`}
                    >
                      <IconHistory size={15} />
                      <i className={`hm-dot tone-${chip.tone}`} aria-hidden="true" />
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
            <ul className="hist-list">
              {tasks.map((t) => {
                const chip = taskChip(t);
                const active = t.id === activeTaskId;
                const label = (t.prompt || '（无描述）').trim() || '（无描述）';
                return (
                  <li key={t.id} className={`hist-item ${active ? 'active' : ''}`}>
                    <button
                      type="button"
                      className="hist-main"
                      onClick={() => onOpenTask(t.id)}
                      title={taskTitle(t)}
                      aria-current={active ? 'true' : undefined}
                    >
                      <span className="hist-title">{label}</span>
                      <span className="hist-meta">
                        <span className={`hist-chip tone-${chip.tone}`}>{chip.label}</span>
                        <span className="hist-time mono">
                          {formatShortTime(t.updated_at || t.created_at)}
                        </span>
                        {t.source ? (
                          <i
                            className={`src-dot ${t.source === 'llm' ? 'llm' : 'fallback'}`}
                            title={t.source === 'llm' ? 'LLM 生成' : '兜底缓存'}
                          />
                        ) : null}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="hist-del"
                      onClick={(e) => {
                        e.stopPropagation();
                        onDeleteTask(t.id);
                      }}
                      title="删除记录"
                      aria-label={`删除记录：${label}`}
                    >
                      <IconTrash size={13} />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>

      <div className="sb-files-wrap">
        {!collapsed ? (
          <div className="sb-label">
            <IconFolder size={12} />
            <span>工程文件</span>
          </div>
        ) : null}
        <div className="sb-files">
          <button
            type="button"
            className="sb-file-btn"
            onClick={() => fileRef.current?.click()}
            title="导入工程（.aifab.json）"
          >
            <IconUpload size={14} />
            <span className={collapsed ? 'sr-only' : undefined}>导入工程</span>
          </button>
          <button
            type="button"
            className="sb-file-btn"
            onClick={onExport}
            disabled={!canExport}
            title={canExport ? '导出工程（.aifab.json）' : '暂无可导出的任务'}
          >
            <IconDownload size={14} />
            <span className={collapsed ? 'sr-only' : undefined}>导出工程</span>
          </button>
        </div>
        <input
          ref={fileRef}
          type="file"
          className="sb-file-input"
          accept=".json,application/json"
          onChange={handleFileChange}
          tabIndex={-1}
          aria-hidden="true"
        />
      </div>

      <div className="sb-foot">
        <button
          type="button"
          className="sb-settings"
          onClick={onOpenSettings}
          title="设置"
        >
          <IconSettings size={16} />
          <span className={collapsed ? 'sr-only' : undefined}>设置</span>
        </button>
        <div className="sb-status" title={statusTitle}>
          <span className={`sb-dot ${online ? 'ok' : 'warn'}`} />
          {!collapsed ? (
            <>
              <span className="sb-status-text">{online ? '服务在线' : '后端未连接'}</span>
              <span className="sb-status-sep" aria-hidden="true">
                ·
              </span>
              <span className={`sb-llm tone-${llmTone}`}>{llmText}</span>
            </>
          ) : (
            <span className="sr-only">{statusTitle}</span>
          )}
        </div>
      </div>
    </aside>
  );
}
