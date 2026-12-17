import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react';
import { ArrowDown, ChevronRight, FileText, FolderOpen, GitBranch, Globe, GripVertical, Loader2, MinusCircle, ListChecks, Pencil, Sparkles, Terminal, Wrench, XCircle } from 'lucide-react';
import { api, type CodeAgentFrame } from '../../api';
import type { StudioRoot, StudioRun, StudioRunCost, StudioSession } from '../../api';
import { renderMarkdown } from '../../components/markdown';
import { highlight, langFor } from './highlight';
import { Composer, checksToRows, checksSummary, type BrowserPageRef, type ProblemRow, type RunMeta } from './Composer';

/** The agent's answer, rendered the way the rest of the console renders an
 *  answer. The studio used to print `t.text` into a `whitespace-pre-wrap`
 *  paragraph, which is what made this screen look cluttered rather than
 *  calm: a reply containing a code fence showed its backticks, a reply with
 *  `**bold**` showed the asterisks, and a reply containing an HTML file —
 *  which is exactly what "create menu_tracker.html" produces — dumped
 *  several hundred lines of raw markup at 14px down the whole column,
 *  because nothing distinguished prose from source.
 *
 *  Long answers are folded rather than truncated: the text is all there, one
 *  click away, and the screen is readable when it arrives. `fold` measures
 *  characters, never drops them. */
function AnswerBody({ text, onFileRefClick }: {
  text: string;
  /** A file link was clicked: open it in the Explorer (right panel). */
  onFileRefClick?: (ref: string) => void;
}) {
  const html = useMemo(() => renderMarkdown(text, 0, false, true), [text]);
  /* File paths in the answer are clickable (`file-ref` buttons in the markdown
     output). A click opens the file in the Explorer on the right — no inline
     diff boxes in the transcript (removed: they cluttered the conversation;
     review lives in the Changes panel / ReviewEditor). */
  const openRef = (e: ReactMouseEvent) => {
    const el = (e.target as Element | null)?.closest?.('[data-file-ref]') as
      HTMLElement | null | undefined;
    if (!el) return;
    e.preventDefault();
    e.stopPropagation();
    const ref = el.getAttribute('data-file-ref') || '';
    if (!ref) return;
    onFileRefClick?.(ref);
  };
  return (
    <div className="min-w-0" onClick={openRef}>
      <div className="prose-chat relative overflow-hidden"
           dangerouslySetInnerHTML={{ __html: html }} />
    </div>
  );
}

/** The studio's conversation: the transcript and the composer that feeds it.
 *
 *  This is the surface the studio opens on, which is the point of the whole
 *  layout — in an agent-first IDE the object you manage is the agent working on
 *  your code, so it gets the centre of the window rather than a sidebar. The
 *  reference product's empty state is a question ("What should we work on in
 *  <folder>?") and one large composer; matching that is not decoration, it is
 *  the difference between a surface that invites a task and one that waits for
 *  you to find a file.
 *
 *  What is deliberately NOT here yet, because it belongs to later slices:
 *  transcript persistence and resume (slice 5), `@`/`/` context sources and the
 *  cost readout (slice 6), approval cards beyond the raw frame (slice 6), and
 *  the browser (slices 9-10). Each is a hole with a number on it, not an
 *  oversight.
 */
export interface Turn {
  id: string;
  role: 'user' | 'aria' | 'note';
  text: string;
  thinking?: string;
  tools: ToolRow[];
  stopped?: string;
  error?: string;
  running: boolean;
  usage?: { in: number; out: number };
  /** The agent's own plan checklist, streamed as `plan` frames. Pinned above
   *  the answer while the run lives and collapsed once it does not. */
  plan?: { title: string; status: string }[];
  /** Plan (read-only) or Build, from the run's `started` frame — shown in
   *  the meta line so a replayed turn says which mode produced it. */
  mode?: string;
  /** The model that produced this turn, from the done frame — the meta line
   *  names it next to the mode ("Build · muse-ember-1.1:free · 45s"). */
  model?: string;
  /** Thinking effort the run was sent with, when the model supports it. */
  effort?: string;
  /** Seconds the run took, from the registry's own clock. */
  elapsed?: number;
  /** The run this turn belongs to, so Stop can address it. */
  run?: string;
  /** The ceilings this run was given, from its `started` frame — so "hop 7"
   *  is measured against the cap the SERVER used, not a constant in here. */
  maxHops?: number;
  contextCap?: number;
  /** The gateway session this run billed into. Real money is read from it. */
  gwSession?: string;
  /** `undefined` = not fetched yet; `unknown: true` = the ledger was not
   *  reachable, which is shown as a gap and never as $0.00. */
  cost?: StudioRunCost;
  /** Only for `role: 'note'` turns: a command's own report, which has to look
   *  different from the agent's answer or it reads as a second reply. */
  tone?: 'info' | 'warn';
  /** Internal: set when a tool frame lands, consumed by the next text chunk.
   *  Marks a hop boundary so the next hop's narration gets its separating
   *  space instead of jamming onto the previous hop's last sentence
   *  ("…anything.Found…"). Never rendered. */
  hopBoundary?: boolean;
  /** Visible narration segments, anchored to the tool count when each
   *  arrived (`at`). This is what makes the transcript sequential: a hop's
   *  preamble renders with its tools, in the order things happened, instead
   *  of every word of text collecting into one block below the timeline.
   *  Segments anchored at the final tool count are the closing answer and
   *  render below the timeline as before. */
  textSegs?: Array<{ at: number; text: string }>;
}

export interface ToolRow {
  id: string;
  name: string;
  detail?: string;
  ok?: boolean;
  state: 'running' | 'done' | 'skipped';
  note?: string;
  /** The call arguments, so the UI can show WHICH file / lines / edit. */
  args?: Record<string, unknown>;
  /** A short excerpt of the tool result (read range, edit confirmation, output). */
  result?: string;
  /** Where in the thinking stream this call happened (in characters of the
   *  accumulated thinking). Replay and live both push tool calls as separate
   *  frames, so the index is stable: the thinking text is append-only. The
   *  transcript interleaves the tool rows into the thinking text at these
   *  offsets instead of dumping them all at the end. */
  atLen?: number;
  /** Display payloads extracted server-side from the untruncated result:
   *  file code for reads, stdout/stderr for shell runs. The expanded row
   *  shows these — the tool's OUTPUT — never the raw result JSON. */
  code?: string;
  output?: string;
  exitCode?: number;
}

let seq = 0;
const nextId = () => `t${++seq}`;

/** The collapsed activity line: what kind of work, not a log of it. Grouped by
 *  what the verb DOES, because "read_file ×3, edit_file ×2" is a diff of the
 *  tool registry rather than an answer to "what has it been doing". */
export function activitySummary(tools: ToolRow[]): string {
  const kind = (name: string): string => {
    const n = name || '';
    if (n.startsWith('browser_')) return 'Browser';
    if (n === 'run_command' || n === 'run_checks' || /^verify/.test(n)) return 'Shell';
    if (/^(edit_file|create_file|delete_file|make_dir|replace)/.test(n)) return 'Edit';
    if (/^(read_file|list_dir|search|grep|document_symbols|code_intel|find)/.test(n)) return 'Read';
    if (/^git/.test(n)) return 'Git';
    return 'Tool';
  };
  /* "Used 22 Shell, Read, Write, Edit" — a total followed by the kinds of
     work, the way an activity log reads rather than a per-tool tally. */
  const order = ['Read', 'Edit', 'Shell', 'Git', 'Browser', 'Tool'];
  const kinds = new Set(tools.map((t) => kind(t.name || '')));
  return `${tools.length} ${order.filter((k) => kinds.has(k)).join(', ') || 'steps'}`;
}

/** The icon and tint for one tool, grouped by what it DOES (same buckets as
 *  `activitySummary`), so a run reads as "explored the tree, edited two files,
 *  ran the checks" instead of twenty identical rows with a glyph. */
export function toolVisual(name: string): { icon: React.ReactNode; tile: string } {
  const n = (name || '').toLowerCase();
  if (n.startsWith('browser_')) return { icon: <Globe size={11} />, tile: 'border-violet-400/30 bg-violet-400/10 text-violet-300' };
  if (n === 'run_command' || n === 'run_checks' || /^verify/.test(n) || /^(lint|test|build|cmd)/.test(n)) {
    return { icon: <Terminal size={11} />, tile: 'border-white/15 bg-white/[0.06] text-zinc-300' };
  }
  if (/^(edit_file|create_file|delete_file|make_dir|replace|write|apply)/.test(n)) {
    return { icon: <Pencil size={11} />, tile: 'border-warn/25 bg-warn-dim text-warn' };
  }
  if (/^(git_|git$|commit|branch|diff_)/.test(n)) {
    return { icon: <GitBranch size={11} />, tile: 'border-glass-border bg-white/5 text-zinc-300' };
  }
  if (/plan/.test(n)) {
    return { icon: <ListChecks size={11} />, tile: 'border-ok/25 bg-ok-dim text-ok' };
  }
  if (/^(read_file|list_dir|search|grep|document_symbols|code_intel|find|recall)/.test(n)) {
    return { icon: <FileText size={11} />, tile: 'border-white/15 bg-white/[0.06] text-zinc-300' };
  }
  return { icon: <Wrench size={11} />, tile: 'border-glass-border bg-white/5 text-zinc-400' };
}
/** Fold one frame into a turn, in place.
 *
 *  Shared by the live stream and the replay of a finished run. That sharing is
 *  the point: a transcript rebuilt from disk used to be a second
 *  implementation of "what this run looked like", and the two drifted — the
 *  replayed version lost tool cards and the live one kept them. One reducer,
 *  two callers. */
/** Mirror of the server's `_tool_detail` for replayed (raw) frames: the
 *  arguments that identify WHICH file/symbol/query, one short line. */
function summarizeArgs(args: unknown): string {
  if (!args || typeof args !== 'object') return '';
  const a = args as Record<string, unknown>;
  for (const key of ['path', 'name', 'query', 'pattern', 'target', 'content',
                     'text', 'root', 'dir', 'command', 'url']) {
    const v = a[key];
    if (typeof v === 'string' && v.trim()) {
      const s = v.split(/\s+/).join(' ');
      return s.length <= 120 ? s : s.slice(0, 117) + '...';
    }
  }
  return '';
}

/** Human-readable "which file / which lines" for a tool call, plus the key
 *  argument pairs to show when expanded. Keeps the transcript legible: a read
 *  shows its range, an edit shows the range and the find→replace, a command
 *  shows the command, a search shows the pattern. */
function toolLineInfo(name: string, a?: Record<string, unknown>): {
  summary: string; pairs: [string, string][];
} {
  const pairs: [string, string][] = [];
  if (!a) return { summary: '', pairs };
  const str = (k: string) => (a[k] != null ? String(a[k]) : '');
  const path = str('path');
  const s = a.start_line ?? a.offset;
  const lines = s != null
    ? `L${s}–${a.end_line ?? (a.limit ? Number(s) + Number(a.limit) - 1 : s)}`
    : '';
  const clip = (v: string, n = 200) => (v.length > n ? v.slice(0, n) + '…' : v);
  if (path) pairs.push(['path', path]);
  if (lines) pairs.push(['lines', lines]);
  let summary = [path, lines].filter(Boolean).join(' · ');
  if (name === 'edit_file') {
    if (str('find')) pairs.push(['find', clip(str('find'))]);
    if (a.replace !== undefined) pairs.push(['replace', clip(str('replace')) || '(delete)']);
    summary = [path, lines].filter(Boolean).join(' · ');
  } else if (name === 'read_file') {
    // Whole-file reads carry no line part — "Read calc.py", not
    // "calc.py · whole file". Partial reads keep their range.
    summary = [path, lines].filter(Boolean).join(' ');
  } else if (name === 'create_file' || name === 'update_file') {
    if (str('content')) pairs.push(['content', clip(str('content'))]);
    summary = path;
  } else if (name === 'run_command' || name === 'run_checks') {
    if (str('command')) pairs.push(['command', str('command')]);
    summary = str('command') || name;
  } else if (name === 'search_files') {
    if (str('pattern')) pairs.push(['pattern', str('pattern')]);
    if (str('include')) pairs.push(['include', str('include')]);
    summary = `"${str('pattern')}"` + (str('include') ? ` in ${str('include')}` : '');
  } else if (name === 'list_dir') {
    summary = path || '.';
  }
  return { summary, pairs };
}

