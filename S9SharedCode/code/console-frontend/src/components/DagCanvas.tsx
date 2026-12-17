import { useCallback, useEffect, useMemo, useRef } from 'react';
import {
  ReactFlow,
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  useNodesState,
  useEdgesState,
  type Edge,
  type NodeChange,
  type ReactFlowInstance,
} from '@xyflow/react';
import Elk from 'elkjs/lib/elk.bundled.js';
import AgentNode, { type AgentNodeType } from './AgentNode';
import { classifyStatus } from './markdown';
import type { GraphPayload } from '../api';

/* React Flow's stylesheet belongs to the DAG, not the app shell. Importing
   it here puts it in this chunk's CSS so the 8 routes that never render a
   graph stop downloading ~18KB of it. */
import '@xyflow/react/dist/style.css';

const nodeTypes = { agent: AgentNode };

/** Node box fed to ELK: the AgentNode card is 200px wide and ~52px tall
 *  (icon row + two text lines + padding); ELK only needs the footprint. */
const NODE_W = 200;
const NODE_H = 58;

const elk = new Elk();

/** Shared keyword classifier, adapted to the node visuals. Skipped and
    cancelled nodes get their own amber visual: lumping them into `idle`
    made them indistinguishable from pending, so a stopped run looked like
    a run that had never started. */
function statusOf(st?: string): 'run' | 'ok' | 'err' | 'idle' | 'skip' {
  if (/skip|cancel/i.test(st || '')) return 'skip';
  const c = classifyStatus(st);
  if (c === 'err') return 'err';
  if (c === 'info') return 'run';
  if (c === 'ok') return 'ok';
  return 'idle';
}

async function layoutGraph(g: GraphPayload, running: boolean, selectedId: string | null,
  onSelect: (id: string) => void) {
  // ELK layered layout replaces the hand-rolled depth columns: it minimizes
  // edge crossings, routes edges orthogonally, and keeps fork/join bundles
  // together — a fan-out reads as a fan-out instead of a grid of columns.
  const byId = new Map(g.nodes.map((n) => [n.id, n]));
  const validEdges = (g.edges || []).filter((e) => byId.has(e.from) && byId.has(e.to));
  const elkGraph = {
    id: 'root',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': 'RIGHT',
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.layering.strategy': 'NETWORK_SIMPLEX',
      'elk.spacing.nodeNode': '30',
      'elk.layered.spacing.nodeNodeBetweenLayers': '90',
      'elk.layered.considerModelOrder.strategy': 'PREFERRED',
    },
    children: g.nodes.map((n) => ({ id: n.id, width: NODE_W, height: NODE_H })),
    edges: validEdges.map((e, i) => ({
      id: `${e.from}->${e.to}#${i}`,
      sources: [e.from],
      targets: [e.to],
    })),
  };
  const positions = new Map<string, { x: number; y: number }>();
  try {
    const laid: { children?: { id: string; x?: number; y?: number }[] } =
      await elk.layout(elkGraph as never);
    for (const c of laid.children || []) {
      positions.set(c.id, { x: c.x || 0, y: c.y || 0 });
    }
  } catch {
    // Layout must never blank the page: fall back to a plain grid.
    g.nodes.forEach((n, i) => {
      positions.set(n.id, { x: (i % 4) * (NODE_W + 60), y: Math.floor(i / 4) * (NODE_H + 40) });
    });
  }
  const nodes: AgentNodeType[] = g.nodes.map((n) => {
    const sk = String(n.skill || n.id);
    return {
      id: n.id,
      type: 'agent',
      // React Flow nodes are focusable by default, but without an explicit
      // label a screen reader announced only the inner text with no skill or
      // status context. Name each node so tabbing through a 40-node run is
      // actually navigable.
      ariaLabel: `${sk.replace(/agent$/i, '')} — ${n.status || 'pending'}`,
      position: positions.get(n.id) || { x: 0, y: 0 },
      data: {
        cap: (sk.replace(/agent$/i, '').toUpperCase().slice(0, 20) || 'STEP') as string,
        sub: ((sk.match(/agent$/i) ? sk : sk + 'Agent').slice(0, 26)) as string,
        status: statusOf(n.status),
        state: (n.status || '').slice(0, 12),
        selected: n.id === selectedId,
        onSelect: () => onSelect(n.id),
      },
    };
  });
  const edges: Edge[] = validEdges.map((e, i) => ({
    id: `${e.from}->${e.to}#${i}`,
    source: e.from,
    target: e.to,
    type: 'smoothstep',
    animated: running,
    style: { stroke: running ? '#8b7cf6' : '#3a3a46', strokeWidth: 1.5 },
  }));
  return { nodes, edges };
}

