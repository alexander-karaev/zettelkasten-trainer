import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { forceCenter, forceCollide, forceLink, forceManyBody, forceSimulation, type SimulationNodeDatum } from "d3-force";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useRenderLatex } from "@/hooks/useRenderLatex";
import { renderOrgToSafeHtml } from "@/lib/org";
import * as api from "@/lib/api";
import type { RoamGraphEdge } from "@/lib/types";

const MAX_RADIUS = 4;
const BASE_VIEW_SIZE = 220; // half-width of the default view (radius 1), in simulation units
const MIN_VIEW_SIZE = 60;
const MAX_VIEW_SIZE = 2000;

interface LayoutNode extends SimulationNodeDatum {
  node_id: string;
  title: string;
}

// Approximates the on-screen footprint of a node's circle + its label (drawn to the right of it,
// see the <text x={12}> below) so forceCollide can keep labels from overlapping each other.
function labelRadius(node: LayoutNode): number {
  return 12 + node.title.length * 3.2;
}

interface RoamViewerProps {
  nodeId: string;
  onClose: () => void;
}

// A read-only graph browser for org-roam nodes: the node's rendered body plus a graph view centered
// on it, pan/zoom via pointer events, tap a node to navigate (push/pop history), more of the graph
// loads in as the user zooms out. Modeled on DeckPanel's backdrop+Card dialog pattern.
export function RoamViewer({ nodeId, onClose }: RoamViewerProps) {
  const [currentNodeId, setCurrentNodeId] = useState(nodeId);
  const [history, setHistory] = useState<string[]>([]);
  const [forward, setForward] = useState<string[]>([]);
  const [radius, setRadius] = useState(1);
  const [view, setView] = useState({ cx: 0, cy: 0, size: BASE_VIEW_SIZE });

  const nodeQuery = useQuery({
    queryKey: ["roam-node", currentNodeId],
    queryFn: () => api.getRoamNode(currentNodeId),
  });
  const graphQuery = useQuery({
    queryKey: ["roam-graph", currentNodeId, radius],
    queryFn: () => api.getRoamNodeGraph(currentNodeId, radius),
  });

  // Tapping a node keeps the current zoom/pan (and radius) as-is -- jumping back to the default
  // view on every navigation would make the user visually lose their place in the graph, like an
  // IDE's "go to definition" resetting your scroll position every time.
  function navigateTo(targetNodeId: string) {
    if (targetNodeId === currentNodeId) return;
    setHistory((prev) => [...prev, currentNodeId]);
    setForward([]);
    setCurrentNodeId(targetNodeId);
  }

  function goBack() {
    setHistory((prev) => {
      if (prev.length === 0) return prev;
      const previousNodeId = prev[prev.length - 1];
      setForward((f) => [...f, currentNodeId]);
      setCurrentNodeId(previousNodeId);
      return prev.slice(0, -1);
    });
  }

  function goForward() {
    setForward((prev) => {
      if (prev.length === 0) return prev;
      const nextNodeId = prev[prev.length - 1];
      setHistory((h) => [...h, currentNodeId]);
      setCurrentNodeId(nextNodeId);
      return prev.slice(0, -1);
    });
  }

  // Persisted across renders so loading a larger radius merges new nodes into the running
  // simulation (old nodes keep their settled x/y) instead of restarting the whole layout.
  const simulationRef = useRef(forceSimulation<LayoutNode>().force("charge", forceManyBody().strength(-160)));
  const nodesByIdRef = useRef(new Map<string, LayoutNode>());
  const [layoutVersion, setLayoutVersion] = useState(0);
  const edgesRef = useRef<RoamGraphEdge[]>([]);

  // Resets the persisted layout when navigating to a different node -- a fresh graph, not a
  // continuation of the previous node's. Declared (and so run) before the populate effect below,
  // so a navigation whose data is already cached doesn't get wiped out immediately after populating.
  useEffect(() => {
    nodesByIdRef.current = new Map();
    edgesRef.current = [];
    simulationRef.current.nodes([]);
  }, [currentNodeId]);

  useEffect(() => {
    const graph = graphQuery.data;
    if (!graph) return;
    const nodesById = nodesByIdRef.current;
    for (const graphNode of graph.nodes) {
      if (!nodesById.has(graphNode.node_id)) {
        nodesById.set(graphNode.node_id, { node_id: graphNode.node_id, title: graphNode.title });
      }
    }
    // Only edges whose both ends are present in the loaded node set are drawable -- a link can
    // point at a roam node that hasn't been synced/indexed yet (see schema.sql's note on why
    // roam_links.to_node_id has no foreign key).
    edgesRef.current = graph.edges.filter((edge) => nodesById.has(edge.from) && nodesById.has(edge.to));
    const simulation = simulationRef.current;
    simulation.nodes(Array.from(nodesById.values()));
    simulation
      .force(
        "link",
        forceLink(edgesRef.current.map((edge) => ({ source: edge.from, target: edge.to })))
          .id((node) => (node as LayoutNode).node_id)
          .distance(70),
      )
      .force("center", forceCenter(0, 0))
      .force("collide", forceCollide((node) => labelRadius(node as LayoutNode)));
    simulation.alpha(1).stop();
    for (let i = 0; i < 300; i += 1) simulation.tick();
    setLayoutVersion((v) => v + 1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [graphQuery.data]);

  const layoutNodes = useMemo(() => Array.from(nodesByIdRef.current.values()), [layoutVersion]);

  // Tracks one in-progress pan/pinch gesture: each pointer's latest position, plus the view and
  // pointer positions recorded at gesture start (so pan/zoom deltas are computed from a fixed
  // reference, not accumulated per-event which would drift).
  const pointerState = useRef<{
    pointers: Map<number, { x: number; y: number }>;
    gestureStartPointers: { x: number; y: number }[];
    viewAtStart: { cx: number; cy: number; size: number };
  }>({ pointers: new Map(), gestureStartPointers: [], viewAtStart: view });

  function updateRadiusForZoom(nextSize: number) {
    // Zooming out past what the current radius's layout comfortably fills loads one more hop --
    // "a small portion by default, more of the graph as you zoom out".
    if (nextSize > BASE_VIEW_SIZE * (radius + 0.5) && radius < MAX_RADIUS && !graphQuery.isFetching) {
      setRadius((r) => Math.min(r + 1, MAX_RADIUS));
    }
  }

  function handlePointerDown(event: React.PointerEvent<SVGSVGElement>) {
    event.currentTarget.setPointerCapture(event.pointerId);
    const state = pointerState.current;
    state.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    state.gestureStartPointers = Array.from(state.pointers.values());
    state.viewAtStart = view;
  }

  function handlePointerMove(event: React.PointerEvent<SVGSVGElement>) {
    const state = pointerState.current;
    if (!state.pointers.has(event.pointerId)) return;
    state.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    const points = Array.from(state.pointers.values());
    const startPoints = state.gestureStartPointers;
    if (points.length >= 2 && startPoints.length >= 2) {
      const distance = Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y) || 1;
      const startDistance = Math.hypot(startPoints[0].x - startPoints[1].x, startPoints[0].y - startPoints[1].y) || 1;
      const nextSize = clamp(state.viewAtStart.size * (startDistance / distance), MIN_VIEW_SIZE, MAX_VIEW_SIZE);
      setView((v) => ({ ...v, size: nextSize }));
      updateRadiusForZoom(nextSize);
    } else if (points.length === 1 && startPoints.length === 1) {
      const svgSize = event.currentTarget.getBoundingClientRect().width || 1;
      const scale = state.viewAtStart.size / (svgSize / 2);
      const dx = (points[0].x - startPoints[0].x) * scale;
      const dy = (points[0].y - startPoints[0].y) * scale;
      setView({ ...state.viewAtStart, cx: state.viewAtStart.cx - dx, cy: state.viewAtStart.cy - dy });
    }
  }

  function handlePointerUp(event: React.PointerEvent<SVGSVGElement>) {
    const state = pointerState.current;
    state.pointers.delete(event.pointerId);
    // Remaining pointer(s), if any, restart their own reference frame rather than jumping.
    state.gestureStartPointers = Array.from(state.pointers.values());
    state.viewAtStart = view;
  }

  function handleWheel(event: React.WheelEvent<SVGSVGElement>) {
    event.preventDefault();
    setView((v) => {
      const nextSize = clamp(v.size * (1 + event.deltaY * 0.001), MIN_VIEW_SIZE, MAX_VIEW_SIZE);
      updateRadiusForZoom(nextSize);
      return { ...v, size: nextSize };
    });
  }

  const contentRef = useRenderLatex<HTMLDivElement>([nodeQuery.data?.node.markdown]);
  const orgHtml = nodeQuery.data ? renderOrgToSafeHtml(nodeQuery.data.node.markdown) : "";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <Card className="flex h-full max-h-[90vh] w-full max-w-2xl flex-col" onClick={(event) => event.stopPropagation()}>
        <CardHeader className="flex-row items-center justify-between gap-2">
          <CardTitle data-testid="roam-viewer-title">{nodeQuery.data?.node.title || "Loading…"}</CardTitle>
          <div className="flex gap-2">
            <Button variant="secondary" size="sm" disabled={history.length === 0} onClick={goBack} data-testid="roam-viewer-back-button">
              Back
            </Button>
            <Button variant="secondary" size="sm" disabled={forward.length === 0} onClick={goForward} data-testid="roam-viewer-forward-button">
              Forward
            </Button>
            <Button variant="outline" size="sm" onClick={onClose} data-testid="roam-viewer-close-button">
              Close
            </Button>
          </div>
        </CardHeader>
        <CardContent className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
          <div
            ref={contentRef}
            className="prose-trainer max-h-48 flex-shrink-0 overflow-y-auto rounded-md border border-[hsl(var(--border))] p-3 text-sm"
            data-testid="roam-viewer-content"
            dangerouslySetInnerHTML={{ __html: orgHtml }}
            onClick={(event) => {
              const target = (event.target as HTMLElement).closest("[data-roam-node-id]");
              const targetNodeId = target?.getAttribute("data-roam-node-id");
              if (targetNodeId) {
                event.preventDefault();
                navigateTo(targetNodeId);
              }
            }}
          />
          <svg
            className="min-h-[220px] flex-1 touch-none rounded-md border border-[hsl(var(--border))]"
            viewBox={`${view.cx - view.size} ${view.cy - view.size} ${view.size * 2} ${view.size * 2}`}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerCancel={handlePointerUp}
            onWheel={handleWheel}
            data-testid="roam-viewer-graph"
          >
            {edgesRef.current.map((edge) => {
              const from = nodesByIdRef.current.get(edge.from);
              const to = nodesByIdRef.current.get(edge.to);
              if (!from || !to) return null;
              return (
                <line
                  key={`${edge.from}-${edge.to}`}
                  x1={from.x}
                  y1={from.y}
                  x2={to.x}
                  y2={to.y}
                  stroke="hsl(var(--border))"
                  strokeWidth={1}
                />
              );
            })}
            {layoutNodes.map((node) => (
              <g
                key={node.node_id}
                transform={`translate(${node.x ?? 0}, ${node.y ?? 0})`}
                data-testid="roam-viewer-node"
                data-roam-node-id={node.node_id}
                onPointerDown={(event) => event.stopPropagation()}
                onPointerUp={(event) => {
                  event.stopPropagation();
                  navigateTo(node.node_id);
                }}
                className="cursor-pointer"
              >
                <circle r={node.node_id === currentNodeId ? 10 : 7} fill={node.node_id === currentNodeId ? "hsl(var(--primary))" : "hsl(var(--muted-foreground))"} />
                <text x={12} y={4} fontSize={11} fill="hsl(var(--foreground))">
                  {node.title}
                </text>
              </g>
            ))}
          </svg>
        </CardContent>
      </Card>
    </div>
  );
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}
