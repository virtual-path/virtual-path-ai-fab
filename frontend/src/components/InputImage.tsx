// Reference image ("参考图") thumbnail + link shown on generation result cards
// and in the 记录 tab whenever the backend stored an input image for the task.
import { fileUrl } from '../api/client';
import type { GenerateResponse } from '../types';
import { formatImageBytes } from '../vision';
import { IconImage } from './workbenchIcons';

export interface InputImageProps {
  gen: GenerateResponse;
  /** Extra class appended after `.chat-input-image`. */
  className?: string;
}

export default function InputImage({ gen, className }: InputImageProps) {
  const raw = typeof gen.input_image_url === 'string' ? gen.input_image_url.trim() : '';
  if (!raw) return null;
  const href = fileUrl(raw);
  const meta = gen.input_image && typeof gen.input_image === 'object' ? gen.input_image : null;
  const facts = [
    typeof meta?.name === 'string' && meta.name.trim() ? meta.name.trim() : '',
    typeof meta?.bytes === 'number' && Number.isFinite(meta.bytes) && meta.bytes > 0
      ? formatImageBytes(meta.bytes)
      : '',
    typeof meta?.width === 'number' &&
    typeof meta?.height === 'number' &&
    meta.width > 0 &&
    meta.height > 0
      ? `${Math.round(meta.width)}×${Math.round(meta.height)}`
      : '',
  ].filter(Boolean);
  return (
    <a
      className={`chat-input-image${className ? ` ${className}` : ''}`}
      href={href}
      target="_blank"
      rel="noreferrer"
      title="查看本次生成使用的输入参考图"
      aria-label="输入参考图"
    >
      <span className="chat-input-image-label">
        <IconImage size={12} /> 参考图
      </span>
      <span className="chat-input-image-thumb">
        <img src={href} alt="输入参考图缩略图" loading="lazy" />
      </span>
      {facts.length > 0 ? (
        <span className="chat-input-image-meta" title={facts.join(' · ')}>
          {facts.join(' · ')}
        </span>
      ) : (
        <span className="chat-input-image-meta">已按参考图生成</span>
      )}
    </a>
  );
}
