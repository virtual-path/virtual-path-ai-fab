// Reference-image attachment helpers: validation, reading as data URL,
// vision-capability mapping (POST /api/vision/check) and the generate gate.
import type { VisionCheckResponse } from './types';

export const IMAGE_MIME_TYPES = ['image/png', 'image/jpeg', 'image/webp'] as const;
export const IMAGE_ACCEPT = IMAGE_MIME_TYPES.join(',');
/** Backend hard limit for reference images (8 MB). */
export const MAX_IMAGE_BYTES = 8 * 1024 * 1024;

export type AttachmentStatus = 'idle' | 'checking' | 'ok' | 'unsupported' | 'unknown' | 'error';

export interface ImageAttachment {
  /** `data:image/(png|jpeg|webp);base64,...` */
  dataUrl: string;
  name: string;
  mime: string;
  bytes: number;
  width?: number;
  height?: number;
  /** Vision-check lifecycle for this attachment. */
  status: AttachmentStatus;
  /** Last successful vision-check payload (when the endpoint answered). */
  vision?: VisionCheckResponse;
  /** Reason / error text shown when the status is not ok. */
  reason?: string;
}

export interface AttachmentReadResult {
  dataUrl: string;
  name: string;
  mime: string;
  bytes: number;
  width?: number;
  height?: number;
}

