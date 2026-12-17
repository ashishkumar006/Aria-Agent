/* Studio UI primitives — one consistent language for every panel.
 *
 * Tabs, buttons, inputs, pills, section heads, empty states and skeletons
 * are defined here once so the studio reads as a single product rather than
 * eleven panels that each reinvented the same control. Everything is scoped
 * to `.studio-oc` (applied by StudioShell) so the rest of the console is
 * untouched. Kept presentational only: no data flow, no api calls.
 *
 * Design language (OpenCode reading, Aria violet accent):
 *   - Monospace for paths, ids, codes; proportional everywhere else.
 *   - Hairline borders, surface-1 cards, surface-0 rails, glass border.
 *   - Violet only as the active/selected signal; never as a fill.
 *   - 120ms transitions, violet focus-visible rings, clear disabled states.
 */
import { memo, type ReactNode } from 'react';
import {
  X, FolderOpen, Search, Terminal, Play, FileText, FileDiff, Globe,
  ScrollText, GitBranch, Loader2,
} from 'lucide-react';

/* ── shared tokens ──────────────────────────────────────────────────── */

const FOCUS_RING = 'ide-focus focus:border-accent/50';
const DISABLED = 'disabled:opacity-40 disabled:cursor-not-allowed';
const TRANSITION = 'transition-colors duration-150';

/* ── Button ───────────────────────────────────────────────────────────
   One button for the whole studio. Variants:
     default  — secondary action, subtle hover
     primary  — accent fill (send / apply / create)
     outline  — hairline-bordered action
     danger   — destructive action
     ghost    — icon-only / chrome control
     text     — bare text link
   All carry the focus ring, hover lift and disabled state. */

export interface BtnProps {
  children: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  variant?: 'default' | 'primary' | 'outline' | 'danger' | 'ghost' | 'text';
  size?: 'sm' | 'md';
  ariaLabel?: string;
  title?: string;
  className?: string;
}

const btnBase =
  'inline-flex items-center justify-center font-mono text-[11px] ' +
  TRANSITION + ' ' + DISABLED + ' ' + FOCUS_RING;

const btnVariants: Record<string, string> = {
  default: 'rounded-sm border border-transparent bg-white/5 text-zinc-300 ' +
    'hover:bg-white/10 hover:text-zinc-100',
  primary: 'rounded-sm bg-accent text-[#0b0b0e] font-bold ' +
    'hover:brightness-110',
  outline: 'rounded-sm border border-glass-border bg-white/5 text-zinc-200 ' +
    'hover:border-white/20 hover:text-zinc-100',
  danger: 'rounded-sm border border-danger/40 bg-danger-dim text-danger ' +
    'hover:bg-danger/20 hover:text-zinc-100',
  ghost: 'rounded-sm border border-transparent text-zinc-400 ' +
    'hover:bg-white/5 hover:text-zinc-100 hover:border-white/10',
  text: 'border-none bg-transparent text-zinc-300 ' +
    'hover:text-zinc-100 underline-offset-4 hover:underline',
};

const btnPadding: Record<string, string> = {
  sm: 'px-2 py-1',
  md: 'px-2.5 py-1.5',
};

export const Btn = memo(function Btn({
  children, onClick, disabled, variant = 'default', size = 'md',
  ariaLabel, title, className = '',
}: BtnProps) {
  return (
    <button type="button" onClick={onClick} disabled={disabled}
            aria-label={ariaLabel} title={title}
            className={`${btnBase} ${btnVariants[variant]} ${btnPadding[size]} ${className}`}>
      {children}
    </button>
  );
});

/* ── Icon button ──────────────────────────────────────────────────────
   Icon-only chrome control: back / close / refresh / plus. Square, 4px
   radius, glyph centred, clear aria label for screen readers. */

export interface IconBtnProps {
  icon: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  ariaLabel: string;
  title?: string;
  size?: 'sm' | 'md';
  active?: boolean;
  className?: string;
}

