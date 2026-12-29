// CAD editor modal: parametric PARAMS form (material + dynamic fields) and an
// advanced build123d script editor. Applies edits through POST
// /api/tasks/{id}/edit (kind = "cad"); the backend rebuilds in the sandbox,
// regenerates MBD / drawing / QA and bumps the revision. Failures (422 / 409 /
// network) keep the modal open with the backend message and leave the previous
// revision intact.
import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api/client';
import { MATERIAL_OPTIONS } from '../constants';
import { drawingRevision } from '../drawing';
import { errorMessage, paramValueText } from '../format';
import type { EditRequest, GenerateResponse } from '../types';
import { IconAlert, IconCube, IconRefresh, IconX } from './icons';

export interface CadEditorProps {
  gen: GenerateResponse;
  taskId?: string | null;
  onClose: () => void;
  onApplied: (newGen: GenerateResponse) => void;
  notify?: (kind: 'ok' | 'error' | 'info', text: string) => void;
}

type CadTab = 'params' | 'script';
type FieldKind = 'number' | 'string' | 'boolean' | 'json';

interface FieldModel {
  key: string;
  kind: FieldKind;
  orig: unknown;
  /** Initial raw text for text-like inputs (numbers, strings, JSON). */
  origText: string;
  wide: boolean;
}

interface FieldEval {
  dirty: boolean;
  invalid: boolean;
  rawChanged: boolean;
  error: string;
  value?: unknown;
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

/** Order-independent JSON stringify for dirty comparison. */
function stableStringify(v: unknown): string {
  if (v === null || typeof v !== 'object') return JSON.stringify(v) ?? 'undefined';
  if (Array.isArray(v)) return `[${v.map((item) => stableStringify(item)).join(',')}]`;
  const rec = v as Record<string, unknown>;
  const keys = Object.keys(rec).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stableStringify(rec[k])}`).join(',')}}`;
}

function initialText(v: unknown, kind: FieldKind): string {
  if (kind === 'number') return String(v);
  if (kind === 'string') return String(v ?? '');
  if (kind === 'json') {
    try {
      return JSON.stringify(v, null, 2);
    } catch {
      return String(v);
    }
  }
  return '';
}

function buildFields(params: Record<string, unknown> | null | undefined): FieldModel[] {
  const out: FieldModel[] = [];
  for (const [key, value] of Object.entries(params ?? {})) {
    if (key === 'assumptions' || key === 'shape') continue;
    let kind: FieldKind;
    if (typeof value === 'number') kind = 'number';
    else if (typeof value === 'string') kind = 'string';
    else if (typeof value === 'boolean') kind = 'boolean';
    else kind = 'json';
    const origText = kind === 'boolean' ? '' : initialText(value, kind);
    const wide = kind === 'json' || (kind === 'string' && origText.length > 48);
    out.push({ key, kind, orig: value, origText, wide });
  }
  return out;
}

function initialValue(field: FieldModel): string | boolean {
  if (field.kind === 'boolean') return field.orig === true;
  return field.origText;
}

function evaluateField(field: FieldModel, raw: string | boolean | undefined): FieldEval {
  const val = raw ?? initialValue(field);
  if (field.kind === 'boolean') {
    const b = val === true;
    const orig = field.orig === true;
    return { dirty: b !== orig, invalid: false, rawChanged: b !== orig, error: '', value: b };
  }
  const text = typeof val === 'string' ? val : String(val ?? '');
  if (field.kind === 'number') {
    const trimmed = text.trim();
    if (trimmed === '') {
      return { dirty: false, invalid: true, rawChanged: true, error: '请输入数值' };
    }
    const n = Number(trimmed);
    if (!Number.isFinite(n)) {
      return { dirty: false, invalid: true, rawChanged: true, error: '请输入有效数值' };
    }
    const orig = Number(field.orig);
    return { dirty: n !== orig, invalid: false, rawChanged: false, error: '', value: n };
  }
  if (field.kind === 'string') {
    const orig = typeof field.orig === 'string' ? field.orig : '';
    return { dirty: text !== orig, invalid: false, rawChanged: false, error: '', value: text };
  }
  // json (arrays / objects / null)
  const trimmed = text.trim();
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    const rawChanged = trimmed !== field.origText.trim();
    return { dirty: false, invalid: true, rawChanged, error: 'JSON 格式无效，请检查括号与引号' };
  }
  if (Array.isArray(field.orig) && !Array.isArray(parsed)) {
    return { dirty: false, invalid: true, rawChanged: true, error: '需为 JSON 数组，例如 [1, 2, 3]' };
  }
  if (isPlainObject(field.orig) && !isPlainObject(parsed)) {
    return { dirty: false, invalid: true, rawChanged: true, error: '需为 JSON 对象，例如 {"a": 1}' };
  }
  const dirty = stableStringify(parsed) !== stableStringify(field.orig);
  return { dirty, invalid: false, rawChanged: false, error: '', value: parsed };
}