/** "820 KB" / "1.4 MB" / "96 B" */
export function formatImageBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${Math.round(bytes)} B`;
}

function mimeFromName(name: string): string {
  const lower = (name || '').toLowerCase();
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  if (lower.endsWith('.webp')) return 'image/webp';
  return '';
}

/** Effective MIME of a picked/dropped/pasted file (falls back to its extension). */
export function imageMimeOf(file: { name?: string; type?: string }): string {
  const type = (file.type || '').toLowerCase();
  if ((IMAGE_MIME_TYPES as readonly string[]).includes(type)) return type;
  return mimeFromName(file.name || '');
}

/** Returns a human-readable error for an invalid reference image, or null when acceptable. */
export function validateImageFile(file: { name?: string; type?: string; size?: number }): string | null {
  const mime = imageMimeOf(file);
  if (!mime) return '仅支持 PNG / JPEG / WebP 图片';
  const size = typeof file.size === 'number' ? file.size : 0;
  if (size > MAX_IMAGE_BYTES) return `图片过大（${formatImageBytes(size)}），最大支持 8 MB`;
  if (size <= 0) return '图片文件为空，请重新选择';
  return null;
}

/** First file of a drop / paste payload (image files preferred). */
export function pickImageFile(files: ArrayLike<File> | null | undefined): File | null {
  if (!files) return null;
  const list = Array.from(files);
  if (list.length === 0) return null;
  return list.find((f) => imageMimeOf(f) !== '') ?? list[0] ?? null;
}

/** Read a File as a data URL and probe its natural dimensions (best effort). */
export function readImageFile(file: File): Promise<AttachmentReadResult> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('读取图片失败，请重试'));
    reader.onload = () => {
      const raw = typeof reader.result === 'string' ? reader.result : '';
      if (!raw.startsWith('data:')) {
        reject(new Error('无法读取图片内容'));
        return;
      }
      const mime = imageMimeOf(file);
      // Normalise the data URL media type when the browser reported an empty type.
      const dataUrl = mime ? raw.replace(/^data:[^;,]*/, `data:${mime}`) : raw;
      const name = file.name || `reference.${mime === 'image/jpeg' ? 'jpg' : mime === 'image/webp' ? 'webp' : 'png'}`;
      let settled = false;
      const finish = (width?: number, height?: number) => {
        if (settled) return;
        settled = true;
        resolve({
          dataUrl,
          name,
          mime: mime || 'image/png',
          bytes: typeof file.size === 'number' && file.size > 0 ? file.size : Math.max(0, Math.round((dataUrl.length - dataUrl.indexOf(',') - 1) * 0.75)),
          width,
          height,
        });
      };
      if (typeof Image === 'undefined') {
        finish();
        return;
      }
      const probe = new Image();
      probe.onload = () => finish(probe.naturalWidth || undefined, probe.naturalHeight || undefined);
      probe.onerror = () => finish();
      probe.src = dataUrl;
      // Never let a slow decode block attaching the image.
      window.setTimeout(() => finish(), 1500);
    };
    reader.readAsDataURL(file);
  });
}

export interface VisionOutcome {
  status: AttachmentStatus;
  reason?: string;
}

/** Map POST /api/vision/check into the attachment status. */
export function mapVisionResult(res: VisionCheckResponse): VisionOutcome {
  const reason = typeof res.reason === 'string' && res.reason.trim() ? res.reason.trim() : '';
  if (res.supported === true) return { status: 'ok' };
  if (res.supported === false) return { status: 'unsupported', reason: reason || '当前模型不支持图片输入' };
  const mode = (res.mode || '').toLowerCase();
  const fallback =
    mode === 'cache'
      ? '当前为离线兜底模式（cache），无法验证视觉能力'
      : res.configured === false
        ? 'LLM 尚未配置，无法验证视觉能力'
        : '无法确认当前模型的视觉能力';
  return { status: 'unknown', reason: reason || fallback };
}

export const VISION_STATUS_TEXT: Record<AttachmentStatus, string> = {
  idle: '等待视觉检查…',
  checking: '视觉检查中…',
  ok: '视觉支持 ✓',
  unsupported: '不支持图片输入',
  unknown: '无法确认视觉能力',
  error: '无法确认视觉能力',
};

export interface AttachmentGate {
  ok: boolean;
  kind: 'info' | 'error';
  message: string;
}

/**
 * Gate before any generate request: an attached image may only be sent when
 * the vision probe passed for the current model/mode. Text-only sends (no
 * attachment) always pass.
 */
export function attachmentGate(att: ImageAttachment | null): AttachmentGate {
  if (!att) return { ok: true, kind: 'info', message: '' };
  if (att.status === 'checking' || att.status === 'idle') {
    return { ok: false, kind: 'info', message: '正在检查模型视觉能力，请稍候…' };
  }
  const mode = (att.vision?.mode || '').toLowerCase();
  if (att.status === 'ok' && att.vision?.supported === true) {
    if (mode === 'cache') {
      return {
        ok: false,
        kind: 'error',
        message:
          '当前为离线兜底模式（cache），无法按图片生成：请在设置 → 模型中切到自动/实时模式并配置支持视觉的模型，或移除参考图后按文字生成。',
      };
    }
    if (att.vision.configured === false) {
      return {
        ok: false,
        kind: 'error',
        message: 'LLM 尚未配置，无法按图片生成：请先在设置 → 模型中完成配置，或移除参考图。',
      };
    }
    return { ok: true, kind: 'info', message: '' };
  }
  const reason = (att.reason || att.vision?.reason || '').trim();
  if (att.status === 'unsupported') {
    return {
      ok: false,
      kind: 'error',
      message: `当前模型不支持图片输入，无法按图片生成${reason ? `（${reason}）` : ''}。请移除参考图，或在设置 → 模型中切换支持视觉的模型。`,
    };
  }
  return {
    ok: false,
    kind: 'error',
    message: `无法确认当前模型的视觉能力，暂不能按图片生成${reason ? `：${reason}` : ''}。请在设置 → 模型中配置支持视觉的模型，或移除参考图。`,
  };
}

/** Warning line under the chip ('' when ok / checking). */
export function attachmentWarning(att: ImageAttachment): string {
  if (att.status === 'unsupported') {
    return att.reason || att.vision?.reason || '当前模型不支持图片输入，请切换支持视觉的模型或移除参考图。';
  }
  if (att.status === 'unknown' || att.status === 'error') {
    return (
      att.reason ||
      att.vision?.reason ||
      '无法确认视觉能力：请检查 LLM 配置（需自动/实时模式并配置支持视觉的模型），或重新检查。'
    );
  }
  return '';
}

/** Tooltip for the vision chip: model / mode / latency / reason details. */
export function visionTooltip(att: ImageAttachment): string {
  const v = att.vision;
  const parts: string[] = [];
  if (v?.model) parts.push(`模型：${v.model}`);
  if (v?.mode) parts.push(`模式：${v.mode}`);
  if (typeof v?.latency_ms === 'number' && Number.isFinite(v.latency_ms)) {
    parts.push(`耗时 ${Math.round(v.latency_ms)} ms`);
  }
  if (v?.cached) parts.push('缓存结果');
  if (v?.configured === false) parts.push('未配置');
  const reason = att.reason || v?.reason || '';
  if (reason) parts.push(reason);
  return parts.filter(Boolean).join(' · ') || VISION_STATUS_TEXT[att.status];
}