export const IconBtn = memo(function IconBtn({
  icon, onClick, disabled, ariaLabel, title, size = 'md', active, className = '',
}: IconBtnProps) {
  const pad = size === 'sm' ? 'h-5 w-5' : 'h-6 w-6';
  return (
    <button type="button" onClick={onClick} disabled={disabled}
            aria-label={ariaLabel} title={title}
            className={`flex items-center justify-center rounded-sm border border-transparent ${pad} text-zinc-400 ${TRANSITION} ${DISABLED} ${FOCUS_RING} ${active ? 'bg-accent/10 text-accent border-accent/40' : ''} ${className}`}>
      <span className="flex-none" aria-hidden>{icon}</span>
    </button>
  );
});

/* ── Input ────────────────────────────────────────────────────────────
   One text input: subtle border, surface-1 fill, violet focus ring,
   monospace where it carries a path or id, proportional elsewhere. */

export interface InputProps {
  value: string;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onKeyDown?: (e: React.KeyboardEvent<HTMLInputElement>) => void;
  placeholder?: string;
  disabled?: boolean;
  ariaLabel?: string;
  mono?: boolean;
  className?: string;
}

export const Input = memo(function Input({
  value, onChange, onKeyDown, placeholder, disabled, ariaLabel, mono = false, className = '',
}: InputProps) {
  return (
    <input value={value} onChange={onChange} onKeyDown={onKeyDown}
           placeholder={placeholder} disabled={disabled} aria-label={ariaLabel}
            autoComplete="off" spellCheck={false}
            className={`min-w-0 rounded-sm border border-glass-border bg-surface-1 px-1.5 py-1 outline-none ${mono ? 'font-mono' : ''} text-[11px] text-zinc-100 placeholder:text-zinc-400 ${FOCUS_RING} ${disabled ? 'opacity-50 cursor-not-allowed' : ''} ${className}`} />
  );
});

/* ── Tab ──────────────────────────────────────────────────────────────
   Editor / session / panel tab: small monospace label, hairline bottom
   border on active (violet), nothing on inactive. Close button optional. */

export interface TabProps {
  children: ReactNode;
  active?: boolean;
  onClick?: () => void;
  onClose?: () => void;
  closeAriaLabel?: string;
  dirty?: boolean;
  preview?: boolean;
  title?: string;
  className?: string;
}

export const Tab = memo(function Tab({
  children, active, onClick, onClose, closeAriaLabel, dirty, preview, title,
  className = '',
}: TabProps) {
  const activeCls = active
    ? 'border-b-accent bg-white/[0.03] text-accent font-semibold'
    : 'border-b-transparent text-zinc-400 hover:bg-white/5 hover:text-zinc-200';
  return (
    <div role="tab" aria-selected={active} onClick={onClick} className={`group ide-tab flex flex-none items-center gap-1 rounded-sm border-r border-glass-border px-2 py-1 text-[11px] font-medium ${activeCls} ${className}`} title={title}>
      <span className={preview ? 'italic text-zinc-400' : 'text-zinc-200'}>{children}</span>
      {dirty && <span className="ml-1 text-accent" title="unsaved">●</span>}
      {onClose && (
        <button type="button" onClick={onClose} aria-label={closeAriaLabel || 'Close tab'}
                className="ide-tab-close flex h-4 w-4 flex-none items-center justify-center rounded-sm text-zinc-400 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 hover:bg-white/10 hover:text-zinc-100">
          <X size={10} aria-hidden />
        </button>
      )}
    </div>
  );
});

/* ── Section head ─────────────────────────────────────────────────────
   Console card head: icon tile, 10px uppercase micro-label, right slot.
   Wears the same shape in every panel so the column reads as one panel. */

export interface SectionHeadProps {
  icon?: ReactNode;
  label: string;
  right?: ReactNode;
  className?: string;
}