/** What a prior turn contributes to the NEXT call's history. The final text
 *  alone is not memory: a run that ended "done." tells the model nothing about
 *  what it actually did. Append a compact digest of the turn's tool activity
 *  (files read/edited + lines, commands, outcomes) so follow-up calls retain the
 *  operational context instead of behaving as if the work never happened. */
function historyContent(t: Turn): string {
  const text = (t.text || '').trim();
  if (t.role === 'user') return text;
  const acts = (t.tools || []).map((r) => {
    const info = toolLineInfo(r.name, r.args);
    const base = info.summary || r.detail || '';
    return `${r.name}${base ? ' ' + base : ''}${r.ok === false ? ' (failed)' : ''}`;
  }).filter(Boolean);
  const digest = acts.length ? `\n[actions: ${acts.join('; ').slice(0, 700)}]` : '';
  return (text + digest).trim();
}

/** Display payloads from a tool result string, for transcripts recorded
 *  before the server sent `code`/`output` fields: parse the JSON the tool
 *  returned and pull out the file content or the shell output. Anything
 *  unparseable (truncated) yields nothing — the panel then shows the
 *  result text as before rather than a half-parsed schema. */
function displayFieldsFromResult(result: string): { code?: string; output?: string; exitCode?: number } {
  try {
    const p = JSON.parse(result) as Record<string, unknown>;
    if (!p || typeof p !== 'object') return {};
    const out: { code?: string; output?: string; exitCode?: number } = {};
    if (typeof p.content === 'string' && p.content) out.code = p.content.slice(0, 12000);
    if ('stdout' in p || 'stderr' in p) {
      const so = String(p.stdout || '');
      const se = String(p.stderr || '');
      const combined = so + (se && so ? '\n' + se : se);
      if (combined) out.output = combined.slice(0, 12000);
      if (typeof p.exit_code === 'number') out.exitCode = p.exit_code;
    }
    return out;
  } catch { return {}; }
}

/** Append one visible-text chunk the way both frame paths must: hop-boundary
 *  space applied once, the segment recorded at the current tool count so the
 *  timeline can interleave narration with tool rows in arrival order. */
function appendText(t: Turn, chunk: string): void {
  if (!chunk) return;
  const needSpace = t.hopBoundary && !!t.text && !/\s$/.test(t.text) && !/^\s/.test(chunk);
  const spaced = (needSpace ? ' ' : '') + chunk;
  t.text += spaced;
  t.hopBoundary = false;
  const at = t.tools.length;
  const segs = t.textSegs || (t.textSegs = []);
  const lastSeg = segs[segs.length - 1];
  if (lastSeg && lastSeg.at === at) lastSeg.text += spaced;
  else segs.push({ at, text: spaced });
}

export function foldFrame(t: Turn, f: Record<string, unknown>): void {
  const kind = String(f.t || f.type || '');
  if (kind === 'started') {
    /* The run's identity and its ceilings. Replayed runs need them too, or a
       transcript opened after a reload shows an answer with no idea which run
       it came from — and Stop, cost and replay all key off that id. */
    if (f.run) t.run = String(f.run);
    if (f.model) t.model = String(f.model);
    if (f.mode) t.mode = f.mode === 'ask' ? 'Plan' : 'Build';
    if (f.effort) t.effort = String(f.effort);
    if (f.max_hops !== undefined) t.maxHops = Number(f.max_hops);
    if (f.max_context_chars !== undefined) t.contextCap = Number(f.max_context_chars);
    if (f.gateway_session) t.gwSession = String(f.gateway_session);
  } else if (kind === 'delta' || kind === 'text') {
    appendText(t, String(f.text || f.delta || ''));
  } else if (kind === 'permission') {
    t.hopBoundary = true;
    t.tools.push({ id: String(f.id || 'ask'),
                   name: String(f.tool || 'write'),
                   detail: String(f.summary || ''),
                   args: (f.args && typeof f.args === 'object')
                     ? f.args as Record<string, unknown> : undefined,
                   state: 'running', note: 'waiting for approval',
                   atLen: (t.thinking || '').length });
  } else if (kind === 'thinking') {
    /* Replay frames are the raw model events (`{t:'thinking', delta:…}`), not
       the SSE wrapper (`{t:'thinking', text:…}`). Live and replay both land
       here, so read both — a thought stream dropped on load looks like a run
       that reasoned in silence. */
    if (!f.thinking_dropped) t.thinking = (t.thinking || '') + String(f.text || f.delta || '');
  } else if (kind === 'tool_call') {
    t.tools.push({ id: String(f.id || f.name || nextId()),
                   name: String(f.name || 'tool'),
                   /* Wire frames carry a server-made `detail`; raw transcript
                      frames don't — derive the same shape from arguments. */
                   detail: String(f.detail || (f.arguments ? summarizeArgs(f.arguments) : '')),
                   args: (f.arguments && typeof f.arguments === 'object')
                     ? f.arguments as Record<string, unknown> : undefined,
                   state: 'running',
                   atLen: (t.thinking || '').length });
    t.hopBoundary = true;
  } else if (kind === 'tool_result') {
    t.hopBoundary = true;
    const id = String(f.id || '');
    const row = [...t.tools].reverse()
      .find((r) => r.id === id || (r.state === 'running' && r.name === String(f.name || '')));
    if (row) {
      row.ok = f.ok !== false;
      row.state = f.skipped ? 'skipped' : 'done';
      row.result = String(f.result || f.error || '').slice(0, 600);
      const disp = displayFieldsFromResult(String(f.result || f.error || ''));
      if (typeof f.code === 'string' && f.code) row.code = f.code;
      else if (disp.code) row.code = disp.code;
      if (typeof f.output === 'string' && f.output) row.output = f.output;
      else if (disp.output) row.output = disp.output;
      const ec = typeof f.exit_code === 'number' ? f.exit_code : disp.exitCode;
      if (typeof ec === 'number') row.exitCode = ec;
    }
  } else if (kind === 'verify') {
    t.tools.push({ id: `v${t.tools.length}`, name: 'verify',
                   detail: f.ok ? 'checks passed' : String(f.error || 'checks failed'),
                   ok: !!f.ok, state: 'done' });
  } else if (kind === 'plan') {
    t.plan = (f.steps as Turn['plan']) || t.plan;
  } else if (kind === 'done') {
    t.running = false;
    if (f.model) t.model = String(f.model);
    if (!t.text) t.text = String(f.answer || '');
    if (f.stopped) t.stopped = String(f.stopped);
    t.usage = { in: Number(f.input_tokens || 0), out: Number(f.output_tokens || 0) };
  } else if (kind === 'error') {
    t.running = false;
    t.error = String(f.text || f.error || 'the run failed');
  }
}

/** One step of the tool timeline. Kept as its own component so the timeline
 *  renderer stays readable — the glyphs and the cut-tool honesty live in one
 *  place. */
