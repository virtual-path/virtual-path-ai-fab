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

// --- Materials ---------------------------------------------------------------

export interface MaterialOption {
  /** Material id sent to POST /api/generate; empty string = auto-detect. */
  id: string;
  name: string;
}

export const MATERIAL_OPTIONS: readonly MaterialOption[] = [
  { id: '', name: '自动识别' },
  { id: '45', name: '45钢' },
  { id: '40cr', name: '40Cr' },
  { id: 'q235', name: 'Q235B' },
  { id: '6061', name: '6061-T6 铝合金' },
  { id: '7075', name: '7075-T6 铝合金' },
  { id: '304', name: '304 不锈钢' },
  { id: '316l', name: '316L 不锈钢' },
  { id: 'h62', name: 'H62 黄铜' },
  { id: 'qt500', name: 'QT500-7 球墨铸铁' },
  { id: '20crmnti', name: '20CrMnTi' },
];

// --- LLM provider presets (settings panel quick-fill, never auto-applied) -----

export interface LlmProviderPreset {
  id: string;
  label: string;
  baseUrl: string;
  model: string;
  hint?: string;
}

export const LLM_PROVIDER_PRESETS: readonly LlmProviderPreset[] = [
  {
    id: 'deepseek',
    label: 'DeepSeek',
    baseUrl: 'https://api.deepseek.com/v1',
    model: 'deepseek-chat',
  },
  {
    id: 'zhipu',
    label: '智谱 GLM',
    baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    model: 'glm-4-flash',
  },
  {
    id: 'qwen',
    label: '通义千问',
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model: 'qwen-plus',
  },
  {
    id: 'kimi',
    label: 'Kimi 月之暗面',
    baseUrl: 'https://api.moonshot.cn/v1',
    model: 'moonshot-v1-8k',
  },
  {
    id: 'siliconflow',
    label: '硅基流动',
    baseUrl: 'https://api.siliconflow.cn/v1',
    model: 'deepseek-ai/DeepSeek-V3',
  },
  {
    id: 'doubao',
    label: '豆包·火山方舟',
    baseUrl: 'https://ark.cn-beijing.volces.com/api/v3',
    model: 'doubao-seed-1-6',
  },
  {
    id: 'openai',
    label: 'OpenAI',
    baseUrl: 'https://api.openai.com/v1',
    model: 'gpt-4o-mini',
  },
  {
    id: 'ollama',
    label: 'Ollama 本地',
    baseUrl: 'http://localhost:11434/v1',
    model: 'qwen2.5:7b',
    hint: '本地可免 Key',
  },
];
