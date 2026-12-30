// Reusable collapsible <details> block styled as the `.script` glass card
// (chevron + summary + muted meta). Used for params, scripts, attempts,
// revision history and report parameters across chat / record / report views.
import type { ReactNode } from 'react';
import { IconChevronRight } from '../icons';

export interface DisclosureProps {
  /** Summary label (e.g. `参数`, `build123d 脚本`). */
  summary: ReactNode;
  /** Muted count/hint after the label (e.g. `（11 项）`). */
  meta?: ReactNode;
  /** Extra classes appended to `.script` (e.g. `chat-script chat-params-details`). */
  className?: string;
  /** Tooltip on the summary row. */
  title?: string;
  defaultOpen?: boolean;
  children: ReactNode;
}

export default function Disclosure({ summary, meta, className, title, defaultOpen, children }: DisclosureProps) {
  return (
    <details className={`script${className ? ` ${className}` : ''}`} open={defaultOpen || undefined}>
      <summary title={title}>
        <IconChevronRight size={13} className="chev" />
        <span>{summary}</span>
        {meta !== undefined ? <span className="muted">{meta}</span> : null}
      </summary>
      {children}
    </details>
  );
}