export default function DagCanvas({
  graph,
  running,
  selectedId,
  onSelect,
}: {
  graph: GraphPayload | null;
  running: boolean;
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const [nodes, setNodes, onNodesChange] = useNodesState<AgentNodeType>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const lastSig = useRef('');
  const rfRef = useRef<ReactFlowInstance<AgentNodeType, Edge> | null>(null);
  /** Dragged positions, so status-only updates never snap nodes back. */
  const posRef = useRef(new Map<string, { x: number; y: number }>());
  /** Structure already fitted, so fitView runs on shape changes — not on
   *  every status flip (which would yank the viewport mid-inspection). */
  const fittedStruct = useRef('');
  /** ELK layout is async: a stale layout finishing after a newer poll must
   *  not overwrite it. Each effect run claims a sequence number. */
  const layoutSeq = useRef(0);

  const sig = useMemo(() => {
    if (!graph) return '';
    return (
      graph.nodes.length + ':' + graph.nodes.map((n) => n.id + (n.status || '')).join(',') +
      `|${running ? 1 : 0}|${selectedId || ''}`
    );
  }, [graph, running, selectedId]);

  const structSig = useMemo(() => {
    if (!graph) return '';
    const ids = graph.nodes.map((n) => n.id).sort().join(',');
    const es = graph.edges.map((e) => `${e.from}>${e.to}`).sort().join(',');
    return `${ids}|${es}`;
  }, [graph]);

  useEffect(() => {
    if (!graph || sig === lastSig.current) return; // signature guard — no churn
    lastSig.current = sig;
    const mySeq = ++layoutSeq.current;
    (async () => {
      const f = await layoutGraph(graph, running, selectedId, onSelect);
      if (layoutSeq.current !== mySeq) return; // superseded by a newer poll
      // Preserve user-dragged positions for nodes we already placed.
      for (const n of f.nodes) {
        const p = posRef.current.get(n.id);
        if (p) n.position = p;
      }
      setNodes(f.nodes);
      setEdges(f.edges);
      if (structSig !== fittedStruct.current) {
        fittedStruct.current = structSig;
        // Fit AFTER ReactFlow commits the new nodes, on the next frame.
        requestAnimationFrame(() => {
          rfRef.current?.fitView({ padding: 0.2, maxZoom: 1 });
        });
      }
    })();
  }, [sig, structSig, graph, running, selectedId, setNodes, setEdges]);

  const handleNodesChange = useCallback(
    (changes: NodeChange<AgentNodeType>[]) => {
      onNodesChange(changes);
      for (const ch of changes) {
        if (ch.type === 'position' && ch.position) {
          posRef.current.set(ch.id, { x: ch.position.x, y: ch.position.y });
        }
      }
    },
    [onNodesChange],
  );

  /* Opening the inspector steals 400px from this pane, but the graph keeps
     the zoom it was fitted to — nodes laid out for the wide pane end up
     hidden underneath the panel (the third node of a 3-node run was
     unreadable). Re-fit when the WIDTH changes materially: that covers the
     inspector opening/closing and window resizes, while deliberately not
     re-fitting on every poll, which would yank the viewport out from under
     a user who has panned or zoomed. */
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const lastW = useRef(0);
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      const w = Math.round(entries[0].contentRect.width);
      if (!w) return;
      const prev = lastW.current;
      lastW.current = w;
      if (prev && Math.abs(w - prev) > 40) {
        requestAnimationFrame(() => {
          rfRef.current?.fitView({ padding: 0.2, maxZoom: 1 });
        });
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [graph ? 1 : 0]);

  const onNodeClick = useCallback(
    (_: unknown, node: { id: string }) => onSelect(node.id),
    [onSelect],
  );

  const setRfInstance = useCallback((inst: ReactFlowInstance<AgentNodeType, Edge> | null) => {
    rfRef.current = inst;
  }, []);

  if (!graph || !graph.nodes.length) return null;
  return (
    <div className="h-full w-full" ref={wrapRef}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={handleNodesChange}
        onEdgesChange={onEdgesChange}
        onNodeClick={onNodeClick}
        onInit={setRfInstance}
        nodeTypes={nodeTypes}
        fitView
fitViewOptions={{ padding: 0.2, maxZoom: 1 }}
    /* The floor, not the aesthetic minimum. fitView caps at maxZoom 1 so the
       graph is never magnified, but it was free to shrink to 0.15 - which
       turned 11px node labels into roughly 7px and the 9px status chip into
       5px on a wide run. "The information flow is too small" is this. The
       trade is explicit: a very wide graph now overflows and pans instead of
       shrinking into illegibility, which is the better failure. */
    minZoom={0.5}
        maxZoom={1.75}
        proOptions={{ hideAttribution: false }}
        colorMode="dark"
      >
        <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="#1d1d25" />
        <Controls showInteractive={false} />
        <MiniMap pannable zoomable className="!bg-[#0e0e12]" />
      </ReactFlow>
    </div>
  );
}
