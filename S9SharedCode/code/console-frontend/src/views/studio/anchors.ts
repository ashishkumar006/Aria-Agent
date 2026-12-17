import type { StudioHunk } from '../../api';

/* Pure hunk anchoring, kept out of ReviewEditor.tsx so it can be unit-tested
   without importing Monaco (which needs a window and dies in the node test
   environment). */

/** 1-based line the hunk's own block ends on inside `lines`, or -1.
 *
 *  Occurrence-aware: when the same block legitimately appears twice (two
 *  identical edited sites), the server's fingerprint distinguishes the
 *  copies by occurrence — anchoring to the FIRST match would hang this
 *  hunk's Keep/Revert bar under the wrong copy. The occurrence comes from
 *  the hunk as served; older payloads without it are counted off the
 *  sibling hunks instead, in the same order the server minted them. */
export function anchorLine(lines: string[], h: StudioHunk,
                           siblings?: StudioHunk[]): number {
  const block = h.new && h.new.length ? h.new : h.old;
  if (!block.length || lines.length < block.length) return -1;
  let occ = h.occurrence ?? 0;
  if (h.occurrence === undefined && siblings) {
    const key = (x: StudioHunk) => `${(x.old || []).join('\n')}\x1f${(x.new || []).join('\n')}`;
    occ = 0;
    for (const s of siblings) {
      if (s === h) break;
      if (key(s) === key(h)) occ += 1;
    }
  }
  let seen = 0;
  for (let i = 0; i + block.length <= lines.length; i += 1) {
    let same = true;
    for (let j = 0; j < block.length; j += 1) {
      if (lines[i + j] !== block[j]) { same = false; break; }
    }
    if (same) {
      if (seen === occ) return i + block.length;
      seen += 1;
    }
  }
  return -1;
}
