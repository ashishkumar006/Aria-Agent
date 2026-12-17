import { describe, expect, it } from 'vitest';
import { anchorLine } from './anchors';
import type { StudioHunk } from '../../api';

/* Duplicate identical blocks: the server fingerprint distinguishes copies by
   occurrence, so the editor's anchor must too — otherwise the second copy's
   Keep/Revert bar is painted (and clicked) under the first. */

const hunk = (over: Partial<StudioHunk>): StudioHunk => ({
  id: 'h-x', index: 0, header: '@@ -1,3 +1,3 @@', old_start: 1, old_lines: 3,
  new_start: 1, new_lines: 3, added: 1, removed: 1,
  old: ['c1', 'OLD', 'c4'], new: ['c1', 'NEW', 'c4'],
  ...over,
});

const lines = [
  'c1', 'NEW', 'c4', // copy 0 ends at line 3
  'pad1', 'pad2', 'pad3', 'pad4', 'pad5', 'pad6', 'pad7', 'pad8',
  'c1', 'NEW', 'c4', // copy 1 ends at line 14
];

describe('anchorLine', () => {
  it('anchors occurrence 0 at the first copy', () => {
    expect(anchorLine(lines, hunk({ occurrence: 0 }))).toBe(3);
  });

  it('anchors occurrence 1 at the second copy, not the first', () => {
    expect(anchorLine(lines, hunk({ occurrence: 1 }))).toBe(14);
  });

  it('counts occurrence off sibling hunks when the payload lacks it', () => {
    const first = hunk({ id: 'h-0' });
    const second = hunk({ id: 'h-1', index: 1 });
    expect(anchorLine(lines, first, [first, second])).toBe(3);
    expect(anchorLine(lines, second, [first, second])).toBe(14);
  });

  it('returns -1 when the nth copy is not there', () => {
    expect(anchorLine(lines, hunk({ occurrence: 2 }))).toBe(-1);
  });

  it('falls back to the old block when the new one is empty', () => {
    const gone = ['c1', 'OLD', 'c4'];
    expect(anchorLine(gone, hunk({ new: [], occurrence: 0 }))).toBe(3);
  });
});
