// Drawing editor modal: live inline preview (view chips + zoom, cache-busted
// current sheet) on the left, structured form on the right — title block,
// technical requirements, general notes, roughness values and GD&T tolerances.
// Applies edits through POST /api/tasks/{id}/edit (kind = "drawing"); only
// changed sections / items are sent. Failures (422 / 409 / network) keep the
// modal open with the backend message and leave the previous revision intact.
import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api/client';
import { drawingPreviewUrl, drawingRevision, resolveDrawingViews } from '../drawing';
import { errorMessage, formatMass } from '../format';
import type {
  DrawingEditModel,
  DrawingTitleBlock,
  EditRequest,
  GenerateResponse,
} from '../types';
import DrawingSheetView, { ViewChips, ZoomControls, clampZoom } from './DrawingSheetView';
import { IconAlert, IconDrawing, IconPlus, IconTrash, IconX } from './icons';

export interface DrawingEditorProps {
  gen: GenerateResponse;
  taskId?: string | null;
  onClose: () => void;
  onApplied: (newGen: GenerateResponse) => void;
  notify?: (kind: 'ok' | 'error' | 'info', text: string) => void;
}

const RA_OPTIONS = ['Ra0.4', 'Ra0.8', 'Ra1.6', 'Ra3.2', 'Ra6.3', 'Ra12.5', 'Ra25'] as const;
const RA_NUMBERS = [0.4, 0.8, 1.6, 3.2, 6.3, 12.5, 25] as const;
const MAX_TECH = 10;
const GDT_RE = /^(?:Ø|⌀|φ|%%c)?\s*\d+(?:\.\d+)?$/i;
const GDT_DIA_PREFIX_RE = /^(?:Ø|⌀|φ|%%c)/i;
/** Diameter prefix (Ø) is only valid for position / concentricity tolerances. */
const GDT_DIA_CHARS = new Set(['位置度', '同轴度', 'position', 'concentricity', 'coaxiality']);
const GDT_FALLBACK: Record<string, string> = {
  coaxiality: '同轴度',
  circular_runout: '圆跳动',
  total_runout: '全跳动',
  flatness: '平面度',
  parallelism: '平行度',
  perpendicularity: '垂直度',
  position: '位置度',
  cylindricity: '圆柱度',
  circularity: '圆度',
  straightness: '直线度',
  symmetry: '对称度',
  profile: '轮廓度',
  angularity: '倾斜度',
  concentricity: '同轴度',
};

interface TitleState {
  part_name: string;
  designer: string;
  reviewer: string;
  approver: string;
  quantityText: string;
  date: string;
}

interface NotesState {
  roughness: string;
  linear_tolerance: string;
  geometric_tolerance: string;
}

interface RoughRow {
  id: string;
  label: string;
  target: string;
  initial: string;
}

interface GdtRow {
  id: string;
  characteristic: string;
  datums: string[];
  initial: string;
}

interface EditorInit {
  title: TitleState;
  quantityNum: number | null;
  tech: string[];
  notes: NotesState;
  rough: RoughRow[];
  gdt: GdtRow[];
}

