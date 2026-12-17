import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, RefreshCw, X } from 'lucide-react';
import {
  api, type StudioBrowserEvent, type StudioBrowserShot,
  type StudioBrowserStatus,
} from '../../api';

/** The browser pane: watch it, read what it said, take the wheel.
 *
 *  Aria's browser was, until this slice, invisible in three separate ways:
 *  `headless=True` hardcoded, no surface anywhere that rendered a page, and
 *  screenshots that were written, served and put on the `done` frame for a
 *  consumer that did not exist in this console — only the legacy `web/app.js`
 *  ever looked at them. A capability nobody can see is a capability nobody
 *  trusts, and "take over" is not true of something you cannot look at.
 *
 *  So the pane has three jobs, in this order:
 *   - **live view** — CDP screencast frames streamed over SSE, newest only.
 *     If the runtime cannot screencast, the pane says so and shows the
 *     filmstrip instead of leaving an empty box to be read as a blank page;
 *   - **evidence** — the console and network the pages produced, plus every
 *     screenshot the agent filed. `dropped` is shown, because an overflowing
 *     log that looks quiet is the same lie as a truncated file that says
 *     nothing about truncating;
 *   - **takeover** — a URL bar and tab strip on the SAME browser the agent
 *     holds, so a login the agent cannot do (it has no credentials and should
 *     not have them) can be done by the person watching.
 */