export default function CadEditor({ gen, taskId, onClose, onApplied, notify }: CadEditorProps) {
  const revision = drawingRevision(gen);
  const tid = (taskId || gen.task_id || '').trim();
  const [tab, setTab] = useState<CadTab>('params');

  const fields = useMemo(() => buildFields(gen.params), [gen.params]);
  const assumptions = useMemo(() => {
    const list: string[] = [];
    for (const item of Array.isArray(gen.assumptions) ? gen.assumptions : []) {
      if (typeof item === 'string' && item.trim()) list.push(item.trim());
    }
    const rawAssumptions = gen.params?.assumptions;
    if (Array.isArray(rawAssumptions)) {
      for (const item of rawAssumptions) {
        if (typeof item === 'string' && item.trim() && !list.includes(item.trim())) list.push(item.trim());
      }
    }
    return list;
  }, [gen.assumptions, gen.params]);
  const shapeValue = gen.params && 'shape' in gen.params ? gen.params.shape : undefined;

  // --- Material ---------------------------------------------------------------
  const currentMaterialId = typeof gen.material?.id === 'string' ? gen.material.id.trim() : '';
  const currentMaterialName =
    typeof gen.material?.name === 'string' && gen.material.name.trim() ? gen.material.name.trim() : '';
  const materialKnown = MATERIAL_OPTIONS.some((opt) => opt.id === currentMaterialId);
  const [material, setMaterial] = useState(currentMaterialId);
  const [initialMaterial] = useState(currentMaterialId);
  const materialChanged = material !== initialMaterial;

  // --- Param field values ------------------------------------------------------
  const [values, setValues] = useState<Record<string, string | boolean>>(() => {
    const init: Record<string, string | boolean> = {};
    for (const f of fields) init[f.key] = initialValue(f);
    return init;
  });

  // --- Script tab ---------------------------------------------------------------
  const scriptOrig = gen.script ?? '';
  const [scriptText, setScriptText] = useState(scriptOrig);
  const scriptChanged = scriptText !== scriptOrig;
  const scriptEmpty = scriptText.trim().length === 0;

  // --- Submission state -----------------------------------------------------------
  const [submitting, setSubmitting] = useState(false);
  const [apiError, setApiError] = useState('');
  const [formError, setFormError] = useState('');
  const [attempted, setAttempted] = useState(false);
  const aliveRef = useRef(true);

  const modalRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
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

  // Esc to close (unless submitting), body scroll lock, focus management.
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

  // --- Evaluated fields -----------------------------------------------------------
  const evaluated = useMemo(() => {
    const map: Record<string, FieldEval> = {};
    for (const f of fields) map[f.key] = evaluateField(f, values[f.key]);
    return map;
  }, [fields, values]);

  const changedParams = useMemo(() => {
    const out: Record<string, unknown> = {};
    for (const f of fields) {
      const ev = evaluated[f.key];
      if (ev && ev.dirty && !ev.invalid) out[f.key] = ev.value;
    }
    return out;
  }, [fields, evaluated]);

  const invalidFields = useMemo(
    () => fields.filter((f) => evaluated[f.key]?.invalid),
    [fields, evaluated],
  );
  const paramsDirtyCount = useMemo(
    () => fields.filter((f) => evaluated[f.key]?.dirty || evaluated[f.key]?.invalid).length,
    [fields, evaluated],
  );
  const paramsHasChange = paramsDirtyCount > 0 || materialChanged;

  // Reset validation/error banners when the user switches tabs.
  const switchTab = (next: CadTab) => {
    if (submitting) return;
    setTab(next);
    setFormError('');
    setAttempted(false);
  };

  const canApply = tab === 'params' ? paramsHasChange : scriptChanged;
  const applyDisabled = submitting || !canApply || !tid;

  const submitParams = async () => {
    setAttempted(true);
    setApiError('');
    if (!tid) {
      setApiError('缺少任务编号，无法应用修改');
      return;
    }
    if (invalidFields.length > 0) {
      setFormError(`请先修正标红的 ${invalidFields.length} 个字段后再应用`);
      return;
    }
    setFormError('');
    if (Object.keys(changedParams).length === 0 && !materialChanged) return;
    const req: EditRequest = { kind: 'cad', params: changedParams };
    if (materialChanged) req.material = material;
    setSubmitting(true);
    try {
      const res = await api.editTask(tid, req);
      if (!aliveRef.current) return;
      setSubmitting(false);
      onApplied(res);
      onCloseRef.current();
    } catch (err) {
      if (!aliveRef.current) return;
      setSubmitting(false);
      const msg = errorMessage(err);
      setApiError(msg);
      notify?.('error', `CAD 修改失败：${msg}`);
    }
  };

  const submitScript = async () => {
    setAttempted(true);
    setApiError('');
    if (!tid) {
      setApiError('缺少任务编号，无法应用修改');
      return;
    }
    if (scriptEmpty) {
      setFormError('脚本不能为空');
      return;
    }
    setFormError('');
    if (!scriptChanged) return;
    setSubmitting(true);
    try {
      const res = await api.editTask(tid, { kind: 'cad', script: scriptText });
      if (!aliveRef.current) return;
      setSubmitting(false);
      onApplied(res);
      onCloseRef.current();
    } catch (err) {
      if (!aliveRef.current) return;
      setSubmitting(false);
      const msg = errorMessage(err);
      setApiError(msg);
      notify?.('error', `脚本应用失败：${msg}`);
    }
  };

  const handleApply = () => {
    if (submitting) return;
    if (tab === 'params') void submitParams();
    else void submitScript();
  };

  if (typeof document === 'undefined') return null;

  const scriptLines = scriptText ? scriptText.split('\n').length : 0;

  return createPortal(
    <div
      className="modal-backdrop cad-editor-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose();
      }}
    >
      <div
        className="modal cad-editor-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="cad-editor-title"
        ref={modalRef}
        tabIndex={-1}
        onKeyDown={(e) => {
          if (e.key === ' ') e.stopPropagation();
        }}
      >
        <div className="modal-header cad-editor-head">
          <div className="modal-title-wrap">
            <div className="eyebrow">CAD 编辑 · 当前版本 {revision}</div>
            <div className="modal-title" id="cad-editor-title">
              <IconCube size={18} /> 编辑 CAD 模型
            </div>
          </div>
          {tid ? (
            <span className="badge badge-slate mono cad-editor-task" title={`任务 ${tid}`}>
              {tid}
            </span>
          ) : null}
          <button
            ref={closeRef}
            type="button"
            className="icon-btn modal-close"
            onClick={onClose}
            disabled={submitting}
            aria-label="关闭 CAD 编辑器"
            title="关闭 CAD 编辑器"
          >
            <IconX size={16} />
          </button>
        </div>

        <div className="settings-tabs cad-edit-tabs" role="tablist" aria-label="CAD 编辑模式">
          <button
            type="button"
            role="tab"
            id="cad-edit-tab-params"
            aria-selected={tab === 'params'}
            aria-controls="cad-edit-panel-params"
            className={`cad-edit-tab${tab === 'params' ? ' active' : ''}`}
            onClick={() => switchTab('params')}
            disabled={submitting}
            title="编辑建模参数与材料"
          >
            参数
            {paramsDirtyCount > 0 || materialChanged ? (
              <span className="cad-edit-tab-dot" aria-label="有未应用的修改" />
            ) : null}
          </button>
          <button
            type="button"
            role="tab"
            id="cad-edit-tab-script"
            aria-selected={tab === 'script'}
            aria-controls="cad-edit-panel-script"
            className={`cad-edit-tab${tab === 'script' ? ' active' : ''}`}
            onClick={() => switchTab('script')}
            disabled={submitting}
            title="直接编辑 build123d 脚本（高级）"
          >
            脚本（高级）
            {scriptChanged ? <span className="cad-edit-tab-dot" aria-label="有未应用的修改" /> : null}
          </button>
        </div>

        <div className="modal-body cad-edit-body">
          {tab === 'params' ? (
            <div
              className="cad-edit-panel"
              role="tabpanel"
              id="cad-edit-panel-params"
              aria-labelledby="cad-edit-tab-params"
            >
              <label className="field cad-material-field">
                <span className="field-label">
                  <span>材料</span>
                  <span className="field-label-note">
                    {materialChanged ? '已修改 · 原值 ' + (currentMaterialName || currentMaterialId || '自动识别') : '更换材料将重新计算重量并重建工程图'}
                  </span>
                </span>
                <select
                  className={`input cad-edit-material${materialChanged ? ' is-dirty' : ''}`}
                  value={material}
                  onChange={(e) => setMaterial(e.target.value)}
                  disabled={submitting}
                  aria-label="材料"
                  title="选择加工材料（自动识别：从描述中识别，缺省 45 钢）"
                >
                  {MATERIAL_OPTIONS.map((opt) => (
                    <option key={opt.id || 'auto'} value={opt.id}>
                      {opt.id ? `${opt.name} · ${opt.id}` : '自动识别（由描述推断）'}
                    </option>
                  ))}
                  {currentMaterialId && !materialKnown ? (
                    <option value={currentMaterialId}>
                      {currentMaterialName || currentMaterialId} · {currentMaterialId}
                    </option>
                  ) : null}
                </select>
              </label>

              {shapeValue !== undefined ? (
                <div className="cad-shape-row" title="形状由建模脚本决定，不能通过参数覆盖修改">
                  <span className="cad-field-key mono">shape</span>
                  <code className="cad-shape-val">{paramValueText(shapeValue)}</code>
                  <span className="cad-field-ro">只读 · 形状由脚本决定</span>
                </div>
              ) : null}

              {fields.length > 0 ? (
                <div className="cad-fields-grid">
                  {fields.map((f) => {
                    const ev = evaluated[f.key];
                    const val = values[f.key];
                    const dirty = !!ev?.dirty;
                    const showErr = !!ev?.invalid && (attempted || ev.rawChanged);
                    const inputId = `cad-param-${f.key}`;
                    return (
                      <div
                        key={f.key}
                        className={`cad-field cad-field-${f.kind}${f.wide ? ' is-wide' : ''}${dirty ? ' is-dirty' : ''}${showErr ? ' is-invalid' : ''}`}
                        data-field-key={f.key}
                      >
                        <label className="field-label cad-field-label" htmlFor={inputId}>
                          <span className="cad-field-key mono">{f.key}</span>
                          <span className="cad-field-meta">
                            {dirty ? <span className="cad-field-dirty">已修改</span> : null}
                            {f.kind !== 'boolean' ? (
                              <span className="cad-field-orig" title={`原值 ${paramValueText(f.orig)}`}>
                                原值 {paramValueText(f.orig)}
                              </span>
                            ) : null}
                          </span>
                        </label>

                        {f.kind === 'boolean' ? (
                          <label className="cad-check" htmlFor={inputId}>
                            <input
                              id={inputId}
                              type="checkbox"
                              data-param-key={f.key}
                              checked={val === true}
                              onChange={(e) =>
                                setValues((prev) => ({ ...prev, [f.key]: e.target.checked }))
                              }
                              disabled={submitting}
                            />
                            <span>{val === true ? 'true · 启用' : 'false · 关闭'}</span>
                          </label>
                        ) : f.kind === 'json' || f.wide ? (
                          <textarea
                            id={inputId}
                            className={`input cad-field-input cad-field-textarea mono${showErr ? ' is-invalid' : ''}`}
                            data-param-key={f.key}
                            rows={f.kind === 'json' ? Math.min(6, Math.max(2, String(val ?? '').split('\n').length)) : 2}
                            value={String(val ?? '')}
                            spellCheck={false}
                            onChange={(e) =>
                              setValues((prev) => ({ ...prev, [f.key]: e.target.value }))
                            }
                            disabled={submitting}
                            aria-invalid={showErr}
                          />
                        ) : (
                          <input
                            id={inputId}
                            className={`input cad-field-input${showErr ? ' is-invalid' : ''}`}
                            data-param-key={f.key}
                            type={f.kind === 'number' ? 'number' : 'text'}
                            step={f.kind === 'number' ? 'any' : undefined}
                            inputMode={f.kind === 'number' ? 'decimal' : undefined}
                            value={String(val ?? '')}
                            spellCheck={false}
                            onChange={(e) =>
                              setValues((prev) => ({ ...prev, [f.key]: e.target.value }))
                            }
                            disabled={submitting}
                            aria-invalid={showErr}
                          />
                        )}

                        {showErr && ev?.error ? (
                          <div className="cad-field-err" role="alert">
                            {ev.error}
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="placeholder-card cad-edit-empty">
                  当前模型没有可编辑的参数（PARAMS 为空），可在「脚本（高级）」中直接编辑建模脚本。
                </div>
              )}

              {assumptions.length > 0 ? (
                <div className="cad-assumptions" role="note" aria-label="建模假设（只读）">
                  <div className="assumptions-head">
                    <span>建模假设（只读）</span>
                    <span className="assumptions-count mono">{assumptions.length}</span>
                  </div>
                  <ul className="assumptions-list">
                    {assumptions.map((text, i) => (
                      <li key={i}>{text}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : (
            <div
              className="cad-edit-panel cad-edit-script-panel"
              role="tabpanel"
              id="cad-edit-panel-script"
              aria-labelledby="cad-edit-tab-script"
            >
              <div className="cad-script-head">
                <span className="field-label">build123d 脚本</span>
                <span className="cad-script-meta">
                  <span className="mono">{scriptLines} 行</span>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost cad-script-reset"
                    onClick={() => setScriptText(scriptOrig)}
                    disabled={submitting || !scriptChanged}
                    title="恢复为当前版本的脚本"
                  >
                    <IconRefresh size={12} /> 恢复当前脚本
                  </button>
                </span>
              </div>
              <textarea
                className={`cad-edit-script mono${attempted && scriptEmpty ? ' is-invalid' : ''}`}
                value={scriptText}
                spellCheck={false}
                wrap="off"
                onChange={(e) => setScriptText(e.target.value)}
                disabled={submitting}
                aria-label="build123d 脚本"
                aria-invalid={attempted && scriptEmpty}
              />
              <p className="field-help cad-script-help">
                直接修改 build123d 脚本（须保留 PARAMS 字典与导出逻辑）。脚本会先经过静态白名单检查，再在沙箱中重新建模、重建
                MBD/工程图并重跑 QA 门禁；校验或执行失败会返回具体错误并保留上一版本。
              </p>
            </div>
          )}

        </div>

        {submitting || apiError || formError ? (
          <div className="cad-edit-strip">
            {submitting ? (
              <div className="cad-edit-progress" role="status" aria-live="polite">
                <span className="spinner spinner-dark" />
                <span>正在重新建模并校验工程图…</span>
              </div>
            ) : apiError ? (
              <div className="cad-edit-error" role="alert" data-error-status="api">
                <div className="cad-edit-error-head">
                  <IconAlert size={13} /> 应用失败，已保留当前版本
                </div>
                <pre className="cad-edit-error-text">{apiError}</pre>
              </div>
            ) : (
              <div className="cad-edit-error is-form" role="alert" data-error-status="form">
                <div className="cad-edit-error-head">
                  <IconAlert size={13} /> {formError}
                </div>
              </div>
            )}
          </div>
        ) : null}

        <div className="modal-footer cad-edit-foot">
          <span className="cad-edit-note" title="事务性修改：失败时保留上一版本">
            将重写脚本中的 PARAMS 并在沙箱中重新建模、重建 MBD/工程图并重跑 QA 门禁；失败时保留上一版本。
          </span>
          <button
            type="button"
            className="btn btn-sm cad-edit-cancel"
            onClick={onClose}
            disabled={submitting}
          >
            取消
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm cad-edit-apply"
            onClick={handleApply}
            disabled={applyDisabled}
            title={
              tab === 'params'
                ? !paramsHasChange
                  ? '请先修改参数或材料'
                  : '应用修改并重新生成模型与工程图'
                : !scriptChanged
                  ? '脚本未修改'
                  : '应用脚本并重新生成模型与工程图'
            }
          >
            {submitting ? <span className="spinner spinner-sm" /> : null}
            {tab === 'params' ? '应用并重新生成' : '应用脚本并重新生成'}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
