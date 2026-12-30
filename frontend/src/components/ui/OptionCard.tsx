// Selectable card used for radio-like choices (theme cards, render-quality
// options): a single button with aria-checked / aria-pressed and the shared
// `is-active` state class.
import type { ReactNode } from 'react';

export interface OptionCardProps {
  active: boolean;
  onSelect: () => void;
  /** Extra class names (e.g. `theme-option theme-option-light`). */
  className?: string;
  title?: string;
  disabled?: boolean;
  /** `radio` (default) or `button` semantics. */
  role?: 'radio' | 'button';
  /** Data attributes forwarded to the button, e.g. { 'data-theme-option': 'dark' }. */
  dataAttrs?: Record<string, string | undefined>;
  children: ReactNode;
}

export default function OptionCard({
  active,
  onSelect,
  className,
  title,
  disabled,
  role = 'radio',
  dataAttrs,
  children,
}: OptionCardProps) {
  const cls = `${className ?? ''}${active ? ' is-active' : ''}`.trim();
  return (
    <button
      type="button"
      role={role === 'radio' ? 'radio' : undefined}
      aria-checked={role === 'radio' ? active : undefined}
      aria-pressed={active}
      className={cls}
      onClick={onSelect}
      title={title}
      disabled={disabled}
      {...dataAttrs}
    >
      {children}
    </button>
  );
}
