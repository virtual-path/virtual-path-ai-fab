// Shared accessible modal primitive. Renders through a portal to <body> so a
// dialog opened from a scrolling card is never clipped, handles backdrop click,
// Esc for the topmost modal only, ref-counted body scroll lock, focus restore,
// and the common header (eyebrow / title / extra badge / close button) + footer.
import { useEffect, useRef, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import IconButton from './IconButton';

export interface ModalProps {
  onClose: () => void;
  /** While true, Esc / backdrop / close button are inert (e.g. submitting). */
  closeDisabled?: boolean;
  /** Extra classes on `.modal-backdrop` (e.g. `drawing-backdrop`, `drawer`). */
  backdropClassName?: string;
  /** Extra classes on `.modal` (e.g. `drawing-modal has-meta`). */
  className?: string;
  /** id of the visible title element (`aria-labelledby`). */
  labelledBy?: string;
  /** `aria-label` when no visible title is referenced. */
  ariaLabel?: string;
  eyebrow?: ReactNode;
  /** Title content (rendered inside `.modal-title` with `titleId`). */
  title?: ReactNode;
  titleIcon?: ReactNode;
  titleId?: string;
  headerClassName?: string;
  /** Extra header content placed before the close button (e.g. task badge). */
  headerExtra?: ReactNode;
  /** Accessible label / tooltip of the close button (default `关闭`). */
  closeLabel?: string;
  closeTitle?: string;
  closeRef?: RefObject<HTMLButtonElement | null>;
  dialogRef?: RefObject<HTMLDivElement | null>;
  /** `close` (default) focuses the close button; `dialog` focuses the dialog box. */
  initialFocus?: 'close' | 'dialog';
  /** Footer content rendered inside `.modal-footer` (+ `footerClassName`). */
  footer?: ReactNode;
  footerClassName?: string;
  children: ReactNode;
}

/** Open-modal stack: only the topmost modal reacts to Esc. */
const modalStack: symbol[] = [];
let scrollLocks = 0;
let savedBodyOverflow = '';

function IconCloseGlyph() {
  return (
    <svg
      width={16}
      height={16}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M6 6l12 12M18 6 6 18" />
    </svg>
  );
}

export default function Modal({
  onClose,
  closeDisabled = false,
  backdropClassName,
  className,
  labelledBy,
  ariaLabel,
  eyebrow,
  title,
  titleIcon,
  titleId,
  headerClassName,
  headerExtra,
  closeLabel = '关闭',
  closeTitle,
  closeRef,
  dialogRef,
  initialFocus = 'close',
  footer,
  footerClassName,
  children,
}: ModalProps) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const closeDisabledRef = useRef(closeDisabled);
  closeDisabledRef.current = closeDisabled;
  const localCloseRef = useRef<HTMLButtonElement | null>(null);
  const localDialogRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const token = Symbol('modal');
    modalStack.push(token);
    if (scrollLocks === 0) {
      savedBodyOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';
    }
    scrollLocks += 1;
    const prevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const timer = window.setTimeout(() => {
      if (initialFocus === 'dialog') (dialogRef?.current ?? localDialogRef.current)?.focus();
      else (closeRef?.current ?? localCloseRef.current)?.focus();
    }, 0);

    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.repeat) return;
      if (modalStack[modalStack.length - 1] !== token) return;
      e.preventDefault();
      e.stopPropagation();
      if (!closeDisabledRef.current) onCloseRef.current();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('keydown', onKey);
      const idx = modalStack.lastIndexOf(token);
      if (idx >= 0) modalStack.splice(idx, 1);
      scrollLocks = Math.max(0, scrollLocks - 1);
      if (scrollLocks === 0) document.body.style.overflow = savedBodyOverflow;
      if (prevFocus && document.contains(prevFocus)) prevFocus.focus();
    };
    // Mount/unmount only: callbacks are read through refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (typeof document === 'undefined') return null;

  const hasHeader = eyebrow !== undefined || title !== undefined;
  const dialogClass = `modal${className ? ` ${className}` : ''}`;
  const backdropClass = `modal-backdrop${backdropClassName ? ` ${backdropClassName}` : ''}`;

  return createPortal(
    <div
      className={backdropClass}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !closeDisabledRef.current) onCloseRef.current();
      }}
    >
      <div
        ref={(node) => {
          localDialogRef.current = node;
          if (dialogRef) dialogRef.current = node;
        }}
        className={dialogClass}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
        aria-label={ariaLabel}
        tabIndex={-1}
        onKeyDown={(e) => {
          // Keep Space inside a dialog from reaching the app-wide playback shortcut.
          if (e.key === ' ') e.stopPropagation();
        }}
      >
        {hasHeader ? (
          <div className={`modal-header${headerClassName ? ` ${headerClassName}` : ''}`}>
            <div className="modal-title-wrap">
              {eyebrow !== undefined ? <div className="eyebrow">{eyebrow}</div> : null}
              {title !== undefined ? (
                <div className="modal-title" id={titleId}>
                  {titleIcon}
                  {title}
                </div>
              ) : null}
            </div>
            {headerExtra}
            <IconButton
              ref={(node) => {
                localCloseRef.current = node;
                if (closeRef) closeRef.current = node;
              }}
              className="modal-close"
              label={closeLabel}
              title={closeTitle ?? closeLabel}
              icon={<IconCloseGlyph />}
              onClick={() => {
                if (!closeDisabledRef.current) onCloseRef.current();
              }}
              disabled={closeDisabled}
            />
          </div>
        ) : null}
        {children}
        {footer !== undefined ? (
          <div className={`modal-footer${footerClassName ? ` ${footerClassName}` : ''}`}>{footer}</div>
        ) : null}
      </div>
    </div>,
    document.body,
  );
}
