// Inline SVG icon set (stroke-based, inherits currentColor). No external assets.
import type { ReactNode, SVGProps } from 'react'

export interface IconProps extends Omit<SVGProps<SVGSVGElement>, 'children'> {
  size?: number
}

function makeIcon(children: ReactNode) {
  return function Icon({ size = 16, ...rest }: IconProps) {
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
    )
  }
}

export const IconCube = makeIcon(
  <>
    <path d="M12 2.5 21 7v10l-9 4.5L3 17V7l9-4.5Z" />
    <path d="M3 7l9 4.5L21 7" />
    <path d="M12 11.5v10" />
  </>
)

export const IconSparkles = makeIcon(
  <>
    <path d="M11 3l1.7 4.4L17 9l-4.3 1.6L11 15l-1.7-4.4L5 9l4.3-1.6L11 3Z" />
    <path d="M18.5 14l.9 2.2 2.1.8-2.1.8-.9 2.2-.9-2.2-2.1-.8 2.1-.8.9-2.2Z" />
    <path d="M5 15.5l.6 1.5 1.4.5-1.4.5L5 19.5l-.6-1.5L3 17.5l1.4-.5.6-1.5Z" />
  </>
)

export const IconRoute = makeIcon(
  <>
    <rect x="3" y="3" width="7" height="7" rx="1.6" />
    <rect x="14" y="14" width="7" height="7" rx="1.6" />
    <path d="M10 6.5h4.5a3 3 0 0 1 3 3V14" />
    <path d="M6.5 10v4.5a3 3 0 0 0 3 3H14" />
  </>
)

export const IconPlay = makeIcon(
  <path d="M7.5 4.5v15l11.5-7.5L7.5 4.5Z" fill="currentColor" stroke="none" />
)

export const IconPause = makeIcon(
  <>
    <rect x="6" y="4.5" width="4" height="15" rx="1.2" fill="currentColor" stroke="none" />
    <rect x="14" y="4.5" width="4" height="15" rx="1.2" fill="currentColor" stroke="none" />
  </>
)

export const IconFileText = makeIcon(
  <>
    <path d="M14 2.5H7a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7.5l-5-5Z" />
    <path d="M14 2.5v5h5" />
    <path d="M9 13h6M9 17h6M9 9h2" />
  </>
)

export const IconSettings = makeIcon(
  <>
    <path d="M4 6h9M18 6h2M4 12h3M12 12h8M4 18h11M20 18h0" />
    <circle cx="15.5" cy="6" r="2" />
    <circle cx="9.5" cy="12" r="2" />
    <circle cx="17.5" cy="18" r="2" />
  </>
)

export const IconX = makeIcon(<path d="M6 6l12 12M18 6 6 18" />)

export const IconCheck = makeIcon(<path d="M4.5 12.5l5 5 10-11" />)

export const IconAlert = makeIcon(
  <>
    <path d="M12 3.5 22 20H2L12 3.5Z" />
    <path d="M12 9.5v5" />
    <circle cx="12" cy="17" r="0.7" fill="currentColor" stroke="none" />
  </>
)

export const IconCopy = makeIcon(
  <>
    <rect x="9" y="9" width="11" height="11" rx="2" />
    <path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" />
  </>
)

export const IconExternal = makeIcon(
  <>
    <path d="M14 4h6v6" />
    <path d="M20 4 11 13" />
    <path d="M19 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h4" />
  </>
)

export const IconDownload = makeIcon(
  <>
    <path d="M12 4v11" />
    <path d="m7.5 10.5 4.5 4.5 4.5-4.5" />
    <path d="M5 19.5h14" />
  </>
)

export const IconRefresh = makeIcon(
  <>
    <path d="M20 11a8 8 0 0 0-14.5-4.5L4 8" />
    <path d="M4 4v4h4" />
    <path d="M4 13a8 8 0 0 0 14.5 4.5L20 16" />
    <path d="M20 20v-4h-4" />
  </>
)

export const IconChevronDown = makeIcon(<path d="m6 9 6 6 6-6" />)

export const IconChevronRight = makeIcon(<path d="m9 6 6 6-6 6" />)

export const IconBolt = makeIcon(<path d="M13 2.5 4.5 13.5H11L10 21.5l8.5-11H12L13 2.5Z" />)

