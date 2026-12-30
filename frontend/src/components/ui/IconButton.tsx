// Icon-only button with an accessible label (`aria-label` + tooltip) used for
// modal close buttons, image attachment actions and other compact controls.
import type { ComponentPropsWithRef, ReactNode } from 'react';

export interface IconButtonProps extends Omit<ComponentPropsWithRef<'button'>, 'children' | 'aria-label'> {
  /** Accessible label (also the default tooltip). */
  label: string;
  icon: ReactNode;
  title?: string;
  /** Extra class names appended after `.icon-btn`. */
  className?: string;
}

export default function IconButton({ label, icon, title, className, type = 'button', ...rest }: IconButtonProps) {
  return (
    <button
      type={type}
      className={`icon-btn${className ? ` ${className}` : ''}`}
      aria-label={label}
      title={title ?? label}
      {...rest}
    >
      {icon}
    </button>
  );
}
