// Compact workflow stepper shown above the center viewport header:
// 模型 → 工程图 QA → 确认验证 → 产线回放 → 报告. Pure presentational; the
// step states are derived from pipeline / gate state by `deriveWorkflowSteps`.
import { IconCheck, IconX } from './icons';

export type WorkflowStepState = 'done' | 'current' | 'todo' | 'blocked' | 'await';
export type WorkflowStepId = 'model' | 'drawing' | 'confirm' | 'line' | 'report';

export interface WorkflowStep {
  id: WorkflowStepId;
  label: string;
  state: WorkflowStepState;
  hint: string;
}

export interface WorkflowInput {
  hasGen: boolean;
  /** qaPassed(gen): CAD + drawing satisfy QA and the sheet SVG exists. */
  gatePassed: boolean;
  gateLegacy: boolean;
  lineConfirmed: boolean;
  awaitingChoice: boolean;
  generateRunning: boolean;
  generateError: boolean;
  procRunning: boolean;
  simRunning: boolean;
  reportRunning: boolean;
  hasProc: boolean;
  hasSim: boolean;
  hasReport: boolean;
}

export function deriveWorkflowSteps(input: WorkflowInput): WorkflowStep[] {
  const hasModel = input.hasGen && !input.generateRunning;

  // 1) 模型
  let model: WorkflowStep;
  if (input.generateRunning) {
    model = { id: 'model', label: '模型', state: 'current', hint: '正在生成 CAD 模型…' };
  } else if (hasModel) {
    model = { id: 'model', label: '模型', state: 'done', hint: 'CAD 模型已生成' };
  } else if (input.generateError) {
    model = { id: 'model', label: '模型', state: 'blocked', hint: '模型生成失败，请重试' };
  } else {
    model = { id: 'model', label: '模型', state: 'current', hint: '等待描述零件并生成模型' };
  }

  // 2) 工程图 QA
  let drawing: WorkflowStep;
  if (!hasModel) {
    drawing = {
      id: 'drawing',
      label: '工程图 QA',
      state: 'todo',
      hint: '生成模型后自动生成 MBD 工程图并执行 QA 门禁',
    };
  } else if (input.gatePassed) {
    drawing = { id: 'drawing', label: '工程图 QA', state: 'done', hint: '工程图已通过 QA 门禁，可发布' };
  } else if (input.gateLegacy) {
    drawing = {
      id: 'drawing',
      label: '工程图 QA',
      state: 'blocked',
      hint: '旧任务缺少 QA 记录，请重新生成模型',
    };
  } else {
    drawing = {
      id: 'drawing',
      label: '工程图 QA',
      state: 'blocked',
      hint: '工程图未通过 QA 门禁，请编辑参数/图纸修正后重试',
    };
  }

  // 3) 确认验证
  let confirm: WorkflowStep;
  if (!hasModel || !input.gatePassed) {
    confirm = {
      id: 'confirm',
      label: '确认验证',
      state: 'todo',
      hint: 'CAD 与工程图通过 QA 后，由你确认是否验证产线回放',
    };
  } else if (input.lineConfirmed) {
    confirm = { id: 'confirm', label: '确认验证', state: 'done', hint: '已确认验证产线回放' };
  } else if (input.awaitingChoice) {
    confirm = {
      id: 'confirm',
      label: '确认验证',
      state: 'await',
      hint: '等待选择：验证产线回放 / 暂不验证',
    };
  } else {
    confirm = {
      id: 'confirm',
      label: '确认验证',
      state: 'current',
      hint: '等待确认是否验证产线回放',
    };
  }

  // 4) 产线回放
  let line: WorkflowStep;
  if (!hasModel || !input.gatePassed || !input.lineConfirmed) {
    line = {
      id: 'line',
      label: '产线回放',
      state: 'todo',
      hint: '确认验证后依次执行 生成工序 → 运行仿真 → 产线回放',
    };
  } else if (input.procRunning || input.simRunning) {
    line = { id: 'line', label: '产线回放', state: 'current', hint: '正在生成工序 / 运行仿真…' };
  } else if (input.hasSim) {
    line = { id: 'line', label: '产线回放', state: 'done', hint: '仿真完成，可查看产线回放' };
  } else {
    line = {
      id: 'line',
      label: '产线回放',
      state: 'current',
      hint: input.hasProc ? '工序已生成，等待运行仿真' : '已确认，等待生成工序并运行仿真',
    };
  }

  // 5) 报告
  let report: WorkflowStep;
  if (input.hasReport && !input.reportRunning) {
    report = { id: 'report', label: '报告', state: 'done', hint: '可行性报告已生成' };
  } else if (input.reportRunning) {
    report = { id: 'report', label: '报告', state: 'current', hint: '正在生成可行性报告…' };
  } else if (hasModel && input.gatePassed && input.lineConfirmed && input.hasSim) {
    report = { id: 'report', label: '报告', state: 'current', hint: '可生成可行性报告' };
  } else {
    report = {
      id: 'report',
      label: '报告',
      state: 'todo',
      hint: '产线验证完成后自动生成可行性报告',
    };
  }

  return [model, drawing, confirm, line, report];
}

export default function WorkflowStepper({
  steps,
  className,
}: {
  steps: WorkflowStep[];
  className?: string;
}) {
  return (
    <ol
      className={`workflow-stepper${className ? ` ${className}` : ''}`}
      aria-label="工作流程"
    >
      {steps.map((step, i) => {
        const current = step.state === 'current' || step.state === 'await';
        return (
          <li
            key={step.id}
            className={`wf-step is-${step.state}`}
            data-step={step.id}
            data-state={step.state}
            title={step.hint}
            aria-current={current ? 'step' : undefined}
          >
            <span className="wf-dot" aria-hidden="true">
              {step.state === 'done' ? (
                <IconCheck size={10} />
              ) : step.state === 'blocked' ? (
                <IconX size={10} />
              ) : step.state === 'await' ? (
                '?'
              ) : (
                i + 1
              )}
            </span>
            <span className="wf-label">{step.label}</span>
            {i < steps.length - 1 ? <span className="wf-sep" aria-hidden="true" /> : null}
          </li>
        );
      })}
    </ol>
  );
}