export const SectionHead = memo(function SectionHead({
  icon, label, right, className = '',
}: SectionHeadProps) {
  return (
    <div className={`flex flex-none items-center gap-1.5 px-3 py-2 ${className}`}>
      {icon && (
        <span aria-hidden className="flex h-4 w-4 flex-none items-center justify-center rounded-[4px] bg-white/[0.06] text-zinc-300">
          {icon}
        </span>
      )}
      <span className="text-[10px] font-bold uppercase tracking-[0.14em] text-zinc-muted">{label}</span>
      <span className="min-w-0 flex-1" />
      {right}
    </div>
  );
});

/* ── Panel ────────────────────────────────────────────────────────────
   Surface-1 card with a glass hairline. Optional accent hairline along the
   top edge. No hover lift — panels are read, not clicked. */

export interface PanelProps {
  children: ReactNode;
  accent?: string;
  className?: string;
}

export const Panel = memo(function Panel({ children, accent, className = '' }: PanelProps) {
  return (
    <div className={`relative overflow-hidden rounded-sm border border-glass-border bg-surface-1 ${className}`}
         style={accent ? ({ '--accent-line': accent } as React.CSSProperties) : undefined}>
      {accent && (
        <span aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-[2px]"
              style={{ background: `linear-gradient(90deg, var(--accent-line) 0%, transparent 100%)`, opacity: 0.7 }} />
      )}
      {children}
    </div>
  );
});

/* ── Pill ─────────────────────────────────────────────────────────────
   Status chip with a coloured dot. ok / err / warn / info / muted. */

export interface PillProps {
  tone?: 'ok' | 'err' | 'warn' | 'info' | 'muted';
  children: ReactNode;
  className?: string;
}

const pillMap: Record<string, string> = {
  ok: 'border-ok/30 bg-ok-dim text-ok',
  err: 'border-danger/30 bg-danger-dim text-danger',
  warn: 'border-warn/30 bg-warn-dim text-warn',
  info: 'border-violet-400/30 bg-violet-400/10 text-violet-300',
  muted: 'border-glass-border bg-glass text-zinc-400',
};
const pillDot: Record<string, string> = {
  ok: 'bg-ok', err: 'bg-danger', warn: 'bg-warn', info: 'bg-violet-400', muted: 'bg-zinc-500',
};

