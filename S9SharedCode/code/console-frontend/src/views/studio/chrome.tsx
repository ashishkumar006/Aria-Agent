import type { ReactNode } from 'react';

/* The studio's chrome, in the console's own idiom.
 *
 * Every console section draws its cards the same way: a surface-1 fill, a
 * glass hairline, a 2px accent line along the top edge (`.instrument-card`
 * in index.css), 10px uppercase micro-labels with wide tracking, a bordered
 * icon tile beside each label, and a violet primary action. The section rails
 * are a step darker (surface-0) and the page canvas darker still (#090909,
 * `bg-void`).
 *
 * These helpers pin the studio to those same tokens, so the two cannot drift
 * into different palettes again; the studio keeps its own rail-free workbench
 * layout, which is a deliberate product decision (CODE_IDE_DESIGN §4.1), not a
 * styling one.
 *
 * `Btn`, `Label` and `Tile` are now built on the shared studio primitives in
 * `./ui.tsx` so there is ONE button / label / tile implementation across all
 * panels. Their prop signatures are unchanged. */

import {
  Panel as UiPanel,
  Btn as UiBtn,
} from './ui';

/* ── Panel ────────────────────────────────────────────────────────────
   The console's card, without the hover lift (these are not tiles you click,
   and a workbench panel that rises under the cursor while you are reading it
   is noise). `accent` draws the hairline; omit it for chrome. */

export function Panel({ children, className = '', accent }: {
  children: ReactNode;
  className?: string;
  accent?: string; }) {
  return (
    <UiPanel accent={accent} className={className}>
      {children}
    </UiPanel>
  );
}

/** 10px bold, wide-tracked, uppercase: the label every console card carries. */
export function Label({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <span className={'text-[10px] font-bold uppercase tracking-[0.14em] text-zinc-muted ' + className}>
      {children}
    </span>
  );
}

/** The bordered tile that sits left of a card's label. */
export function Tile({ children, tone = 'muted' }: { children: ReactNode; tone?: 'muted' | 'accent' }) {
  return (
    <span aria-hidden
          className={'flex h-6 w-6 flex-none items-center justify-center rounded-md border border-glass-border '
            + (tone === 'accent' ? 'bg-white/[0.06] text-zinc-400' : 'bg-white/[0.04] text-zinc-400')}>
      {children}
    </span>
  );
}

const BTN = {
  primary: 'rounded-sm bg-accent text-[#0b0b0e] font-bold transition-colors duration-150 hover:brightness-110 disabled:opacity-40',
  ghost: 'rounded-sm border border-transparent text-zinc-400 transition-colors duration-150 hover:bg-white/5 hover:text-zinc-100 hover:border-white/10 disabled:opacity-40',
  outline: 'rounded-sm border border-glass-border bg-white/5 text-zinc-200 transition-colors duration-150 hover:border-white/20 hover:text-zinc-100 disabled:opacity-40',
  danger: 'rounded-sm border border-danger/40 bg-danger-dim text-danger transition-colors duration-150 hover:bg-danger/20 hover:text-zinc-100 disabled:opacity-40',
} as const;

export function Btn({ kind = 'outline', children, onClick, disabled, title, ariaLabel, className = '' }: {
  kind?: keyof typeof BTN;
  children: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  title?: string;
  ariaLabel?: string;
  className?: string; }) {
  const variant = kind === 'primary' ? 'primary' : kind === 'danger' ? 'danger' : kind === 'outline' ? 'outline' : 'ghost';
  return (
    <UiBtn variant={variant} onClick={onClick} disabled={disabled} title={title} aria-label={ariaLabel} className={className}>
      {children}
    </UiBtn>
  );
}