function ToolRowItem({ row, running }: { row: ToolRow; running: boolean }) {
  const vis = toolVisual(row.name);
  const info = toolLineInfo(row.name, row.args);
  const detail = info.summary || row.detail || row.note || '';
  /* A tool cut off by the stop keeps no "running" label: in a finished run
     that state only exists for the call the stop interrupted. */
  const effState = running ? row.state : (row.state === 'running' ? 'skipped' : row.state);
  const expandable = info.pairs.length > 0 || !!row.result;
  /* Verb-first labels, the way modern editors narrate a tool timeline:
     Read <file>, Edit <file> +N −M, Shell <command>. Reads drop the icon
     tile (it was noise on every row); edits carry their diff counts in
     green/red; a running shell pulses while it executes. */
  const isRead = row.name === 'read_file';
  const isEdit = /^(edit_file|create_file|update_file)$/.test(row.name);
  const isShell = row.name === 'run_command' || row.name === 'run_checks';
  const verb = isRead ? 'Read' : isEdit ? 'Edit' : isShell ? 'Shell' : row.name;
  let diffAdd = 0;
  let diffDel = 0;
  if (isEdit && row.args) {
    const pick = (...ks: string[]) => {
      for (const k of ks) {
        const v = row.args?.[k];
        if (typeof v === 'string' && v) return v;
      }
      return '';
    };
    const oldS = pick('old_string', 'find', 'oldString');
    const newS = pick('new_string', 'replace', 'newString', 'content', 'text');
    diffDel = oldS ? oldS.split('\n').length : 0;
    diffAdd = newS ? newS.split('\n').length : 0;
  }
  /* Two-tone paths: the folder part stays grey, the filename goes white —
     the eye lands on the file, the directory is context. The line range
     after the path (e.g. "L1–220") stays grey with the folder part. */
  const pathArg = (isRead || isEdit) && typeof row.args?.path === 'string' ? row.args.path : '';
  const slashAt = pathArg.lastIndexOf('/');
  const dirPart = slashAt >= 0 ? pathArg.slice(0, slashAt + 1) : '';
  const basePart = slashAt >= 0 ? pathArg.slice(slashAt + 1) : pathArg;
  const restPart = pathArg && detail.startsWith(pathArg) ? detail.slice(pathArg.length) : '';
  const head = (
    <>
      {isEdit && (
        <span aria-hidden className="flex-none text-amber-300/90">
          <Pencil size={12} />
        </span>
      )}
      {!isRead && !isEdit && (
        <span aria-hidden
              className={'flex h-5 w-5 flex-none items-center justify-center rounded-md border ' + vis.tile}>
          {vis.icon}
        </span>
      )}
      <span className="flex-none text-[12.5px] font-bold text-zinc-100">{verb}</span>
      {pathArg ? (
        <span className="flex min-w-0 flex-1 items-baseline truncate text-[12px]" title={detail}>
          {dirPart && <span className="flex-none text-zinc-500">{dirPart}</span>}
          <span className={'min-w-0 truncate font-semibold '
            + (row.ok === false ? 'text-red-200' : 'text-zinc-100')}>{basePart}</span>
          {restPart.trim() && <span className="ml-1 flex-none text-zinc-500">{restPart.trim()}</span>}
        </span>
      ) : (
        <span className={'min-w-0 flex-1 truncate text-[12px] '
          + (row.ok === false ? 'text-red-300/90'
            : effState === 'running' ? 'animate-pulse text-zinc-300' : 'text-zinc-400')}
              title={detail}>
          {detail}
        </span>
      )}
      {row.ok === false && row.result && (
        <span className="min-w-0 flex-1 truncate text-[12px] text-red-400/90"
              title={row.result}>{row.result.split('\n')[0]}</span>
      )}
      {isEdit && diffAdd > 0 && (
        <span className="flex-none text-[12px] font-semibold text-emerald-400">+{diffAdd}</span>
      )}
      {isEdit && diffDel > 0 && (
        <span className="flex-none text-[12px] font-semibold text-red-400">−{diffDel}</span>
      )}
      <span className="flex flex-none items-center justify-center"
            title={effState === 'skipped' && row.state === 'running' ? 'cut before it answered — the run was stopped first' : undefined}>
        {effState === 'running'
          ? <Loader2 size={12} className="animate-spin text-zinc-300" />
          : row.ok === false
            ? <XCircle size={12} className="text-danger" />
            : effState === 'skipped'
              ? <MinusCircle size={12} className="text-warn" />
              : null}
      </span>
      {expandable && (
        <ChevronRight size={12} aria-hidden
                      className="flex-none text-zinc-500 transition-transform duration-150 group-open/tool:rotate-90" />
      )}
    </>
  );
  /* Edit rows sit in their own bordered box, like the reference timeline:
     an edit is a thing that happened to a file, set apart from the plain
     Read/Shell narration lines around it. */
  const boxCls = 'mx-2 my-1 rounded-md border border-white/10 bg-white/[0.02] px-2.5 py-[7px]';
  if (!expandable) {
    return (
      <li className={isEdit ? boxCls : undefined}>
        <div className={isEdit ? 'flex min-w-0 items-center gap-2' : 'flex min-w-0 items-center gap-2.5 px-3 py-[3px]'}>{head}</div>
      </li>
    );
  }
  return (
    <li className={'min-w-0' + (isEdit ? ` ${boxCls}` : '')}>
      <details className="group/tool">
        <summary className={isEdit
          ? 'flex min-w-0 cursor-pointer list-none items-center gap-2 hover:bg-white/[0.03]'
          : 'flex min-w-0 cursor-pointer list-none items-center gap-2.5 px-3 py-[3px] hover:bg-white/[0.03]'}>
          {head}
        </summary>
        <div className={isEdit
          ? 'mt-1.5 space-y-1 rounded-md border border-white/5 bg-white/[0.02] px-2.5 py-1.5'
          : 'mx-3 mb-1.5 ml-10 space-y-1 rounded-md border border-white/5 bg-white/[0.02] px-2.5 py-1.5'}>
          {isEdit && (() => {
            /* The edit itself, as red/green lines: what was removed, then
               what replaced it. Capped so a whole-file create does not dump
               hundreds of lines into the transcript — the row's own
               neighbourhood (Changes panel) holds the full text. */
            const pick = (...ks: string[]) => {
              for (const k of ks) {
                const v = row.args?.[k];
                if (typeof v === 'string') return v;
              }
              return '';
            };
            const oldText = pick('find', 'old_string', 'oldString');
            const newText = pick('replace', 'new_string', 'newString', 'content', 'text');
            if (!oldText && !newText) return null;
            const CAP = 40;
            const oldLines = oldText ? oldText.split('\n') : [];
            const newLines = newText ? newText.split('\n') : [];
            return (
              <div className="code-view overflow-hidden rounded-md border border-white/5 text-[11px] leading-relaxed">
                {oldLines.slice(0, CAP).map((l, i) => (
                  <div key={`o${i}`} className="whitespace-pre-wrap break-words bg-red-400/10 px-2 py-px text-red-300/90">
                    <span aria-hidden className="select-none opacity-60">− </span>{l || ' '}
                  </div>
                ))}
                {oldLines.length > CAP && (
                  <div className="bg-red-400/5 px-2 py-px text-red-300/60">… {oldLines.length - CAP} more removed line(s)</div>
                )}
                {newLines.slice(0, CAP).map((l, i) => (
                  <div key={`n${i}`} className="whitespace-pre-wrap break-words bg-emerald-400/10 px-2 py-px text-emerald-300/90">
                    <span aria-hidden className="select-none opacity-60">+ </span>{l || ' '}
                  </div>
                ))}
                {newLines.length > CAP && (
                  <div className="bg-emerald-400/5 px-2 py-px text-emerald-300/60">… {newLines.length - CAP} more added line(s)</div>
                )}
              </div>
            );
          })()}
          {/* The tool's OUTPUT, not its transport schema: a read shows the
              file's code, a shell run shows what it printed. Raw result JSON
              is never rendered — for tools without a dedicated display the
              parsed fields are laid out as plain key/value or list lines. */}
          {row.code && (
            <div className="overflow-hidden rounded-md border border-white/5">
              <div className="border-b border-white/5 bg-white/[0.03] px-2 py-0.5 font-mono text-[10px] text-zinc-400">
                {typeof row.args?.path === 'string' ? row.args.path : 'code'}
              </div>
              <pre className="code-view max-h-[320px] overflow-auto whitespace-pre-wrap break-words bg-black/30 px-2 py-1.5 text-[11.5px] leading-relaxed text-zinc-200">{highlight(row.code, langFor(typeof row.args?.path === 'string' ? row.args.path.split('.').pop() : '', row.code))}</pre>
            </div>
          )}
          {row.output && (
            <div className="overflow-hidden rounded-md border border-white/5">
              <div className="flex items-center gap-2 border-b border-white/5 bg-white/[0.03] px-2 py-0.5 font-mono text-[10px] text-zinc-400">
                <span>output</span>
                {typeof row.exitCode === 'number' && (
                  <span className={row.exitCode === 0 ? 'text-zinc-500' : 'text-red-300'}>exit {row.exitCode}</span>
                )}
              </div>
              <pre className="code-view max-h-[320px] overflow-auto whitespace-pre-wrap break-words bg-black/30 px-2 py-1.5 text-[11.5px] leading-relaxed text-zinc-200">{row.output}</pre>
            </div>
          )}
          {!row.code && !row.output && row.result && (() => {
            try {
              const p = JSON.parse(row.result) as unknown;
              if (Array.isArray(p)) {
                return (
                  <div className="space-y-0.5 font-mono text-[11px] leading-relaxed text-zinc-300">
                    {p.slice(0, 40).map((it, i) => (
                      <div key={i} className="whitespace-pre-wrap break-words">
                        {typeof it === 'string' ? it
                          : (it && typeof it === 'object'
                            ? String((it as Record<string, unknown>).path
                              || (it as Record<string, unknown>).name
                              || (it as Record<string, unknown>).text
                              || JSON.stringify(it))
                            : String(it))}
                      </div>
                    ))}
                    {p.length > 40 && <div className="text-zinc-500">… {p.length - 40} more</div>}
                  </div>
                );
              }
              if (p && typeof p === 'object') {
                const rec = p as Record<string, unknown>;
                const listKey = ['entries', 'matches', 'results', 'hits', 'files', 'items']
                  .find((k) => Array.isArray(rec[k]));
                if (listKey) {
                  const arr = rec[listKey] as unknown[];
                  return (
                    <div className="space-y-0.5 font-mono text-[11px] leading-relaxed text-zinc-300">
                      {arr.slice(0, 40).map((it, i) => (
                        <div key={i} className="whitespace-pre-wrap break-words">
                          {typeof it === 'string' ? it
                            : (it && typeof it === 'object'
                              ? String((it as Record<string, unknown>).path
                                || (it as Record<string, unknown>).name
                                || (it as Record<string, unknown>).text
                                || JSON.stringify(it))
                              : String(it))}
                        </div>
                      ))}
                      {arr.length > 40 && <div className="text-zinc-500">… {arr.length - 40} more</div>}
                    </div>
                  );
                }
                const lines = Object.entries(rec)
                  .filter(([k]) => !['content', 'numbered', 'stdout', 'stderr'].includes(k))
                  .filter(([, v]) => v !== null && v !== undefined && v !== '');
                if (lines.length) {
                  return (
                    <div className="space-y-0.5 font-mono text-[11px] leading-relaxed">
                      {lines.slice(0, 12).map(([k, v]) => (
                        <div key={k} className="flex gap-2">
                          <span className="flex-none text-zinc-500">{k}</span>
                          <span className="min-w-0 whitespace-pre-wrap break-words text-zinc-300">
                            {typeof v === 'object' ? JSON.stringify(v) : String(v)}
                          </span>
                        </div>
                      ))}
                    </div>
                  );
                }
              }
            } catch { /* not JSON — fall through to the plain result text */ }
            return (
              <div className="flex gap-2 font-mono text-[10.5px] leading-snug">
                <span className="flex-none text-zinc-400">result</span>
                <span className={'min-w-0 whitespace-pre-wrap break-words ' + (row.ok === false ? 'text-danger/80' : 'text-zinc-400')}>
                  {row.result.slice(0, 600)}
                </span>
              </div>
            );
          })()}
          {!row.code && !row.output && info.pairs.filter(([k]) => !(isEdit && (k === 'find' || k === 'replace'))).map(([k, v]) => (
            <div key={k} className="flex gap-2 font-mono text-[10.5px] leading-snug">
              <span className="flex-none text-zinc-400">{k}</span>
              <span className="min-w-0 whitespace-pre-wrap break-words text-zinc-400">{v}</span>
            </div>
          ))}
        </div>
      </details>
    </li>
  );
}

/** Render a slice of the thinking stream: prose stays italic, but fenced code
 *  blocks (```lang … ```) become formatted monospace blocks. Handles streaming:
 *  an opened-but-not-yet-closed fence renders its partial body as code. */
function thinkingNodes(text: string, keyBase: string): ReactNode[] {
  const out: ReactNode[] = [];
  /* Thinking is prose too: `**bold**`, `## headings`, lists and `code` used to
     render as literal markdown characters. It goes through the same renderer as
     the answer, at thinking size/colour (`.thinking-md`). */
  const proseCls = 'prose-chat thinking-md px-3 py-1';
  const re = /```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)(?:```|$)/g;
  let last = 0; let i = 0; let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    if (m.index > last) {
      out.push(<div key={`${keyBase}p${i}`} className={proseCls}
                    dangerouslySetInnerHTML={{ __html: renderMarkdown(text.slice(last, m.index), 0, false, false) }} />);
    }
    out.push(
      <div key={`${keyBase}c${i}`} className="mx-3 my-1 overflow-hidden rounded-md border border-glass-border bg-black/40">
        <div className="flex items-center border-b border-glass-border bg-white/[0.03] px-2 py-0.5">
          <span className="font-mono text-[10px] lowercase tracking-wide text-zinc-400">{m[1] || 'code'}</span>
        </div>
        <pre className="code-view overflow-x-auto p-2 text-[11.5px] leading-relaxed text-zinc-300">
          <code>{highlight(m[2].replace(/\n$/, ''), langFor(m[1], m[2]))}</code>
        </pre>
      </div>,
    );
    last = re.lastIndex; i++;
  }
  if (last < text.length) {
    out.push(<div key={`${keyBase}tail`} className={proseCls}
                  dangerouslySetInnerHTML={{ __html: renderMarkdown(text.slice(last), 0, false, false) }} />);
  }
  return out;
}

/** Where the tool calls land inside the thinking stream. Tool events arrive
 *  as their own frames between thinking deltas, so the timeline interleaves
 *  them at the offset they fired (each row carries the `atLen` of the
 *  thinking text at that moment). Rendering one block of text then a list
 *  of tools the reader watched happen would flatten exactly the bit that
 *  makes the agent's work legible. */
type SeqItem =
  | { kind: 'think'; text: string }
  | { kind: 'text'; text: string }
  | { kind: 'tool'; row: ToolRow };

/** One turn as a single chronological sequence: thinking slices (by char
 *  offset), visible narration segments (by tool anchor) and tool rows,
 *  merged in arrival order. The render groups contiguous think/tool items
 *  into "used" blocks; narration segments stand outside them, in the main
 *  flow, exactly where the agent said them. */
function turnSeq(t: Turn): SeqItem[] {
  const thinking = t.thinking || '';
  const byAt = [...t.tools].sort((a, b) => (a.atLen ?? 0) - (b.atLen ?? 0));
  const segs = t.textSegs || [];
  const items: SeqItem[] = [];
  let cursor = 0;
  let segIdx = 0;
  const flushSegs = (upto: number) => {
    while (segIdx < segs.length && segs[segIdx].at <= upto) {
      items.push({ kind: 'text', text: segs[segIdx].text });
      segIdx++;
    }
  };
  byAt.forEach((row, i) => {
    const at = row.atLen ?? thinking.length;
    if (at > cursor) {
      items.push({ kind: 'think', text: thinking.slice(cursor, at) });
      cursor = at;
    }
    flushSegs(i);
    items.push({ kind: 'tool', row });
  });
  if (cursor < thinking.length) items.push({ kind: 'think', text: thinking.slice(cursor) });
  flushSegs(byAt.length - 1);
  return items;
}