export function BrowserPane({ sid, onFocusChange }: {
  sid: string;
  /** The pane holds a real Chromium. A "stop" that leaves it running has to
   *  be visible somewhere, and this is the surface that knows. */
  onFocusChange?: (running: boolean) => void;
}) {
  const [status, setStatus] = useState<StudioBrowserStatus | null>(null);
  const [view, setView] = useState<'live' | 'console' | 'network' | 'shots'>('live');
  const [frame, setFrame] = useState<string>('');
  const [, setFrameUrl] = useState('');
  const [streamErr, setStreamErr] = useState('');
  const [, setCasting] = useState(false);
  const [events, setEvents] = useState<StudioBrowserEvent[]>([]);
  const [dropped, setDropped] = useState(0);
  const [shots, setShots] = useState<StudioBrowserShot[]>([]);
  const [more, setMore] = useState(0);
  const [urlBar, setUrlBar] = useState('');
  const [busy, setBusy] = useState(false);
  const [, setNote] = useState('');
  const [pick, setPick] = useState<StudioBrowserShot | null>(null);
  const abort = useRef<AbortController | null>(null);
  /* Refs for the two values refreshStatus reads but must not depend on:
     the parent hands an inline arrow per render, and the URL bar holds the
     person's half-typed address. Either in the dep list re-ran the status
     effect (a fetch) on every parent render / keystroke. */
  const onFocusRef = useRef(onFocusChange);
  onFocusRef.current = onFocusChange;
  const statusRef = useRef<StudioBrowserStatus | null>(null);

  const refreshStatus = useCallback(async () => {
    try {
      const s = await api.studioBrowserStatus(sid);
      setStatus(s);
      statusRef.current = s;
      onFocusRef.current?.(!!s.running);
      /* Fill the bar from the page only while it is still empty — a
         functional update, so typing never has to be a dependency (and a
         refresh can never clobber text being typed). */
      if (s.running && s.url) setUrlBar((cur) => cur || s.url || cur);
      return s;
    } catch (e) {
      const failed = { running: false, error: e instanceof Error ? e.message : String(e) };
      setStatus(failed);
      statusRef.current = failed;
      return null;
    }
  }, [sid]);

  useEffect(() => { void refreshStatus(); }, [refreshStatus]);

  /* The live view owns its own connection, and the server ends the window
     when the page stops repainting. Reopening it here — rather than holding a
     socket forever — is what keeps an idle pane from being background load. */
  const startStream = useCallback(async () => {
    abort.current?.abort();
    const ctrl = new AbortController();
    abort.current = ctrl;
    setStreamErr('');
    try {
      for await (const f of api.studioBrowserView(sid, 50, ctrl.signal)) {
        if (ctrl.signal.aborted) return;
        const kind = String(f.type || '');
        if (kind === 'cast') setCasting(true);
        else if (kind === 'frame' && f.image) {
          setFrame(`data:image/jpeg;base64,${f.image}`);
          setFrameUrl(f.url || '');
        } else if (kind === 'unsupported') {
          setCasting(false);
          /* Read through the ref: this callback is memoised on `sid` alone,
             so a closed-over `status` would be the status from mount. */
          setStreamErr(statusRef.current?.running
            ? 'This browser cannot be viewed live here. The agent can still file screenshots.'
            : 'No browser is open in this session yet. Type an address above to start one, '
              + 'or ask the agent to open a page — it is the same browser either way.');
        } else if (kind === 'disabled') {
          setCasting(false);
          setStreamErr('browser.tools is off, so there is no browser to show');
        } else if (kind === 'idle') {
          setCasting(false);
        } else if (kind === 'closed') {
          setCasting(false);
        }
      }
    } catch (e) {
      if (!ctrl.signal.aborted) {
        setStreamErr(e instanceof Error ? e.message : 'the live view stopped');
      }
    }
  }, [sid]);

  /* Depend on the two booleans the decision actually needs, not the status
     object: every refreshStatus replaces it, and restarting the screencast
     on each one tore the stream down and redialled it for no reason. */
  const statusReady = !!status;
  const statusDisabled = !!status?.disabled;
  useEffect(() => {
    // Wait for the first status: opening the stream before it answers means
    // dialling `/view` for a browser the flag says does not exist.
    if (!statusReady || statusDisabled) return undefined;
    if (view !== 'live') { abort.current?.abort(); setCasting(false); return undefined; }
    void startStream();
    return () => abort.current?.abort();
  }, [view, startStream, statusReady, statusDisabled]);

  const loadEvents = useCallback(async (kind: 'console' | 'network') => {
    try {
      const r = await api.studioBrowserEvents(sid, kind, true);
      setEvents(r.events || []);
      setDropped(r.dropped || 0);
      if (r.error) setNote(r.error);
    } catch (e) {
      setEvents([]);
      setNote(e instanceof Error ? e.message : 'the page log failed');
    }
  }, [sid]);

  const loadShots = useCallback(async () => {
    try {
      const r = await api.studioBrowserShots(sid, 24);
      setShots(r.shots || []);
      setMore(r.more || 0);
    } catch { setShots([]); }
  }, [sid]);

  useEffect(() => {
    if (view === 'console') void loadEvents('console');
    if (view === 'network') void loadEvents('network');
    if (view === 'shots') void loadShots();
  }, [view, loadEvents, loadShots]);

  const navigate = useCallback(async () => {
    const url = urlBar.trim();
    if (!url) return;
    setBusy(true);
    setNote('');
    try {
      const r = await api.studioBrowserNavigate(sid, url);
      if (r.error) setNote(r.error);
      else {
        setNote(`opened ${r.url || url}${r.status ? ` · ${r.status}` : ''}`);
        await refreshStatus();
        if (view === 'shots') void loadShots();
      }
    } catch (e) {
      setNote(e instanceof Error ? e.message : 'navigation failed');
    } finally {
      setBusy(false);
    }
  }, [urlBar, sid, refreshStatus, view, loadShots]);

  const tabOp = useCallback(async (action: string, index?: number) => {
    setBusy(true);
    try {
      const r = await api.studioBrowserTab(sid, action, index);
      if (r?.error) setNote(String(r.error));
      await refreshStatus();
    } finally {
      setBusy(false);
    }
  }, [sid, refreshStatus]);

  const s = status || {};
  const tabs = (s.tabs || 0);

  /* The screencast is a picture; this is the mouse and keyboard behind it.
     Coordinates are mapped from the displayed image back to page space. */
  const sendInput = useCallback((ev: { kind: string; x?: number; y?: number; dx?: number; dy?: number; text?: string; key?: string }) => {
    void api.studioBrowserInput(sid, ev).catch(() => {});
  }, [sid]);

  const toPage = (e: React.MouseEvent<HTMLImageElement> | React.WheelEvent<HTMLImageElement>) => {
    const img = e.currentTarget;
    const rect = img.getBoundingClientRect();
    const nw = img.naturalWidth || rect.width || 1;
    const nh = img.naturalHeight || rect.height || 1;
    const scale = Math.min(rect.width / nw, rect.height / nh) || 1;
  const ox = rect.left + (rect.width - nw * scale) / 2;
    const oy = rect.top + (rect.height - nh * scale) / 2;
    const vp = (status?.viewport || {}) as { width?: number; height?: number };
    const vx = (vp.width || nw) / nw;
    const vy = (vp.height || nh) / nh;
    return { x: (e.clientX - ox) / scale * vx, y: (e.clientY - oy) / scale * vy };
  };

  /* One sentence when the feature is off. Before this the pane said it three
     times — in the live-view box, in the footer strip and above it as a
     paragraph — while still drawing a URL bar, a tab strip and a +/close pair
     that all answer `disabled`. A kill switch that leaves residue is worse than
     no kill switch, so nothing that needs a browser is rendered at all. */
  if (s.disabled) {
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center p-4">
        <p className="max-w-[46ch] text-center font-mono text-[11px] leading-relaxed text-zinc-muted">
          <span className="text-zinc-200">Browser tools are off.</span> The
          agent has no browser verbs, so there is nothing to watch, take over or
          prove. Switch{' '}
          <span className="text-violet-300">browser.tools</span>{' '}
          on and restart the agent to give this session a Chromium.
        </p>
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col font-mono text-[11px]">
      {/* The URL bar is the takeover. It drives the same browser the agent is
          holding, which is the only reason "take over" means anything here. */}
      <div className="flex flex-none items-center gap-1 px-2 py-1.5">
        <button type="button" onClick={() => void tabOp('back')} disabled={busy}
                aria-label="Back" title="Back"
                className="flex h-5 w-5 flex-none items-center justify-center rounded-sm text-zinc-400 hover:bg-white/5 hover:text-zinc-200 disabled:opacity-30 transition-colors duration-150">
          <ArrowLeft size={11} />
        </button>
        <button type="button" onClick={() => void tabOp('forward')} disabled={busy}
                aria-label="Forward" title="Forward"
                className="flex h-5 w-5 flex-none items-center justify-center rounded-sm text-zinc-400 hover:bg-white/5 hover:text-zinc-200 disabled:opacity-30 transition-colors duration-150">
          <ArrowRight size={11} />
        </button>
        <button type="button" onClick={() => void tabOp('reload')} disabled={busy}
                aria-label="Reload" title="Reload"
                className="flex h-5 w-5 flex-none items-center justify-center rounded-sm text-zinc-400 hover:bg-white/5 hover:text-zinc-200 disabled:opacity-30 transition-colors duration-150">
          <RefreshCw size={11} />
        </button>
        <input value={urlBar}
               onChange={(e) => setUrlBar(e.target.value)}
               onKeyDown={(e) => { if (e.key === 'Enter') void navigate(); }}
               placeholder="Search or enter a URL"
               aria-label="Browser address"
               className="min-w-0 flex-1 rounded-sm border border-white/10 bg-black/40 px-2 py-1 font-mono text-[11px] outline-none focus:border-violet-400/60" />
      </div>

      {tabs > 1 && (
        <div className="flex flex-none items-center gap-1 overflow-x-auto border-b border-white/10 px-2 py-1">
          {Array.from({ length: tabs }).map((_x, i) => (
            <div key={i}
                 className={'flex flex-none items-center gap-0.5 rounded-sm border px-1.5 py-0.5 font-mono text-[10px] '
                   + (i === (s.active || 0)
                     ? 'border-violet-400 bg-violet-400/10 text-violet-300'
                     : 'border-white/10 text-zinc-400 hover:bg-white/5')}>
              <button type="button"
                      onClick={() => void tabOp('select', i)}
                      aria-pressed={i === (s.active || 0)}>
                tab {i + 1}
              </button>
              <button type="button" aria-label={`Close tab ${i + 1}`}
                      onClick={() => void tabOp('close', i)}
                      className="flex h-5 w-5 items-center justify-center rounded-sm hover:bg-white/10 hover:text-red-400 transition-colors duration-150"><X size={10} /></button>
            </div>
          ))}
        </div>
      )}

      {/* Evidence views: the agent's console/network/screenshots, switchable
          without going through the agent. The stream stops off-Live (the
          effect above aborts it); each view loads its own data on select. */}
      <div className="flex flex-none items-center gap-1 border-b border-white/10 px-2 py-1" role="tablist" aria-label="Browser evidence views">
        {([
          { id: 'live', label: 'Live' },
          { id: 'console', label: events.length ? `Console (${events.length})` : 'Console' },
          { id: 'network', label: 'Network' },
          { id: 'shots', label: shots.length ? `Shots (${shots.length})` : 'Shots' },
        ] as const).map((v) => (
          <button key={v.id} type="button" role="tab" aria-selected={view === v.id}
                  onClick={() => setView(v.id)}
                  className={'rounded-sm border px-2 py-0.5 font-mono text-[10.5px] transition-colors duration-150 '
                    + (view === v.id
                      ? 'border-violet-400 bg-violet-400/10 text-violet-300'
                      : 'border-white/10 text-zinc-400 hover:bg-white/5 hover:text-zinc-200')}>
            {v.label}
          </button>
        ))}
        {view === 'console' && !!dropped && (
          <span className="ml-auto text-[10px] text-amber-300">{dropped} dropped</span>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-auto">
        {view === 'live' && (
          <div className="relative min-h-0 flex-1 p-1">
            {frame ? (
              <img src={frame} alt="The page the session's browser is showing"
                   className="h-full w-full cursor-crosshair object-contain"
                   tabIndex={0}
                   onClick={(e) => { const p = toPage(e); sendInput({ kind: 'click', x: p.x, y: p.y }); }}
                   onWheel={(e) => { sendInput({ kind: 'wheel', dx: e.deltaX, dy: e.deltaY }); }}
                   onKeyDown={(e) => {
                     if (e.key.length === 1) sendInput({ kind: 'type', text: e.key });
                     else sendInput({ kind: 'key', key: e.key });
                   }}
                   title="Click to interact · type to send keys" />
            ) : (
              /* One empty state, not three. The box used to sit under a
                 paragraph and above a "not streaming" line, all saying that
                 nothing is open. */
              <div className="flex min-h-[200px] w-full flex-col items-center justify-center gap-1.5 rounded-sm border border-dashed border-white/10 px-4 text-center font-mono text-[11px] leading-relaxed text-zinc-muted">
                {streamErr || (s.running
                  ? 'waiting for the page to paint…'
                  : 'No page is open. Type an address above, or ask the agent to check one — it is the same browser either way.')}
              </div>
            )}
          </div>
        )}

        {view === 'console' && (
          <ul className="divide-y divide-white/5">
            {events.map((e, i) => (
              <li key={i} className="flex gap-1.5 px-2 py-1">
                <span className={'flex-none font-mono text-[10px] '
                  + (e.level === 'error' ? 'text-red-400'
                    : e.level === 'warning' ? 'text-amber-300' : 'text-zinc-400')}>
                  {e.type === 'pageerror' ? 'uncaught' : (e.level || 'log')}
                </span>
                <span className="min-w-0 flex-1 break-words font-mono text-[11px] text-zinc-200">{e.text}</span>
              </li>
            ))}
            {!events.length && (
              <li className="px-2 py-2 text-zinc-muted">
                Nothing logged yet — an empty log only means "no errors" once a
                page has actually loaded.
              </li>
            )}
            {!!dropped && (
              <li className="px-2 py-1 text-[11px] text-amber-300">
                {dropped} earlier message(s) were pushed out of the ring
              </li>
            )}
          </ul>
        )}

        {view === 'network' && (
          <ul className="divide-y divide-white/5">
            {events.map((e, i) => (
              <li key={i} className="flex gap-2 px-2 py-1">
                <span className={'flex-none font-mono text-[11px] '
                  + ((e.status || 0) >= 400 ? 'text-red-400'
                    : e.status ? 'text-zinc-muted' : 'text-zinc-muted')}>
                  {e.status ?? '…'}
                </span>
                <span className="flex-none font-mono text-[10px] text-zinc-400">{e.method}</span>
                <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-zinc-200" title={e.url}>
                  {e.url}
                </span>
              </li>
            ))}
            {!events.length && (
              <li className="px-2 py-2 text-zinc-muted">this page has made no requests.</li>
            )}
          </ul>
        )}

        {view === 'shots' && (
          <div className="p-2">
            {pick && (
              <div className="mb-2">
                <img src={pick.url} alt={`Screenshot ${pick.name}`}
                     className="max-h-[420px] w-auto max-w-full rounded-sm border border-white/10" />
                <p className="font-mono text-[11px] text-zinc-muted leading-snug">
                  {pick.name} · {Math.round(pick.bytes / 1024)} KB ·
                  served from the session artifact dir
                  <button type="button" onClick={() => setPick(null)}
                          className="ml-2 rounded-sm border border-white/10 px-1.5 py-0.5 hover:bg-white/5 transition-colors duration-150">
                    back
                  </button>
                </p>
              </div>
            )}
            {!pick && (
              <div className="grid grid-cols-3 gap-2">
                {shots.map((sh) => (
                  <button key={sh.name} type="button" onClick={() => setPick(sh)}
                          className="overflow-hidden rounded-sm border border-white/10 hover:border-white/30 transition-colors duration-150">
                    <img src={sh.url} alt="" loading="lazy"
                         className="h-[70px] w-full object-cover object-top" />
                    <span className="block truncate px-1 py-0.5 font-mono text-[10.5px] text-zinc-muted">
                      {new Date(sh.at * 1000).toLocaleTimeString()}
                    </span>
                  </button>
                ))}
                {!shots.length && (
                  <p className="col-span-3 font-mono text-[11px] text-zinc-muted">
                    no screenshots filed yet. Every browser action can leave
                    one, and the agent is told to prove what it claims.
                  </p>
                )}
              </div>
            )}
            {!!more && (
              <p className="mt-1 text-[11px] text-zinc-muted">
                {more} older screenshot(s) not listed here
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
