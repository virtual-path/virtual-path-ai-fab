// Shared UI constants: prompts, pipeline stage labels and demo metadata.

export const DEFAULT_PROMPT = '方形法兰盘，中心孔30mm，四角4个M8安装孔';

export const EXAMPLE_PROMPTS: readonly string[] = [
  '方形法兰盘，中心孔30mm，四角4个M8安装孔',
  'L 型安装支架，底板 80×60×8mm，立板高 50mm，底板两个 Ø6.5 安装孔',
  '圆柱轴套，外径 50mm，内径 25mm，长 40mm',
  '阶梯轴，总长 120mm，两端直径 20mm，中间直径 30mm，带一个键槽',
  '铝制散热器，底板 100×80×6mm，20 片散热鳍片，高 30mm',
  '轴承座，底座 120×40×12mm，中心孔径 30mm，两侧两个 M10 安装孔',
];

export type Stage = 'generate' | 'process' | 'simulate' | 'report';
export type StageState = 'idle' | 'running' | 'done' | 'error';
export type StageStates = Record<Stage, StageState>;
export type StageErrors = Partial<Record<Stage, string>>;

export interface DemoState {
  active: boolean;
  /** Stage currently running while `active` is true. */
  stage: Stage | null;
  done: boolean;
  error: string | null;
}

export const IDLE_DEMO: DemoState = { active: false, stage: null, done: false, error: null };

export const STAGE_ORDER: readonly Stage[] = ['generate', 'process', 'simulate', 'report'];

export const STAGE_LABELS: Record<Stage, string> = {
  generate: '生成模型',
  process: '生成工序',
  simulate: '运行仿真',
  report: '生成报告',
};

export const STAGE_SHORT: Record<Stage, string> = {
  generate: '模型',
  process: '工序',
  simulate: '仿真',
  report: '报告',
};

export const STAGE_STATE_LABELS: Record<StageState, string> = {
  idle: '待执行',
  running: '运行中',
  done: '已完成',
  error: '失败',
};

export const IDLE_STAGES: StageStates = {
  generate: 'idle',
  process: 'idle',
  simulate: 'idle',
  report: 'idle',
};

export const DEMO_STAGE_INDEX: Record<Stage, number> = {
  generate: 1,
  process: 2,
  simulate: 3,
  report: 4,
};