export const Pill = memo(function Pill({ tone = 'muted', children, className = '' }: PillProps) {
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-1 text-[10.5px] font-bold ${pillMap[tone]} ${className}`}>
      <span className={`h-1.5 w-1.5 rounded-full ${pillDot[tone]}`} />
      {children}
    </span>
  );
});

/* ── Badge ────────────────────────────────────────────────────────────
   Small count / status badge, monospace tabular numbers. */

export interface BadgeProps {
  children: ReactNode;
  tone?: 'muted' | 'accent' | 'ok' | 'warn' | 'danger';
  className?: string;
}

const badgeMap: Record<string, string> = {
  muted: 'bg-white/[0.06] text-zinc-400',
  accent: 'bg-accent/15 text-accent',
  ok: 'bg-ok-dim text-ok',
  warn: 'bg-warn-dim text-warn',
  danger: 'bg-danger-dim text-danger',
};

export const Badge = memo(function Badge({ children, tone = 'muted', className = '' }: BadgeProps) {
  return (
    <span className={`flex-none rounded-full border px-1.5 py-px text-[10px] font-bold tabular-nums ${badgeMap[tone]} ${className}`}>
      {children}
    </span>
  );
});

/* ── Kbd ──────────────────────────────────────────────────────────────
   Keyboard hint for cmd/ctrl affordances. */

export interface KbdProps {
  children: ReactNode;
  className?: string;
}

export const Kbd = memo(function Kbd({ children, className = '' }: KbdProps) {
  return (
    <kbd className={`rounded border border-glass-border px-1.5 py-0.5 font-mono text-[10px] text-zinc-400 ${className}`}>
      {children}
    </kbd>
  );
});

/* ── Divider ──────────────────────────────────────────────────────────
   Hairline divider between sections. */

export interface DividerProps {
  className?: string;
}

export const Divider = memo(function Divider({ className = '' }: DividerProps) {
  return <span aria-hidden className={`h-px bg-white/5 ${className}`} />;
});

/* ── Empty state ──────────────────────────────────────────────────────
   Calm, informative empty state: icon, title, sub, optional primary action.
   Used by every panel that can show "nothing here". */

export interface EmptyProps {
  icon?: ReactNode;
  title: string;
  sub?: string;
  action?: ReactNode;
  className?: string;
}

export const Empty = memo(function Empty({ icon, title, sub, action, className = '' }: EmptyProps) {
  return (
    <div className={`animate-fade-in-up flex min-h-0 flex-1 flex-col items-center justify-center gap-2 px-6 text-center ${className}`}>
      <div className="mb-3 flex justify-center text-zinc-muted animate-pulse-glow">
        {icon || <FileText size={32} />}
      </div>
      <div className="text-sm font-bold text-zinc-300">{title}</div>
      {sub && <div className="mx-auto mt-1.5 max-w-[360px] text-xs leading-relaxed text-zinc-muted">{sub}</div>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
});

/* ── Loading ──────────────────────────────────────────────────────────
   Subtle inline loading state, used while a panel's content is in flight. */

export interface LoadingProps {
  message?: string;
  className?: string;
}

export const Loading = memo(function Loading({ message = 'loading…', className = '' }: LoadingProps) {
  return (
    <p className={`flex-none px-3 py-2 text-[12px] text-zinc-muted ${className}`}>
      {message}
    </p>
  );
});

/* ── Skeleton ─────────────────────────────────────────────────────────
   Shimmer skeleton for list / card loading. */

export interface SkelProps {
  n?: number;
  className?: string;
}

export const Skel = memo(function Skel({ n = 3, className = '' }: SkelProps) {
  return (
    <div className={`space-y-2 p-2.5 stagger ${className}`}>
      {Array.from({ length: n }).map((_, i) => (
        <div key={i} className="instrument-card p-3">
          <div className="shimmer h-2.5 w-4/5 rounded-md" />
          <div className="shimmer mt-2 h-2.5 w-3/5 rounded-md" />
        </div>
      ))}
    </div>
  );
});

/* ── Row ──────────────────────────────────────────────────────────────
   List row with hover state and optional selected/active styling. */

export interface RowProps {
  children: ReactNode;
  active?: boolean;
  disabled?: boolean;
  className?: string;
}

export const Row = memo(function Row({ children, active, disabled, className = '' }: RowProps) {
  return (
    <div className={`group flex items-center gap-1.5 rounded-sm px-2 py-1 transition-colors duration-150 ${active ? 'bg-white/[0.04] border border-white/30' : `hover:bg-white/[0.03] ${disabled ? 'opacity-50 cursor-not-allowed' : ''}`} ${className}`}>
      {children}
    </div>
  );
});

/* ── Icon library ─────────────────────────────────────────────────────
   One place the studio picks section icons, so the activity bar, the panel
   tabs and the menus never disagree about what a section is called. */

export const STUDIO_ICONS: Record<string, ReactNode> = {
  explorer: <FolderTreeIcon />,
  search: <Search size={15} />,
  changes: <FileDiff size={15} />,
  git: <GitBranch size={15} />,
  browser: <Globe size={15} />,
  runs: <Play size={15} />,
  terminal: <Terminal size={15} />,
  context: <ScrollTextIcon />,
};

function FolderTreeIcon(props: { size?: number } = {}) {
  return <FolderOpen size={props.size ?? 16} aria-hidden />;
}
function ScrollTextIcon(props: { size?: number } = {}) {
  return <ScrollText size={props.size ?? 16} aria-hidden />;
}

export function StudioIcon({ id }: { id: string }) {
  const Comp = STUDIO_ICONS[id];
  return <span aria-hidden>{Comp}</span>;
}

/* Loader used inline (spinner) */
export const StudioLoader = memo(function StudioLoader({ size = 11, className = '' }: { size?: number; className?: string }) {
  return <Loader2 size={size} className={`animate-spin text-zinc-400 ${className}`} aria-hidden />;
});
