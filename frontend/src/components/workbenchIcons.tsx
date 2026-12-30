// Workbench chrome icons (fold chevrons, fullscreen brackets, dock chat glyph).
// Kept in a separate module from the shared brand/icon set so layout work does
// not collide with brand asset updates in `icons.tsx`.
import type { ReactNode, SVGProps } from 'react';

export interface WorkbenchIconProps extends Omit<SVGProps<SVGSVGElement>, 'children'> {
  size?: number;
}

function makeIcon(children: ReactNode) {
  return function Icon({ size = 16, ...rest }: WorkbenchIconProps) {
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth={1.8}
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
        {...rest}
      >
        {children}
      </svg>
    );
  };
}

export const IconChevronUp = makeIcon(<path d="m6 15 6-6 6 6" />);

// Expand / fullscreen: four corner brackets opening outward.
export const IconMaximize = makeIcon(
  <>
    <path d="M9 4H4v5" />
    <path d="M15 4h5v5" />
    <path d="M15 20h5v-5" />
    <path d="M9 20H4v-5" />
  </>,
);

// Collapse / exit fullscreen: four corner brackets folding inward.
export const IconMinimize = makeIcon(
  <>
    <path d="M4 9h5V4" />
    <path d="M20 9h-5V4" />
    <path d="M20 15h-5v5" />
    <path d="M4 15h5v5" />
  </>,
);

export const IconMessage = makeIcon(
  <path d="M20 14.5a2.5 2.5 0 0 1-2.5 2.5H9l-5 3.5V6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v8Z" />,
);

export const IconSun = makeIcon(
  <>
    <circle cx="12" cy="12" r="4" />
    <path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M18.7 5.3l-1.6 1.6M6.9 17.1l-1.6 1.6" />
  </>,
);

export const IconMoon = makeIcon(
  <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5Z" />,
);

export const IconImage = makeIcon(
  <>
    <rect x="3" y="4" width="18" height="16" rx="2.6" />
    <circle cx="8.6" cy="9.4" r="1.6" />
    <path d="m3.6 17 4.9-4.6a1.6 1.6 0 0 1 2.2 0l3.1 2.9 1.9-1.7a1.6 1.6 0 0 1 2.1 0l3 2.7" />
  </>,
);

export const IconImagePlus = makeIcon(
  <>
    <path d="M20.5 12.5V6.6A2.6 2.6 0 0 0 17.9 4H5.6A2.6 2.6 0 0 0 3 6.6v10.8A2.6 2.6 0 0 0 5.6 20h7.4" />
    <circle cx="8.6" cy="9.4" r="1.5" />
    <path d="m3.5 16.6 4.2-3.9a1.5 1.5 0 0 1 2 0l2.9 2.7" />
    <path d="M18.5 15.5v5M16 18h5" />
  </>,
);

// Export: tray with an upward arrow (native export into the exports folder).
export const IconExport = makeIcon(
  <>
    <path d="M12 15V3.5" />
    <path d="m7.5 8 4.5-4.5L16.5 8" />
    <path d="M4.5 14.5v3.2A2.3 2.3 0 0 0 6.8 20h10.4a2.3 2.3 0 0 0 2.3-2.3v-3.2" />
  </>,
);

export const IconFolderOpen = makeIcon(
  <path d="M3 8.5V6.8A2.3 2.3 0 0 1 5.3 4.5h3.9l2 2.1h7.5A2.3 2.3 0 0 1 21 8.9V10M3.4 10h18.2l-1.8 7.7a2 2 0 0 1-2 1.6H5.2a2 2 0 0 1-2-1.6L3.4 10Z" />,
);