export const IconFactory = makeIcon(
  <>
    <path d="M3 20V10l5 3V10l5 3V6l8 4v10H3Z" />
    <path d="M7 20v-3h2v3M12 20v-3h2v3M17 20v-3h2v3" />
  </>
)

export const IconClock = makeIcon(
  <>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7v5l3.5 2" />
  </>
)

export const IconGauge = makeIcon(
  <>
    <path d="M4 18a9 9 0 1 1 16 0" />
    <path d="m12 14 4-5" />
    <circle cx="12" cy="15" r="1.5" />
  </>
)

export const IconFlame = makeIcon(
  <path d="M12 3c1 3.5 5 5 5 10a5 5 0 0 1-10 0c0-2 1-3 2-4 .5 1.5 1.5 2 2 2 0-3-1-5 1-8Z" />
)

export const IconLayers = makeIcon(
  <>
    <path d="m12 3 9 5-9 5-9-5 9-5Z" />
    <path d="m3 13 9 5 9-5" />
  </>
)

export const IconChart = makeIcon(<path d="M4 20v-7M10 20V5M16 20v-9M22 20H2" />)

export const IconMill = makeIcon(
  <>
    <circle cx="12" cy="9" r="3.6" />
    <path d="M12 5.4V2.5M12 15.4V20M8.4 9H2.5M21.5 9h-5.9M9.5 6.5 7.3 4.3M14.5 6.5l2.2-2.2M9.5 11.5l-2.2 2.2M14.5 11.5l2.2 2.2" />
  </>
)

export const IconDrill = makeIcon(
  <>
    <rect x="9" y="2.5" width="6" height="5" rx="1" />
    <path d="M10 7.5h4v9l-2 4.5-2-4.5v-9Z" />
    <path d="M10 11h4M10 14.5h4" />
  </>
)

// Lathe / turning: stepped workpiece between centers with a cutting tool.
export const IconLathe = makeIcon(
  <>
    <path d="M2.5 12h2.5M19 12h2.5" />
    <rect x="5" y="8.5" width="4.4" height="7" rx="1" />
    <rect x="9.4" y="9.5" width="4.6" height="5" rx="1" />
    <path d="M14 12h5" />
    <path d="m13.2 16 4.4-2.3 1.5 2.3-4.4 2.3Z" />
  </>
)

// Boring: outer bore wall, inner bore and crosshair ticks.
export const IconBore = makeIcon(
  <>
    <circle cx="12" cy="12" r="7.8" />
    <circle cx="12" cy="12" r="3.1" />
    <path d="M12 2v2.2M12 19.8V22M2 12h2.2M19.8 12H22" />
  </>
)

// Sawing: toothed blade.
export const IconSaw = makeIcon(
  <>
    <circle cx="12" cy="12" r="4" />
    <circle cx="12" cy="12" r="1.2" />
    <path d="M12 3v2.4M12 18.6V21M3 12h2.4M18.6 12H21M5.6 5.6 7.3 7.3M16.7 16.7l1.7 1.7M18.4 5.6 16.7 7.3M7.3 16.7l-1.7 1.7" />
  </>
)

// Machine tool (enclosure + spindle) used for equipment chips.
export const IconMachine = makeIcon(
  <>
    <path d="M3 20h18" />
    <rect x="4" y="11" width="16" height="6.2" rx="1.4" />
    <path d="M7.5 11V6.2A1.7 1.7 0 0 1 9.2 4.5h5.6a1.7 1.7 0 0 1 1.7 1.7V11" />
    <path d="M12 7.2V10" />
    <path d="M6 20v-2.8M18 20v-2.8" />
  </>
)

// Engineering drawing sheet: views + title block lines.
export const IconDrawing = makeIcon(
  <>
    <rect x="3" y="3.5" width="18" height="17" rx="2.2" />
    <circle cx="9.6" cy="10.2" r="2.8" />
    <path d="M14.5 8h3.5M14.5 12.2h3.5M6.5 17h11" />
  </>
)

export const IconEye = makeIcon(
  <>
    <path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z" />
    <circle cx="12" cy="12" r="3" />
  </>
)