function text(v: unknown): string {
  return typeof v === 'string' ? v : typeof v === 'number' && Number.isFinite(v) ? String(v) : '';
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

function buildInit(model: DrawingEditModel): EditorInit {
  const tb = isRecord(model.title_block) ? model.title_block : {};
  const qty = tb.quantity;
  const quantityNum = typeof qty === 'number' && Number.isFinite(qty) ? qty : null;
  const title: TitleState = {
    part_name: text(tb.part_name),
    designer: text(tb.designer),
    reviewer: text(tb.reviewer),
    approver: text(tb.approver),
    quantityText: quantityNum !== null ? String(quantityNum) : text(qty),
    date: text(tb.date),
  };
  const rawTech = Array.isArray(model.tech_requirements) ? model.tech_requirements : [];
  const tech = rawTech.filter((t): t is string => typeof t === 'string');
  const notesRaw = isRecord(model.general_notes) ? model.general_notes : {};
  const notes: NotesState = {
    roughness: text(notesRaw.roughness),
    linear_tolerance: text(notesRaw.linear_tolerance),
    geometric_tolerance: text(notesRaw.geometric_tolerance),
  };
  const rough: RoughRow[] = [];
  for (const item of Array.isArray(model.roughness) ? model.roughness : []) {
    if (!isRecord(item)) continue;
    const id = text(item.id).trim();
    if (!id) continue;
    const target = text(item.target).trim();
    rough.push({
      id,
      label: text(item.label).trim() || target || id,
      target,
      initial: text(item.value).trim(),
    });
  }
  const gdt: GdtRow[] = [];
  for (const item of Array.isArray(model.gdt) ? model.gdt : []) {
    if (!isRecord(item)) continue;
    const id = text(item.id).trim();
    if (!id) continue;
    const characteristic =
      text(item.characteristic).trim() || GDT_FALLBACK[id.toLowerCase()] || id;
    const datums = Array.isArray(item.datums)
      ? item.datums.map((d) => text(d).trim()).filter(Boolean)
      : [];
    gdt.push({
      id,
      characteristic,
      datums,
      initial: text(item.tolerance_text).trim(),
    });
  }
  return { title, quantityNum, tech, notes, rough, gdt };
}

function todayIso(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function projectionLabel(raw: string): string {
  const key = raw.trim().toLowerCase();
  if (key === 'first_angle') return '第一角画法';
  if (key === 'third_angle') return '第三角画法';
  return raw;
}

function isValidIsoDate(s: string): boolean {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
  if (!m) return false;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return false;
  const dt = new Date(Date.UTC(y, mo - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === mo - 1 && dt.getUTCDate() === d;
}

function buildRoughOptions(current: string): string[] {
  const opts: string[] = [...RA_OPTIONS];
  if (current && !opts.includes(current)) opts.unshift(current);
  return opts;
}

interface EditComputation {
  payload: NonNullable<EditRequest['drawing']>;
  errors: Record<string, string>;
  rawChanged: Record<string, boolean>;
  changedCount: number;
}

function computeEdit(
  init: EditorInit,
  title: TitleState,
  tech: string[],
  notes: NotesState,
  roughValues: Record<string, string>,
  gdtValues: Record<string, string>,
  today: string,
): EditComputation {
  const errors: Record<string, string> = {};
  const rawChanged: Record<string, boolean> = {};
  const payload: NonNullable<EditRequest['drawing']> = {};
  let changedCount = 0;

  // --- Title block -----------------------------------------------------------
  const tb: Partial<DrawingTitleBlock> = {};

  const pn = title.part_name.trim();
  rawChanged['title.part_name'] = title.part_name !== init.title.part_name;
  if (!pn) errors['title.part_name'] = '零件名称不能为空';
  else if (pn.length > 60) errors['title.part_name'] = '零件名称不得超过 60 个字符';
  else if (pn !== init.title.part_name.trim()) tb.part_name = pn;

  const people: ('designer' | 'reviewer' | 'approver')[] = ['designer', 'reviewer', 'approver'];
  const peopleLabels = { designer: '设计', reviewer: '审核', approver: '批准' } as const;
  for (const key of people) {
    const raw = title[key];
    const val = raw.trim();
    rawChanged[`title.${key}`] = raw !== init.title[key];
    if (!val) {
      // Backend requires non-empty values when the key is present; initial defaults are non-empty.
      if (init.title[key].trim() !== '') errors[`title.${key}`] = `${peopleLabels[key]}不能为空`;
    } else if (val.length > 60) {
      errors[`title.${key}`] = `${peopleLabels[key]}不得超过 60 个字符`;
    } else if (val !== init.title[key].trim()) {
      tb[key] = val;
    }
  }

  const qtyText = title.quantityText.trim();
  rawChanged['title.quantity'] = title.quantityText !== init.title.quantityText;
  if (qtyText === '') {
    if (init.quantityNum !== null) errors['title.quantity'] = '数量需为 1–999 的整数';
  } else {
    const q = Number(qtyText);
    if (!Number.isInteger(q) || q < 1 || q > 999) {
      errors['title.quantity'] = '数量需为 1–999 的整数';
    } else if (q !== init.quantityNum) {
      tb.quantity = q;
    }
  }

  const dateVal = title.date.trim();
  rawChanged['title.date'] = title.date !== init.title.date;
  if (dateVal === '') {
    if (init.title.date.trim() !== '') errors['title.date'] = '日期不能为空（格式 YYYY-MM-DD）';
  } else if (!isValidIsoDate(dateVal)) {
    errors['title.date'] = '日期格式需为 YYYY-MM-DD（有效日期）';
  } else if (dateVal < '2000-01-01') {
    errors['title.date'] = '日期不得早于 2000-01-01';
  } else if (dateVal > today) {
    errors['title.date'] = `日期不得晚于今天（${today}）`;
  }
  if (!errors['title.date'] && dateVal !== init.title.date.trim()) tb.date = dateVal;

  if (Object.keys(tb).length > 0) {
    payload.title_block = tb;
    changedCount += 1;
  }

  // --- Technical requirements --------------------------------------------------
  const techTrimmed = tech.map((line) => line.trim());
  const initTech = init.tech.map((line) => line.trim());
  const techChanged = JSON.stringify(techTrimmed) !== JSON.stringify(initTech);
  rawChanged['tech'] = JSON.stringify(tech) !== JSON.stringify(init.tech);
  if (tech.length < 1 || tech.length > MAX_TECH) {
    errors['tech'] = `技术要求需为 1–${MAX_TECH} 条`;
  }
  tech.forEach((_line, i) => {
    const val = techTrimmed[i] ?? '';
    rawChanged[`tech.${i}`] = tech[i] !== (init.tech[i] ?? '');
    if (!val) errors[`tech.${i}`] = '技术要求内容不能为空';
    else if (val.length > 300) errors[`tech.${i}`] = '单条技术要求不得超过 300 个字符';
  });
  if (techChanged && !errors['tech'] && !tech.some((_, i) => errors[`tech.${i}`])) {
    payload.tech_requirements = techTrimmed;
    changedCount += 1;
  }

  // --- General notes -------------------------------------------------------------
  const noteKeys: (keyof NotesState)[] = ['roughness', 'linear_tolerance', 'geometric_tolerance'];
  const noteLabels: Record<keyof NotesState, string> = {
    roughness: '其余粗糙度',
    linear_tolerance: '未注尺寸公差',
    geometric_tolerance: '未注几何公差',
  };
  const gnotes: Record<string, string> = {};
  for (const key of noteKeys) {
    const val = notes[key].trim();
    rawChanged[`notes.${key}`] = notes[key] !== init.notes[key];
    if (!val) {
      // Backend requires non-empty general notes when a key is provided.
      if (init.notes[key].trim() !== '') errors[`notes.${key}`] = `${noteLabels[key]}不能为空`;
    } else if (val.length > 60) {
      errors[`notes.${key}`] = `${noteLabels[key]}不得超过 60 个字符`;
    } else if (key === 'roughness' && /ra/i.test(val)) {
      const tokens = Array.from(val.matchAll(/ra\s*([0-9]+(?:\.[0-9]+)?)/gi)).map((m) => Number(m[1]));
      const bad =
        tokens.length === 0 || tokens.some((n) => !RA_NUMBERS.some((a) => Math.abs(a - n) <= 1e-9));
      if (bad) {
        errors[`notes.${key}`] =
          'Ra 值需为 Ra0.4 / Ra0.8 / Ra1.6 / Ra3.2 / Ra6.3 / Ra12.5 / Ra25 之一';
      } else if (val !== init.notes[key].trim()) {
        gnotes[key] = val;
      }
    } else if (val !== init.notes[key].trim()) {
      gnotes[key] = val;
    }
  }
  if (Object.keys(gnotes).length > 0) {
    payload.general_notes = gnotes;
    changedCount += 1;
  }

  // --- Roughness values ------------------------------------------------------------
  const rough: { id: string; value: string }[] = [];
  for (const row of init.rough) {
    const value = (roughValues[row.id] ?? row.initial).trim();
    rawChanged[`rough.${row.id}`] = (roughValues[row.id] ?? row.initial) !== row.initial;
    if (!value) {
      errors[`rough.${row.id}`] = '粗糙度不能为空';
    } else if (value !== row.initial) {
      rough.push({ id: row.id, value });
    }
  }
  if (rough.length > 0) {
    payload.roughness = rough;
    changedCount += rough.length;
  }

  // --- GD&T tolerances ---------------------------------------------------------------
  const gdt: { id: string; tolerance_text: string }[] = [];
  for (const row of init.gdt) {
    const raw = gdtValues[row.id] ?? row.initial;
    const value = raw.trim();
    rawChanged[`gdt.${row.id}`] = raw !== row.initial;
    if (value === row.initial) continue;
    const numMatch = GDT_RE.exec(value);
    const num = numMatch ? Number(value.replace(/^(?:Ø|⌀|φ|%%c)/i, '').trim()) : NaN;
    if (!numMatch || !Number.isFinite(num) || num < 0.001) {
      errors[`gdt.${row.id}`] = '请输入正数公差（≥ 0.001），如 0.02 或 Ø0.2';
    } else if (
      GDT_DIA_PREFIX_RE.test(value) &&
      !GDT_DIA_CHARS.has(row.characteristic.trim().toLowerCase())
    ) {
      errors[`gdt.${row.id}`] = '仅位置度 / 同轴度公差可使用 Ø 前缀（例如 Ø0.2）';
    } else {
      gdt.push({ id: row.id, tolerance_text: value });
    }
  }
  if (gdt.length > 0) {
    payload.gdt = gdt;
    changedCount += gdt.length;
  }

  return { payload, errors, rawChanged, changedCount };
}

export default function DrawingEditor({ gen, taskId, onClose, onApplied, notify }: DrawingEditorProps) {
  const revision = drawingRevision(gen);
  const tid = (taskId || gen.task_id || '').trim();
  const model = gen.drawing_edit && typeof gen.drawing_edit === 'object' ? gen.drawing_edit : null;
  const views = useMemo(() => resolveDrawingViews(gen), [gen]);
  const svgUrl = drawingPreviewUrl(gen);

  const init = useMemo<EditorInit | null>(() => (model ? buildInit(model) : null), [model]);

  const [title, setTitle] = useState<TitleState>(
    () =>
      init?.title ?? {
        part_name: '',
        designer: '',
        reviewer: '',
        approver: '',
        quantityText: '',
        date: '',
      },
  );
  const [tech, setTech] = useState<string[]>(() => (init && init.tech.length > 0 ? init.tech : ['']));
  const [notes, setNotes] = useState<NotesState>(
    () => init?.notes ?? { roughness: '', linear_tolerance: '', geometric_tolerance: '' },
  );
  const [roughValues, setRoughValues] = useState<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    for (const r of init?.rough ?? []) out[r.id] = r.initial;
    return out;
  });
  const [gdtValues, setGdtValues] = useState<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    for (const g of init?.gdt ?? []) out[g.id] = g.initial;
    return out;
  });

  // Preview pane state.
  const [previewView, setPreviewView] = useState('full');
  const [previewZoom, setPreviewZoom] = useState(1);

  // Submission state.
  const [submitting, setSubmitting] = useState(false);
  const [apiError, setApiError] = useState('');
  const [formError, setFormError] = useState('');
  const [attempted, setAttempted] = useState(false);

  const aliveRef = useRef(true);
  const modalRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const submittingRef = useRef(submitting);
  submittingRef.current = submitting;

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    const prevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    document.body.style.overflow = 'hidden';
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submittingRef.current) {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    window.addEventListener('keydown', onKey);
    modalRef.current?.focus();
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener('keydown', onKey);
      if (prevFocus && document.contains(prevFocus)) prevFocus.focus();
    };
  }, []);

  const today = todayIso();
  const computed = useMemo<EditComputation | null>(() => {
    if (!init) return null;
    return computeEdit(init, title, tech, notes, roughValues, gdtValues, today);
  }, [init, title, tech, notes, roughValues, gdtValues, today]);

  const errors = computed?.errors ?? {};
  const rawChanged = computed?.rawChanged ?? {};
  const payload = computed?.payload;
  const hasChanges = !!computed && computed.changedCount > 0;
  const showErr = (key: string): string => {
    const msg = errors[key];
    if (!msg) return '';
    return attempted || rawChanged[key] ? msg : '';
  };

  const tbRaw = model && isRecord(model.title_block) ? model.title_block : {};
  const roAll: [string, string][] = [
    ['图号', text(tbRaw.drawing_number)],
    ['版本', text(tbRaw.revision) || revision],
    ['材料', text(tbRaw.material)],
    ['比例', text(tbRaw.scale)],
    [
      '重量',
      typeof tbRaw.mass_kg === 'number' && Number.isFinite(tbRaw.mass_kg)
        ? formatMass(tbRaw.mass_kg)
        : text(tbRaw.mass_kg),
    ],
    ['投影', projectionLabel(text(tbRaw.projection))],
    ['单位', text(tbRaw.unit)],
  ];
  const roItems = roAll.filter(([, v]) => v.trim().length > 0 && v !== '—');

  const applyDisabled = submitting || !tid || !model || !hasChanges;
  const formErrorCount = Object.keys(errors).length;

  const handleApply = async () => {
    if (submitting || !init || !payload) return;
    setAttempted(true);
    setApiError('');
    if (!tid) {
      setApiError('缺少任务编号，无法应用修改');
      return;
    }
    if (formErrorCount > 0) {
      setFormError(`请先修正标红的 ${formErrorCount} 处问题后再应用`);
      return;
    }
    setFormError('');
    if (!hasChanges || Object.keys(payload).length === 0) return;
    setSubmitting(true);
    try {
      const res = await api.editTask(tid, { kind: 'drawing', drawing: payload });
      if (!aliveRef.current) return;
      setSubmitting(false);
      onApplied(res);
      onCloseRef.current();
    } catch (err) {
      if (!aliveRef.current) return;
      setSubmitting(false);
      const msg = errorMessage(err);
      setApiError(msg);
      notify?.('error', `图纸修改失败：${msg}`);
    }
  };

  if (typeof document === 'undefined') return null;

  // Modal alert strip: always visible above the footer.
  const renderStrip = () => {
    if (submitting) {
      return (
        <div className="de-msg-strip">
          <div className="drawing-edit-progress" role="status" aria-live="polite">
            <span className="spinner spinner-dark" />
            <span>正在重绘图纸并重跑 QA 门禁…</span>
          </div>
        </div>
      );
    }
    const message = apiError || formError;
    if (!message) return null;
    return (
      <div className="de-msg-strip">
        <div
          className={`drawing-edit-error${apiError ? '' : ' is-form'}`}
          role="alert"
          data-error-status={apiError ? 'api' : 'form'}
        >
          <div className="de-error-head">
            <IconAlert size={13} /> {apiError ? '应用失败，已保留当前版本' : '请先修正表单'}
          </div>
          <pre className="de-error-text">{message}</pre>
        </div>
      </div>
    );
  };

  return createPortal(
    <div
      className="modal-backdrop drawing-editor-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose();
      }}
    >
      <div
        className="modal drawing-editor-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="drawing-editor-title"
        ref={modalRef}
        tabIndex={-1}
        onKeyDown={(e) => {
          if (e.key === ' ') e.stopPropagation();
        }}
      >
        <div className="modal-header drawing-editor-head">
          <div className="modal-title-wrap">
            <div className="eyebrow">工程图编辑 · 当前版本 {revision}</div>
            <div className="modal-title" id="drawing-editor-title">
              <IconDrawing size={18} /> 编辑工程图
            </div>
          </div>
          {tid ? (
            <span className="badge badge-slate mono drawing-editor-task" title={`任务 ${tid}`}>
              {tid}
            </span>
          ) : null}
          <button
            type="button"
            className="icon-btn modal-close"
            onClick={onClose}
            disabled={submitting}
            aria-label="关闭图纸编辑器"
            title="关闭图纸编辑器"
          >
            <IconX size={16} />
          </button>
        </div>

        <div className="drawing-editor-body">
          <div className="de-preview-pane">
            <div className="de-preview-bar">
              <ViewChips
                views={views}
                activeViewId={previewView}
                onViewChange={(id) => {
                  setPreviewView(id);
                  setPreviewZoom(1);
                }}
              />
              <ZoomControls
                zoom={previewZoom}
                onZoomChange={(z) => setPreviewZoom(clampZoom(z))}
                disabled={!svgUrl}
              />
            </div>
            <div className="de-preview-frame">
              {svgUrl ? (
                <DrawingSheetView
                  svgUrl={svgUrl}
                  views={views}
                  activeViewId={previewView}
                  zoom={previewZoom}
                  onViewChange={(id) => {
                    setPreviewView(id);
                    setPreviewZoom(1);
                  }}
                  onZoomChange={(z) => setPreviewZoom(clampZoom(z))}
                  ariaLabel={`工程图预览 · 当前版本 ${revision}`}
                />
              ) : (
                <div className="de-preview-empty" role="note">
                  <IconDrawing size={22} />
                  <b>当前版本没有可预览的工程图</b>
                  <span>SVG 可能未生成或被 QA 门禁阻止发布；仍可在右侧修正图纸字段后重新应用。</span>
                </div>
              )}
            </div>
            <div className="de-preview-note">
              <IconDrawing size={12} /> 预览为当前已发布版本（版本 {revision}）；应用修改后将重绘并刷新为
              新版本。
            </div>
          </div>

          <div className="de-form-pane">
            {!init || !model ? (
              <div className="drawing-edit-unavailable" role="note">
                <span className="de-unavailable-icon" aria-hidden="true">
                  <IconAlert size={20} />
                </span>
                <b>当前任务没有可编辑的图纸数据，请重新生成模型</b>
                <span>
                  旧版本生成的任务未包含结构化图纸编辑模型（drawing_edit）；可查看上方工程图预览，或重新生成模型后再编辑。
                </span>
              </div>
            ) : (
              <>
                {/* --- Title block ------------------------------------------------ */}
                <section className="de-section" aria-label="标题栏">
                  <div className="de-section-head">
                    <h3 className="de-section-title">标题栏</h3>
                    <span className="de-section-sub">修改的字段会随图纸一起重绘</span>
                  </div>
                  <div className="de-grid">
                    <label className="field de-field de-span-2">
                      <span className="field-label">
                        <span>零件名称</span>
                        <span className="field-label-note">必填 · ≤ 60 字</span>
                      </span>
                      <input
                        type="text"
                        className={`input de-title-part-name${showErr('title.part_name') ? ' is-invalid' : ''}`}
                        value={title.part_name}
                        maxLength={80}
                        onChange={(e) => setTitle((p) => ({ ...p, part_name: e.target.value }))}
                        disabled={submitting}
                        aria-invalid={!!showErr('title.part_name')}
                      />
                      {showErr('title.part_name') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('title.part_name')}
                        </span>
                      ) : null}
                    </label>

                    <label className="field de-field">
                      <span className="field-label">设计</span>
                      <input
                        type="text"
                        className={`input de-title-designer${showErr('title.designer') ? ' is-invalid' : ''}`}
                        value={title.designer}
                        placeholder="设计者"
                        onChange={(e) => setTitle((p) => ({ ...p, designer: e.target.value }))}
                        disabled={submitting}
                      />
                      {showErr('title.designer') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('title.designer')}
                        </span>
                      ) : null}
                    </label>
                    <label className="field de-field">
                      <span className="field-label">审核</span>
                      <input
                        type="text"
                        className={`input de-title-reviewer${showErr('title.reviewer') ? ' is-invalid' : ''}`}
                        value={title.reviewer}
                        placeholder="审核者"
                        onChange={(e) => setTitle((p) => ({ ...p, reviewer: e.target.value }))}
                        disabled={submitting}
                      />
                      {showErr('title.reviewer') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('title.reviewer')}
                        </span>
                      ) : null}
                    </label>
                    <label className="field de-field">
                      <span className="field-label">批准</span>
                      <input
                        type="text"
                        className={`input de-title-approver${showErr('title.approver') ? ' is-invalid' : ''}`}
                        value={title.approver}
                        placeholder="批准者"
                        onChange={(e) => setTitle((p) => ({ ...p, approver: e.target.value }))}
                        disabled={submitting}
                      />
                      {showErr('title.approver') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('title.approver')}
                        </span>
                      ) : null}
                    </label>
                    <label className="field de-field">
                      <span className="field-label">数量</span>
                      <input
                        type="number"
                        className={`input de-title-quantity${showErr('title.quantity') ? ' is-invalid' : ''}`}
                        value={title.quantityText}
                        min={1}
                        max={999}
                        step={1}
                        inputMode="numeric"
                        onChange={(e) => setTitle((p) => ({ ...p, quantityText: e.target.value }))}
                        disabled={submitting}
                        aria-invalid={!!showErr('title.quantity')}
                      />
                      {showErr('title.quantity') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('title.quantity')}
                        </span>
                      ) : null}
                    </label>
                    <label className="field de-field">
                      <span className="field-label">
                        <span>日期</span>
                        <span className="field-label-note">YYYY-MM-DD · 2000 年起且不晚于今天</span>
                      </span>
                      <input
                        type="text"
                        className={`input de-title-date${showErr('title.date') ? ' is-invalid' : ''}`}
                        value={title.date}
                        placeholder="YYYY-MM-DD"
                        spellCheck={false}
                        onChange={(e) => setTitle((p) => ({ ...p, date: e.target.value }))}
                        disabled={submitting}
                        aria-invalid={!!showErr('title.date')}
                      />
                      {showErr('title.date') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('title.date')}
                        </span>
                      ) : null}
                    </label>
                  </div>
                  {roItems.length > 0 ? (
                    <dl className="de-readonly" aria-label="只读标题栏字段">
                      {roItems.map(([k, v]) => (
                        <div key={k} className="de-ro-item">
                          <dt>{k}</dt>
                          <dd title={v}>{v}</dd>
                        </div>
                      ))}
                    </dl>
                  ) : null}
                </section>

                {/* --- Technical requirements ------------------------------------- */}
                <section className="de-section" aria-label="技术要求">
                  <div className="de-section-head">
                    <h3 className="de-section-title">技术要求</h3>
                    <span className="de-section-sub">
                      {tech.length}/{MAX_TECH} 条
                    </span>
                  </div>
                  <p className="de-hint">
                    QA 要求至少 4 条，且包含材料名称、GB/T 1804、GB/T 1184 及“去毛刺/不得有划伤”等词；不满足会被
                    QA 拦截。
                  </p>
                  {showErr('tech') ? (
                    <div className="de-field-err" role="alert">
                      {showErr('tech')}
                    </div>
                  ) : null}
                  <div className="de-tech-list">
                    {tech.map((line, i) => {
                      const err = showErr(`tech.${i}`);
                      return (
                        <div key={i} className={`de-tech-row${err ? ' is-invalid' : ''}`}>
                          <span className="de-tech-no mono" aria-hidden="true">
                            {i + 1}
                          </span>
                          <textarea
                            className={`input de-tech-input${err ? ' is-invalid' : ''}`}
                            data-tech-index={i}
                            rows={1}
                            value={line}
                            placeholder={`第 ${i + 1} 条技术要求`}
                            onChange={(e) =>
                              setTech((prev) =>
                                prev.map((t, idx) => (idx === i ? e.target.value : t)),
                              )
                            }
                            disabled={submitting}
                            aria-label={`技术要求第 ${i + 1} 条`}
                            aria-invalid={!!err}
                          />
                          <button
                            type="button"
                            className="icon-btn de-tech-remove"
                            onClick={() =>
                              setTech((prev) =>
                                prev.length <= 1 ? prev : prev.filter((_, idx) => idx !== i),
                              )
                            }
                            disabled={submitting || tech.length <= 1}
                            aria-label={`删除第 ${i + 1} 条技术要求`}
                            title="删除该条技术要求"
                          >
                            <IconTrash size={13} />
                          </button>
                          {err ? (
                            <div className="de-field-err de-tech-err" role="alert">
                              {err}
                            </div>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost de-tech-add"
                    onClick={() => setTech((prev) => (prev.length >= MAX_TECH ? prev : [...prev, '']))}
                    disabled={submitting || tech.length >= MAX_TECH}
                    title={tech.length >= MAX_TECH ? `最多 ${MAX_TECH} 条技术要求` : '新增一条技术要求'}
                  >
                    <IconPlus size={12} /> 添加技术要求
                  </button>
                </section>

                {/* --- General notes ------------------------------------------------ */}
                <section className="de-section" aria-label="默认注释">
                  <div className="de-section-head">
                    <h3 className="de-section-title">默认注释</h3>
                    <span className="de-section-sub">其余粗糙度 / 未注公差</span>
                  </div>
                  <div className="de-grid">
                    <label className="field de-field de-span-2">
                      <span className="field-label">其余粗糙度</span>
                      <input
                        type="text"
                        className={`input de-note-roughness${showErr('notes.roughness') ? ' is-invalid' : ''}`}
                        value={notes.roughness}
                        placeholder="例如：其余 Ra12.5"
                        onChange={(e) => setNotes((p) => ({ ...p, roughness: e.target.value }))}
                        disabled={submitting}
                      />
                      {showErr('notes.roughness') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('notes.roughness')}
                        </span>
                      ) : null}
                    </label>
                    <label className="field de-field">
                      <span className="field-label">未注尺寸公差</span>
                      <input
                        type="text"
                        className={`input de-note-linear${showErr('notes.linear_tolerance') ? ' is-invalid' : ''}`}
                        value={notes.linear_tolerance}
                        placeholder="例如：GB/T 1804-m"
                        onChange={(e) =>
                          setNotes((p) => ({ ...p, linear_tolerance: e.target.value }))
                        }
                        disabled={submitting}
                      />
                      {showErr('notes.linear_tolerance') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('notes.linear_tolerance')}
                        </span>
                      ) : null}
                    </label>
                    <label className="field de-field">
                      <span className="field-label">未注几何公差</span>
                      <input
                        type="text"
                        className={`input de-note-geometric${showErr('notes.geometric_tolerance') ? ' is-invalid' : ''}`}
                        value={notes.geometric_tolerance}
                        placeholder="例如：GB/T 1184-K"
                        onChange={(e) =>
                          setNotes((p) => ({ ...p, geometric_tolerance: e.target.value }))
                        }
                        disabled={submitting}
                      />
                      {showErr('notes.geometric_tolerance') ? (
                        <span className="de-field-err" role="alert">
                          {showErr('notes.geometric_tolerance')}
                        </span>
                      ) : null}
                    </label>
                  </div>
                </section>

                {/* --- Roughness values --------------------------------------------- */}
                <section className="de-section" aria-label="粗糙度">
                  <div className="de-section-head">
                    <h3 className="de-section-title">粗糙度</h3>
                    <span className="de-section-sub">{init.rough.length} 项标注</span>
                  </div>
                  {init.rough.length === 0 ? (
                    <div className="de-empty-line">当前图纸没有粗糙度标注项</div>
                  ) : (
                    <div className="de-table de-rough-table">
                      {init.rough.map((row) => {
                        const val = roughValues[row.id] ?? row.initial;
                        const changed = val !== row.initial;
                        const opts = buildRoughOptions(row.initial);
                        if (val && !opts.includes(val)) opts.push(val);
                        return (
                          <div
                            key={row.id}
                            className={`de-row de-rough-row${changed ? ' is-dirty' : ''}`}
                            data-rough-id={row.id}
                          >
                            <div className="de-row-label">
                              <span className="de-row-name">{row.label}</span>
                              {row.target && row.target !== row.label ? (
                                <span className="de-row-target mono">{row.target}</span>
                              ) : null}
                            </div>
                            <select
                              className="input de-rough-select"
                              data-rough-id={row.id}
                              value={val}
                              onChange={(e) =>
                                setRoughValues((p) => ({ ...p, [row.id]: e.target.value }))
                              }
                              disabled={submitting}
                              aria-label={`${row.label} 粗糙度`}
                            >
                              {opts.map((o) => (
                                <option key={o} value={o}>
                                  {o}
                                </option>
                              ))}
                            </select>
                            <span className="de-row-flag">
                              {changed ? '已修改' : `原值 ${row.initial || '—'}`}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>

                {/* --- GD&T tolerances ---------------------------------------------- */}
                <section className="de-section" aria-label="形位公差">
                  <div className="de-section-head">
                    <h3 className="de-section-title">形位公差</h3>
                    <span className="de-section-sub">{init.gdt.length} 项标注</span>
                  </div>
                  <p className="de-hint">
                    公差填写正数（≥ 0.001），如 0.02；位置度 / 同轴度可写 Ø0.2（直径符号 Ø / ⌀ / φ）。
                  </p>
                  {init.gdt.length === 0 ? (
                    <div className="de-empty-line">当前图纸没有形位公差标注项</div>
                  ) : (
                    <div className="de-table de-gdt-table">
                      {init.gdt.map((row) => {
                        const val = gdtValues[row.id] ?? row.initial;
                        const changed = val.trim() !== row.initial;
                        const err = showErr(`gdt.${row.id}`);
                        return (
                          <div
                            key={row.id}
                            className={`de-row de-gdt-row${changed ? ' is-dirty' : ''}${err ? ' is-invalid' : ''}`}
                            data-gdt-id={row.id}
                          >
                            <div className="de-row-label">
                              <span className="de-row-name">{row.characteristic}</span>
                              {row.datums.length > 0 ? (
                                <span className="de-datums" title="基准">
                                  {row.datums.map((d) => (
                                    <i key={d} className="de-datum mono">
                                      {d}
                                    </i>
                                  ))}
                                </span>
                              ) : null}
                            </div>
                            <input
                              type="text"
                              className={`input de-gdt-input mono${err ? ' is-invalid' : ''}`}
                              data-gdt-id={row.id}
                              value={val}
                              placeholder="如 0.02 或 Ø0.2"
                              spellCheck={false}
                              onChange={(e) =>
                                setGdtValues((p) => ({ ...p, [row.id]: e.target.value }))
                              }
                              disabled={submitting}
                              aria-label={`${row.characteristic} 公差值`}
                              aria-invalid={!!err}
                            />
                            <span className="de-row-flag">
                              {changed ? '已修改' : `原值 ${row.initial || '—'}`}
                            </span>
                            {err ? (
                              <div className="de-field-err de-gdt-err" role="alert">
                                {err}
                              </div>
                            ) : null}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>
              </>
            )}
          </div>
        </div>

        {renderStrip()}

        <div className="modal-footer drawing-edit-foot">
          <span
            className="drawing-edit-note"
            title="事务性修改：失败时保留上一版本；成功会生成新版本号并刷新全部图纸产物"
          >
            失败时保留上一版本；成功将生成新版本号并刷新 MBD/工程图/QA/PDF。
          </span>
          <button
            type="button"
            className="btn btn-sm drawing-edit-cancel"
            onClick={onClose}
            disabled={submitting}
          >
            取消
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm drawing-edit-apply"
            onClick={() => void handleApply()}
            disabled={applyDisabled}
            title={
              !model
                ? '当前任务没有可编辑的图纸数据'
                : !hasChanges
                  ? '请先修改至少一项图纸内容'
                  : '应用图纸修改并重新生成工程图、重跑 QA 门禁'
            }
          >
            {submitting ? <span className="spinner spinner-sm" /> : null}
            应用图纸修改
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
