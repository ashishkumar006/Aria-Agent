import {
  memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState,
} from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import {
  Plus, RefreshCw, Search, Send, Download, Eye, X, Loader2, FileText, Table2, Presentation,
  Paperclip, Clock, Mic, MicOff, Volume2, VolumeX, Square,
  Image as ImageIcon,
} from 'lucide-react';
import { Rail, TopBar, Empty, Skel, Pill, useHealth, SkipLink } from '../components/ui';
import { useMainId, useSectionActive } from '../components/KeepAlive';
import { Pane, PaneStrip, usePaneMode } from '../lib/panes';

/* Chat grounds the turn in retrievable TEXT, so this lists the text-bearing
   formats only. Images carry no search text (there is no OCR), so they are
   excluded here on purpose — Documents accepts them as figure sources an
   author can place. Same api.uploadDocument otherwise; the server rejects
   anything else with a 400 naming the problem. */
const UPLOAD_ACCEPT =
  '.pdf,.docx,.md,.markdown,.txt,.text,.log,.html,.htm,.csv,.tsv,.xlsx,.xlsm,.pptx';
import { renderMarkdown } from '../components/markdown';
import {
  api, CONF, headers, type ChatThread, type DocFolder, type DocPreview,
  type StreamFile, type A2uiSurface, type VoiceOption, type VoiceStatus,
} from '../api';
import { flattenFolders } from '../lib/folders';
import { ModelPicker } from '../components/ModelPicker';
import { useFocusTrap } from '../lib/a11y';
import { A2ui } from '../components/A2ui';
import { Feedback } from '../components/Feedback';
import { SpeakButton } from '../components/SpeakButton';
import {
  DEFAULT_VOICES, VoiceRecorder, filenameFor, loadVoicePrefs,
  mediaRecordingSupported, saveVoicePrefs, speakText, stopSpeaking,
  subscribeSpeech,
} from '../lib/voice';
import { DocumentModal } from '../components/DocumentModal';

/** Mirrors agent_server._CHAT_MAX_QUERY. The server rejects a longer query
 *  with a 400, so the composer has to refuse one - visibly, with the text
 *  still in the box - rather than quietly clamping it and losing the tail. */
const CHAT_MAX_QUERY = 4000;

/** Which engine answers a chat turn. "light" is one direct gateway call
 *  (classic chat); "dag" runs the full planner/executor graph. */
type ChatMode = 'light' | 'dag';

interface ArtRef {
  id: string;
  /** The link text the model used, when it wrote one. The only name an
   *  answer carries; the server re-derives its own from the descriptor. */
  label?: string;
}

/** What the artifact store says about a handle the transcript named. */
type ArtState =
  | { status: 'pending' }
  | { status: 'missing' }
  | { status: 'ok'; preview: DocPreview };

interface Msg {
  id: number;
  who: 'you' | 'aria' | 'err';
  html?: string;
  text?: string;
  meta?: string;
  /** Artifact handles this answer names. See artRefs. */
  arts?: ArtRef[];
  /** "report" when this message is a research report displayed in full. The
   *  raw markdown rides on `text` (not `html`) so the reader dialog can
   *  render it; the bubble shows a preview card instead of the whole thing. */
  kind?: string;
  /** The report's name (the research topic). */
  title?: string;
  /** A server-owned turn that has not settled yet. The placeholder survives
   *  a refresh, so the transcript can show work instead of an empty thread. */
  pending?: boolean;
  /** A2UI surface for structured responses. */
  surface?: A2uiSurface;
  /** Provenance of a self-scheduled turn: why Aria armed a watch, the job that
   *  fired, and what had changed when it did. Set only when kind === 'wake'. */
  wake?: { reason?: string; schedule_id?: string; counts?: Record<string, number>;
           wakes_left?: number; at?: number };
  /** Identity of the stored turn this row came from. Local-only turns have
   *  none. Used by the poll merge, never by the renderer. */
  sig?: string;
}

/** The shape the thread endpoint returns. */
interface StoredMsg {
  role: string;
  content: string;
  kind?: string;
  title?: string;
  pending?: boolean;
  surface?: A2uiSurface;
  wake?: { reason?: string; schedule_id?: string; counts?: Record<string, number>;
           wakes_left?: number; at?: number };
}

/** What makes two stored turns the same row. The server list is append-only
 *  within a thread, so this is enough to know a poll changed nothing. */
function storedSig(m: StoredMsg): string {
  /* Empty kind/title and absent kind/title are the same stored turn. Live
     frames arrive with "" while reloaded rows have undefined (null in JSON);
     without normalising, the feedback note's msg_id stopped matching after a
     refresh. */
  return JSON.stringify([
    m.role, m.content, m.kind || null, m.title || null,
    !!m.pending, m.surface ?? null,
  ]);
}

/** One stored turn → one bubble. The id is derived from the row's position,
 *  not minted from a counter: a poll that returns the same list must produce
 *  the same keys, or React remounts the whole transcript. */
function toMsg(m: StoredMsg, id: number, sig: string): Msg {
  if (m.role === 'user') return { id, who: 'you', text: m.content, sig };
  if (m.pending) {
    /* An unsettled server turn is a slot, not a wall of "…". The bubble paints
       its own working state; the poll fills it in without the row vanishing. */
    return { id, who: 'aria', html: '', pending: true, sig };
  }
  if (m.surface) {
    return { id, who: 'aria', surface: m.surface, arts: [], sig };
  }
  if (m.kind === 'report') {
    return { id, who: 'aria', text: m.content,
      kind: 'report', title: m.title || '', arts: artRefs(m.content), sig };
  }
  if (m.kind === 'error') {
    return { id, who: 'aria', text: m.content,
      meta: 'failed', arts: artRefs(m.content), sig };
  }
  if (m.kind === 'stopped') {
    return { id, who: 'aria', html: renderMarkdown(m.content),
      text: m.content, meta: 'stopped', arts: artRefs(m.content), sig };
  }
  if (m.kind === 'wake') {
    /* A turn the agent took because it scheduled itself. It renders as an
       ordinary answer so it can be replied to, but it is labelled: a message
       that appeared with nobody typing has to say where it came from, and the
       reason it was armed is the sentence that makes it make sense. */
    return { id, who: 'aria', html: renderMarkdown(m.content), text: m.content,
      kind: 'wake', wake: m.wake, arts: artRefs(m.content), sig };
  }
  return { id, who: 'aria', html: renderMarkdown(m.content),
    text: m.content, arts: artRefs(m.content), sig };
}

/** Stored thread messages → transcript bubbles. One mapper for both load
 *  paths (thread switch, deep-link restore), because they drifted before and
 *  a fix to one silently missed the other. A stored `kind: "report"` message
 *  comes back as the preview card it rendered as live - not as a wall of
 *  markdown - and keeps its title. */
function toMsgs(list: StoredMsg[]): Msg[] {
  return (list || []).map((m, i) => toMsg(m, -(i + 1), storedSig(m)));
}

/** Merge a poll result into the transcript instead of replacing it.
 *
 *  `toMsgs` used to mint a fresh id for every message on every tick, and the
 *  transcript was rebuilt from scratch every 1.2-1.5s. Every bubble remounted:
 *  A2UI table sort/page state reset moments after the user set it, text
 *  selection was lost, and transitions were cut off mid-flight. A row that did
 *  not change keeps its object (so a memoised row can skip), and a row whose
 *  content changed keeps its id (so React updates it in place rather than
 *  replacing it). */
function mergeMsgs(prev: Msg[], list: StoredMsg[]): Msg[] {
  const rows = list || [];
  const out: Msg[] = [];
  let changed = prev.length !== rows.length;
  rows.forEach((m, i) => {
    const sig = storedSig(m);
    const old = prev[i];
    if (old && old.sig === sig) {
      out.push(old);
      return;
    }
    changed = true;
    out.push(toMsg(m, old ? old.id : -(i + 1), sig));
  });
  return changed ? out : prev;
}

/** The artifact handles an answer names.
 *
 *  The `done` frame now carries a verified `files` array (a delegated
 *  authoring run reports the documents it rendered), and that array is
 *  preferred. This scrape stays as the fallback for a model that names a
 *  handle in its own sentence without rendering anything, which is also what
 *  the thread store persists - so a handle found in a conversation reopened
 *  today is exactly as live as one from the turn streaming right now. The id
 *  grammar is the server's own. */
function artRefs(s: string): ArtRef[] {
  const text = String(s || '');
  const out = new Map<string, ArtRef>();
  for (const m of text.matchAll(/\[([^\]\n]{1,160})\]\((art:[0-9a-fA-F]{16})\)/g)) {
    out.set(m[2], { id: m[2], label: m[1].trim() });
  }
  for (const m of text.matchAll(/art:[0-9a-fA-F]{16}/g)) {
    if (!out.has(m[0])) out.set(m[0], { id: m[0] });
  }
  return Array.from(out.values());
}

/** A server failure, without its HTTP status.
 *
 *  The shared client prefixes the status so its own logs stay readable, which
 *  meant a rejected turn rendered in the transcript as the assistant having
 *  said "400 query too long (max 4000 chars)" - a status code in chat prose.
 *  The one failure a person can cause from the composer is said in their
 *  terms instead; anything else keeps the server's own words, minus the code. */
function humanError(raw: unknown, sentChars?: number): string {
  const s = String(raw ?? '')
    .replace(/^HTTP\s+\d{3}\s*/i, '')
    .replace(/^\d{3}\s+/, '')
    .trim();
  const tooLong = /query too long \(max (\d+) chars\)/i.exec(s);
  if (tooLong) {
    const max = Number(tooLong[1]) || CHAT_MAX_QUERY;
    const over = sentChars ? sentChars - max : 0;
    return (over > 0
      ? `That message is ${over.toLocaleString()} characters over the `
      : 'That message is over the ')
      + `${max.toLocaleString()}-character limit, so it was not sent. `
      + 'Trim it and send again.';
  }
  return s || 'chat failed.';
}

/** Did this turn die on the length limit? Those are the only failures where
 *  the text provably never reached the model, and so the only ones worth
 *  putting back into the composer. */
const isTooLong = (m: unknown) => /query too long|max \d+ chars/i.test(String(m || ''));

/** The name the server chose for a file, out of its Content-Disposition.
 *  `filename*` (RFC 5987) first: it is the UTF-8 form browsers actually use,
 *  and the plain `filename` beside it is ASCII-folded. */
function serverFileName(cd: string | null): string {
  if (!cd) return '';
  const star = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(cd);
  if (star) {
    try { return decodeURIComponent(star[1].trim()); }
    catch { /* not valid percent-encoding: fall back */ }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(cd);
  return plain ? plain[1].trim() : '';
}

const KIND_ICON: Record<string, typeof FileText> = {
  pdf: FileText, pptx: Presentation, docx: FileText, xlsx: Table2,
  png: ImageIcon, jpg: ImageIcon, jpeg: ImageIcon, gif: ImageIcon,
  webp: ImageIcon, bmp: ImageIcon, svg: ImageIcon, image: ImageIcon,
};

// Kinds that should render as an inline picture in the transcript, not just a
// file row. A browser <img src="/api/artifact/…"> cannot send the auth header
// (403), so the bytes are fetched with headers() and handed a blob URL.
const IMG_KINDS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'image']);

/* The server names the kind from the artifact descriptor, and an image stored by
   `fetch_image` arrives with the format it was uploaded as. Falling back to the
   label's own extension means a photograph does not present as `document.bin`
   in the transcript — which is what made a produced image look like it had
   failed to appear at all. */
function artKind(kind: string, label: string): string {
  if (kind) return kind;
  const m = /\.([A-Za-z0-9]{1,5})$/.exec((label || '').trim());
  return m ? m[1].toLowerCase() : '';
}

/** One produced document, inside the answer that named it: the file row, the
 *  download and the preview.
 *
 *  Rendered per handle rather than in a side panel because a transcript can
 *  name several files across several turns, and each belongs to the sentence
 *  that promised it. Owns its own download state so two files in one answer
 *  do not share a spinner. */
