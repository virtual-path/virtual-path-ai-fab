// Accessible switch row (label + description + sliding toggle) used by the
// Settings → 外观 display options.
import { useId } from 'react';

export interface SwitchRowProps {
  /** Stable id (used for the input id `pref-switch-<id>`). */
  id: string;
  label: string;
  description?: string;
  checked: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
  title?: string;
}

export default function SwitchRow({ id, label, description, checked, onChange, disabled, title }: SwitchRowProps) {
  const autoId = useId();
  const inputId = id ? `pref-switch-${id}` : autoId;
  return (
    <label
      className={`pref-switch${checked ? ' is-on' : ''}${disabled ? ' is-disabled' : ''}`}
      htmlFor={inputId}
      title={title ?? description}
    >
      <span className="pref-switch-text">
        <span className="pref-switch-label">{label}</span>
        {description ? <span className="pref-switch-desc">{description}</span> : null}
      </span>
      <input
        id={inputId}
        type="checkbox"
        className="switch-input"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
        aria-label={label}
      />
      <span className="switch-track" aria-hidden="true">
        <span className="switch-thumb" />
      </span>
    </label>
  );
}
