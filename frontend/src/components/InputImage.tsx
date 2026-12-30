// Reference image ("参考图") thumbnail shown on generation result cards and in
// the 记录 tab whenever the backend stored an input image for the task.
// Clicking opens an in-app preview dialog (no new browser tab).
import { useState } from 'react';
import { fileUrl } from '../api/client';
import type { GenerateResponse } from '../types';
import { formatImageBytes } from '../vision';
import { IconImage } from './workbenchIcons';
import { Modal } from './ui';

export interface InputImageProps {
  gen: GenerateResponse;
  /** Extra class appended after `.chat-input-image`. */
  className?: string;
}

export default function InputImage({ gen, className }: InputImageProps) {
  const [open, setOpen] = useState(false);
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
  const metaText = facts.length > 0 ? facts.join(' · ') : '已按参考图生成';

  return (
    <>
      <button
        type="button"
        className={`chat-input-image${className ? ` ${className}` : ''}`}
        onClick={() => setOpen(true)}
        title="在应用内查看输入参考图"
        aria-label="查看输入参考图"
        aria-haspopup="dialog"
      >
        <span className="chat-input-image-label">
          <IconImage size={12} /> 参考图
        </span>
        <span className="chat-input-image-thumb">
          <img src={href} alt="输入参考图缩略图" loading="lazy" />
        </span>
        <span className="chat-input-image-meta" title={metaText}>
          {metaText}
        </span>
      </button>
      {open ? (
        <Modal
          onClose={() => setOpen(false)}
          className="image-preview-modal"
          labelledBy="image-preview-title"
          eyebrow="REFERENCE IMAGE"
          title="输入参考图"
          titleId="image-preview-title"
          titleIcon={<IconImage size={17} />}
          closeLabel="关闭参考图"
          footer={
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setOpen(false)}>
              关闭
            </button>
          }
        >
          <div className="image-preview-body">
            <img className="image-preview-img" src={href} alt={`输入参考图 ${metaText}`} />
            <div className="image-preview-meta mono">{metaText}</div>
          </div>
        </Modal>
      ) : null}
    </>
  );
}