function ThinkingTimeline({ thinking, tools, running, textSegs, onFileRefClick }: {
  thinking?: string;
  tools: ToolRow[];
  running: boolean;
  /** Visible narration segments anchored by tool count (Turn.textSegs).
   *  Segments anchored at the final tool count are the closing answer and
   *  render below the timeline instead — everything earlier interleaves. */
  textSegs?: Array<{ at: number; text: string }>;
  onFileRefClick?: (p: string) => void;
}) {
  const text = thinking || '';
  const byAt = [...tools].sort((a, b) => (a.atLen ?? 0) - (b.atLen ?? 0));
  const parts: ReactNode[] = [];
  let cursor = 0;
  let segIdx = 0;
  const flushSegs = (upto: number) => {
    while (segIdx < (textSegs?.length || 0) && textSegs![segIdx].at <= upto) {
      const seg = textSegs![segIdx++];
      parts.push(
        <li key={`seg${segIdx}`} className="min-w-0 px-3 py-0.5">
          <AnswerBody text={seg.text} onFileRefClick={onFileRefClick} />
        </li>,
      );
    }
  };
  byAt.forEach((row, i) => {
    const at = row.atLen ?? text.length;
    if (at > cursor) {
      parts.push(...thinkingNodes(text.slice(cursor, at), `t${cursor}`));
      cursor = at;
    }
    flushSegs(i);
    parts.push(<ToolRowItem key={row.id} row={row} running={running} />);
  });
  if (cursor < text.length) {
    parts.push(...thinkingNodes(text.slice(cursor), 'tail'));
  }
  /* Segments anchored before the last tool that no flush reached (their
     anchor equals a tool index already passed) still belong in sequence. */
  flushSegs(byAt.length - 1);
  return <ol className="ml-1.5 border-l border-glass-border py-1 pl-3">{parts}</ol>;
}

/** The Ctrl+Enter stack: queries waiting for the agent to finish. Rendered
 *  above the composer so a queued thought is visible, ordered and removable —
 *  a queue you cannot see is just a message that vanished. */
function QueueStack({ items, onRemove }: {
  items: string[];
  onRemove: (index: number) => void;
}) {
  if (!items.length) return null;
  return (
    <div className="-mb-px flex flex-col">
      {items.map((text, i) => (
        <div key={`${i}-${text.slice(0, 12)}`}
             className="animate-queue-in group/q relative z-10 flex items-center gap-2 rounded-t-xl border border-b-0 border-glass-border bg-surface-2 px-3 py-2 text-[12px]">
          <GripVertical size={13} aria-hidden
                        className="flex-none cursor-grab text-zinc-400" />
          <span className="min-w-0 flex-1 truncate text-zinc-300" title={text}>{text}</span>
          {items.length > 1 && (
            <span className="flex-none font-mono text-[10px] text-zinc-400">{i + 1}/{items.length}</span>
          )}
          <button type="button" onClick={() => onRemove(i)}
                  aria-label={`Remove queued message ${i + 1}`}
                  title="Remove from queue"
                  className="flex-none rounded p-0.5 text-zinc-400 opacity-60 transition hover:text-danger group-hover/q:opacity-100">
            <XCircle size={12} />
          </button>
        </div>
      ))}
    </div>
  );
}