function ArtRow({ art, label, state }: { art: string; label?: string; state: ArtState }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; bad: boolean } | null>(null);
  const [imgUrl, setImgUrl] = useState('');
  const p = state.status === 'ok' ? state.preview : null;
  const kind = artKind(p && p.kind !== 'unknown' ? p.kind : '', label || '');
  const Icon = KIND_ICON[kind] || FileText;
  // Inline picture for image artifacts: fetch with the auth header and use a
  // blob URL (a plain <img src> would 403). Clicking it opens the full preview.
  useEffect(() => {
    if (!IMG_KINDS.has(kind) || state.status !== 'ok') { setImgUrl(''); return; }
    let live = true; let url = '';
    (async () => {
      try {
        const r = await fetch(`/api/artifact/${art}`, { headers: headers() });
        if (!r.ok) return;
        const b = await r.blob();
        url = URL.createObjectURL(b);
        if (live) setImgUrl(url);
      } catch { /* leave the row as a file if the bytes cannot be read */ }
    })();
    return () => { live = false; if (url) URL.revokeObjectURL(url); };
  }, [art, kind, state.status]);
  // Prefer the model's own link text when it looks like a filename. The server
  // re-derives a name from the artifact descriptor and that is the name the
  // saved file actually gets, so this is a label, not the save name.
  const raw = (label || '').trim();
  const name = raw
    ? (/\.[A-Za-z0-9]{1,6}$/.test(raw) ? raw : `${raw}.${kind || 'bin'}`)
    : `document.${kind || 'bin'}`;

  const get = async () => {
    if (busy) return;
    setBusy(true);
    setNote(null);
    try {
      // An <a href> navigation cannot send the auth header, so this fetch is
      // authed and the browser is handed a blob url instead.
      const r = await fetch(`/api/artifact/${art}?download=1`, { headers: headers() });
      if (!r.ok) {
        let msg = `the server refused it (${r.status})`;
        try { msg = String((await r.json())?.error || msg); } catch { /* not json */ }
        throw new Error(msg);
      }
      const blob = await r.blob();
      const saved = serverFileName(r.headers.get('content-disposition')) || name;
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = saved;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
      setNote({
        text: `saved ${saved} (${Math.max(1, Math.round(blob.size / 1024))} KB)`,
        bad: false,
      });
    } catch (e) {
      setNote({ text: `download failed: ${String((e as Error)?.message || e)}`, bad: true });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-lg border border-white/10 bg-black/30 p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <Icon size={14} className="flex-none text-violet-300" />
        <span className="min-w-0 flex-1 basis-40">
          <span className="block truncate text-[12.5px] font-semibold">{p ? name : art}</span>
          {p?.subtitle && (
            <span className="block truncate text-[10.5px] text-zinc-muted">{p.subtitle}</span>
          )}
        </span>
        {kind && <Pill tone="info">{kind}</Pill>}
        {state.status === 'ok' && p && (
          <>
            {p.kind !== 'unknown' && (
              <button
                type="button"
                onClick={() => setOpen(true)}
                aria-haspopup="dialog"
                aria-label={`Open ${name} in the document window`}
                className="flex flex-none items-center gap-1 rounded-md border border-white/10 px-2 py-1 text-[11px] font-semibold hover:border-violet-400"
              >
                {open ? <X size={12} /> : <Eye size={12} />} preview
              </button>
            )}
            <button
              type="button"
              onClick={get}
              disabled={busy}
              aria-label={`Download ${name}`}
              className="flex flex-none items-center gap-1 rounded-md border border-white/10 px-2 py-1 text-[11px] font-semibold hover:border-violet-400 disabled:opacity-60"
            >
              {busy ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />} Get
            </button>
          </>
        )}
      </div>
      {imgUrl && (
        <button type="button" onClick={() => setOpen(true)}
                aria-label={`Open ${name} in the document window`}
                className="mt-2 block w-full overflow-hidden rounded-md border border-white/10 hover:border-violet-400">
          <img src={imgUrl} alt={name}
               className="max-h-[280px] w-full bg-black/40 object-contain" />
        </button>
      )}
      {state.status === 'pending' && (
        <p className="mt-1 text-[11px] text-zinc-muted">checking the artifact store…</p>
      )}
      {/* Say it rather than quietly dropping the handle: a dead download
          button for a file that was never rendered is the same unreachable
          document, wearing a different hat. */}
      {state.status === 'missing' && (
        <p className="mt-1 text-[11px] text-amber-300">
          {art} is not in the artifact store - the answer names a file that was never rendered.
        </p>
      )}
      {note && (
        <p role="status"
          className={`mt-1 text-[11px] ${note.bad ? 'text-red-300' : 'text-zinc-muted'}`}>
          {note.text}
        </p>
      )}
      {open && p && p.kind !== 'unknown' && (
        /* The shared document window, not an inline pane. A produced PDF is
           the same object whether it was opened from Documents, from a run's
           files or from the sentence in chat that named it, and it should look
           the same: the page behind it dims, focus is trapped, Escape closes.
           Inline here meant a 46vh strip inside the transcript that scrolled
           with the conversation, had no zoom parity with the window, and left
           the reader staring at a document while the answer that produced it
           moved out of view. */
        <DocumentModal
          open
          target={{ kind: 'artifact', artifact: art, format: p.kind, label: name }}
          onClose={() => setOpen(false)}
        />
      )}
    </div>
  );
}
/* One research report, as a preview card that opens full size.
 *
 *  A report hand-delegated from chat is the research agent's own text, shown
 *  VERBATIM - not the model's summary of it. At several thousand words it
 *  cannot be inlined (it would bury the conversation) and must not be hidden
 *  behind a link (that would bury the thing the user asked for), so the bubble
 *  carries a card: the title, the opening lines and a word count, with the
 *  whole report opening in a dialog over the blurred backdrop the Ctrl+K
 *  palette uses. The transcript keeps its shape; the report keeps all its
 *  words. */
