// Right detail rail: segmented tabs for the AI chat transcript, KPI board,
// process route and the generation record + LLM engine row. The active tab is
// controlled by App so pipeline actions can auto-switch to 对话.
// Collapsing folds the rail into a slim 56px dock at the right edge; the
// collapse/expand toggle stays pinned to the same top-right corner of the rail
// in both states (same DOM node, icon + aria-label + aria-expanded flip).
import type { ReactNode } from 'react';
import type {
  GenerateResponse,
  HealthResponse,
  ProcessResponse,
  SimulateResponse,
} from '../types';
import ChatPanel, { type ChatPanelProps } from './ChatPanel';
import GenerationLog from './GenerationLog';
import KpiPanel, { SourceBadge } from './KpiPanel';
import ProcessChain from './ProcessChain';
import {
  IconChart,
  IconChevronLeft,
  IconChevronRight,
  IconHistory,
  IconRoute,
  IconSettings,
} from './icons';
import { IconMessage } from './workbenchIcons';

export type RailTab = 'chat' | 'kpi' | 'process' | 'log';

const TABS: { id: RailTab; label: string; title: string }[] = [
  { id: 'chat', label: '对话', title: 'AI 对话' },
  { id: 'kpi', label: 'KPI', title: 'KPI 看板' },
  { id: 'process', label: '工序', title: '工艺路线' },
  { id: 'log', label: '记录', title: '生成记录' },
];

const DOCK_ICONS: Record<RailTab, ReactNode> = {
  chat: <IconMessage size={17} />,
  kpi: <IconChart size={17} />,
  process: <IconRoute size={17} />,
  log: <IconHistory size={17} />,
};

export interface RightRailProps {
  tab: RailTab;
  onTabChange: (tab: RailTab) => void;
  sim: SimulateResponse | null;
  proc: ProcessResponse | null;
  gen: GenerateResponse | null;
  taskId: string | null;
  health: HealthResponse | null;
  onOpenSettings: () => void;
  /** Props forwarded to the chat tab panel. */
  chat: ChatPanelProps;
  /** Generation record (记录 tab) edit entry points. */
  onEditCad?: (gen: GenerateResponse) => void;
  onEditDrawing?: (gen: GenerateResponse) => void;
  /** True when the rail is folded into the slim right-edge dock. */
  collapsed?: boolean;
  /** Collapse the rail (toggle button in expanded state). */
  onCollapse?: () => void;
  /** Expand the rail, optionally switching to a tab (toggle button or dock icon). */
  onExpand?: (tab?: RailTab) => void;
}

export default function RightRail({
  tab,
  onTabChange,
  sim,
  proc,
  gen,
  taskId,
  health,
  onOpenSettings,
  chat,
  onEditCad,
  onEditDrawing,
  collapsed = false,
  onCollapse,
  onExpand,
}: RightRailProps) {
  const llm = health?.llm ?? null;

  return (
    <aside
      className={`panel panel-right${collapsed ? ' is-dock' : ''}`}
      id="app-right-rail"
      aria-label={collapsed ? '右侧面板（已收起）' : '对话、KPI、工序与生成记录'}
    >
      <button
        type="button"
        className={`icon-btn rail-collapse-btn${collapsed ? ' rail-expand-btn' : ''}`}
        onClick={() => (collapsed ? onExpand?.() : onCollapse?.())}
        aria-label={collapsed ? '展开右侧面板' : '收起右侧面板'}
        aria-expanded={!collapsed}
        aria-controls="app-right-rail"
        title={collapsed ? '展开右侧面板' : '收起右侧面板'}
      >
        {collapsed ? <IconChevronLeft size={17} /> : <IconChevronRight size={17} />}
      </button>

      {collapsed ? (
        <div className="rail-dock" role="tablist" aria-label="右侧面板快捷入口" aria-orientation="vertical">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              className={`rail-dock-btn${tab === t.id ? ' active' : ''}`}
              onClick={() => onExpand?.(t.id)}
              title={`${t.title}（点击展开）`}
              aria-label={`展开${t.title}`}
              data-rail-tab={t.id}
            >
              {DOCK_ICONS[t.id]}
              <span>{t.label}</span>
            </button>
          ))}
        </div>
      ) : (
        <>
          <div className="rail-tabs" role="tablist" aria-label="右侧面板">
            {TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                id={`rail-tab-${t.id}`}
                aria-selected={tab === t.id}
                aria-controls={`rail-panel-${t.id}`}
                className={tab === t.id ? 'active' : ''}
                onClick={() => onTabChange(t.id)}
                title={t.title}
              >
                {t.label}
              </button>
            ))}
          </div>

          {tab === 'chat' ? <ChatPanel {...chat} /> : null}

          {tab !== 'chat' ? (
            <div
              className="panel-scroll rail-body"
              role="tabpanel"
              id={`rail-panel-${tab}`}
              aria-labelledby={`rail-tab-${tab}`}
            >
              {tab === 'kpi' ? (
                <>
                  <div className="rail-head">
                    <h2 className="rail-title">KPI 看板</h2>
                    {sim ? <SourceBadge sim={sim} /> : <span className="badge badge-slate">待仿真</span>}
                  </div>
                  <KpiPanel sim={sim} steps={proc?.steps ?? null} taskId={taskId} />
                </>
              ) : null}

              {tab === 'process' ? (
                <>
                  <div className="rail-head">
                    <h2 className="rail-title">工艺路线</h2>
                    {proc ? <span className="count-pill mono">{proc.steps.length} 道工序</span> : null}
                  </div>
                  {proc ? (
                    <ProcessChain proc={proc} />
                  ) : (
                    <div className="placeholder-card">尚未生成工序</div>
                  )}
                </>
              ) : null}

              {tab === 'log' ? (
                <>
                  <div className="rail-head">
                    <h2 className="rail-title">生成记录</h2>
                  </div>
                  {gen ? (
                    <GenerationLog gen={gen} onEditCad={onEditCad} onEditDrawing={onEditDrawing} />
                  ) : (
                    <div className="placeholder-card">尚未生成模型</div>
                  )}

                  <div className="llm-row" aria-label="LLM 引擎">
                    <div className="llm-row-main">
                      <div className="llm-row-title">
                        <span className={`llm-dot ${llm?.configured ? 'ok' : 'warn'}`} />
                        <b>{llm ? llm.model || (llm.mode === 'cache' ? '离线兜底' : '未指定模型') : '未连接后端'}</b>
                        {llm ? <span className="badge badge-slate">{llm.mode}</span> : null}
                      </div>
                      <div className="llm-row-url mono" title={llm?.base_url || undefined}>
                        {llm ? llm.base_url || '未设置 Base URL' : '后端未连接，无法读取 LLM 配置'}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost llm-row-btn"
                      onClick={onOpenSettings}
                      title="打开设置 · 模型"
                    >
                      <IconSettings size={13} /> 设置
                    </button>
                  </div>
                </>
              ) : null}
            </div>
          ) : null}
        </>
      )}
    </aside>
  );
}