export const IconCog = makeIcon(
  <>
    <circle cx="12" cy="12" r="3.2" />
    <path d="M12 2.5v2.8M12 18.7v2.8M2.5 12h2.8M18.7 12h2.8M5.3 5.3l2 2M16.7 16.7l2 2M18.7 5.3l-2 2M7.3 16.7l-2 2" />
  </>
)

export const IconInfo = makeIcon(
  <>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 11v5" />
    <circle cx="12" cy="8" r="0.8" fill="currentColor" stroke="none" />
  </>
)

export const IconArrowRight = makeIcon(
  <>
    <path d="M4 12h16" />
    <path d="m14 6 6 6-6 6" />
  </>
)

export const IconArrowUpRight = makeIcon(
  <>
    <path d="M7 17 17 7" />
    <path d="M8.5 7H17v8.5" />
  </>
)

export const IconPlus = makeIcon(<path d="M12 5v14M5 12h14" />)

export const IconChevronLeft = makeIcon(<path d="m14.5 6-6 6 6 6" />)

export const IconMenu = makeIcon(<path d="M4 7h16M4 12h16M4 17h16" />)

export const IconPanelLeft = makeIcon(
  <>
    <rect x="3" y="4" width="18" height="16" rx="2.6" />
    <path d="M9.5 4v16" />
  </>
)

export const IconHistory = makeIcon(
  <>
    <path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5" />
    <path d="M3.5 4.5v4h4" />
    <path d="M12 7.5V12l3 1.8" />
  </>
)

export const IconTrash = makeIcon(
  <>
    <path d="M4 7h16" />
    <path d="M9.5 7V4.5h5V7" />
    <path d="M6.5 7l1 12.4a1 1 0 0 0 1 .9h7a1 1 0 0 0 1-.9L17.5 7" />
    <path d="M10 11v5.5M14 11v5.5" />
  </>
)

export const IconFolder = makeIcon(
  <path d="M3 7a2 2 0 0 1 2-2h4l2 2.2h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z" />
)

export const IconUpload = makeIcon(
  <>
    <path d="M12 15V4" />
    <path d="m7.5 8.5 4.5-4.5 4.5 4.5" />
    <path d="M5 19.5h14" />
  </>
)

// --- Window chrome glyphs (slim 16px grid for the custom title bar) ----------

function makeWindowIcon(children: ReactNode, viewBox = '0 0 16 16') {
  return function WindowIcon({ size = 15, ...rest }: IconProps) {
    return (
      <svg
        width={size}
        height={size}
        viewBox={viewBox}
        fill="none"
        stroke="currentColor"
        strokeWidth={1.3}
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
        {...rest}
      >
        {children}
      </svg>
    )
  }
}

export const IconWinMin = makeWindowIcon(<path d="M3.2 8h9.6" />)

export const IconWinMax = makeWindowIcon(<rect x="3.4" y="3.4" width="9.2" height="9.2" rx="1.5" />)

export const IconWinRestore = makeWindowIcon(
  <>
    <rect x="5.4" y="5.4" width="7.2" height="7.2" rx="1.4" />
    <path d="M3.4 10.4V4.9c0-.83.67-1.5 1.5-1.5h5.5" />
  </>
)

export const IconWinClose = makeWindowIcon(<path d="m3.6 3.6 8.8 8.8M12.4 3.6l-8.8 8.8" />)

// AI-Fab brand emblem: isometric hex billet, four-point AI spark with its blue core node, and the
// Virtual Path V band. Flat polygon geometry, matching docs/brand/mark.png on dark surfaces.
export function BrandMark({ size = 20, ...rest }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="63.75 78 384.5 444"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      <polygon points="256,78 448.25,189 256,300 63.75,189" fill="#D6D0C3" />
      <polygon points="63.75,189 256,300 256,522 63.75,411" fill="#F2F0E9" />
      <polygon points="448.25,189 448.25,411 256,522 256,300" fill="#A19B8F" />
      <polygon
        points="256,112 271,178 337,193 271,208 256,274 241,208 175,193 241,178"
        fill="#0A0B0D"
      />
      <rect x="246.4" y="183.4" width="19.2" height="19.2" fill="#0A84FF" />
      <polygon points="96,336 256,462 416,336 416,378 256,504 96,378" fill="#0A84FF" />
    </svg>
  )
}