function ReportCard({ title, body }: { title: string; body: string }) {
  const [open, setOpen] = useState(false);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  useFocusTrap(dialogRef, { active: open, onEscape: () => setOpen(false) });
  const html = useMemo(() => renderMarkdown(body || ''), [body]);
  const words = useMemo(
    () => (body.trim() ? body.trim().split(/\s+/).length : 0), [body]);
  const preview = useMemo(() => {
    const t = body.replace(/^#+\s*/gm, '').replace(/[*_`>]/g, '').trim();
    if (t.length <= 360) return t;
    // Cut on a word boundary: "battery innovation and cha…" read as a typo.
    return t.slice(0, 360).replace(/\s+\S*$/, '').trimEnd() + '…';
  }, [body]);
  const name = title || 'Research report';

  return (
    <div className="rounded-lg border border-violet-400/25 bg-violet-400/[0.04]">
      <div className="flex flex-wrap items-center gap-2 border-b border-white/10 px-3 py-2">
        <FileText size={14} className="flex-none text-violet-300" />
        <span className="min-w-0 flex-1 basis-40 truncate text-[12.5px] font-semibold">{name}</span>
        <Pill tone="info">report</Pill>
        <span className="text-[10.5px] text-zinc-muted">{words.toLocaleString()} words</span>
      </div>
      <p className="whitespace-pre-wrap px-3 py-2 text-[12.5px] leading-relaxed text-zinc-300">
        {preview}
      </p>
      <div className="px-3 pb-3">
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-haspopup="dialog"
          aria-label={`Read the full report: ${name}`}
          className="flex items-center gap-1.5 rounded-md border border-white/10 px-2.5 py-1 text-[11.5px] font-semibold hover:border-violet-400"
        >
          <Eye size={12} /> Read the full report
        </button>
      </div>
      {open && createPortal(
        /* The same surface as the command palette (Ctrl+K): dim, blurred
           backdrop, panel near the top. Escape and a backdrop click close it;
           focus is trapped inside the dialog while it is up. Portaled to
           <body>: `.msg-in` animates a transform, and a transformed ancestor
           becomes the containing block for `position: fixed` - which made this
           dialog render inside the message bubble instead of over the page. */
        <div
          className="fixed inset-0 z-[300] flex items-start justify-center bg-black/55 p-4 pt-[6vh] backdrop-blur-[3px]"
          onMouseDown={(e) => { if (e.target === e.currentTarget) setOpen(false); }}
        >
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-label={name}
            className="flex max-h-[86vh] w-full max-w-[860px] flex-col overflow-hidden rounded-xl border border-white/15 bg-[#0e0e12] shadow-2xl"
          >
            <div className="flex items-center gap-2 border-b border-white/10 px-4 py-3">
              <FileText size={15} className="flex-none text-violet-300" />
              <span className="min-w-0 flex-1 truncate text-[14px] font-bold">{name}</span>
              <span className="hidden text-[11px] text-zinc-muted sm:inline">
                {words.toLocaleString()} words
              </span>
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label="Close report"
                className="flex-none rounded-md border border-white/15 px-2 py-1 hover:border-violet-400"
              >
                <X size={13} />
              </button>
            </div>
            <div
              className="prose-chat min-h-0 flex-1 overflow-y-auto px-5 py-4 text-[13px] leading-relaxed text-zinc-200"
              dangerouslySetInnerHTML={{ __html: html }}
            />
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}

/* One transcript row.
 *
 *  Extracted and memoised for one reason: the live answer repaints on every
 *  animation frame, and without this every finished bubble in the thread
 *  re-rendered with it. A row's `m` is stable between polls (see mergeMsgs),
 *  so the comparator can be identity-based; it only ignores the shared artifact
 *  map for rows that name no artifact. */
const MessageRow = memo(function MessageRow({
  m, streaming, artStates, onAction, sessionId, msgId, voiceId,
}: {
  m: Msg;
  streaming: boolean;
  artStates: Record<string, ArtState>;
  onAction: (action: string, args: Record<string, unknown>) => void;
  sessionId: string;
  msgId: string;
  voiceId: string;
}) {
  return (
    <div
      /* An error is an error, not something Aria said. role=alert announces
         it as one; without it a rejected turn was read out in the
         transcript's own voice, in the middle of a conversation. */
      role={m.who === 'err' ? 'alert' : undefined}
      aria-live={m.who === 'aria' && streaming ? 'polite' : undefined}
      aria-atomic={m.who === 'aria' && streaming ? 'false' : undefined}
      /* A surface is a dashboard, not prose. The 720px reading column left its
         tables cramped while a third of the pane sat empty. */
      className={`${m.surface ? 'max-w-[900px]' : 'max-w-[720px]'} msg-in rounded-[10px] border p-4 transition-colors duration-150 ${
        m.who === 'you'
          ? 'ml-auto border-violet-400/30 bg-violet-400/[0.07]'
          : m.who === 'err'
            ? 'border-red-400/40 bg-red-400/5'
            : 'border-white/10 bg-[#0e0e12]'
      }`}
    >
      <div className="mb-1 text-xs font-bold text-violet-300">
        {m.who === 'you' ? 'You' : m.who === 'err' ? 'Error' : 'Aria'}
      </div>
      {m.pending && !m.html ? (
        /* The slot exists from the moment the turn is sent, so the transcript
           grows once instead of on first delta and again on settle. */
        <div className="flex items-center gap-2 py-0.5 text-[13px] text-zinc-400">
          <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-violet-400" />
          working…
        </div>
      ) : m.surface ? (
        <A2ui surface={m.surface} onAction={onAction} />
      ) : m.kind === 'report' ? (
        <ReportCard title={m.title || ''} body={m.text || ''} />
      ) : m.kind === 'wake' ? (
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-1.5 text-[10.5px] text-zinc-muted">
            <span className="inline-flex items-center gap-1 rounded border border-violet-400/30
                             bg-violet-400/10 px-1.5 py-0.5 font-semibold text-violet-200">
              <Clock size={10} /> Aria woke up
            </span>
            {m.wake?.reason && <span className="min-w-0 break-words">“{m.wake.reason}”</span>}
            {m.wake?.counts && Object.keys(m.wake.counts).length > 0 && (
              <span title="what had changed since Aria last looked" className="font-mono text-[10px]">
                {Object.entries(m.wake.counts).filter(([, n]) => n > 0)
                  .map(([k, n]) => `${k} +${n}`).join(' · ')}
              </span>
            )}
          </div>
          <div className="prose-chat space-y-2 text-[13px] leading-relaxed text-zinc-200"
            dangerouslySetInnerHTML={{ __html: m.html || '' }} />
        </div>
      ) : m.html ? (
        <div className="prose-chat space-y-2 text-[13px] leading-relaxed text-zinc-200"
          dangerouslySetInnerHTML={{ __html: m.html }} />
      ) : (
        <p className="whitespace-pre-wrap break-words text-[13px] leading-relaxed text-zinc-200">{m.text}</p>
      )}
      {/* A document this run rendered. It used to exist only as prose: the
          model says "you can download it here", the markdown sanitiser keeps
          http(s) links only, so the handle in that sentence was dropped on the
          floor and a real 4,698-byte PDF sat in the artifact store with no row,
          no preview and no download. */}
      {m.who === 'aria' && !!m.arts?.length && (
        <div className="mt-3 space-y-2">
          {m.arts.map((a) => (
            <ArtRow
              key={a.id}
              art={a.id}
              label={a.label}
              state={artStates[a.id] || { status: 'pending' }}
            />
          ))}
        </div>
      )}
      {m.meta && <div className="mt-1.5 text-[11px] text-zinc-muted">{m.meta}</div>}
      {m.who === 'aria' && !m.pending && (m.text || msgId) && (
        <div className="mt-2 flex min-w-0 flex-wrap items-center gap-1.5">
          {m.text && <SpeakButton text={m.text} voice={voiceId} />}
          {msgId && <Feedback msgId={msgId} sessionId={sessionId} />}
        </div>
      )}
    </div>
  );
}, (a, b) =>
  a.m === b.m
  && a.streaming === b.streaming
  && a.onAction === b.onAction
  && a.sessionId === b.sessionId
  && a.msgId === b.msgId
  && a.voiceId === b.voiceId
  && (!a.m.arts?.length || a.artStates === b.artStates));

/* What to show in the activity line while a DAG run is going.

   The executor's stdout arrives as `log` frames, and every line used to become
   the status verbatim — so the progress bar cycled through a wall of `====`,
   "[memory.read] 8 hit(s) visible to every skill this run" and the raw node
   table, and the reader could not tell which of those meant work was happening.
   Between real lines the only thing left was "working… 40s elapsed", which looks
   identical whether one planner is thinking or six researchers are fetching.

   Node lines carry the answer already: `[n:2] researcher running · Construction
   materials: mortar and pozzolana…`. Take the skill and its brief, drop the
   padding, and hold the last one while an elapsed-time tick arrives — so the
   ticker refreshes the number without erasing what is actually running.

   Returns null for anything that is not activity, which is then ignored rather
   than displayed. */
const ACTIVITY_RE = /^\[([^\]]+)\]\s+([a-z_]+)\s+(running|complete|failed|skipped)\b\s*(.*)$/;

export function activityLabel(raw: string): string | null {
  const m = ACTIVITY_RE.exec(raw.trim());
  if (!m) return null;
  const [, , skill, state, tail] = m;
  const human = state === 'running' ? 'reading' : state;
  // `complete (51.9s)` keeps the timing; `running · <brief>` keeps the brief.
  const timing = /\((\d+(?:\.\d+)?s)\)/.exec(tail);
  const brief = tail.replace(/\([^)]*\)/, '').replace(/^[·\-–—]\s*/, '').trim();
  if (state === 'running' && brief) {
    return `${skill} ${human}: ${brief}`;
  }
  return timing ? `${skill} ${human} in ${timing[1]}` : `${skill} ${human}`;
}

/* Lightweight chat: one direct LLM call per turn via /api/chat/simple.
   No DAG, no sessions, no cost ledger — threads live in their own store
   and never appear in Runs. Research keeps the full pipeline. */
export default function Chat() {
  const mainId = useMainId();
  const active = useSectionActive();
  const navigate = useNavigate();
  const [threads, setThreads] = useState<ChatThread[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [filter, setFilter] = useState('');
  /* Chat search lives in a centred popup (magnifier in the Threads header),
     not an always-on filter box in the rail. */
  const [searchOpen, setSearchOpen] = useState(false);
  /* Which conversation is open. PERSISTED, because this is component state
     and the view unmounts on navigation: `cid` was plain useState(''), so
     clicking into another section reset it and the transcript came back empty
     on return. The messages were never lost — they were in the thread store
     the whole time; the view simply no longer knew which thread it was
     looking at. An empty pane next to a full sidebar reads as data loss.
     localStorage survives reload and navigation; the URL does not survive the
     router's own state, and a deep link is not the point here. */
  const LAST_CID_KEY = 'aria_chat_last_cid';
  const lastCidKey = (m: ChatMode) => `aria_chat_last_cid_${m}`;
  const [cid, setCid] = useState(() => {

    try {
      // One remembered thread PER ENGINE. A single key made the Lightweight
      // and DAG panes erase each other's place: switching tabs replaced the
      // open id, and switching back found nothing to restore.
      const m = localStorage.getItem('aria.chat.mode') === 'dag' ? 'dag' : 'light';
      return localStorage.getItem(lastCidKey(m))
        || (m === 'light' ? localStorage.getItem(LAST_CID_KEY) : '')
        || '';
    } catch { return ''; }
  });
  const cidRef = useRef(cid);
  const rememberCid = (next: string, forMode: ChatMode = modeRef.current) => {
    cidRef.current = next;
    setCid(next);
    try {
      if (next) localStorage.setItem(lastCidKey(forMode), next);
      else localStorage.removeItem(lastCidKey(forMode));
      // Keep writing the old key for lightweight so an existing install
      // still reopens its last conversation after this upgrade.
      if (forMode === 'light') {
        if (next) localStorage.setItem(LAST_CID_KEY, next);
        else localStorage.removeItem(LAST_CID_KEY);
      }
    } catch { /* private mode: the thread still lives server-side */ }
  };
  const [msgs, setMsgs] = useState<Msg[]>([]);
  /* Read by the stable A2UI action handler. The handler used to depend on
     `msgs`, so it was a new function on every render and every memoised row
     re-rendered anyway. */
  const msgsRef = useRef<Msg[]>([]);
  msgsRef.current = msgs;
  /* Set at the end of each render to the CURRENT send closure, so the queue
     drain and A2UI "rerun" never call a stale one. */
  const sendRef = useRef<(q?: string) => void>(() => {});
  const [input, setInput] = useState('');
  const nearLimit = input.length > CHAT_MAX_QUERY * 0.9;
  const overLimit = input.length > CHAT_MAX_QUERY;
  const [sending, setSending] = useState(false);
  /* A turn can still be running server-side after a refresh or a thread
     switch. `sending` only describes THIS component's stream; this describes
     the server's run, so the Stop control remains available when we reattach. */
  const [remoteActive, setRemoteActive] = useState(false);
  const remoteActiveRef = useRef(false);
  useEffect(() => { remoteActiveRef.current = remoteActive; }, [remoteActive]);
  /* A Stop the user asked for, until the server confirms the run is gone.
     `stop()` aborts this tab's stream, which flips `remoteActive` back on to
     keep the composer busy while the cancellation is persisted — and the
     abort's `finally` clears `status`, so the banner fell through to "still
     running on the server…" at the exact moment the user had asked it to
     stop. This flag names that window honestly. */
  const [stopping, setStopping] = useState(false);
  const stoppingRef = useRef(false);
  /* Per-conversation document access. On by default; turning it off means no
     uploaded document may contribute to this conversation's answers. */
  const [useDocs, setUseDocs] = useState(true);
  /* Folder scope for this conversation. '' means all enabled documents; a
     folder id limits retrieval to that subtree. Stored with the thread prefs. */
  const [docFolder, setDocFolder] = useState('');
  const [docFolders, setDocFolders] = useState<DocFolder[]>([]);
  /* Execution engine for the NEXT message. The choice is pinned onto a thread
     when its first message is sent, so an existing conversation never
     silently changes engines under the user. */
  const [mode, setMode] = useState<ChatMode>(() => {
    try { return localStorage.getItem('aria.chat.mode') === 'dag' ? 'dag' : 'light'; }
    catch { return 'light'; }
  });
  /* The model this chat asks the gateway for. Empty = the gateway routes. */
  const [aiModel, setAiModel] = useState(() => {
    try { return localStorage.getItem('aria.chat.model') || ''; } catch { return ''; }
  });
  /* Per-thread pin of {mode, model}, so reopening a thread restores the engine
     and model it actually ran on rather than the current global default. */
  const prefsRef = useRef<Record<string, { mode: ChatMode; model: string }>>({});
  useEffect(() => {
    try { prefsRef.current = JSON.parse(localStorage.getItem('aria.chat.prefs') || '{}') || {}; }
    catch { prefsRef.current = {}; }
  }, []);
  const savePrefs = () => {
    try { localStorage.setItem('aria.chat.prefs', JSON.stringify(prefsRef.current)); }
    catch { /* private mode */ }
  };
  useEffect(() => {
    try { localStorage.setItem('aria.chat.mode', mode); } catch { /* private mode */ }
  }, [mode]);
  useEffect(() => {
    try {
      if (aiModel) localStorage.setItem('aria.chat.model', aiModel);
      else localStorage.removeItem('aria.chat.model');
    } catch { /* private mode */ }
  }, [aiModel]);
  /* ── voice channel ───────────────────────────────────────────────────
     Capture happens here (getUserMedia); the gateway owns STT/TTS. Voice
     mode means: transcribed speech auto-sends, and replies are spoken
     automatically. The per-message speaker works even with voice mode off. */
  const [voiceMode, setVoiceMode] = useState(() => loadVoicePrefs().mode);
  const [voiceId, setVoiceId] = useState(() => loadVoicePrefs().voice);
  const voiceModeRef = useRef(voiceMode);
  const voiceIdRef = useRef(voiceId);
  const ttsReadyRef = useRef(true);
  const [voices, setVoices] = useState<VoiceOption[]>(DEFAULT_VOICES);
  const [voiceStatus, setVoiceStatus] = useState<VoiceStatus | null>(null);
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const recorderRef = useRef<VoiceRecorder | null>(null);
  const recordTimerRef = useRef<number | undefined>(undefined);
  const recordingRef = useRef(false);
  const voiceBaseRef = useRef('');
  const liveSeqRef = useRef(0);
  const liveBusyRef = useRef(false);
  const liveTimerRef = useRef<number | undefined>(undefined);
  const lastLiveRef = useRef('');
  const sttChainRef = useRef<Promise<unknown>>(Promise.resolve());
  const canRecord = mediaRecordingSupported();
  const sttReady = voiceStatus?.stt?.available !== false;
  const ttsReady = voiceStatus?.tts?.available !== false;

  useEffect(() => {
    voiceModeRef.current = voiceMode;
    saveVoicePrefs({ mode: voiceMode });
  }, [voiceMode]);
  useEffect(() => {
    voiceIdRef.current = voiceId;
    saveVoicePrefs({ voice: voiceId });
  }, [voiceId]);
  useEffect(() => {
    ttsReadyRef.current = ttsReady;
  }, [ttsReady]);
  useEffect(() => {
    let live = true;
    api.ttsVoices().then((d) => {
      if (live && d.voices?.length) setVoices(d.voices);
    }).catch(() => { /* curated fallback already shown */ });
    api.voiceStatus().then((d) => {
      if (!live) return;
      setVoiceStatus(d);
      if (d.voices?.length) setVoices(d.voices);
    }).catch(() => { /* status is advisory; the calls report real errors */ });
    return () => { live = false; };
  }, []);
  useEffect(() => subscribeSpeech((_owner, state) => {
    setSpeaking(state === 'speaking' || state === 'loading');
  }), []);
  useEffect(() => () => {
    recordingRef.current = false;
    liveSeqRef.current++;
    recorderRef.current?.cancel();
    if (recordTimerRef.current) window.clearTimeout(recordTimerRef.current);
    if (liveTimerRef.current) window.clearInterval(liveTimerRef.current);
    stopSpeaking();
  }, []);
  const [status, setStatus] = useState('');
  /* The last node line seen this run, so an elapsed-time tick can repeat it
   * instead of wiping it. Cleared when a turn starts. */
  const lastActRef = useRef('');

  const handleA2uiAction = useCallback((action: string, args: Record<string, unknown>) => {
    // Dispatch the action to the appropriate handler. Stable identity: every
    // A2UI row is memoised on this prop, and a new function per render would
    // have defeated the memo for the whole transcript.
    switch (action) {
      case 'rerun': {
        // Re-run the last query
        const lastUserMsg = [...msgsRef.current].reverse().find(m => m.who === 'you');
        if (lastUserMsg?.text) {
          sendRef.current(lastUserMsg.text);
        }
        break;
      }
      case 'approve':
        // Approve a pending action
        if (args.approvalId) {
          void api.computerDecide(args.approvalId as string, true);
        }
        break;
      case 'computer_action':
        // Dispatch computer action
        void api.computerAction(args.action as string, args.params as Record<string, unknown>);
        break;
      case 'open_part': {
        // A DAG part card is useful even in Chat; opening the section is a
        // navigation, not an agentic operation, so it stays lightweight.
        const part = String(args.part || args.part_id || '');
        if (part) navigate(`/parts?id=${encodeURIComponent(part)}`);
        break;
      }
      default:
        console.warn('Unknown A2UI action:', action, args);
    }
  }, [navigate]);
  /* The gateway pill reads the shared health hook like every other page.
     A hand-rolled one-shot fetch here stayed stale after a gateway flap
     while the rail dot next to it updated — two indicators disagreeing. */
  const gwUp = useHealth();
  const [crumb, setCrumb] = useState('Chat');
  const boxRef = useRef<HTMLDivElement>(null);
  const reqRef = useRef(0);
  const idRef = useRef(1);
  const abortRef = useRef<AbortController | null>(null);
  // Synchronous mirror of `sending` — see the guard in send().
  const sendingRef = useRef(false);
  const stickRef = useRef(true);
  /* The same value as a state, for the jump-to-latest pill. A ref alone does
     not repaint the pill when the user scrolls up while the answer is idle. */
  const [stuck, setStuck] = useState(true);
  const scrollRaf = useRef(0);
  const progRef = useRef(false);
  const jumpRef = useRef(false);
  const taRef = useRef<HTMLTextAreaElement>(null);
  // Mirror of `threads` for callbacks that must not be re-created on every
  // list update (engine switch cache, selected-thread lookup).
  const threadsRef = useRef<ChatThread[]>([]);
  useEffect(() => { threadsRef.current = threads; }, [threads]);
  /* Per-engine list cache. Switching to DAG and back used to reset the list
     to page 0, so the 50 older threads the user had just paged in vanished.
     Keep each engine's loaded pages and restore them on the way back; the
     first-page refresh then merges over the cache instead of clearing it. */
  const threadCacheRef = useRef<Partial<Record<ChatMode, {
    threads: ChatThread[]; total: number;
  }>>>({});
  // Mirror of `mode` for the fetch callbacks, whose identity must stay stable
  // across a toggle. The sidebar lists only the current engine's threads.
  const modeRef = useRef<ChatMode>(mode);
  useEffect(() => { modeRef.current = mode; }, [mode]);
  const mountedRef = useRef(true);
  /* How long the current turn has been waiting. The status pill used to say a
     flat "thinking…", which is indistinguishable from a hang during the 10-15
     seconds a cold model can take before its first token. */
  const [waitedS, setWaitedS] = useState(0);
  const turnStartRef = useRef(0);
  /* A composer-level message: why a send did not happen. Whitespace-only Enter
     used to clear the box and say nothing, which reads as a dead key. */
  const [hint, setHint] = useState<{ text: string; tone: 'warn' | 'err' } | null>(null);
  /* Follow-ups typed while a run is streaming. A DAG run is long, and the old
     `if (sendingRef.current) return` guard discarded whatever was typed next
     without a word. They run in order, one at a time, as each turn ends. */
  const [queued, setQueued] = useState<string[]>([]);
  /* What chat can actually reach. null means "not read yet or unreadable" —
     never a fallback number, because a wrong number here is a lie. */
  const [toolCount, setToolCount] = useState<number | null>(null);
  const [toolsOn, setToolsOn] = useState<boolean | null>(null);
  const [arts, setArts] = useState<Record<string, ArtState>>({});
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort(); // stop listening if we navigate away mid-stream
    };
  }, []);

  const nextId = () => idRef.current++;

  /* The server pages at 100 rows max. The rail loads EVERY page on its first
     read instead of offering a "load 50 older" button: the user asked for all
     threads, and the summary rows are small. Subsequent 15s polls read page 0
     only and merge, so a growing store costs one cheap request per poll. */
  const PAGE = 100;
  const [total, setTotal] = useState(0);
  const loadedModesRef = useRef<Set<ChatMode>>(new Set());
  useEffect(() => {
    if (!loaded) return;
    threadCacheRef.current[mode] = { threads, total };
  }, [threads, total, mode, loaded]);

  const refresh = useCallback(async () => {
    const which = modeRef.current;
    try {
      const d = await api.chatThreads(PAGE, 0, which);
      if (!mountedRef.current) return;
      let all = d.threads || [];
      let serverTotal = typeof d.total === 'number' ? d.total : all.length;
      let hasMore = Boolean(d.has_more);
      /* First read for this engine: walk the pages until every thread is in
         the rail. The guard prevents an insane/corrupt total from looping
         forever; 30 pages is 3,000 threads. */
      if (!loadedModesRef.current.has(which)) {
        let offset = all.length;
        for (let i = 0; i < 30 && hasMore; i++) {
          const next = await api.chatThreads(PAGE, offset, which);
          if (!mountedRef.current || modeRef.current !== which) return;
          const rows = next.threads || [];
          all = [...all, ...rows];
          offset += rows.length;
          hasMore = Boolean(next.has_more) && rows.length > 0;
          if (typeof next.total === 'number') serverTotal = next.total;
        }
        loadedModesRef.current.add(which);
        setThreads(all);
      } else {
        /* Keep the full list while the poll refreshes page 0. */
        setThreads((prev) => {
          const seen = new Set(all.map((t) => t.conversation_id));
          return [...all, ...prev.filter((t) => !seen.has(t.conversation_id))];
        });
      }
      setTotal(serverTotal);
      setLoaded(true);
      setLoadError('');
    } catch (e) {
      if (!mountedRef.current) return;
      setLoaded(true);
      setLoadError(e instanceof Error ? e.message : String(e));
    }
  }, []);
  /* Load one thread into the transcript. The request counter is the same one
     `select` and `send` use, so a stale fetch cannot paint over a newer one. */
  const loadThread = async (id: string, req: number, fallback = 'Chat',
                             forget = false) => {
    try {
      const d = await api.chatThread(id);
      if (!mountedRef.current || reqRef.current !== req) return;
      setCrumb((d.title || fallback).slice(0, 40));
      /* Opening a thread starts at its latest turn, not wherever the previous
         thread happened to be scrolled. */
      stickRef.current = true;
      setStuck(true);
      jumpRef.current = true;
      setMsgs(toMsgs(d.messages || []));
      setRemoteActive(!!d.active);
      // A thread the server says is not running is not stopping either. This
      // is the reload `stop()` schedules, so it is where a Stop normally ends.
      if (!d.active) {
        stoppingRef.current = false;
        setStopping(false);
      }
    } catch {
      if (!mountedRef.current || reqRef.current !== req) return;
      if (forget) {
        try { localStorage.removeItem(lastCidKey(modeRef.current)); } catch { /* ignore */ }
        if (modeRef.current === 'light') {
          try { localStorage.removeItem(LAST_CID_KEY); } catch { /* ignore */ }
        }
        rememberCid('', modeRef.current);
        setRemoteActive(false);
      } else {
        setMsgs([{ id: nextId(), who: 'err', text: 'could not load this thread.' }]);
      }
    }
  };
  /* Switching engine switches the whole context: a thread belongs to exactly
     one engine, so the open thread, the transcript and the list are reset to
     the target engine's threads. Each engine remembers its own open thread;
     the previous run is only DETACHED, never stopped (only Stop does that). */
  const switchMode = (next: ChatMode) => {
    if (next === mode) return;
    reqRef.current++;
    abortRef.current?.abort();
    abortRef.current = null;
    setQueued([]);
    sendingRef.current = false;
    setSending(false);
    setStatus('');
    stoppingRef.current = false;
    setStopping(false);
    setMode(next);
    modeRef.current = next;
    let nextCid = '';
    try { nextCid = localStorage.getItem(lastCidKey(next)) || ''; } catch { /* ignore */ }
    if (!nextCid && next === 'light') {
      try { nextCid = localStorage.getItem(LAST_CID_KEY) || ''; } catch { /* ignore */ }
    }
    rememberCid(nextCid, next);
    threadCacheRef.current[mode] = { threads: threadsRef.current, total };
    const cached = threadCacheRef.current[next];
    setThreads(cached?.threads ?? []);
    setTotal(cached?.total ?? 0);
    setLoaded(!!cached);
    setRemoteActive(false);
    setMsgs([]);
    stickRef.current = true;
    setStuck(true);
    jumpRef.current = true;
    setCrumb('Chat');
    if (nextCid) void loadThread(nextCid, reqRef.current, 'Chat', true);
    void refresh();
  };
  /* What the tool pill says, read from the server rather than asserted here.
     It was the literal "21 tools", so it would go on claiming 21 the day the
     next tool landed. Two reads, both already-authed client calls:

     `/api/capabilities` builds `tools.tools` from the server's own
     `_CHAT_TOOLS` list — the same list that generates the chat system prompt,
     and the one definition of what chat can reach. That is the single source
     of truth this pill uses. `/api/tools` is NOT it: it is the whole skill
     catalog (40 entries), including the ones chat deliberately refuses
     (send_email, delete_file, computer_action), so counting it would overstate
     the surface by nineteen.

     The `chat.tools` flag is read as well, because it can switch tool calling
     off entirely — and then the honest number is zero, not the size of the
     catalog. */
  const loadCaps = useCallback(async () => {
    const [caps, flags] = await Promise.allSettled([
      fetch('/api/capabilities', { headers: headers() }).then(async (r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return (await r.json()) as { tools?: { tools?: unknown } };
      }),
      api.flags(),
    ]);
    if (!mountedRef.current) return;
    if (caps.status === 'fulfilled') {
      const names = caps.value?.tools?.tools;
      setToolCount(Array.isArray(names) ? names.length : null);
    } else {
      setToolCount(null);
    }
    if (flags.status === 'fulfilled') {
      const row = (flags.value.flags || []).find((f) => f.name === 'chat.tools');
      setToolsOn(row ? row.value !== false : null);
    } else {
      setToolsOn(null);
    }
  }, []);

  useEffect(() => { loadCaps(); }, [loadCaps]);

  /* Retry a read that failed rather than leaving "tools unknown" parked in
     the header until someone hits refresh. Only while it is unknown: the
     capability document is static per deploy, so polling it forever would be
     one request every 15s to re-read a constant. */
  useEffect(() => {
    if (!active) return;
    if (toolCount !== null && toolsOn !== null) return;
    const t = setTimeout(() => { loadCaps(); }, CONF.pollSlowMs);
    return () => clearTimeout(t);
  }, [active, toolCount, toolsOn, loadCaps]);

  useEffect(() => {
    if (active) refresh();
  }, [active, refresh]);

  /* Re-open the thread that was on screen before navigating away. Without
     this the view remounted with a remembered `cid` but an EMPTY transcript,
     because only `select()` ever loaded messages — so the fix above would
     have restored the id and nothing else. Runs once per mount, and is
     skipped while a turn is streaming so it cannot stomp the live bubble. */
  const restoredRef = useRef(false);
  useEffect(() => {
    // `send()` mints the conversation id and calls rememberCid while the first
    // answer is still streaming. Restoring at that moment fetched an EMPTY
    // thread and replaced the live transcript with it. A turn in flight owns
    // the pane; only a mount with no turn running may restore.
    if (restoredRef.current || !cid || sendingRef.current) return;
    restoredRef.current = true;
    const t = threadsRef.current.find((x) => x.conversation_id === cid);
    if (t) { void select(t); return; }
    // The thread is not in the first page (or was deleted while away): fetch
    // it directly rather than leaving an empty pane that looks like loss.
    let cancelled = false;
    (async () => {
      try {
        const d = await api.chatThread(cid);
        if (cancelled || !mountedRef.current) return;
        /* The list is usually still empty at this point on a reload, so this
           fallback is the normal restore path. Read the same prefs `select()`
           reads, or a folder scope look like it reset to all on every reload
           even though the server still had it. */
        try {
          const pr = await api.chatThreadPrefs(cid);
          if (!cancelled && mountedRef.current) {
            setUseDocs(pr.prefs?.use_documents !== false);
            setDocFolder(pr.prefs?.folder_ids?.[0] || '');
          }
        } catch { /* keep the all-documents default */ }
        setCrumb((d.title || 'Chat').slice(0, 40));
        stickRef.current = true;
        setStuck(true);
        jumpRef.current = true;
        setMsgs(toMsgs(d.messages || []));
        setRemoteActive(!!d.active);
        if (!d.active) {
          stoppingRef.current = false;
          setStopping(false);
        }
      } catch {
        // Gone for good: forget it, so the next visit starts clean instead of
        // retrying a dead id on every mount.
        try { localStorage.removeItem(lastCidKey(modeRef.current)); } catch { /* ignore */ }
        if (modeRef.current === 'light') {
          try { localStorage.removeItem(LAST_CID_KEY); } catch { /* ignore */ }
        }
        rememberCid('');
      }
    })();
    return () => { cancelled = true; };
  }, [cid]);

  /* Reattach to a server-owned run after a refresh, a navigation, or a thread
     switch. The answer used to exist only in the stream that was closed, so
     the transcript looked empty (or question-only) until the user guessed to
     reload again. */
  const hasPending = msgs.some((m) => m.pending);
  useEffect(() => {
    if (!active || !cid || sending || (!hasPending && !remoteActive)) return;
    let alive = true;
    let timer: number | undefined;
    const tick = async () => {
      if (!alive || !mountedRef.current) return;
      if (sendingRef.current) {
        timer = window.setTimeout(tick, 1200);
        return;
      }
      try {
        const d = await api.chatThread(cid);
        if (!alive || !mountedRef.current) return;
        setCrumb((d.title || 'Chat').slice(0, 40));
        /* Merge, never replace. Replacing re-keyed every bubble and reset
           every A2UI table twice a second while a detached run finished. */
        setMsgs((prev) => mergeMsgs(prev, d.messages || []));
        setRemoteActive(!!d.active);
        if (!d.active) {
          // The run is gone (cancelled or finished): the stopping window is
          // over, and the banner must stop saying so.
          stoppingRef.current = false;
          setStopping(false);
        }
        if (d.active || (d.messages || []).some((m) => m.pending)) {
          timer = window.setTimeout(tick, 1500);
        } else {
          refresh();
        }
      } catch {
        timer = window.setTimeout(tick, 3000);
      }
    };
    timer = window.setTimeout(tick, 700);
    return () => {
      alive = false;
      if (timer) window.clearTimeout(timer);
    };
  }, [active, cid, sending, hasPending, remoteActive, refresh]);

  /* Follow the stream only while the user is already at the bottom. The
     unconditional `scrollTop = scrollHeight` on every delta physically
     prevented scrolling up to re-read earlier text mid-answer, because
     every arriving frame yanked the transcript back down.

     Incremental growth is applied directly, so the text tracks the bottom
     exactly. A large jump - a settled answer replaced by a report or a 900px
     surface - is eased instead of teleporting the transcript. */
  const smoothTo = (el: HTMLDivElement, target: number, dur = 220) => {
    cancelAnimationFrame(scrollRaf.current);
    const from = el.scrollTop;
    const dist = target - from;
    if (Math.abs(dist) < 2) {
      el.scrollTop = target;
      return;
    }
    progRef.current = true;
    const start = performance.now();
    const step = (now: number) => {
      const t = Math.min(1, (now - start) / dur);
      const eased = 1 - Math.pow(1 - t, 3);
      el.scrollTop = from + dist * eased;
      if (t < 1) {
        scrollRaf.current = requestAnimationFrame(step);
      } else {
        progRef.current = false;
      }
    };
    scrollRaf.current = requestAnimationFrame(step);
  };

  /* Pinned before paint. As a passive effect the transcript painted the new
     text at the previous offset and then jumped, which is the visible stutter
     on every arriving chunk. A layout effect sets the offset in the same frame
     the text is committed. */
  useLayoutEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    if (!stickRef.current) return;
    const target = Math.max(0, el.scrollHeight - el.clientHeight);
    const dist = target - el.scrollTop;
    if (dist <= 1) return;
    cancelAnimationFrame(scrollRaf.current);
    progRef.current = false;
    if (jumpRef.current || dist < 140) {
      el.scrollTop = target;
      jumpRef.current = false;
      return;
    }
    smoothTo(el, target);
  }, [msgs]);

  useEffect(() => () => {
    cancelAnimationFrame(scrollRaf.current);
    progRef.current = false;
  }, []);

  /* The composer grows with the draft instead of being a two-row box the user
     has to drag open. Capped at 200px, then it scrolls internally. */
  useEffect(() => {
    const el = taRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const height = el.scrollHeight + 2;
    el.style.height = `${Math.min(height, 200)}px`;
    el.style.overflowY = height > 200 ? 'auto' : 'hidden';
    /* A taller composer steals height from the transcript above it. If the
       reader was at the bottom, keep them there instead of letting the last
       message slide under the composer as they type. */
    const box = boxRef.current;
    if (box && stickRef.current) box.scrollTop = box.scrollHeight;
  }, [input]);

  /* Every artifact handle the transcript names, verified against the artifact
     store. `api.artifactPreview` resolves the bytes, so it is the honest
     check: a model can print an `art:` id it never rendered, and only the
     store knows which ones are real. A handle that does not resolve gets no
     download button. Keyed by the joined id set, so a turn that names no new
     file causes no request and the effect cannot loop on its own state. */
  const artKey = useMemo(
    () => Array.from(new Set(msgs.flatMap((m) => m.arts || []).map((a) => a.id))).sort().join(','),
    [msgs],
  );
  useEffect(() => {
    const ids = artKey ? artKey.split(',') : [];
    if (!ids.length) {
      setArts({});
      return;
    }
    let alive = true;
    (async () => {
      const got: Record<string, ArtState> = {};
      for (const id of ids) {
        if (!alive) return;
        try {
          const pv = await api.artifactPreview(id);
          if (!alive) return;
          got[id] = { status: 'ok', preview: pv };
        } catch {
          if (!alive) return;
          got[id] = { status: 'missing' };
        }
      }
      if (!alive) return;
      setArts(got);
    })();
    return () => { alive = false; };
  }, [artKey]);

  /* The slow poll keeps the thread list fresh (a thread created in another
     tab appears without a manual refresh). */
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => {
      if (!mountedRef.current) return;
      refresh();
    }, CONF.pollSlowMs);
    return () => clearInterval(t);
  }, [active, refresh]);

  /* One clock for the whole turn, however it is being served: a local stream, a
     reattached server run, or the wait for the first token. */
  useEffect(() => {
    if (!sending && !remoteActive) {
      turnStartRef.current = 0;
      setWaitedS(0);
      return;
    }
    if (!turnStartRef.current) turnStartRef.current = Date.now();
    const tick = () => {
      setWaitedS(Math.max(0, Math.floor((Date.now() - turnStartRef.current) / 1000)));
    };
    tick();
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, [sending, remoteActive]);

  const select = async (t: ChatThread) => {
    // Switching threads only DETACHES the current viewer. The server-owned
    // run keeps going and persists its answer; Stop is the only cancel.
    abortRef.current?.abort();
    abortRef.current = null;
    const req = ++reqRef.current;
    setQueued([]);
    setHint(null);
    setRemoteActive(false);
    // Show the engine + model this thread actually ran on, not the default.
    const pref = prefsRef.current[t.conversation_id];
    const threadMode = pref?.mode || t.mode || modeRef.current;
    if (pref) setAiModel(pref.model);
    if (threadMode !== modeRef.current) {
      setMode(threadMode);
      modeRef.current = threadMode;
    }
    rememberCid(t.conversation_id, threadMode);
    setCrumb((t.title || 'Chat').slice(0, 40));
    // Load this conversation's document preference so the toggle reflects
    // what the server will actually do, rather than always reading "on".
    try {
      const pr = await api.chatThreadPrefs(t.conversation_id);
      if (!mountedRef.current || reqRef.current !== req) return;
      setUseDocs(pr.prefs?.use_documents !== false);
      setDocFolder(pr.prefs?.folder_ids?.[0] || '');
    } catch { /* leave the default */ }
    // Hands are scanned on reload too, so a document produced in an earlier
    // conversation comes back reachable rather than as prose. A report comes
    // back as its preview card, not as a wall of markdown.
    await loadThread(t.conversation_id, req, t.title || 'Chat');
  };
  const STARTERS = [
    'What can you do?',
    'Summarize my recent runs',
    'What is in my memory?',
  ];

  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const folderOptions = useMemo(() => flattenFolders(docFolders), [docFolders]);
  useEffect(() => {
    let live = true;
    api.documentFolders()
      .then((d) => { if (live) setDocFolders(d.folders || []); })
      .catch(() => { /* folders unavailable: the picker falls back to all/off */ });
    return () => { live = false; };
  }, []);

  /* A fresh upload lands DISABLED: the Documents view deliberately asks the
     user to review a file before it informs answers. Chat is different - the
     user attached it to this conversation, so leaving it off made a perfectly
     good upload look broken ("can you read this?" -> "I can't see any file").
     The gateway refuses `enabled` until indexing finishes, so poll the
     document and switch it on when it reaches ready. */
  const enableDocWhenReady = async (id: string, name: string) => {
    for (let i = 0; i < 90; i++) {
      await new Promise((r) => setTimeout(r, 2000));
      if (!mountedRef.current) return;
      try {
        const d = (await api.documentDetail(id)).document;
        if (!d) return;
        if (d.status === 'ready') {
          await api.setDocumentEnabled(id, true);
          if (!mountedRef.current) return;
          if (!useDocs) {
            setUseDocs(true);
            if (cid) await api.setChatThreadPrefs(cid, true).catch(() => { });
          }
          setHint({ tone: 'warn', text: `${name} is ready and switched on for this chat` });
          return;
        }
        if (d.status === 'failed' || d.status === 'blocked') {
          setHint({
            tone: 'err',
            text: `${name} could not be read${d.error ? `: ${d.error}` : ''}`,
          });
          return;
        }
      } catch { return; }
    }
    if (!mountedRef.current) return;
    setHint({
      tone: 'warn',
      text: `${name} is still indexing; switch it on in Documents once it is ready`,
    });
  };

  /* Upload, then name the files in the composer so the turn refers to them.
     Uploading silently would leave the user unsure what was attached, and
     the agent has nothing to ground on unless the file is named. */
  const onPickFiles = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    e.target.value = '';
    if (!files.length) return;
    setUploading(true);
    const ok: string[] = [];
    const bad: string[] = [];
    for (const f of files) {
      try {
        const r = await api.uploadDocument(f, docFolder);
        ok.push(f.name);
        if (r.document?.id) void enableDocWhenReady(r.document.id, f.name);
      } catch (err) {
        bad.push(`${f.name}: ${(err as Error).message || 'failed'}`);
      }
    }
    setUploading(false);
    setHint(bad.length
      ? { tone: 'err', text: `${ok.length} attached, ${bad.length} failed — ${bad[0]}` }
      : { tone: 'warn', text: `attached ${ok.join(', ')}` });
    if (ok.length) {
      setInput((prev) => (prev ? `${prev}\n` : '') +
        ok.map((n) => `[attached: ${n}]`).join('\n'));
    }
  };

  const send = async (override?: string) => {
    const raw = override ?? input;
    const q = raw.trim();
    if (!q) {
      /* Whitespace-only Enter was a dead key: `if (!q) return` fired before
         anything, so the composer kept its spaces, no request went out and
         nothing on screen said why. Drop the spaces — they were never a
         message — and say that nothing was sent. Enter on a genuinely empty
         box stays silent on purpose: there is nothing there to explain. */
      if (raw.length > 0) {
        setInput('');
        setHint({ text: 'That message was blank, so nothing was sent.', tone: 'warn' });
      }
      return;
    }
    /* Refuse an over-long query here, in the open, instead of relying on
       maxLength to swallow the tail. The cap used to clamp the textarea at
       4000, so pasting 5000 characters dropped 1000 of them without a word
       and left the counter showing a reassuring amber "4000 / 4000": the
       user's text was gone and the UI said it was fine. Nothing is clamped
       now. The overflow is visible, the reason is stated, and the text stays
       in the box to be edited down. */
    if (q.length > CHAT_MAX_QUERY) {
      setHint({
        text: `${q.length.toLocaleString()} characters is ${(q.length - CHAT_MAX_QUERY).toLocaleString()} over the `
          + `${CHAT_MAX_QUERY.toLocaleString()}-character limit, so it was not sent. `
          + 'Trim it and send again.',
        tone: 'err',
      });
      return;
    }
    // `sending` is React state, so the guard read a stale closure: two
    // activations inside ONE tick (a dblclick on a starter chip, Enter
    // twice) both saw false, both posted a billed turn, and the second
    // reqRef bump made the first stream bail before creating its bubble
    // — two user bubbles, one answer. A ref is synchronous, so the claim
    // is atomic; the state flag still drives the disabled UI.
    if (sendingRef.current || remoteActiveRef.current) {
      // A long run kept the composer live but the Send button disabled and
      // this guard silently dropping the next message. Queue it instead; it
      // runs, in order, when this turn finishes. A run reattached after a
      // refresh is just as busy as one this component started.
      setQueued((list) => [...list, q]);
      setInput('');
      return;
    }
    sendingRef.current = true;
    const req = ++reqRef.current;
    // Read the picker ONCE, at send time: a later change must not re-route a
    // message that is already in flight.
    const useMode = mode;
    const useModel = aiModel;
    const pinThis = (id: string) => {
      if (!id || prefsRef.current[id]) return;
      prefsRef.current[id] = { mode: useMode, model: useModel };
      savePrefs();
    };
    setSending(true);
    setHint(null);
    // A new turn is never a stopping one; leaving the flag set would make its
    // own `finally` keep a "stopping…" status alive forever.
    stoppingRef.current = false;
    setStopping(false);
    // An override comes from a starter chip or the queue drain; clearing the
    // composer then would wipe whatever the user is typing for the next turn.
    if (override === undefined) setInput('');
    setStatus('thinking…');
    lastActRef.current = '';
    /* The assistant slot is reserved in the same commit as the question. It
       used to appear only when the first delta arrived, then change height
       again at settle: three layout steps for one turn. */
    const userId = nextId();
    const bubbleId = nextId();
    setMsgs((m) => [...m,
      { id: userId, who: 'you', text: q },
      { id: bubbleId, who: 'aria', html: '', pending: true },
    ]);
    /* The crumb names the CONVERSATION, so only the first message of a thread may
       set it. This used to overwrite it on every turn, so after a follow-up the
       breadcrumb showed the latest question while the sidebar kept the thread's
       own title — two different names for one conversation, depending on where
       you looked. */
    if (!cid) setCrumb(q.length > 40 ? q.slice(0, 40) + '…' : q);
    const t0 = Date.now();
    // Aria's bubble fills in as deltas arrive.
    const ac = new AbortController();
    abortRef.current = ac;
    let acc = '';
    // Coalesce paints to one per animation frame. The server sends a frame
    // every ~12ms; re-running renderMarkdown over the whole accumulated
    // answer and rebuilding the array on every one is O(n²) on the main
    // thread, which is what made long answers feel like they stuttered.
    let queued = 0;
    let lastHtml = '';
    const paint = () => {
      if (!mountedRef.current || reqRef.current !== req) return;
      if (queued) return;
      queued = requestAnimationFrame(() => {
        queued = 0;
        if (!mountedRef.current || reqRef.current !== req) return;
        const html = renderMarkdown(acc || '…');
        /* A frame that produced no visible change must not rebuild the row (or
           its footer). The elapsed clock used to live here too, so the bubble
           re-rendered ten times a second even when the model paused. */
        if (html === lastHtml) return;
        lastHtml = html;
        setMsgs((m) => {
          const i = m.findIndex((x) => x.id === bubbleId);
          if (i === -1) return [...m, { id: bubbleId, who: 'aria', html, pending: true }];
          if (m[i].html === html) return m;
          const out = m.slice();
          out[i] = { ...m[i], html, pending: true };
          return out;
        });
      });
    };
    // Scanned only at settle, never mid-stream: the handle is the last thing
    // an answer contains, and a file row appearing inside the live region
    // while the text is still arriving reads as a glitch.
    // A report settles as a CARD, not as rendered markdown: the server sends
    // the research agent's own text as the answer, and inlining several
    // thousand words would bury the conversation it belongs to.
const settle = (meta: string, files?: StreamFile[], kind?: string,
    title?: string, surface?: A2uiSurface, sig?: string) => {
      if (queued) { cancelAnimationFrame(queued); queued = 0; }
      const next: Msg = kind === 'report'
        ? { id: bubbleId, who: 'aria', meta, text: acc,
            kind: 'report', title: title || '', arts: artRefs(acc) }
        : surface
        ? { id: bubbleId, who: 'aria', meta, surface, arts: [] }
        : {
          id: bubbleId, who: 'aria', html: renderMarkdown(acc || '…'), text: acc,
          meta, arts: files?.length
            ? files.map((f) => ({ id: f.artifact, label: f.filename }))
            : artRefs(acc),
        };
      /* A live turn never went through `toMsg`, which is where stored rows get
         their signature. Without one here, Feedback refuses to render and a
         fresh answer has no thumbs until the thread is reloaded. */
      if (sig) next.sig = sig;
      /* Replace the reserved slot, never filter-and-append: the bubble keeps
         its position and its identity, so the transcript does not collapse
         and regrow when the answer arrives. */
      setMsgs((m) => {
        const i = m.findIndex((x) => x.id === bubbleId);
        if (i === -1) return [...m, next];
        const out = m.slice();
        out[i] = next;
        return out;
      });
    };
    /* Errors replace the slot in place for the same reason. */
    const replaceBubble = (next: Msg) => {
      setMsgs((m) => {
        const i = m.findIndex((x) => x.id === bubbleId);
        if (i === -1) return [...m, next];
        const out = m.slice();
        out[i] = next;
        return out;
      });
    };
    try {
      // DAG frames are log/done; the lightweight stream is status/delta/done.
      // The loop below reads both by type, so the transcript rendering is
      // identical either way.
      const frames = useMode === 'dag'
        ? api.chat(q, cid, ac.signal, { runKind: 'chat' })
        : api.chatSimpleStream(q, cid, ac.signal, useModel || undefined);
      for await (const ev of frames) {
        if (!mountedRef.current || reqRef.current !== req) return; // superseded
        if (ev.type === 'started' && (ev as { conversation_id?: string }).conversation_id) {
          const nid = (ev as { conversation_id?: string }).conversation_id as string;
          rememberCid(nid, useMode);
          pinThis(nid);
      } else if (ev.type === 'status' || ev.type === 'log') {
            const raw = (ev as { text?: string }).text || '';
            const act = activityLabel(raw);
            if (act) {
              lastActRef.current = act;
              setStatus(act);
            } else if (ev.type === 'status') {
              // An elapsed-time tick. Shown beside what is running rather than
              // instead of it — "reading: gradients and hydraulics… · 40s"
              // answers the question a bare "working…" cannot.
              setStatus(lastActRef.current
                ? `${lastActRef.current} · ${raw}`
                : (raw || 'working…'));
            }
            // Any other log line (the session banner, the memory count, a JSON
            // repair notice) stays in the transcript and never hijacks the
            // status, which is how a wall of ==== became the progress bar.
          } else if (ev.type === 'delta') {
            acc += (ev as { text?: string }).text ?? '';
            paint();
          } else if (ev.type === 'done') {
            acc = (ev as { answer?: string }).answer ?? acc;

          if ((ev as { conversation_id?: string }).conversation_id) {
            const nid = (ev as { conversation_id?: string }).conversation_id as string;
            rememberCid(nid, useMode);
            pinThis(nid);
          }
          /* Prefer the server's measurement over the client's. The client
             starts counting when the stream opens, so it silently drops the
             time spent establishing the request — which is the part a slow
             model makes the user wait through. Fall back to the local clock
             for older backends that do not send it. */
          const serverMs = (ev as { elapsed_ms?: number }).elapsed_ms;
          const ms = typeof serverMs === 'number' && serverMs >= 0
            ? serverMs
            : Date.now() - t0;
          const secs = ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`;
           const stopped = !!(ev as { stopped?: boolean }).stopped;
           const surfaceVal = (ev as { surface?: A2uiSurface }).surface;
           const kindVal = (ev as { kind?: string }).kind;
           const titleVal = (ev as { title?: string }).title;
           /* The signature is computed from the stored shape, before a
              surface replaces the visible text. It must match the server's
              `storedSig` so the feedback row survives a reload. */
           const sigText = acc;
           const localSig = storedSig({
             role: 'assistant', content: sigText, kind: kindVal,
             title: titleVal, pending: false, surface: surfaceVal,
           });
           if (surfaceVal) {
             acc = '';  // surface replaces text
           }
           settle(stopped
             ? `stopped after ${secs}`
             : `done in ${secs} · ${useMode === 'dag' ? 'DAG' : 'lightweight'}`,
             (ev as { files?: StreamFile[] }).files,
             kindVal,
             titleVal,
             surfaceVal,
             localSig);
          // Voice replies are for completed answers only; a stopped or
          // surface-only turn has nothing natural to read aloud.
          if (!stopped && !surfaceVal) playVoiceReply(acc);
          /* Both engines persist their own turn server-side now. Writing the
             DAG turn a second time here duplicated it, and was the reason a
             refresh could show the answer twice. */
          setRemoteActive(false);
          refresh();
        } else if (ev.type === 'error') {
          // The server can emit `error` AFTER the answer finished streaming
          // ("answer delivered but could not be saved"). Replacing the bubble
          // here threw away a complete answer the user had just watched
          // arrive, including any file rows. Keep the answer; append the
          // problem as a note on it.
          if (acc.trim()) {
            settle(`could not save · ${((Date.now() - t0) / 1000).toFixed(1)}s`);
            setMsgs((m) => [...m, {
              id: nextId(), who: 'aria',
              text: humanError((ev as { text?: string }).text),
            }]);
          } else {
            replaceBubble({ id: bubbleId, who: 'err', text: humanError((ev as { text?: string }).text) });
          }
          setRemoteActive(false);
          refresh();
        }
      }
    } catch (e) {
      if (!mountedRef.current || reqRef.current !== req) return;
      if ((e as Error).name === 'AbortError') {
        // Stopping mid-answer must not throw away what already streamed:
        // the gateway call was billed, so the user keeps the partial text.
        if (acc.trim()) settle(`stopped after ${((Date.now() - t0) / 1000).toFixed(1)}s · partial answer`);
        /* A user-initiated Stop is not a failure. It was rendered as
           who:'err' — a red bubble whose author reads literally "Error" and
           whose text says "stopped before any answer arrived", for a
           deliberate action that simply had nothing to show. Say what
           happened, in the normal voice. */
        else replaceBubble({ id: bubbleId, who: 'aria', text: 'Stopped.' });
        // Stop cancels server-side too; keep the composer busy until the
        // cancellation has been persisted and the thread is reloaded.
        setRemoteActive(!!cidRef.current);
        refresh();
      } else {
        const msg = String((e as Error).message || e);
        /* The composer was emptied when the turn started, so on a length
           rejection the text would be stranded in a bubble having reached
           nobody. Put it back: this failure is the one case where the turn
           provably never got to the model. */
        if (isTooLong(msg) && override === undefined) setInput(q);
        replaceBubble({ id: bubbleId, who: 'err', text: humanError(msg, q.length) });
      }
    } finally {
      // The busy flag and the controller must clear even when this turn was
      // superseded (thread switch, New chat). Guarding them on `req` left
      // Send disabled and `stop` a no-op forever — a wedged composer.
      if (abortRef.current === ac) abortRef.current = null;
      // The ref mirror clears even when unmounted — a stale `true` here
      // would wedge the composer after a thread switch.
      sendingRef.current = false;
      if (mountedRef.current) {
        setSending(false);
        // A Stop is still in flight until the server confirms it: keep the
        // status line saying so instead of dropping back to the idle guess.
        setStatus(stoppingRef.current ? 'stopping…' : '');
      }
    }
  };
  const stop = () => {
    const dropped = queued.length;
    if (dropped) {
      setMsgs((m) => [...m, {
        id: nextId(), who: 'aria' as const,
        text: `Stopped ${dropped} queued message${dropped === 1 ? '' : 's'} before they ran — they were not sent.`,
      }]);
    }
    setQueued([]);
    // Aborting this viewer only detaches it. The run lives on the server, so
    // Stop has to tell the server; otherwise the answer appeared later in a
    // thread the user believed they had stopped. Read the ref, not the render
    // closure: the id is minted by the `started` frame and may not have been
    // painted yet when Stop is clicked.
    const liveCid = cidRef.current;
    if (liveCid) void api.cancelRun({ conversation_id: liveCid }).catch(() => { });
    abortRef.current?.abort();
    // Only a run the SERVER owns has a cancellation to wait for. With no
    // conversation id the abort ends this tab's turn and `busy` clears
    // immediately, so there is no window to describe.
    if (liveCid) {
      stoppingRef.current = true;
      setStopping(true);
      setStatus('stopping…');
    }
    // Give the worker a moment to persist its partial/stopped row, then
    // reattach so the transcript matches what a reload would show.
    if (liveCid) {
      window.setTimeout(() => {
        if (mountedRef.current) {
          void loadThread(liveCid, ++reqRef.current, crumb, false);
          refresh();
        }
      }, 900);
    }
  };

  /* `send` is recreated every render, so the drain reads it through a ref and
     depends only on the state it must react to (a turn ending, the queue
     changing). Including `send` would re-fire the effect on every render.
     The ref itself is declared with the transcript state, because the stable
     A2UI action handler needs it too. */
  useEffect(() => { sendRef.current = send; });

  /* Run the next queued follow-up once the current turn has ended. Dequeuing
     here, not inside `send`, keeps exactly one turn in flight and reads the
     CURRENT queue rather than the one captured when the turn started. */
  useEffect(() => {
    if (sending || remoteActive || queued.length === 0) return;
    const [next, ...rest] = queued;
    setQueued(rest);
    void sendRef.current(next);
  }, [sending, remoteActive, queued]);

  /* Voice replies. Only live completions call this; a restored transcript
     must not start talking on its own. */
  function playVoiceReply(text: string) {
    if (!voiceModeRef.current || !ttsReadyRef.current) return;
    if (!String(text || '').trim()) return;
    void speakText(text, voiceIdRef.current).catch((e) => {
      setHint({
        text: `Voice reply failed: ${e instanceof Error ? e.message : String(e)}`,
        tone: 'err',
      });
    });
  }

  /* All STT calls run one at a time: live snapshots and the final full clip
     must not transcribe concurrently on the same Whisper model. */
  const transcribe = (blob: Blob): Promise<{ text: string }> => {
    const run = sttChainRef.current.then(
      () => api.stt(blob, filenameFor(blob)));
    sttChainRef.current = run.then(() => undefined, () => undefined);
    return run;
  };

  const transcribeLive = async (session: number) => {
    if (!recordingRef.current || session !== liveSeqRef.current
        || liveBusyRef.current) return;
    const snap = recorderRef.current?.snapshot();
    if (!snap || snap.size < 1500) return;
    liveBusyRef.current = true;
    try {
      const { text } = await transcribe(snap);
      if (!recordingRef.current || session !== liveSeqRef.current) return;
      const trimmed = String(text || '').trim();
      if (!trimmed) return;
      lastLiveRef.current = trimmed;
      setInput([voiceBaseRef.current, trimmed].filter(Boolean).join(' '));
    } catch {
      // The final pass reports failures; a slow partial is not fatal.
    } finally {
      liveBusyRef.current = false;
    }
  };

  const finishRecording = async () => {
    const rec = recorderRef.current;
    if (!rec) return;
    recorderRef.current = null;
    recordingRef.current = false;
    liveSeqRef.current += 1; // invalidate any in-flight partial result
    if (recordTimerRef.current) {
      window.clearTimeout(recordTimerRef.current);
      recordTimerRef.current = undefined;
    }
    if (liveTimerRef.current) {
      window.clearInterval(liveTimerRef.current);
      liveTimerRef.current = undefined;
    }
    setRecording(false);
    setTranscribing(true);
    setHint({ text: 'Finishing transcript…', tone: 'warn' });
    let finalText = '';
    try {
      const blob = await rec.stop();
      const { text } = await transcribe(blob);
      finalText = String(text || '').trim();
    } catch (e) {
      if (lastLiveRef.current) {
        finalText = lastLiveRef.current;
        setHint({
          text: `Final transcript failed; keeping the live text. ${e instanceof Error ? e.message : String(e)}`,
          tone: 'warn',
        });
      } else {
        setHint({
          text: `Voice input failed: ${e instanceof Error ? e.message : String(e)}`,
          tone: 'err',
        });
        setTranscribing(false);
        return;
      }
    }
    if (!finalText && lastLiveRef.current) finalText = lastLiveRef.current;
    if (!finalText) {
      setHint({ text: 'No speech detected. Try again closer to the mic.', tone: 'err' });
      setTranscribing(false);
      return;
    }
    const merged = [voiceBaseRef.current, finalText].filter(Boolean).join(' ');
    setInput(merged);
    if (voiceModeRef.current) {
      setInput('');
      sendRef.current(merged);
    } else {
      setHint({ text: 'Transcript ready — edit it or press Send.', tone: 'warn' });
    }
    setTranscribing(false);
  };

  const toggleRecording = async () => {
    if (transcribing) return;
    if (recording) {
      await finishRecording();
      return;
    }
    if (!canRecord) {
      setHint({ text: 'This browser cannot record audio. Voice input is unavailable.', tone: 'err' });
      return;
    }
    if (!sttReady) {
      setHint({
        text: voiceStatus?.stt?.error || 'Speech-to-text is not available on the gateway.',
        tone: 'err',
      });
      return;
    }
    try {
      stopSpeaking();
      const rec = new VoiceRecorder();
      await rec.start();
      recorderRef.current = rec;
      recordingRef.current = true;
      voiceBaseRef.current = input.trim();
      lastLiveRef.current = '';
      const session = ++liveSeqRef.current;
      setRecording(true);
      setHint({
        text: 'Listening — your words appear here as you speak. Click the mic to stop.',
        tone: 'warn',
      });
      liveTimerRef.current = window.setInterval(() => {
        void transcribeLive(session);
      }, 2500);
      recordTimerRef.current = window.setTimeout(() => {
        if (recorderRef.current === rec) void finishRecording();
      }, 120_000);
    } catch (e) {
      setHint({
        text: e instanceof Error ? e.message : String(e),
        tone: 'err',
      });
    }
  };

  const fresh = () => {
    if (recordingRef.current) {
      recordingRef.current = false;
      liveSeqRef.current += 1;
      recorderRef.current?.cancel();
      recorderRef.current = null;
      if (liveTimerRef.current) window.clearInterval(liveTimerRef.current);
      if (recordTimerRef.current) window.clearTimeout(recordTimerRef.current);
      setRecording(false);
      setTranscribing(false);
    }
    reqRef.current++; // invalidate any in-flight select/send
    abortRef.current?.abort(); // detach this viewer; the server run continues
    abortRef.current = null;
    // Starting a new chat is NOT Stop. The previous run keeps going and
    // persists its answer; this pane simply starts looking at a new thread.
    const hadTurn = sendingRef.current || remoteActiveRef.current;
    const wasQueued = queued.length;
    rememberCid('');
    setQueued([]);
    setMsgs(hadTurn || wasQueued ? [{
      id: nextId(), who: 'aria' as const,
      text: wasQueued
        ? `Started a new chat. ${wasQueued} queued message${wasQueued === 1 ? '' : 's'} were not sent. The previous run continues in the sidebar.`
        : 'Started a new chat. The previous run continues in the sidebar; only Stop cancels a run.',
    }] : []);
    setCrumb('Chat');
    setHint(null);
    setRemoteActive(false);
    stickRef.current = true;
    setStuck(true);
    jumpRef.current = true;
    sendingRef.current = false;
    setSending(false);
    setStatus('');
    stoppingRef.current = false;
    setStopping(false);
  };

  const jumpToLatest = () => {
    const el = boxRef.current;
    if (!el) return;
    stickRef.current = true;
    setStuck(true);
    const target = Math.max(0, el.scrollHeight - el.clientHeight);
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      el.scrollTop = target;
    } else {
      smoothTo(el, target, 260);
    }
  };

  const vis = threads.filter((t) => !filter || (t.title || '').toLowerCase().includes(filter.toLowerCase()));
  const closeSearch = useCallback(() => { setSearchOpen(false); setFilter(''); }, []);

  /* Only the bubble streaming right now is a live region. Every aria
     bubble used to carry aria-live, so a screen reader treated the
     whole transcript as a stack of regions to re-announce whenever
     any of them re-rendered. */
  const busy = sending || remoteActive;
  /* The reserved slot carries `pending`, whether this tab is streaming it or
     reattached to a server run. One definition for both paths. */
  const streamingId = busy
    ? (msgs.find((m) => m.pending)?.id ?? null)
    : null;

  /* Never a fallback number. Unread is "tools unknown", and switched off is
     "no tools" — both honest, both distinguishable from a real count. */
  const toolLabel = toolsOn === false
    ? 'no tools'
    : toolCount === null ? 'tools unknown' : `${toolCount} tool${toolCount === 1 ? '' : 's'}`;

  const threadsMode = usePaneMode('chat.threads');
  return (
    <div className="flex h-full flex-col lg:flex-row">
      <SkipLink />
      <Rail />
      {threadsMode === 'collapsed'
        ? <PaneStrip id="chat.threads" label="Threads list" />
        : (
      <div className="flex w-full max-h-[34vh] flex-none flex-col border-b border-white/10 bg-[#0b0b0e] lg:max-h-none lg:w-[248px] lg:border-b-0 lg:border-r">
          <div className="flex items-center justify-between px-3.5 pb-2 pt-3.5 text-xs font-bold tracking-wide">
            Threads
          <span className="flex items-center gap-1.5">
          {/* "showing 50 of 65", not a bare 50 that reads as a total. */}
          <span className="rounded-full border border-white/10 bg-white/5 px-2.5 py-0.5 text-[10.5px] font-bold text-zinc-400">
            {!loaded ? '—' : total > threads.length ? `${threads.length} of ${total}` : threads.length}
          </span>
          <button type="button" onClick={() => setSearchOpen(true)}
                  aria-label="Search chats" title="Search chats"
                  className="flex h-6 w-6 items-center justify-center rounded-full border border-white/10 bg-white/5 text-zinc-300 transition-colors duration-150 hover:bg-white/10 hover:text-zinc-100">
            <Search size={12} />
          </button>
          </span>
        </div>
        {/* Engine + model for the next chat. In the rail because these are
            properties of a conversation, not of a single message. */}
        <div className="space-y-1.5 px-2.5 pb-2">
          <div role="group" aria-label="Chat engine for new chats"
               className="flex rounded-md border border-white/10 bg-black/40 p-0.5 text-[10.5px] font-semibold">
            <button type="button" onClick={() => switchMode('light')}
                    aria-pressed={mode === 'light'}
                    title="One direct gateway call — fast, single-shot"
                    className={`flex-1 rounded px-1.5 py-1 ${mode === 'light' ? 'bg-violet-400/20 text-violet-100' : 'text-zinc-400 hover:text-zinc-200'}`}>
              Lightweight
            </button>
            <button type="button" onClick={() => switchMode('dag')}
                    aria-pressed={mode === 'dag'}
                    title="Full planner/executor graph — multi-step, slower"
                    className={`flex-1 rounded px-1.5 py-1 ${mode === 'dag' ? 'bg-violet-400/20 text-violet-100' : 'text-zinc-400 hover:text-zinc-200'}`}>
              DAG
            </button>
          </div>
          <ModelPicker model={aiModel} onChange={setAiModel} busy={busy}
                       label="Model for chat" applyDefault={false} />
        </div>
        <div className="min-h-0 flex-1 space-y-2 overflow-y-auto px-2.5 pb-3">
          {!loaded && <Skel />}
          {loaded && loadError && !threads.length && (
            <div className="rounded-lg border border-red-400/30 bg-red-400/5 p-3 text-center text-xs text-red-200">
              couldn't load threads ({loadError}). <button onClick={refresh} className="underline">retry</button>
            </div>
          )}
          {/* A failed 15s refresh with threads on screen used to be silent
              (stale list, no indication) while Runs/Research show an amber
              banner for exactly this state. */}
          {loaded && loadError && !!threads.length && (
            <div className="rounded-lg border border-amber-400/30 bg-amber-400/5 p-2.5 text-center text-[11px] text-amber-200">
              refresh failed — showing last data. <button onClick={refresh} className="underline">retry</button>
            </div>
          )}
          {loaded && !loadError && !vis.length && <Empty title="No threads" sub="Say hello below to start the first one." />}
          {vis.map((t) => (
            <div
              key={t.conversation_id}
              className={`group relative rounded-[10px] border transition-colors duration-150 ${t.conversation_id === cid && cid ? 'border-violet-400/60 bg-violet-400/5' : 'border-white/10 bg-[#0e0e12] hover:border-white/25'}`}
            >
              <button
                onClick={() => select(t)}
                className="block w-full p-2.5 text-left"
              >
                <div className="truncate text-[12.5px] font-semibold">{(t.title || '(untitled)').slice(0, 90)}</div>
              </button>
            </div>
          ))}
        </div>
        {searchOpen && createPortal(
          <div className="fixed inset-0 z-[100] flex items-start justify-center bg-black/60 pt-[12vh] backdrop-blur-[3px]"
               onPointerDown={(e) => { if (e.target === e.currentTarget) closeSearch(); }}>
            <div role="dialog" aria-modal="true" aria-label="Search chats"
                 className="w-[560px] max-w-[92vw] overflow-hidden rounded-xl border border-white/10 bg-surface-1 shadow-2xl">
              <div className="flex items-center gap-2 border-b border-white/10 px-3">
                <Search size={15} className="flex-none text-zinc-400" aria-hidden />
                <input autoFocus value={filter}
                       onChange={(e) => setFilter(e.target.value)}
                       onKeyDown={(e) => { if (e.key === 'Escape') closeSearch(); }}
                       placeholder="Search chats…"
                       aria-label="Search chats"
                       className="h-11 min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-zinc-500" />
                <button type="button" aria-label="Close search" onClick={closeSearch}
                        className="flex h-6 w-6 flex-none items-center justify-center rounded-sm text-zinc-400 transition-colors hover:bg-white/5 hover:text-zinc-100">
                  <X size={13} />
                </button>
              </div>
              <div className="max-h-[46vh] overflow-y-auto p-1.5">
                {vis.map((t) => (
                  <button key={t.conversation_id} type="button"
                          onClick={() => { select(t); closeSearch(); }}
                          className="block w-full rounded-md px-2.5 py-2 text-left transition-colors hover:bg-white/5">
                    <span className="block truncate text-[13px] font-medium text-zinc-100"
                          title={t.title || ''}>{(t.title || '(untitled)').slice(0, 90)}</span>
                  </button>
                ))}
                {!vis.length && (
                  <p className="px-2.5 py-3 text-center text-[12px] text-zinc-500">
                    {filter ? `No chats match "${filter}"` : 'No chats yet.'}
                  </p>
                )}
              </div>
            </div>
          </div>,
          document.body,
        )}
      </div>
        )}
      <main id={mainId} tabIndex={-1} className="flex min-h-0 min-w-0 flex-1 flex-col outline-none">
        <TopBar crumb={crumb} panes="chat">
          {/* What chat can reach, counted from the server's own chat toolset
              rather than asserted here. It used to read a hardcoded
              "21 tools · no pipeline", which would keep claiming 21 after
              the next tool landed. */}
          {/* Pill takes no title, so the provenance rides on a wrapper. */}
          <span
            title={`Tools chat can call, counted from /api/capabilities${
              toolsOn === false ? ' — tool calling is switched off (chat.tools)' : ''}`}
          >
            <Pill tone={toolsOn === false ? 'warn' : 'muted'}>
              {toolLabel} · no pipeline
            </Pill>
          </span>
          <select
            value={useDocs ? docFolder : 'off'}
            onChange={async (e) => {
              const value = e.target.value;
              const nextUse = value !== 'off';
              const nextFolder = value === 'off' ? '' : value;
              const prevUse = useDocs;
              const prevFolder = docFolder;
              setUseDocs(nextUse);
              setDocFolder(nextFolder);
              if (!cid) return;
              try {
                await api.setChatThreadPrefs(cid, nextUse,
                  nextFolder ? [nextFolder] : []);
              } catch {
                setUseDocs(prevUse);
                setDocFolder(prevFolder);
              }
            }}
            disabled={!cid}
            aria-label="Document scope for this chat"
            title="Choose which uploaded documents may inform this chat"
            className="max-w-[160px] rounded-full border border-white/15 bg-white/5 px-2 py-1 text-[10.5px] font-bold text-zinc-400 outline-none hover:border-violet-400 disabled:opacity-40"
          >
            <option value="off">docs off</option>
            <option value="">all documents</option>
            {folderOptions.map((f) => (
              <option key={f.id} value={f.id}>{f.path}</option>
            ))}
          </select>
          <Pill tone={gwUp ? 'ok' : 'muted'}>{gwUp ? 'gateway' : 'gateway…'}</Pill>
          <button onClick={() => { refresh(); loadCaps(); }} title="Refresh" aria-label="Refresh threads" className="rounded-md border border-white/15 bg-white/5 px-2.5 py-1.5 hover:border-violet-400"><RefreshCw size={14} /></button>
          <button onClick={fresh} title="New chat" aria-label="Start new chat" className="rounded-md border border-white/15 bg-white/5 px-2.5 py-1.5 hover:border-violet-400"><Plus size={14} /></button>
        </TopBar>
        {/* The transcript and its two transient controls. The controls float
            over the scroller instead of occupying rows inside it: adding a
            status row at send and removing it at settle changed the scroll
            height twice per turn. */}
        <div className="relative flex min-h-0 flex-1 flex-col">
          <div
            ref={boxRef}
            onScroll={() => {
              /* Ignore the scroll events our own follow animation emits; the
                 user has not moved, so they must not cancel the follow. */
              if (progRef.current) return;
              const el = boxRef.current;
              if (!el) return;
              const at = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
              stickRef.current = at;
              setStuck(at);
            }}
            className="scroll-stable min-h-0 flex-1 space-y-3 overflow-y-auto p-4 pb-20"
          >
            {!msgs.length && (
              <div className="max-w-[640px] rounded-[10px] border border-white/10 bg-[#0e0e12] p-4">
                <div className="mb-1 text-xs font-bold text-violet-300">Aria</div>
                <p className="text-[13px] leading-relaxed text-zinc-300">
                  Quick answers, no pipeline, nothing recorded in Runs. For deep research with a visible pipeline, use <a href="/research" className="text-violet-300 hover:underline">Research</a>.
                </p>
                <Pane id="chat.starters">
                <div className="mt-3 flex flex-wrap gap-2" role="group" aria-label="Starter prompts">
                  {STARTERS.map((s) => (
                    <button
                      key={s}
                      onClick={() => send(s)}
                      disabled={busy}
                      className="rounded-full border border-violet-400/30 bg-violet-400/[0.07] px-3 py-1.5 text-xs text-violet-200 transition-colors hover:border-violet-400/60 hover:bg-violet-400/[0.14] disabled:opacity-50"
                    >
                      {s}
                    </button>
                  ))}
                </div>
                </Pane>
              </div>
            )}
            {msgs.map((m) => (
              <MessageRow
                key={m.id}
                m={m}
                streaming={m.who === 'aria' && streamingId === m.id}
                artStates={arts}
                onAction={handleA2uiAction}
                sessionId={cid}
                msgId={m.sig || ''}
                voiceId={voiceId}
              />
            ))}
          </div>
          <div className="pointer-events-none absolute inset-x-0 bottom-3 z-20 flex flex-col items-center gap-2 px-3">
            <Pane id="chat.jump">
            <div className={`transition-all duration-200 ${
              stuck || !msgs.length
                ? 'pointer-events-none translate-y-1 opacity-0'
                : 'pointer-events-auto translate-y-0 opacity-100'
            }`}>
              <button
                onClick={jumpToLatest}
                className="rounded-full border border-white/15 bg-[#0e0e12]/95 px-3 py-1 text-[11px] font-bold text-zinc-300 shadow-lg backdrop-blur hover:border-violet-400"
              >
                jump to latest
              </button>
            </div>
            </Pane>
            <div
              role="status"
              aria-live="polite"
              className={`flex items-center gap-2 rounded-full border border-white/10 bg-[#0e0e12]/95 px-3 py-1.5 text-[11.5px] text-zinc-300 shadow-lg backdrop-blur transition-all duration-200 ${
                busy
                  ? 'pointer-events-auto translate-y-0 opacity-100'
                  : 'pointer-events-none translate-y-1 opacity-0'
              }`}
            >
              {busy && (
                <>
                  <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-violet-400" />
                  <span className="max-w-[46ch] truncate">
                    {status || (stopping ? 'stopping…' : remoteActive ? 'still running on the server…' : 'thinking…')}
                  </span>
                  {/* Visual clock only: a live region announcing a new number
                      every second would bury the actual status. */}
                  {waitedS >= 3 && (
                    <span aria-hidden="true" className="tabular-nums text-[10.5px] text-zinc-500">
                      {waitedS}s
                    </span>
                  )}
                  <button onClick={stop} title="Stop the server run"
                    className="rounded border border-white/15 bg-white/5 px-2 py-0.5 text-[10.5px] font-bold text-zinc-300 transition-colors hover:border-red-400/60 hover:text-red-200">stop</button>
                </>
              )}
            </div>
          </div>
        </div>
        <div className="border-t border-white/10 p-2.5">
          <div className="flex items-end gap-1.5">
            {/* Attach. Chat had no upload affordance at all, so the only way
                to get a file into a conversation was to leave for Documents
                and come back - while the CONSUMPTION half already existed
                here (the useDocs toggle reads the shared Documents store into
                answers). This calls the same api.uploadDocument Documents
                uses, so no backend change was needed. */}
            <input
              ref={fileRef}
              type="file"
              multiple
              className="hidden"
              accept={UPLOAD_ACCEPT}
              onChange={onPickFiles}
              aria-label="Attach files"
            />
            <button
              onClick={() => fileRef.current?.click()}
              disabled={busy || uploading}
              title="Attach a document: PDF, DOCX, PowerPoint, MD, TXT, HTML, CSV or XLSX (images have no search text — add them in Documents as figures)"
              aria-label="Attach files"
              className="flex h-10 w-10 flex-none items-center justify-center self-end rounded-md border border-white/15 bg-white/5 text-zinc-300 transition-colors hover:border-violet-400 hover:text-zinc-100 disabled:opacity-50"
            >
              {uploading
                ? <Loader2 size={14} className="animate-spin" />
                : <Paperclip size={15} />}
            </button>
            <button
              type="button"
              onClick={() => void toggleRecording()}
              disabled={transcribing || !canRecord || !sttReady}
              title={!canRecord
                ? 'This browser cannot record audio'
                : !sttReady
                  ? (voiceStatus?.stt?.error || 'Speech-to-text is unavailable')
                  : recording ? 'Stop recording' : 'Record a voice message'}
              aria-label={recording ? 'Stop voice recording'
                : transcribing ? 'Transcribing voice message' : 'Record a voice message'}
              aria-pressed={recording}
              className={`flex h-10 w-10 flex-none items-center justify-center self-end rounded-md border transition-colors disabled:opacity-50 ${
                recording
                  ? 'border-red-400/60 bg-red-400/10 text-red-200'
                  : 'border-white/15 bg-white/5 text-zinc-300 hover:border-violet-400 hover:text-zinc-100'
              }`}
            >
              {transcribing
                ? <Loader2 size={14} className="animate-spin" />
                : recording ? <MicOff size={15} /> : <Mic size={15} />}
            </button>
            <textarea
              ref={taRef}
              value={input}
              /* No maxLength, deliberately. It was the whole bug: the browser
                 clamped the value at 4000, so a 5000-character paste lost 1000
                 characters with no indication at all, and `overLimit` — which
                 is what turns the counter red — could never be true, so the
                 counter showed a reassuring amber "4000 / 4000" for text that
                 was already truncated. Nothing is clamped now: the composer
                 shows the real length, refuses the send, and says why. The
                 server's 400 is still the backstop for any path that sets the
                 value without typing it. */
              onChange={(e) => { setInput(e.target.value); setHint(null); }}
              onKeyDown={(e) => {
                // Enter while an IME is composing confirms the candidate, not
                // the message — sending there posts half-composed text.
                if (e.nativeEvent.isComposing || (e.nativeEvent as unknown as { keyCode?: number }).keyCode === 229) return;
                if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
              }}
              placeholder="Message Aria…"
              aria-label="Message Aria"
              aria-describedby="chat-len chat-help"
              aria-invalid={overLimit || undefined}
              rows={1}
              className="min-h-[44px] max-h-[200px] flex-1 resize-none rounded-lg border border-white/10 bg-black/40 p-2.5 text-[13px] outline-none transition-colors focus:border-violet-400 aria-invalid:border-red-400/70"
            />
            {/* Not disabled while over the limit: a disabled Send is a dead
                key that explains nothing. send() refuses it and states the
                reason, so clicking and pressing Enter both say the same
                thing. */}
            {/* While a run streams this queues the message rather than being
                disabled: a dead Send is exactly what lost the text before. */}
            <button onClick={() => send()} disabled={busy && !input.trim()}
              aria-label={busy ? 'Queue message' : 'Send message'}
              title={busy ? 'Queue — runs when this turn finishes' : undefined}
              className="flex min-w-[86px] items-center justify-center gap-1.5 self-end rounded-md bg-violet-400 px-4 py-2.5 text-xs font-bold text-[#0b0b0e] shadow-[0_0_16px_rgba(139,124,246,0.35)] transition-[filter,opacity] hover:brightness-110 disabled:opacity-50">
              {busy ? <Clock size={13} /> : <Send size={13} />} {busy ? 'Queue' : 'Send'}
            </button>
          </div>
          <div className="mt-1.5 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
            {/* The limit, stated once, read out when the composer takes focus.
                The live counter below is deliberately NOT a live region: it
                changes on every keystroke, and a polite announcement per
                character is noise. */}
            <span id="chat-help" className="sr-only">
              Up to 4000 characters. Longer than that cannot be sent.
              Enter sends, Shift+Enter starts a new line.
            </span>
            {/* The keys used to live in the placeholder, which at a 1000px
                window wrapped to two lines and made the empty composer 17px
                taller than a typed one. Stated here it also survives typing. */}
            <span aria-hidden title="Enter sends; Shift+Enter adds a new line"
                  className="text-[10.5px] text-zinc-muted">
              Enter sends
            </span>
            {/* Which engine answers — the same control that lives in the rail,
                repeated here on purpose. The rail is hideable (`ui.pane_hiding`)
                and narrow, and the mode decides whether a turn costs 2s or 60s
                and whether it appears in Runs at all; a choice that important
                was invisible enough that the user asked for it to be added.
                Kept to two 6px-tall buttons so the composer does not grow. */}
            <div role="group" aria-label="Engine for this conversation"
                 className="flex overflow-hidden rounded border border-white/15 bg-white/5 text-[10px] font-semibold">
              <button type="button" onClick={() => switchMode('light')}
                      aria-pressed={mode === 'light'}
                      title="Lightweight — one direct model call. Fast, not recorded in Runs."
                      className={`px-1.5 py-0.5 ${mode === 'light'
                        ? 'bg-violet-400/25 text-violet-100'
                        : 'text-zinc-400 hover:text-zinc-200'}`}>
                Light
              </button>
              <button type="button" onClick={() => switchMode('dag')}
                      aria-pressed={mode === 'dag'}
                      title="DAG — planner and executor. Multi-step, visible pipeline, recorded in Runs."
                      className={`px-1.5 py-0.5 ${mode === 'dag'
                        ? 'bg-violet-400/25 text-violet-100'
                        : 'text-zinc-400 hover:text-zinc-200'}`}>
                DAG
              </button>
            </div>
            <Pane id="chat.voice">
            <button
              type="button"
              onClick={() => setVoiceMode((v) => !v)}
              disabled={!ttsReady}
              aria-pressed={voiceMode}
              aria-label={voiceMode ? 'Turn automatic voice replies off' : 'Turn automatic voice replies on'}
              title={!ttsReady
                ? `Voice replies unavailable: ${voiceStatus?.tts?.error || 'gateway TTS is down'}`
                : voiceMode
                  ? 'Replies are spoken automatically'
                  : 'Speak replies automatically'}
              className={`flex h-6 w-6 items-center justify-center rounded border transition-colors disabled:opacity-50 ${
                voiceMode
                  ? 'border-violet-400/50 bg-violet-400/10 text-violet-200'
                  : 'border-white/15 bg-white/5 text-zinc-400 hover:border-violet-400'
              }`}
            >
              {voiceMode ? <Volume2 size={11} /> : <VolumeX size={11} />}
            </button>
            {voices.length > 0 && (
              <select
                value={voiceId}
                onChange={(e) => setVoiceId(e.target.value)}
                aria-label="Voice for spoken replies"
                disabled={!ttsReady}
                className="w-[148px] truncate rounded border border-white/15 bg-[#0e0e12] px-1 py-0.5 text-[10.5px] text-zinc-300 outline-none focus:border-violet-400 disabled:opacity-50"
              >
                {(voices.some((v) => v.id === voiceId)
                  ? voices
                  : [{ id: voiceId, label: voiceId }, ...voices]).map((v) => (
                  <option key={v.id} value={v.id}>{v.label}</option>
                ))}
              </select>
            )}
            </Pane>
            {speaking && (
              <button
                type="button"
                onClick={stopSpeaking}
                className="flex items-center gap-1 rounded border border-violet-400/40 bg-violet-400/10 px-2 py-0.5 text-[11px] font-bold text-violet-200"
              >
                <Square size={10} /> stop voice
              </button>
            )}
            {voiceStatus && (!ttsReady || !sttReady) && (
              <span
                className="text-[11px] text-amber-300/80"
                title={[voiceStatus.tts?.error, voiceStatus.stt?.error]
                  .filter(Boolean).join(' · ')}
              >
                {!ttsReady ? 'voice replies unavailable' : 'voice input unavailable'}
              </span>
            )}
            {hint && (
              <span
                role="status"
                className={`min-w-0 text-[11.5px] ${hint.tone === 'err' ? 'text-red-300' : 'text-amber-300'}`}
              >
                {hint.text}
              </span>
            )}
            {queued.length > 0 && (
              <span className="flex items-center gap-1 rounded-full border border-violet-400/40 bg-violet-400/10 px-2 py-0.5 text-[11px] text-violet-200"
                title={`${queued.length} follow-up${queued.length === 1 ? '' : 's'} waiting`}>
                <Clock size={10} /> {queued.length} queued
                <button type="button" onClick={() => setQueued([])} aria-label="Clear queued messages"
                  className="ml-0.5 text-violet-200/70 hover:text-violet-100"><X size={10} /></button>
              </span>
            )}
            <Pane id="chat.counter">
            <span
              id="chat-len"
              className={`ml-auto tabular-nums text-[11px] ${overLimit ? 'text-red-300' : nearLimit ? 'text-amber-300' : 'text-zinc-muted'}`}
            >
              {overLimit
                ? `${input.length.toLocaleString()} / ${CHAT_MAX_QUERY.toLocaleString()}`
                  + ` · ${(input.length - CHAT_MAX_QUERY).toLocaleString()} over`
                : nearLimit
                  ? `${input.length.toLocaleString()} / ${CHAT_MAX_QUERY.toLocaleString()}`
                  : ''}
            </span>
            </Pane>
          </div>
        </div>
      </main>
    </div>
  );
}