export function AgentPanel({ sid, activePath, activeText, openFiles,
                             onOpenPath, onOpenInExplorer, insertRequest, model, disabled, onPending,
                             roots, onAddFolder,
                             onContext, onBrowseDisk,
                             projects, onOpenProject, onSwitchSession,
                             onFirstTask, onChanges, runs, onWatch,
                             onRunStarted, onNewSession, onUndo, onRedo, onTerminal,
                             onRefresh, branch, refreshBranch, setModel,
                             runsReady = true }: {
  sid: string;
  activePath: string;
  activeText: string;
  openFiles: string[];
  onOpenPath: (p: string) => void;
  /** Open a clicked file link in the Explorer preview (right panel). */
  onOpenInExplorer?: (p: string) => void;
  /** Text to insert into the composer (editor-selection popup submits here). */
  insertRequest?: { text: string; n: number } | null;
  /** The picker is GLOBAL by decision: a session records which model answered
   *  it, it does not configure one. The state lives in Studio so the session
   *  column and this panel show the same truth. */
  model: string;
  setModel: (v: string) => void;
  disabled: boolean;
  /** Tells the shell its unreviewed set is stale: one fetch owns that truth,
   *  and a second copy inside this panel is how the two disagree. */
  onPending?: () => void;

  roots: StudioRoot[];
  onAddFolder: () => void;
  /** Reports the context readout (chars used / ceiling) to the top bar. */
  onContext?: (chars: number, cap: number) => void;

  /** Open the in-app disk browser. */
  onBrowseDisk?: () => void;

  /** Every project the studio knows, with its sessions. */
  projects?: { path: string; name: string; sessions: StudioSession[] }[];
  onOpenProject?: (path: string) => void;
  onSwitchSession?: (sid: string) => void;
  /** Called with the first task text, so the session gets a readable name in
   *  the left column instead of "New session - 2026-11-06". */
  onFirstTask?: (text: string) => void;
  /** Opens the workbench on the unreviewed changes. */
  onChanges?: () => void;
  /** The session's runs, newest first. Owned by the shell because the left
   *  column shows the same numbers, and two copies of a live count drift. */
  runs: StudioRun[];
  /** Open the watcher stream. Called when a run starts, since the server
   *  closes the stream whenever nothing is live. */
  onWatch?: () => void;
  /** Tell the shell a run began, so it can refresh the list immediately. */
  onRunStarted?: (run: StudioRun) => void;
  /** `/new`, `/undo` and `/terminal` are the shell's verbs, not this panel's:
   *  a session switch, a checkpoint restore and a dock. Missing ones say so
   *  in the transcript instead of quietly sending the word to the model. */
  onNewSession?: () => void;
  onUndo?: () => Promise<string> | string;
  /** `/redo`: put back what the last `/undo` replaced. */
  onRedo?: () => Promise<string> | string;
  onTerminal?: () => void;
  /** Re-read the shell's own state (used by `/checks` to refresh the rail). */
  onRefresh?: () => void;
  /** The branch the session's folders point at, read by the shell (it shares
   *  the read with the session column rather than paying for a second
   *  `git status` on mount). */
  branch: string | null;
  refreshBranch: () => void;
  /** False until the session's run list is in. While it is false the panel shows
   *  a calm skeleton instead of the empty-state hero — otherwise a session with
   *  a finished, billed answer flashed the hero for a frame before the replay
   *  landed, which is what "switching sessions blinks" was. */
  runsReady?: boolean;
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState('');
  /* Selection-popup submits land here: append with a line break, then focus
     the composer so the person can finish the thought and send. */
  const lastInsertN = useRef(0);
  useEffect(() => {
    if (!insertRequest || insertRequest.n === lastInsertN.current) return;
    lastInsertN.current = insertRequest.n;
    setInput((prev) => (prev.trim()
      ? `${prev.replace(/\s*$/, '')}\n${insertRequest.text}`
      : insertRequest.text));
    requestAnimationFrame(() => composerRef.current?.focus());
  }, [insertRequest]);
  /* Thinking effort (gateway reasoning low/medium/high), persisted per
     window. Empty = unset — the gateway's own defaults apply exactly as
     before effort existed. Supported-ness is per selected model. */
  const [effort, setEffort] = useState<string>(() => {
    try { return localStorage.getItem('aria.studio.effort') || ''; }
    catch { return ''; }
  });
  useEffect(() => {
    try {
      if (effort) localStorage.setItem('aria.studio.effort', effort);
      else localStorage.removeItem('aria.studio.effort');
    } catch { /* private mode */ }
  }, [effort]);
  /* Per-model thinking levels from the gateway roster — NOT one menu for
     every model. A model that declares no reasoning parameter gets an empty
     list (menu hidden); a model the roster does not know (a non-Kilo pin)
     keeps the full set and the gateway strips what it cannot honour. Auto
     resolves through the roster's default model once it lands. */
  const [effortsByModel, setEffortsByModel] = useState<Record<string, string[]>>({});
  const [ctxWinByModel, setCtxWinByModel] = useState<Record<string, number>>({});
  const [rosterDefault, setRosterDefault] = useState('');
  const [rosterLoaded, setRosterLoaded] = useState(false);
  useEffect(() => {
    let live = true;
    void api.models(false, true)
      .then((r) => {
        if (!live) return;
        const m: Record<string, string[]> = {};
        const w: Record<string, number> = {};
        for (const mm of r.models || []) {
          m[mm.id] = Array.isArray(mm.reasoning_efforts)
            ? mm.reasoning_efforts
            : mm.supports_reasoning ? ['low', 'medium', 'high'] : [];
          if (mm.context_length) w[mm.id] = mm.context_length;
        }
        setEffortsByModel(m);
        setCtxWinByModel(w);
        setRosterDefault(r.default || '');
        setRosterLoaded(true);
      })
      .catch(() => { /* unknown support: the gateway still enforces caps */ });
    return () => { live = false; };
  }, []);
  const efforts: string[] = !model
    ? (rosterDefault && effortsByModel[rosterDefault] ? effortsByModel[rosterDefault] : ['low', 'medium', 'high'])
    : (model in effortsByModel ? effortsByModel[model] : ['low', 'medium', 'high']);
  /* A persisted effort the newly selected model cannot honour would be sent
     and silently stripped — clear it the moment the roster says so. */
  useEffect(() => {
    if (rosterLoaded && effort && !efforts.includes(effort)) setEffort('');
  }, [rosterLoaded, efforts, effort]);
  /* Attach-from-disk: OS picker on the server, copy into the workspace,
     insert the returned @-reference. */
  const pickDiskFile = useCallback(async (): Promise<string | null> => {
    try {
      const r = await api.studioPickFile(sid);
      return r?.rel || null;
    } catch { return null; }
  }, [sid]);
  /* Queries typed while the agent is busy. Ctrl+Enter pushes here instead of
     sending; the stack drains one at a time as each run finishes. */
  const [queue, setQueue] = useState<string[]>([]);
  /* True from mount until the replay says "here are the turns" or "there are
     none". Without this gate the empty hero paints for one frame between the
     runs list arriving and the frames loading — the refresh flash. */
  const [replaying, setReplaying] = useState(true);
  /* The floating ↓ appears only when the reader has scrolled away from the
     newest turn — when they are already at the bottom it would be noise. */
  const [showScrollDown, setShowScrollDown] = useState(false);
  const [running, setRunning] = useState(false);
  /* The run this tab is driving. Set from the `started` frame, and the only
     way to stop the AGENT rather than this fetch. */
  const [runId, setRunId] = useState('');
  /* A run this tab did not start but is now following: replay found it still
     live (started in another tab, or before a reload), so the transcript is
     tailed by line-cursor polls instead of a frozen snapshot with a spinner
     that never settles. The cursor lives in a ref; the state only arms the
     poll. */
  const [tail, setTail] = useState<{ sid: string; runId: string; turnId: string } | null>(null);
  const tailCursor = useRef(0);
  const runIdRef = useRef('');
  runIdRef.current = runId;
  const patch = useCallback((id: string, fn: (t: Turn) => Turn) => {
    setTurns((all) => all.map((t) => (t.id === id ? fn(t) : t)));
  }, []);
  /* Problems the person attached with `#`. Held here, not in the composer, so
     a replayed transcript and the live chips read the same list. */
  const [problems, setProblems] = useState<ProblemRow[]>([]);
  /* The newest plan that still has work left. It is painted on the composer,
     not in the transcript: a checklist belongs beside the box you are typing in
     while the agent works, and it disappears when the last step is done. */
  const livePlan = useMemo(() => {
    for (let i = turns.length - 1; i >= 0; i--) {
      const p = turns[i].plan;
      if (p?.length) {
        return p.every((s) => /done|complete/i.test(s.status)) ? undefined : p;
      }
    }
    return undefined;
  }, [turns]);
  /* `@browser` — the page this session's browser is on, read on demand. */
  const [browserPage, setBrowserPage] = useState<BrowserPageRef | null>(null);
  const refreshBrowserPage = useCallback(async () => {
    try {
      const s = await api.studioBrowserStatus(sid);
      if (!s.running) { setBrowserPage(null); return; }
      const p = await api.studioBrowserPage(sid, 'read');
      const log = await api.studioBrowserEvents(sid, 'console');
      setBrowserPage({
        url: String(p.url || s.url || ''),
        text: String(p.text || ''),
        title: '',
        errors: (log.events || []).filter((e) => e.level === 'error')
          .map((e) => String(e.text || '')).slice(0, 8),
      });
    } catch { setBrowserPage(null); }
  }, [sid]);
  /* The composer's live readout: hops used against the server's own cap, and
     the wall clock of the run rather than of the render loop. */
  const [meta, setMeta] = useState<RunMeta>({});
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!running) return undefined;
    const t = setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [running]);
  void tick;
  /* Ask ⇄ Agent is the read-only switch, surfaced as a mode rather than a
     checkbox: it decides whether the agent can touch a file at all, which is
     the first thing a user wants to see, not a footnote. Mode + approval are
     persisted PER SESSION: they used to reset to Plan/manual on every
     remount, silently revoking a person's standing trust choice mid-work. */
  const modeKey = `aria.studio.mode.${sid}`;
  const savedMode = (() => {
    try {
      const raw = localStorage.getItem(`aria.studio.mode.${sid}`);
      return raw ? (JSON.parse(raw) as { readOnly?: boolean; approval?: string }) : {};
    } catch { return {}; }
  })();
  const [readOnly, setReadOnly] = useState<boolean>(!!savedMode.readOnly);
  /* Manual → auto files → auto files+commands. Three levels, one control,
     because "auto" as a checkbox hid the fact that running the project's own
     checks is a different risk from editing a file. */
  const [approval, setApproval] = useState<'manual' | 'files' | 'files+exec'>(
    savedMode.approval === 'files' || savedMode.approval === 'files+exec'
      ? savedMode.approval : 'manual');
  useEffect(() => {
    try {
      localStorage.setItem(modeKey, JSON.stringify({ readOnly, approval }));
    } catch { /* private mode: mode just resets next visit */ }
  }, [modeKey, readOnly, approval]);
  /* An approval this tab owes an answer to. Rendered as a card in the
     transcript, never a modal: a modal blocks the rest of the surface while a
     decision that belongs inline is being asked for. */
  const [asked, setAsked] = useState<Record<string, unknown> | null>(null);
  const askedRef = useRef<Record<string, unknown> | null>(null);
  askedRef.current = asked;
  /* Ids this tab already answered, so the reattach poll below cannot
     resurrect a card in the window between the POST and the server
     dropping its registry entry. */
  const answeredRef = useRef<Set<string>>(new Set());
  const [menu, setMenu] = useState<'' | 'mode' | 'approval' | 'folder' | 'model' | 'projects' | 'attach' | 'effort'>('');
  const abortRef = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);
  /* Only chase the bottom when the reader is already there — a person who
     scrolled up to reread an answer must not be yanked down by the next
     delta. */
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 160) {
      el.scrollTop = el.scrollHeight;
    }
  }, [turns]);

  /* Replay on mount: the run this session finished last is rebuilt from its
     transcript, so a reload does not throw away an answer that was already
     paid for.
     *
     Frames are folded through the same reducer the live stream uses
     (`foldFrame`), which is the only reason a replay cannot disagree with a
     live run about what the transcript looked like.
     *
     It waits for the run LIST rather than running on the mount tick: on a
     cold load `runs` is still empty when this panel first renders, and an
     effect keyed only on `sid` then decided there was nothing to replay —
     which is why reloading the studio landed on the hero question with a
     finished, billed answer missing from the transcript. `replayedFor` keeps
     it to exactly one replay per session, so a `runs` update that arrives
     while the person is working cannot overwrite the live transcript. */
  const replayedFor = useRef('');
  const sidRef = useRef(sid);
  sidRef.current = sid;
  const mounted = useRef(true);
  useEffect(() => () => { mounted.current = false; }, []);
  /* A session switch is a different conversation: clear the transcript, or the
     next session shows the previous one's turns (or nothing, if the replay was
     skipped because the old turns were still in state). */
  const prevSid = useRef(sid);
  useEffect(() => {
    if (prevSid.current === sid) return;
    prevSid.current = sid;
    setTurns([]);
    setRunning(false);
    setRunId('');
    setTail(null);
    replayedFor.current = '';
    setReplaying(true);
  }, [sid]);
  useEffect(() => {
    if (!runsReady) return;                            // the run list is still in flight
    if (replayedFor.current === sid) return;
    replayedFor.current = sid;                         // claim the decision once
    if (turns.length) { setReplaying(false); return; }
    /* Load ALL prior runs, oldest first, up to _CODE_ASK_HISTORY_TURNS
       turns (8) so the agent can see the full conversation history rather
       than just the most recent turn. Live ones are candidates too: a run
       still `waiting` on an approval is exactly the transcript a reload
       must rebuild — the old filter kept only finished runs whenever any
       existed, so the waiting one (and its card) vanished from the panel
       while the server kept it parked. */
    if (!runs.length) { setReplaying(false); return; }  // genuinely empty session
    const mySid = sid;
    (async () => {
      try {
        /* Oldest first — runs are newest-first; take the last 8 (the history
           window) and reverse so a reload restores the full conversation the
           next call will see, not just the most recent exchange. */
        const toLoad = runs.slice(0, 8).reverse();
        const rebuilt: Turn[] = [];
        let liveTail: { runId: string; turnId: string; cursor: number } | null = null;
        for (const run of toLoad) {
          const got = await api.studioRunFrames(mySid, run.id);
          if (!mounted.current || sidRef.current !== mySid) return;
          if (!got?.frames?.length) continue;
          rebuilt.push({ id: `replay-q-${run.id}`, role: 'user',
                         text: run.question, tools: [], running: false });
          const live = run.status === 'running' || run.status === 'waiting'
            || run.status === 'stopping';
          const aria: Turn = { id: `replay-a-${run.id}`, role: 'aria',
                                text: '', tools: [], running: live };
          for (const f of got.frames) foldFrame(aria, f);
          /* A `done` frame settles this itself; a run with none is still
             out there, and rendering it finished (its tool rows reading
             `skipped`) was the reload lie this block exists to prevent. */
          aria.running = live && !aria.usage;
          if (live) {
            aria.run = run.id;
            /* Newest live run wins (the loop is oldest-first): its transcript
               is followed from the cursor this read ended at. */
            liveTail = { runId: run.id, turnId: aria.id,
                         cursor: typeof got.lines === 'number' ? got.lines : 0 };
          }
          aria.elapsed = Math.max(0, Math.round((run.ended || 0)
            - (run.started || 0)));
          if (!live) {
            void api.studioRunCost(mySid, run.id)
              .then((c) => setTurns((all) => all.map((t) => (t.id === `replay-a-${run.id}`
                ? { ...t, cost: c } : t))))
              .catch(() => { /* the token line stays, which is still the truth */ });
          }
          rebuilt.push(aria);
        }
        if (!mounted.current || sidRef.current !== mySid) return;
        /* A parked approval survives the reload: the registry still holds
           the exact frame, so rebuild the card from it (the transcript's
           copy folded into a dead tool row above and answered nothing). */
        try {
          const pend = await api.studioPendingPermission(mySid);
          if (mounted.current && sidRef.current === mySid && pend?.pending?.id) {
            setAsked(pend.pending as Record<string, unknown>);
            const prid = String(pend.pending.run || '');
            if (prid) setRunId(prid);
          }
        } catch { /* no card reconstructed; the transcript still shows */ }
        if (mounted.current && sidRef.current === mySid && rebuilt.length) {
          /* Never clobber a live turn: replay claimed its decision before
             the fetches, but a message sent DURING them is already on
             screen. Prepend the rebuilt history ahead of it instead of
             replacing it — order is chronological, nothing is lost. */
          setTurns((all) => (all.length ? [...rebuilt, ...all] : rebuilt));
        }
        /* A run still live at replay time gets followed, not just drawn:
           arm the tail poll below and adopt its id, so Stop addresses the
           run and its later frames land in this transcript as they happen. */
        if (liveTail && mounted.current && sidRef.current === mySid) {
          tailCursor.current = liveTail.cursor;
          setTail({ sid: mySid, runId: liveTail.runId, turnId: liveTail.turnId });
          setRunId(liveTail.runId);
          setRunning(true);
        }
      } catch { /* an empty transcript is simply an empty panel */ }
      finally { if (mounted.current && sidRef.current === mySid) setReplaying(false); }
    })();
    // `runs` is a dep because the list arrives after the first render, and
    // `replayedFor` — not the key — is what keeps this to one replay per
    // session. Every later runs update returns at the first line.
  }, [sid, runs, runsReady, turns.length]);

  /* Reattach to a parked approval this tab did not watch arrive — a reload
     (handled in the replay above), a second tab, or switching back to a
     session whose run is waiting on you. While any run of this session is
     `waiting` and this tab is not itself streaming (the stream owns the
     card then), ask the registry what is parked and show that card. A null
     answer clears a stale one — decided in another tab, or timed out. */
  const anyWaiting = runs.some((r) => r.status === 'waiting');
  useEffect(() => {
    if (!anyWaiting || running) return undefined;
    let live = true;
    const read = () => {
      void api.studioPendingPermission(sid)
        .then((r) => {
          if (!live || sidRef.current !== sid) return;
          const p = r?.pending;
          if (p?.id && answeredRef.current.has(String(p.id))) return;
          const cur = askedRef.current?.id;
          const next = p?.id ? String(p.id) : null;
          if (next !== (cur ? String(cur) : null)) {
            setAsked(p ? (p as Record<string, unknown>) : null);
            if (p?.run) setRunId(String(p.run));
          }
        })
        .catch(() => { /* the next beat lands */ });
    };
    read();
    const t = window.setInterval(read, 3000);
    return () => { live = false; window.clearInterval(t); };
  }, [sid, anyWaiting, running]);

  /* Tail a run this tab adopted at replay: poll its transcript by line
     cursor and fold each new frame through the same reducer the live stream
     uses, until the server reports the run no longer live. Without this a
     reload mid-run froze the transcript at the reload moment — spinner up,
     no more text, forever — while the run carried on without this tab.
     A `waiting` run tails too: frames pause at the approval, then continue
     the moment any tab answers it. */
  useEffect(() => {
    if (!tail || tail.sid !== sid) return undefined;
    let live = true;
    let busy = false;
    const read = async () => {
      if (busy || !live) return;
      busy = true;
      try {
        const got = await api.studioRunFrames(sid, tail.runId, tailCursor.current);
        if (!live || sidRef.current !== sid) return;
        if (typeof got?.lines === 'number') tailCursor.current = got.lines;
        const frames = got?.frames || [];
        if (frames.length) {
          patch(tail.turnId, (t) => {
            for (const f of frames) foldFrame(t, f as Record<string, unknown>);
            t.running = !!got.live && !t.usage;
            return t;
          });
        }
        if (!got?.live) {
          setTail(null);
          if (runIdRef.current === tail.runId) setRunning(false);
          void api.studioRunCost(sid, tail.runId)
            .then((c) => patch(tail.turnId, (t) => ({ ...t, cost: c })))
            .catch(() => { /* the token line stays, which is still true */ });
        }
      } catch { /* the next beat lands */ }
      finally { busy = false; }
    };
    void read();
    const iv = window.setInterval(() => { void read(); }, 1500);
    return () => { live = false; window.clearInterval(iv); };
  }, [sid, tail, patch]);

  /* Close any open composer menu on an outside click. The menus are the only
     overlay in this column, so one listener serves all three rather than three
     listeners racing each other shut. */
  useEffect(() => {
    if (!menu) return undefined;
    const onDown = (e: MouseEvent) => {
      const t = e.target;
      if (t instanceof Element && !t.closest('[data-composer-menu]')) setMenu('');
    };
    window.addEventListener('mousedown', onDown);
    return () => window.removeEventListener('mousedown', onDown);
  }, [menu]);

  /* The branch is read by the shell (it shares the read with the session
     column). Kept as props so the two never disagree. */

  /* The unreviewed-set truth is the shell's: one fetch owns it (the shell's
     `loadPending` feeds the session column and the changes bar). This panel's
     copy of it was how the two disagreed. */
  const refreshChanges = useCallback(() => {
    onPending?.();
  }, [onPending]);

  /* Ctrl+Enter lands here. The composer clears its own box; the stack is the
     visible record of what will run next. */
  const enqueue = useCallback((text: string) => {
    const t = text.trim();
    if (t) setQueue((q) => [...q, t]);
  }, []);
  const removeQueued = useCallback((index: number) => {
    setQueue((q) => q.filter((_, i) => i !== index));
  }, []);

  const send = useCallback(async (override?: string) => {
    const question = (override ?? input).trim();
    if (!question || running) return;
    setInput('');
    if (!turns.length) onFirstTask?.(question);
    setRunning(true);
    const userId = nextId();
    const ariaId = nextId();
    setTurns((all) => [...all,
      { id: userId, role: 'user', text: question, tools: [], running: false },
      { id: ariaId, role: 'aria', text: '', tools: [], running: true }]);
    const history = turns
    .slice(-(8 * 2))
    .map((t) => ({
      role: (t.role === 'user' ? 'user' : 'assistant') as 'user' | 'assistant',
      content: historyContent(t),
    }))
    .filter((m) => m.content !== '');

  const ctrl = new AbortController();
    abortRef.current = ctrl;
    let sawText = false;
    let hops = 0;
    /* Tool-row count as frames ARRIVE. The text-segment anchor must be
       captured when the chunk queues, not when the rAF flush runs: tool
       frames patch synchronously in the stream loop, so a flush-time count
       includes tools that had not happened yet when the words were spoken —
       narration landed after its own tools (the sequencing bug live paths
       had that replay never did). */
    let toolCount = 0;
    let ridRun = '';
    const startedAt = Date.now() / 1000;
    const deltaBuffer = { text: '', thinking: '', at: 0 };
    let deltaScheduled = false;
    const flushDeltas = () => {
      deltaScheduled = false;
      const { text, thinking, at } = deltaBuffer;
      deltaBuffer.text = '';
      deltaBuffer.thinking = '';
      deltaBuffer.at = toolCount;
      if (text) patch(ariaId, (t) => {
        /* Hop-boundary space + segment anchor, same rules as foldFrame's
           appendText: fragments within a hop stay welded; the first chunk
           of a new hop gets its separator and lands in the timeline at the
           current tool count. */
        const needSpace = t.hopBoundary && !!t.text && !/\s$/.test(t.text) && !/^\s/.test(text);
        const spaced = (needSpace ? ' ' : '') + text;
        const segs = (t.textSegs || []).map((s) => ({ ...s }));
        const lastSeg = segs[segs.length - 1];
        if (lastSeg && lastSeg.at === at) lastSeg.text += spaced;
        else segs.push({ at, text: spaced });
        return { ...t, text: t.text + spaced, textSegs: segs, hopBoundary: false };
      });
      if (thinking) patch(ariaId, (t) => ({ ...t, thinking: (t.thinking || '') + thinking }));
    };
    /* One flush per animation frame. The 45ms timer coalesced too coarsely —
       the stream read as "blocks of text landing" rather than text flowing;
       painting every delta at 60fps is what the rest of the console looks
       like. The cost is one patch() per frame, same work small deltas did
       before the batching existed. */
    const queueDelta = (kind: 'text' | 'thinking', chunk: string) => {
      if (kind === 'text' && !deltaBuffer.text) deltaBuffer.at = toolCount;
      deltaBuffer[kind] += chunk;
      if (deltaScheduled) return;
      deltaScheduled = true;
      requestAnimationFrame(flushDeltas);
    };
    setMeta({ startedAt, running: true, hops: 0,
             contextChars: question.length + activeText.length });
    try {
      for await (const f of api.codeAgentStream(
        question, activePath, activeText, history, ctrl.signal,
        model || undefined, undefined, openFiles,
        approval !== 'manual', readOnly,
        { tabs: openFiles, diagnostics: problems,
          ...(browserPage ? { browser_page: browserPage } : {}) },
        approval === 'files+exec',
        sid, sid, effort || undefined)) {
        /* Widened on purpose. `CodeAgentFrame` types the frames this app has
           always consumed; the skip/note/write fields come from the same
           `tool_result` frame and are simply not in the interface yet, and
           inventing optional fields there would make the old Code page's
           compiler check weaker to fix a studio lint. */
        const frame = f as CodeAgentFrame & {
          skipped?: boolean; note?: string; write?: boolean;
          /* `run` arrives on the `started` frame and is the id every later
             verb — Stop, cost, replay — is keyed on. Not in the shared
             interface yet, for the same reason as the fields above. */
          run?: string; sid?: string; turn?: string;
          /* The ceilings this run was given, and the gateway session its
             money lands in. Also slice-6 additions to a shared frame type. */
          max_hops?: number; max_context_chars?: number;
          gateway_session?: string;
          /* Tool-call arguments and result excerpt, so the timeline can show
             which file / lines / edit each call touched. */
          arguments?: Record<string, unknown>; result?: string;
          context_chars?: number;
          chars?: number; cap?: number;
          /* Display payloads + the model that answered, same story as above. */
          code?: string; output?: string; exit_code?: number;
          model?: string; mode?: string;
        };
        const kind = frame.type || '';
        if (kind === 'started') {
          /* The run's own id, from the server. Everything about stopping,
             listing and costing this agent hangs off it, so it is taken before
             any other frame can arrive — and the watcher stream is opened now,
             because the server closes it whenever nothing is live.
             The ceilings come on the same frame: the chip that says "hop 7"
             needs the cap the SERVER is enforcing, because a cap copied into
             this file is a number that quietly goes out of date. */
          const rid = String(frame.run || '');
          ridRun = rid;
          if (rid) {
            setRunId(rid);
            patch(ariaId, (t) => ({ ...t, run: rid,
                                    mode: frame.mode ? (frame.mode === 'ask' ? 'Plan' : 'Build') : t.mode,
                                    model: frame.model ? String(frame.model) : t.model,
                                    maxHops: frame.max_hops === undefined
                                      ? t.maxHops : Number(frame.max_hops),
                                    contextCap: frame.max_context_chars === undefined
                                      ? t.contextCap : Number(frame.max_context_chars),
                                    gwSession: frame.gateway_session
                                      ? String(frame.gateway_session) : t.gwSession }));
            setMeta((m) => ({ ...m,
                              maxHops: frame.max_hops === undefined
                                ? m.maxHops : Number(frame.max_hops),
                              contextCap: frame.max_context_chars === undefined
                                ? m.contextCap : Number(frame.max_context_chars) }));
            onWatch?.();
            onRunStarted?.({ id: rid, sid, question, status: 'running',
                             started: Date.now() / 1000, live: true });
          }
        } else if (kind === 'permission') {
          /* An approval request is a card in the transcript, never a modal: a
             modal freezes the surface that is asking to be read while the
             answer is being decided, and the run is parked either way.
             Flush first: narration spoken before this frame must anchor at
             the tool count BEFORE this row exists. */
          flushDeltas();
          toolCount += 1;
          setAsked(frame as unknown as Record<string, unknown>);
          patch(ariaId, (t) => ({ ...t, hopBoundary: true,
            tools: [...t.tools, {
              id: String(frame.id || 'ask'), name: String(frame.tool || 'write'),
              detail: String(frame.summary || ''), state: 'running',
              atLen: (t.thinking || '').length }] }));
        } else if (kind === 'delta' || kind === 'text') {
          sawText = true;
          queueDelta('text', frame.text || '');
        } else if (kind === 'thinking') {
          queueDelta('thinking', frame.text || '');
        } else if (kind === 'tool_call') {
          /* A tool call means a model call happened to make it, so this is the
             hop counter — read off the stream rather than guessed from elapsed
             time, and bounded by the server's own cap in the chip below. */
          flushDeltas();
          toolCount += 1;
          hops += 1;
          setMeta((m) => ({ ...m, hops }));
          patch(ariaId, (t) => ({ ...t, hopBoundary: true, tools: [...t.tools, {
            id: String(frame.id || frame.name || nextId()),
            name: String(frame.name || 'tool'),
            detail: frame.detail, state: 'running',
            args: frame.arguments,
            atLen: (t.thinking || '').length }] }));
        } else if (kind === 'tool_result') {
          flushDeltas();
          patch(ariaId, (t) => ({ ...t, hopBoundary: true, tools: t.tools.map((row) => (
            row.id === String(frame.id || '') || row.name === String(frame.name || '')
              && row.state === 'running'
              ? { ...row, ok: frame.ok !== false,
                  state: frame.skipped ? 'skipped' : 'done',
                  note: frame.note || row.note,
                  code: frame.code || row.code
                    || displayFieldsFromResult(String(frame.result || '')).code,
                  output: frame.output || row.output
                    || displayFieldsFromResult(String(frame.result || '')).output,
                  exitCode: typeof frame.exit_code === 'number' ? frame.exit_code
                    : (row.exitCode ?? displayFieldsFromResult(String(frame.result || '')).exitCode),
                  result: String(frame.result || '').slice(0, 600) || row.result }
              : row)) }));
          /* Any write tool, not just one of them. The trigger used to name
             `write_file` alone, which is not a tool this agent has: an
             `edit_file` or `create_file` landed on disk and the panel kept
             showing nothing until the next reload — the review list looked
             empty right after the change that created it. */
          if (frame.write || /^(edit_file|create_file|update_file|write_file|delete_file|make_dir)$/.test(String(frame.name || ''))) {
            void refreshChanges();
          }
        } else if (kind === 'context') {
          setMeta((m) => ({ ...m,
            contextChars: Number(frame.chars || 0) || m.contextChars,
            contextCap: Number(frame.cap || 0) || m.contextCap }));
        } else if (kind === 'status') {
          if (!sawText) patch(ariaId, (t) => ({ ...t, text: t.text || '' }));
        } else if (kind === 'verify') {
          flushDeltas();
          toolCount += 1;
          patch(ariaId, (t) => ({ ...t, tools: [...t.tools, {
            id: `v${t.tools.length}`, name: 'verify',
            detail: frame.ok ? 'checks passed' : (frame.error || 'checks failed'),
            ok: !!frame.ok, state: 'done' }] }));
        } else if (kind === 'done') {
          flushDeltas();
          setAsked(null);
          setRunId('');
          const elapsed = Math.max(0, Math.round(Date.now() / 1000 - startedAt));
          patch(ariaId, (t) => ({
            ...t, running: false,
            model: frame.model ? String(frame.model) : t.model,
            text: t.text || String(frame.answer || ''),
            stopped: frame.stopped || undefined,
            elapsed,
            usage: { in: Number(frame.input_tokens || 0),
                     out: Number(frame.output_tokens || 0) },
          }));
          setMeta((m) => ({ ...m, running: false,
            contextChars: Number(frame.context_chars || 0) || m.contextChars }));
          /* The money, from the gateway ledger under this run's own session.
             Tokens x a price typed into this file is not a cost: it misses
             cache reads, reasoning tokens and every hop that failed after
             being billed. A failure here leaves `cost` unset and the panel
             shows the token counts it has, which is honest, rather than $0. */
          if (ridRun) {
            void api.studioRunCost(sid, ridRun)
              .then((c) => patch(ariaId, (t) => ({ ...t, cost: c })))
              .catch(() => patch(ariaId, (t) => ({ ...t,
                cost: { unknown: true, usd: null,
                        note: 'the ledger was not reachable' } })));
          }
        } else if (kind === 'error') {
          patch(ariaId, (t) => ({ ...t, running: false,
            error: frame.error || frame.text || 'the run failed' }));
          setMeta((m) => ({ ...m, running: false }));
        }
      }
    } catch (e) {
      patch(ariaId, (t) => ({ ...t, running: false,
        error: e instanceof Error ? e.message : String(e) }));
    } finally {
      flushDeltas();
      setRunning(false);
      abortRef.current = null;
      void refreshChanges();
    }
  }, [input, running, turns.length, turns, activePath, activeText, openFiles, approval,
      readOnly, model, sid, patch, refreshChanges, onFirstTask, onWatch,
      onRunStarted, problems, browserPage]);

  /* Drain the Ctrl+Enter stack: each finished run releases the next query.
     Keyed on `running` and `queue`, so it fires exactly when a run ends (or
     when a query is queued while idle) and never mid-run. */
  useEffect(() => {
    if (running || !queue.length) return;
    const [next, ...rest] = queue;
    setQueue(rest);
    void send(next);
  }, [running, queue, send]);

  /* A local note in the transcript. Commands answer here rather than in a
     toast: the record of what was asked and what happened belongs in the same
     column as the conversation, and a toast is gone before it is read. */
  const note = useCallback((text: string, tone: 'info' | 'warn' = 'info') => {
    setTurns((all) => [...all, { id: nextId(), role: 'note', tone,
                                 text, tools: [], running: false } as Turn]);
  }, []);

  /* A `file-ref` button in the answer: a path goes to the review surface;
     a bare filename (`renamed.txt`, `app.py`) goes through the mentions
     route — exactly one exact match opens it, anything else says so in the
     transcript rather than guessing. */
  const resolveRefTo = useCallback((ref: string, open: (p: string) => void,
    onAmbiguous?: () => void) => {
    /* A leading ./ is the composer's own relative vocabulary; strip it before
       deciding it is a bare filename or a path. */
    const cleaned = ref.replace(/^(?:\.[\\/])+/, '');
    const bare = !/[\\/]/.test(cleaned) && !/^[A-Za-z]:/.test(cleaned);
    if (!bare) { open(cleaned); return; }
    void (async () => {
      try {
        const r = await api.studioMentions(sid, cleaned);
        const exact = (r.matches || []).filter((m) =>
          !m.dir && m.name && m.name.toLowerCase() === cleaned.toLowerCase());
        if (exact.length === 1) { open(exact[0].path); return; }
        // Ambiguous or absent: still surface the Explorer (open('') opens the
        // panel without a preview) so the person can pick from the tree —
        // a dead click that only posts a note reads as broken.
        onAmbiguous?.();
        note(exact.length
          ? `${exact.length} files are called ${cleaned} — open one from the tree instead`
          : `no file called ${cleaned} in this session's folders`, 'warn');
      } catch {
        note(`could not look for ${cleaned}`, 'warn');
      }
    })();
  }, [sid, note]);

  /* Clicking a file link opens it in the Explorer on the right. */
  const openRefInExplorer = useCallback((ref: string) => {
    resolveRefTo(
      ref,
      (p) => (onOpenInExplorer ?? onOpenPath)?.(p),
      () => (onOpenInExplorer ?? onOpenPath)?.(''),
    );
  }, [resolveRefTo, onOpenInExplorer, onOpenPath]);

  /** The `/` commands. Each one either is a verb this panel owns, delegates
   *  to the shell through a prop, or says plainly that it is not wired — the
   *  last of those being the only honest alternative to sending "/undo" to the
   *  model as a question and letting it pretend. */
  const runCommand = useCallback(async (name: string, rest: string) => {
    if (name === 'stop') { if (running) await stopRef.current?.(); else note('nothing is running', 'warn'); return; }
    if (name === 'new') {
      if (onNewSession) { onNewSession(); note('started a new session'); }
      else note('the shell did not give this panel a way to start a session', 'warn');
      return;
    }
    if (name === 'undo') {
      if (!onUndo) { note('undo is not wired into this shell', 'warn'); return; }
      const msg = await onUndo();
      note(msg || 'restored the last checkpoint');
      return;
    }
    if (name === 'redo') {
      if (!onRedo) { note('redo is not wired into this shell', 'warn'); return; }
      const msg = await onRedo();
      note(msg || 'put back what the last undo replaced');
      return;
    }
    if (name === 'review') { onChanges?.(); note('opened the review editor'); return; }
    if (name === 'terminal') {
      if (onTerminal) { onTerminal(); note('showed the dock'); }
      else note('the terminal is a later slice', 'warn');
      return;
    }
    if (name === 'roots') {
      note(roots.length
        ? `this session holds: ${roots.map((r) => r.name).join(', ')}`
        : 'this session holds no folder yet', roots.length ? 'info' : 'warn');
      return;
    }
    if (name === 'checks') {
      note('running the project checks…');
      try {
        const r = await api.codeChecks(undefined, undefined, sid);
        setProblems(checksToRows(r));
        note(`${checksSummary(r)}\n\n`
             + (r.results || []).filter((x) => !x.ok && x.available !== false)
               .map((x) => `--- ${x.tool} ---\n${String(x.stderr || x.stdout || '').slice(0, 1200)}`)
               .join('\n\n') || 'no output', r.ok ? 'info' : 'warn');
        onRefresh?.();
      } catch (e) {
        note(`the checks could not run: ${e instanceof Error ? e.message : e}`, 'warn');
      }
      return;
    }
    if (name === 'verify') {
      /* The verification half of the loop: run the project's checks and say
         plainly whether the work passes, so a turn cannot report success on
         an unverified change. */
      note('verifying the project…');
      try {
        const r = await api.codeChecks(undefined, undefined, sid);
        setProblems(checksToRows(r));
        const ran = (r.results || []).filter((x) => x.available !== false);
        const bad = ran.filter((x) => !x.ok);
        /* Nothing ran is not a pass. A project with no detectable checker used
           to fall through to "verify passed", which is the one sentence this
           command exists to prevent. */
        note(!ran.length
          ? `verify could not run: ${String(r.error || 'no checker detected — '
             + 'nothing verified this change')}`
          : bad.length
            ? `verify failed: ${bad.map((x) => x.tool).join(', ')}`
            : `verify passed · ${checksSummary(r)}`,
             bad.length || !ran.length ? 'warn' : 'info');
        onRefresh?.();
      } catch (e) {
        note(`verify could not run: ${e instanceof Error ? e.message : e}`, 'warn');
      }
      return;
    }
    if (name === 'commit-msg') {
      note('drafting a commit message from the staged diff…');
      try {
        const r = await api.studioCommitMsg(sid, rest !== 'working', model || undefined);
        if (r?.error) { note(`no message: ${r.error}`, 'warn'); return; }
        const text = String(r.text || '');
        setInput(text);
        composerRef.current?.focus();
        note([
          `wrote from the ${r.staged ? 'STAGED' : 'WORKING'} diff in ${r.repo}`,
          `${r.files?.length ?? 0} file(s) changed, `
            + `${r.files_with_diffs?.length ?? 0} with their hunks`,
          r.truncated
            ? `hunks left out (named to the model, not shown): ${r.omitted?.join(', ')}`
            : '',
          'the text is in the composer — nothing has been committed.',
        ].filter(Boolean).join('\n'));
      } catch (e) {
        note(`the commit message failed: ${e instanceof Error ? e.message : e}`, 'warn');
      }
      return;
    }
    note(`/${name} is not a command this studio has. The list the server owns `
         + 'is what this popup shows, so an unknown verb is a real gap, not a '
         + 'typo to guess at.', 'warn');
  }, [running, sid, model, roots, note, onChanges, onNewSession, onTerminal,
      onUndo, onRedo, onRefresh, setInput]);

  const patchPendingStop = useCallback((why: string) => {
    setTurns((all) => all.map((t) => (t.running
      ? { ...t, running: false, stopped: why }
      : t)));
  }, []);

  /* Stop the AGENT, not just this view. Two verbs, both needed:
       - the registry stop ends the loop at its next hop, from any tab;
       - aborting the fetch closes this stream.
     Doing only the second is what the old panel did, and it left the model
     buying calls after the user pressed Stop. The abort follows the stop
     rather than replacing it, and the label says which one happened. */
  const stop = useCallback(async () => {
    if (runId) {
      const r = await api.studioRunStop(sid, runId).catch(() => null);
      if (r && r.ok === false) {
        // Not live any more: the run finished between the last frame and the
        // click. Say that instead of pretending the button worked.
        patchPendingStop(String(r.error || 'that run had already finished'));
        return;
      }
    }
    abortRef.current?.abort();
    patchPendingStop(runId ? 'stopped at the next hop' : 'closed this view');
  }, [runId, sid, patchPendingStop]);

  /* `/stop` is defined above `stop` in this file, and a callback that closed
     over it would capture the first render's version. A ref keeps one truth. */
  const stopRef = useRef<typeof stop | null>(null);
  stopRef.current = stop;

  /** Answer one parked write. The run is waiting on exactly this POST, so a
   *  card with no answer path is a hung agent, and a refusal is a real answer
   *  — the model is told and carries on rather than stalling. */
  const answer = useCallback(async (id: string, approve: boolean, remember = false) => {
    if (id) answeredRef.current.add(id);
    setAsked(null);
    try {
      await api.codePermission(id, approve, remember);
    } catch (e) {
      setTurns((all) => all.map((t) => (t.running
        ? { ...t, error: `the approval could not be sent: ${e instanceof Error ? e.message : e}` }
        : t)));
    }
  }, []);

  /* The file-level keep/revert verbs used to live in this column. They moved
     to the review surface, where a decision is made per hunk against the
     baseline the server will actually restore to — two panels offering two
     different "revert this file" buttons is how a user ends up undoing work
     they had already accepted. */
  /* Refresh on mount and whenever the session changes — keyed on `sid`, NOT on
     `refreshChanges`. The callback's identity depends on a prop the parent
     recreates each render, so depending on it made this effect re-run on every
     render: fetch → setChanges → render → new callback → fetch. Unbounded,
     three requests a round, and the page stops responding. A child must never
     be able to be driven in circles by an unstable parent. */
  const refreshRef = useRef(refreshChanges);
  refreshRef.current = refreshChanges;
  useEffect(() => { void refreshRef.current(); }, [sid]);

  /* Two states, not one: `empty` = nothing is coming (render the hero), `settling`
     = the list hasn't arrived yet (render a calm skeleton). Showing the hero
     before runsReady made every session switch flash it. */
  const empty = !turns.length && runsReady && !replaying;
  const settling = !turns.length && (!runsReady || replaying);
  /* The context ring: how much of the selected model's window this session has
     used. Before the first run there is no measurement, and the ring says so
     rather than claiming "0%" of a window it never saw. */
  const ctxChars = meta.contextChars || 0;
  /* The ring's denominator is the SELECTED model's real context window
     (roster context_length, in tokens, ×4 to the chars domain the server
     reports in). It used to be the server's max_context_chars — the
     elision ceiling, a fixed budget unrelated to which model was picked —
     so the ring measured share-of-elision-cap while its label claimed
     share-of-model-window, and switching models never changed it. The
     server cap remains the fallback for models the roster doesn't know. */
  const winTokens = ctxWinByModel[model || rosterDefault] || 0;
  const ctxCap = winTokens ? winTokens * 4 : (meta.contextCap || 0);
  /* The top bar draws the ring; this is the only wire it needs. */
  useEffect(() => { onContext?.(ctxChars, ctxCap); }, [ctxChars, ctxCap, onContext]);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div ref={scroller}
           onScroll={(e) => {
             const el = e.currentTarget;
             setShowScrollDown(el.scrollHeight - el.scrollTop - el.clientHeight > 160);
           }}
           className={'relative min-h-0 flex-1 overflow-auto '
             + (empty ? 'flex flex-col items-center justify-center px-4' : 'px-4 py-4')}>
        {settling && (
          <div aria-hidden
               className="mx-auto flex w-full max-w-[700px] flex-col gap-3 pt-6">
            {[0, 1, 2].map((i) => (
              <div key={i} className="h-[72px] animate-pulse rounded-sm border border-white/5 bg-white/[0.03]" />
            ))}
          </div>
        )}
        {empty && (
          <div className="flex w-full max-w-[700px] flex-col items-center">
            {/* Pixel wordmark. No icon tile, no sentence — the composer is the
                action. Brand violet, monospace. */}
            <h1 aria-label="Aria"
                className="mb-5 select-none text-center font-mono text-[40px] font-black uppercase leading-none tracking-[0.2em] text-zinc-50"
                style={{ textShadow: '2px 2px 0 rgba(109,74,255,0.35)' }}>
              ARIA
            </h1>
            <p className="mb-6 text-[11px] ide-dim tracking-wider text-center uppercase">
              Agent-first coding workspace
            </p>
            {/* The only thing possible with no folder is opening one — make it
                the primary action instead of the small chip under the composer. */}
            <button type="button" onClick={() => onBrowseDisk?.()}
                    className="mb-4 flex items-center gap-2 rounded-sm border border-accent/30 bg-accent/5 px-3 py-1.5 text-[12px] font-medium text-accent transition-colors duration-150 hover:bg-accent/10 hover:border-accent/50">
              <FolderOpen size={13} className="text-accent" aria-hidden />
              Open a project folder
            </button>
            <Composer {...{ input, setInput, disabled, readOnly, setReadOnly,
                             approval, setApproval, menu, setMenu, roots,
                             onAddFolder, branch, refreshBranch, running, send, stop,
                             composerRef, wide: true, sid, model, setModel, plan: livePlan, onEnqueue: enqueue,
                             onCommand: (n: string, r: string) => { void runCommand(n, r); },
                             meta, problems, setProblems, onPickFile: onOpenPath,
                             effort, setEffort, efforts, onPickDiskFile: pickDiskFile,
                             browserPage, setBrowserPage, onBrowseDisk, projects, onOpenProject, onSwitchSession,
                             refreshBrowser: refreshBrowserPage }} />
          </div>
        )}

        {!empty && (
          <div className="mx-auto flex w-full max-w-[700px] flex-col gap-3">
            {turns.map((t) => (
              <div key={t.id} className="min-w-0">
                {t.role === 'note' ? (
                  /* A command's report, in the transcript's order but visibly
                     not the agent's voice — the alternative is a `/checks`
                     output that reads like an answer nobody asked for. */
                  <p role="status"
                     className={'whitespace-pre-wrap break-words rounded-sm border px-2.5 py-1.5 font-mono text-[11px] leading-snug '
                       + (t.tone === 'warn'
                         ? 'border-warn/40 bg-warn-dim text-warn'
                         : 'border-glass-border bg-surface-1 text-zinc-300')}>
                    {t.text}
                  </p>
                ) : t.role === 'user' ? (
                  <div className="flex flex-col items-end">
                    <div className="max-w-[80%] rounded-sm border border-white/10 bg-white/[0.03] px-3 py-2">
                      <p className="whitespace-pre-wrap break-words font-sans text-[13px] leading-relaxed text-zinc-100">
                        {t.text}
                      </p>
                    </div>
                  </div>
                ) : (
                  <div className="space-y-2">
                    {(() => {
                      /* Sequential turn: the agent's visible words stand in the
                         main flow OUTSIDE the "used" work blocks, in the order
                         they were said; thinking+tools group into a collapsible
                         used block between narration segments. Only the closing
                         segment(s) render as the final answer below. Turns
                         without segments (recorded before anchoring) keep the
                         single used block + full text. */
                      const finalText = t.textSegs?.length
                        ? t.textSegs.filter((s) => s.at >= t.tools.length).map((s) => s.text).join('')
                        : t.text;
                      const summaryFor = (workTools: ToolRow[]) => (
                        <>
                          <Sparkles size={9} aria-hidden className="flex-none text-zinc-500" />
                          <span className="flex-none text-zinc-500">{t.running ? 'working' : 'used'}</span>
                          {!!workTools.length && (() => {
                            const parts = activitySummary(workTools).split(' ');
                            return (
                              <>
                                <span className="flex-none font-bold text-zinc-100">{parts[0]}</span>
                                <span className="min-w-0 truncate text-zinc-400">{parts.slice(1).join(' ')}</span>
                              </>
                            );
                          })()}
                          {!!workTools.filter((x) => x.ok === false).length && (
                            <span className="flex-none text-danger">{workTools.filter((x) => x.ok === false).length} failed</span>
                          )}
                        </>
                      );
                      if (!t.textSegs?.length) {
                        return (
                          <>
                            {(!!t.thinking || t.tools.length > 0) && (
                              <details open={t.running} className="group/act">
                                <summary className="flex cursor-pointer list-none items-center gap-1.5 px-2.5 py-1 text-[12px] transition-colors duration-150 hover:text-zinc-200">
                                  {summaryFor(t.tools)}
                                </summary>
                                <div className="border-t border-white/5">
                                  <ThinkingTimeline thinking={t.thinking} tools={t.tools}
                                                    running={t.running} />
                                </div>
                              </details>
                            )}
                            {finalText && <AnswerBody text={finalText} onFileRefClick={openRefInExplorer} />}
                          </>
                        );
                      }
                      type Block = { type: 'text'; text: string } | { type: 'work'; items: SeqItem[] };
                      const blocks: Block[] = [];
                      for (const it of turnSeq(t)) {
                        if (it.kind === 'text') blocks.push({ type: 'text', text: it.text });
                        else {
                          const lastBlock = blocks[blocks.length - 1];
                          if (lastBlock?.type === 'work') lastBlock.items.push(it);
                          else blocks.push({ type: 'work', items: [it] });
                        }
                      }
                      return (
                        <>
                          {blocks.map((b, bi) => b.type === 'text' ? (
                            <div key={`tx${bi}`} className="min-w-0">
                              <AnswerBody text={b.text} onFileRefClick={openRefInExplorer} />
                            </div>
                          ) : (
                            <details key={`wk${bi}`} open={t.running} className="group/act">
                              <summary className="flex cursor-pointer list-none items-center gap-1.5 px-2.5 py-1 text-[12px] transition-colors duration-150 hover:text-zinc-200">
                                {summaryFor(b.items.filter((x) => x.kind === 'tool').map((x) => (x as { row: ToolRow }).row))}
                              </summary>
                              <div className="border-t border-white/5">
                                <ol className="ml-1.5 border-l border-glass-border py-1 pl-3">
                                  {b.items.map((it, ii) => it.kind === 'tool' ? (
                                    <ToolRowItem key={it.row.id} row={it.row} running={t.running} />
                                  ) : (
                                    <Fragment key={`th${bi}-${ii}`}>
                                      {thinkingNodes(it.text, `w${bi}-${ii}`)}
                                    </Fragment>
                                  ))}
                                </ol>
                              </div>
                            </details>
                          ))}
                          {finalText && <AnswerBody text={finalText} onFileRefClick={openRefInExplorer} />}
                        </>
                      );
                    })()}
                    {t.stopped && !/\[stopped:/.test(t.text || '') && (
                      /* The run's reason arrives twice when there is no answer
                         to carry it: the server writes it into `answer` as
                         "[stopped: …]" AND the done frame keeps `stopped`.
                         Printing both showed the same sentence twice in two
                         typefaces, which reads as two different failures. */
                      /already-successful call/i.test(t.stopped || '') ? (
                        <p className="font-mono text-[11px] text-zinc-muted">
                          Paused after repeating a step — the work above is complete;
                          continue when you are ready.
                        </p>
                      ) : (
                        <p className="font-mono text-[11px] text-warn">stopped early: {t.stopped}</p>
                      )
                    )}
                    {t.error && (
                      <p className="font-mono text-[11px] text-danger">{t.error}</p>
                    )}
                    {/* One line: the money and the seconds, both measured.
                        `cost unknown` is spelled out rather than drawn as a
                        fake $0. The call and step counts live in the session
                        column (Usage) — they do not need to repeat here. */}
                    {(!!t.usage && (t.usage.in || t.usage.out)) || t.elapsed !== undefined ? (
                      <p className="font-sans text-[11px] text-zinc-400 leading-snug">
                        {[
                          t.mode,
                          t.model,
                          t.effort,
                          t.elapsed !== undefined && t.elapsed > 0 ? `${t.elapsed}s` : '',
                          t.usage?.out && t.elapsed && t.elapsed > 0
                            ? `${Math.round(t.usage.out / t.elapsed)} tok/s` : '',
                          t.cost && !t.cost.unknown
                            ? `$${(t.cost.usd ?? 0).toFixed(4)}`
                            : t.cost?.unknown
                              ? 'cost unknown (ledger unreachable)'
                              : t.running ? 'cost pending' : '',
                        ].filter(Boolean).join(' · ')}
                      </p>
                    ) : null}
                    {t.running && !t.text && (
                      <p className="font-sans text-[11px] text-zinc-400">working…</p>
                    )}
                  </div>
                )}
              </div>
            ))}

            {/* The parked write. Inline, in the order it happened, because the
                run is stopped right here and the context that explains the
                diff is the two lines above it. */}
            {asked && (
              <div role="group" aria-label="Approval requested"
                   className="rounded-sm border border-warn/40 bg-warn-dim p-2.5 mb-2">
                <p className="font-mono text-[11px] text-warn leading-snug">
                  The agent wants to {String(asked.tool || 'write')}
                  {asked.path ? <> · <span className="text-zinc-200">{String(asked.path)}</span></> : null}
                </p>
                {asked.summary ? (
                  <p className="mt-1 font-mono text-[11px] text-zinc-300 leading-snug">{String(asked.summary)}</p>
                ) : null}
                {asked.diff ? (
                  <pre className="mt-1.5 max-h-[200px] overflow-auto rounded-sm border border-glass-border bg-void p-1.5 font-mono text-[11px] leading-snug text-zinc-300">
                    {String(asked.diff).slice(0, 4000)}
                  </pre>
                ) : null}
                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <button type="button"
                          onClick={() => void answer(String(asked.id || ''), true)}
                          className="rounded-sm border border-accent/40 bg-accent/10 px-2 py-0.5 font-mono text-[11px] text-accent transition-colors duration-150 hover:bg-accent/20">
                    Approve
                  </button>
                  {asked.rememberable ? (
                    <button type="button"
                            onClick={() => void answer(String(asked.id || ''), true, true)}
                            title="Allow this exact command for the rest of this session"
                            className="rounded-sm border border-glass-border px-2 py-0.5 font-mono text-[11px] text-zinc-200 hover:bg-white/5">
                      Approve &amp; remember
                    </button>
                  ) : null}
                  <button type="button"
                          onClick={() => void answer(String(asked.id || ''), false)}
                          className="rounded-sm border border-danger/40 bg-danger-dim px-2 py-0.5 font-mono text-[11px] text-danger hover:bg-danger/20">
                    Refuse
                  </button>
                  <span className="min-w-0 flex-1 font-mono text-[11px] text-zinc-muted">
                    Refusing is an answer: the model is told and carries on.
                  </span>
                </div>
              </div>
            )}

          </div>
        )}
        {showScrollDown && (
          <button type="button"
                  onClick={() => scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: 'smooth' })}
                  aria-label="Scroll to bottom" title="Scroll to bottom"
                  className="sticky bottom-2 left-1/2 z-20 flex h-5 w-5 -translate-x-1/2 items-center justify-center rounded-sm border border-transparent bg-white/5 text-zinc-400 transition-colors duration-150 hover:bg-white/10 hover:text-zinc-200 hover:border-white/10">
            <ArrowDown size={11} />
          </button>
        )}
      </div>

      {/* With a transcript the composer stays the same card, pinned below it —
          one shape in both states, so the thing you type into never moves. */}
      {!empty && (
        <div className="flex-none px-4 pb-3">
          <div className="mx-auto w-full max-w-[700px]">
            <QueueStack items={queue} onRemove={removeQueued} />
            <Composer {...{ input, setInput, disabled, readOnly, setReadOnly,
                             approval, setApproval, menu, setMenu, roots,
                             onAddFolder, branch, refreshBranch, running, send, stop,
                             composerRef, wide: false, sid, model, onEnqueue: enqueue,
                             setModel, plan: livePlan,
                             onCommand: (n: string, r: string) => { void runCommand(n, r); },
                             meta, problems, setProblems, onPickFile: onOpenPath,
                             effort, setEffort, efforts, onPickDiskFile: pickDiskFile,
                             browserPage, setBrowserPage, onBrowseDisk, projects, onOpenProject, onSwitchSession,
                             refreshBrowser: refreshBrowserPage }} />
          </div>
        </div>
      )}
    </div>
  );
}
