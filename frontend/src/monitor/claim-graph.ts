import { rafCoalesce } from "../shared/motion.ts";
import {
  activeState,
  activeWindow,
  appendSvgText,
  clear,
  getEl,
  scientificPreviewText,
  svg,
  type GraphLayout,
  type GraphPoint,
  type MonitorClaimEdge,
  type MonitorClaimNode,
} from "./state.ts";

interface CachedEdgeRef {
  sourceId: string;
  targetId: string;
  path: SVGPathElement;
  label: SVGTextElement;
}

let cachedEdgeRefs: CachedEdgeRef[] = [];
let inspectorNotify: () => void = () => {};

export function setGraphInspectorCallback(cb: () => void): void {
  inspectorNotify = cb;
}

const CJK_WIDE_RE =
  /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe10-\ufe6f\uff00-\uff60\uffe0-\uffe6]/;

export function charDisplayWidth(ch: string): number {
  const code = ch.codePointAt(0) ?? 0;
  return code > 255 && (CJK_WIDE_RE.test(ch) || code >= 0x3000) ? 2 : 1;
}

export function textDisplayWidth(value: string): number {
  let width = 0;
  for (const ch of value) width += charDisplayWidth(ch);
  return width;
}

export function truncateText(value: unknown, width: number): string {
  const copy = String(value ?? "").replace(/\s+/g, " ").trim();
  if (width <= 0) return "";
  if (textDisplayWidth(copy) <= width) return copy;
  if (width <= 1) return "\u2026";
  const limit = width - 1;
  let used = 0;
  let out = "";
  for (const ch of copy) {
    const step = charDisplayWidth(ch);
    if (used + step > limit) break;
    used += step;
    out += ch;
  }
  return `${out.trimEnd()}\u2026`;
}

export function wrapText(value: unknown, width: number, maxLines: number): string[] {
  const normalized = String(value ?? "").replace(/\s+/g, " ").trim();
  if (!normalized || width <= 0 || maxLines <= 0) return [];
  const tokens: Array<{ text: string; isSpace: boolean }> = [];
  let asciiBuf = "";
  const flushAscii = () => {
    if (asciiBuf) {
      tokens.push({ text: asciiBuf, isSpace: false });
      asciiBuf = "";
    }
  };
  for (const ch of normalized) {
    if (ch === " ") {
      flushAscii();
      tokens.push({ text: " ", isSpace: true });
    } else if (charDisplayWidth(ch) === 2) {
      flushAscii();
      tokens.push({ text: ch, isSpace: false });
    } else {
      asciiBuf += ch;
    }
  }
  flushAscii();

  const lines: string[] = [];
  let current = "";
  let currentWidth = 0;
  let index = 0;
  let truncated = false;

  while (index < tokens.length && lines.length < maxLines) {
    const token = tokens[index];
    if (token.isSpace) {
      if (current && currentWidth + 1 <= width) {
        current += " ";
        currentWidth += 1;
      }
      index += 1;
      continue;
    }
    const tokenWidth = textDisplayWidth(token.text);
    if (tokenWidth > width) {
      if (current.trimEnd()) {
        lines.push(current.trimEnd());
        current = "";
        currentWidth = 0;
        continue;
      }
      lines.push(truncateText(token.text, width));
      index += 1;
      truncated = true;
      continue;
    }
    if (currentWidth + tokenWidth <= width) {
      current += token.text;
      currentWidth += tokenWidth;
      index += 1;
    } else {
      lines.push(current.trimEnd());
      current = "";
      currentWidth = 0;
    }
  }
  if (current.trimEnd() && lines.length < maxLines) {
    lines.push(current.trimEnd());
  }
  while (index < tokens.length && tokens[index].isSpace) index += 1;
  if (index < tokens.length) truncated = true;
  if (truncated && lines.length) {
    const last = lines[lines.length - 1].replace(/[.…]+$/, "").trimEnd();
    lines[lines.length - 1] = truncateText(`${last}\u2026`, width);
    if (!lines[lines.length - 1].endsWith("\u2026")) {
      lines[lines.length - 1] = truncateText(`${last} `, width);
    }
  }
  return lines;
}

export function isScientificClaim(item: Partial<MonitorClaimNode> | null | undefined): boolean {
  return Boolean(item && (item.kind === "scientific" || item.id === "claim_root"));
}

export function isCommissioningStage(item: Partial<MonitorClaimNode> | null | undefined): boolean {
  return Boolean(item && item.node_type === "stage" && item.stage === "commissioning");
}

export function toggleClaimKinds(): void {
  const st = activeState();
  st.showAllClaims = !st.showAllClaims;
  const toggleBtn = getEl("claim-kind-toggle");
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-pressed", String(st.showAllClaims));
    SimjectureI18n.bindText(toggleBtn, () =>
      st.showAllClaims
        ? SimjectureI18n.t("ui.all-claim-kinds")
        : SimjectureI18n.t("ui.scientific-only"),
    );
  }
  st.graphSignature = null;
  st.graphHasFitted = false;
  renderGraph(false);
}

export function graphData(): { nodes: MonitorClaimNode[]; edges: MonitorClaimEdge[] } {
  const st = activeState();
  if (!st.snapshot) return { nodes: [], edges: [] };
  const graph = st.snapshot.claim_graph || { nodes: [], edges: [] };
  const rawNodes = graph.nodes || [];
  const rawEdges = graph.edges || [];
  if (!st.showAllClaims) {
    const nodes = rawNodes.filter(isScientificClaim);
    const ids = new Set(nodes.map((node) => node.id));
    return {
      nodes,
      edges: rawEdges.filter((edge) => ids.has(edge.source) && ids.has(edge.target)),
    };
  }

  const claimsById = new Map(rawNodes.map((node) => [node.id, node]));
  // i18n-technical-start: internal derived commissioning stage graph topology records
  const stages: MonitorClaimNode[] = (st.snapshot.commissioning?.stages || []).map((stage) => {
    const target = claimsById.get(stage.scientific_claim_id);
    const claimIds = stage.claim_ids || [];
    return {
      ...stage,
      claim_ids: claimIds,
      statement: `Qualifies instruments for ${stage.scientific_claim_id}`,
      scientific_target_statement: target?.statement || stage.scientific_claim_id,
      evidence_count: claimIds.length,
      contract_count: stage.binding_count,
    };
  });
  // i18n-technical-end
  const stageByInstrument = new Map<string, MonitorClaimNode>();
  for (const stage of stages) {
    for (const claimId of stage.claim_ids || []) stageByInstrument.set(claimId, stage);
  }
  const edges: MonitorClaimEdge[] = [];
  for (const edge of rawEdges) {
    const targetStage = stageByInstrument.get(edge.target);
    const sourceStage = stageByInstrument.get(edge.source);
    const isCommissioningOwnership =
      Boolean(targetStage && edge.source === targetStage.scientific_claim_id) ||
      Boolean(sourceStage && edge.target === sourceStage.scientific_claim_id);
    if (isCommissioningOwnership) continue;

    const source = claimsById.get(edge.source);
    const target = claimsById.get(edge.target);
    const prerequisiteRelation = ["instrument_of", "diagnostic_of", "control_for"].includes(
      edge.relation || "",
    );
    if (prerequisiteRelation && isScientificClaim(source || {}) && !isScientificClaim(target || {})) {
      edges.push({ ...edge, source: edge.target, target: edge.source, workflow_direction: true });
      continue;
    }
    edges.push(edge);
  }
  for (const stage of stages) {
    for (const claimId of stage.claim_ids || []) {
      edges.push({
        source: claimId,
        target: stage.id,
        relation: "qualifies",
        derived: true,
      });
    }
    edges.push({
      source: stage.id,
      target: stage.scientific_claim_id || "",
      relation: "enables evidence for",
      derived: true,
    });
  }
  return { nodes: [...rawNodes, ...stages], edges };
}

export function renderGraph(preserveScroll: boolean): void {
  const st = activeState();
  if (st.graphDragging || st.graphPan) {
    st.graphPendingRender = true;
    return;
  }
  st.graphPendingRender = false;
  const graph = getEl("claim-graph") as unknown as SVGSVGElement | null;
  const viewport = getEl("graph-viewport");
  if (!graph || !viewport) return;
  const previousScroll = { left: viewport.scrollLeft, top: viewport.scrollTop };
  clear(graph);
  cachedEdgeRefs = [];
  if (!st.snapshot) return;
  const data = graphData();
  const nodes = data.nodes || [];
  const edges = data.edges || [];
  const scientific = nodes.filter(isScientificClaim);
  const nodesById = new Map(nodes.map((node) => [node.id, node]));
  const placeholder = getEl("graph-placeholder");
  if (placeholder) placeholder.hidden = scientific.length > 0;
  graph.style.display = scientific.length === 0 ? "none" : "";
  if (scientific.length === 0) graph.setAttribute("hidden", "");
  else graph.removeAttribute("hidden");
  if (!scientific.length) return;

  const layout = layoutClaimGraph(nodes, edges);
  st.currentGraphLayout = layout;
  const keepView = preserveScroll && st.graphHasFitted;
  if (!keepView) {
    cancelPendingZoom();
    st.graphZoom = fitZoomForLayout(layout);
    st.graphHasFitted = true;
  }
  graph.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
  applyGraphZoomImmediate();

  const definitions = svg("defs");
  const arrow = svg("marker", {
    id: "graph-arrow",
    viewBox: "0 0 9 8",
    refX: "8",
    refY: "4",
    markerWidth: "7",
    markerHeight: "7",
    orient: "auto",
    markerUnits: "strokeWidth",
  });
  arrow.append(svg("path", { d: "M 0 0 L 9 4 L 0 8 z", fill: "context-stroke" }));
  definitions.append(arrow);
  const clipIds = new Map<string, string>();
  nodes.forEach((item, index) => {
    const point = layout.positions.get(item.id);
    if (!point) return;
    const clipId = `graph-node-clip-${index}`;
    const clip = svg("clipPath", { id: clipId, clipPathUnits: "userSpaceOnUse" });
    clip.append(
      svg("rect", {
        x: "8",
        y: "4",
        width: String(Math.max(1, point.width - 16)),
        height: String(Math.max(1, point.height - 8)),
        rx: "5",
      }),
    );
    definitions.append(clip);
    clipIds.set(item.id, clipId);
  });
  graph.append(definitions);

  const edgeLayer = svg("g", { class: "edge-layer" });
  for (const edge of edges) {
    const source = layout.positions.get(edge.source);
    const target = layout.positions.get(edge.target);
    if (!source || !target) continue;
    const sourceNode = nodesById.get(edge.source);
    const targetNode = nodesById.get(edge.target);
    const edgeKind = graphEdgeKind(sourceNode, targetNode);
    const supporting = edgeKind !== "scientific";
    const geometry = graphEdgeGeometry(source, target);
    const path = svg("path", {
      class: `graph-edge${supporting ? ` supporting ${edgeKind}` : ""}`,
      d: geometry.path,
      "marker-end": "url(#graph-arrow)",
      "data-source": edge.source,
      "data-target": edge.target,
    });
    edgeLayer.append(path);
    const label = svg("text", {
      class: "graph-edge-label",
      x: String(geometry.labelX),
      y: String(geometry.labelY),
      "text-anchor": "middle",
      "data-source": edge.source,
      "data-target": edge.target,
    });
    SimjectureI18n.bindText(label, () => SimjectureI18n.label(edge.relation || "related"));
    edgeLayer.append(label);
    cachedEdgeRefs.push({ sourceId: edge.source, targetId: edge.target, path, label });
  }
  graph.append(edgeLayer);

  const nodeLayer = svg("g", { class: "node-layer" });
  for (const item of nodes) {
    const point = layout.positions.get(item.id);
    if (!point) continue;
    const scientificClaim = isScientificClaim(item);
    const commissioningStage = isCommissioningStage(item);
    const kind = item.kind || "scientific";
    const selected = commissioningStage
      ? item.id === st.selectedStage
      : item.id === st.selectedClaim;
    const group = svg("g", {
      class: `graph-node ${scientificClaim ? "scientific" : `supporting ${kind}`}${selected ? " selected" : ""}`,
      "data-status": item.status || "open",
      "data-node-id": item.id,
      role: "button",
      tabindex: "0",
      transform: `translate(${point.x} ${point.y})`,
      "aria-label": SimjectureI18n.live(() =>
        commissioningStage
          ? SimjectureI18n.t("ui.commissioning-stage-for", {
              p0: item.scientific_claim_id || "",
              p1: SimjectureI18n.label(item.status),
            })
          : SimjectureI18n.t("ui.claim", {
              p0: SimjectureI18n.label(kind),
              p1: item.id,
              p2: SimjectureI18n.label(item.status),
              p3: scientificPreviewText(item.statement),
            }),
      ),
    });
    if (commissioningStage) {
      const titleEl = svg("title");
      SimjectureI18n.bindText(titleEl, () =>
        SimjectureI18n.t("ui.qualifies-instruments-for", { p0: item.scientific_claim_id || "" }),
      );
      group.append(titleEl);
    }
    group.append(
      svg("rect", {
        class: "node-body",
        width: String(point.width),
        height: String(point.height),
        rx: scientificClaim || commissioningStage ? "10" : "8",
      }),
    );
    group.append(
      svg("line", {
        class: "status-line",
        x1: "2",
        x2: "2",
        y1: "12",
        y2: String(point.height - 12),
      }),
    );
    const content = svg("g", {
      class: "node-content",
      "clip-path": `url(#${clipIds.get(item.id)})`,
    });
    group.append(content);
    appendSvgText(
      content,
      SimjectureI18n.live(() =>
        commissioningStage
          ? SimjectureI18n.t("ui.commissioning-for-scientific-claim")
          : SimjectureI18n.label(kind),
      ),
      16,
      21,
      "node-id",
    );
    appendSvgText(
      content,
      SimjectureI18n.live(() => SimjectureI18n.label(item.status)),
      point.width - 14,
      21,
      "node-status",
      "end",
    );
    const copy = commissioningStage
      ? `${item.scientific_claim_id}: ${scientificPreviewText(item.scientific_target_statement)}`
      : scientificPreviewText(item.statement || item.id);
    const copyWidth = scientificClaim ? 43 : commissioningStage ? 42 : 31;
    const copyLines = scientificClaim ? 3 : commissioningStage ? 3 : 2;
    const lines = wrapText(copy, copyWidth, copyLines);
    lines.forEach((line, index) =>
      appendSvgText(content, line, 16, 48 + index * 17, "node-copy"),
    );
    const claimIds = item.claim_ids || [];
    const counts = () =>
      commissioningStage
        ? SimjectureI18n.t("ui.graph-commissioning-counts", {
            p0: claimIds.length,
            p1: SimjectureI18n.getLanguage() === "en" && claimIds.length !== 1 ? "s" : "",
            p2: item.binding_count ?? 0,
            p3: SimjectureI18n.getLanguage() === "en" && item.binding_count !== 1 ? "s" : "",
            p4: item.guided_available ? SimjectureI18n.t("ui.guided-suffix") : "",
          })
        : kind === "instrument" && item.owner_id
          ? SimjectureI18n.t("ui.graph-scientific-target", {
              p0: item.owner_id,
              p1: item.evidence_count ?? 0,
              p2: item.sufficient_evidence_count ?? 0,
              p3: item.contract_count ?? 0,
            })
          : `${item.id} \u00b7 E${item.evidence_count ?? 0}/S${item.sufficient_evidence_count ?? 0}/C${item.contract_count ?? 0}`;
    appendSvgText(
      content,
      SimjectureI18n.live(() =>
        truncateText(counts(), scientificClaim ? 43 : commissioningStage ? 43 : 33),
      ),
      16,
      point.height - 12,
      "node-counts",
    );
    bindGraphNode(group, item, point);
    nodeLayer.append(group);
  }
  graph.append(nodeLayer);
  if (keepView) {
    viewport.scrollLeft = previousScroll.left;
    viewport.scrollTop = previousScroll.top;
  } else {
    viewport.scrollTo({ left: 0, top: 0 });
  }
}

// i18n-technical-start: Dagre layout calculation, edge geometry, and SVG coordinate math
function graphNodeSize(item: MonitorClaimNode): { width: number; height: number } {
  if (isCommissioningStage(item)) return { width: 310, height: 118 };
  if (isScientificClaim(item)) return { width: 300, height: 126 };
  return { width: 230, height: 90 };
}

function graphEdgeLabelWidth(relation?: string): number {
  const raw = relation || "related";
  let width = 38;
  const languages =
    typeof SimjectureLanguages === "object" && SimjectureLanguages
      ? Object.keys(SimjectureLanguages)
      : ["en"];
  for (const locale of languages) {
    const caption = SimjectureI18n.label(raw, raw, locale);
    let estimate = 0;
    for (const ch of caption) estimate += (ch.codePointAt(0) ?? 0) > 255 ? 12 : 6;
    width = Math.max(width, estimate);
  }
  return Math.min(width, 150);
}

export function dagreLayoutCandidate(
  nodes: MonitorClaimNode[],
  edges: MonitorClaimEdge[],
  rankdir: "LR" | "TB",
): GraphLayout | null {
  const dagreLib = activeWindow().dagre;
  if (!dagreLib?.graphlib?.Graph || typeof dagreLib.layout !== "function") return null;
  const engine = new dagreLib.graphlib.Graph({ multigraph: true });
  engine.setGraph({
    rankdir,
    ranker: "network-simplex",
    align: rankdir === "LR" ? "UL" : undefined,
    nodesep: rankdir === "LR" ? 28 : 36,
    ranksep: rankdir === "LR" ? 76 : 62,
    edgesep: 18,
    marginx: 34,
    marginy: 34,
  });
  engine.setDefaultEdgeLabel(() => ({}));
  for (const item of nodes) engine.setNode(item.id, graphNodeSize(item));
  edges.forEach((edge, index) => {
    if (!engine.hasNode(edge.source) || !engine.hasNode(edge.target)) return;
    (
      engine.setEdge as unknown as (
        v: string,
        w: string,
        value: Record<string, unknown>,
        name: string,
      ) => void
    )(
      edge.source,
      edge.target,
      { width: graphEdgeLabelWidth(edge.relation), height: 16 },
      `edge-${index}`,
    );
  });
  dagreLib.layout(engine);
  const positions = new Map<string, GraphPoint>();
  for (const item of nodes) {
    const position = engine.node(item.id);
    const size = graphNodeSize(item);
    if (!position) continue;
    positions.set(item.id, {
      x: position.x - size.width / 2,
      y: position.y - size.height / 2,
      ...size,
    });
  }
  const dimensions = engine.graph();
  return {
    positions,
    width: Math.max(1, dimensions.width || 1),
    height: Math.max(1, dimensions.height || 1),
    direction: rankdir,
    engine: "dagre",
  };
}

function finishGraphLayout(layout: GraphLayout): GraphLayout {
  const st = activeState();
  for (const [nodeId, saved] of st.graphPositions.entries()) {
    const point = layout.positions.get(nodeId);
    if (!point || !Number.isFinite(saved.x) || !Number.isFinite(saved.y)) continue;
    point.x = Math.max(10, saved.x);
    point.y = Math.max(10, saved.y);
  }
  let maxX = 1;
  let maxY = 1;
  for (const point of layout.positions.values()) {
    maxX = Math.max(maxX, point.x + point.width);
    maxY = Math.max(maxY, point.y + point.height);
  }
  return { ...layout, width: maxX + 34, height: maxY + 34 };
}

function fallbackClaimGraphLayout(nodes: MonitorClaimNode[]): GraphLayout {
  const positions = new Map<string, GraphPoint>();
  const columns = Math.max(1, Math.ceil(Math.sqrt(nodes.length)));
  nodes.forEach((item, index) => {
    const size = graphNodeSize(item);
    positions.set(item.id, {
      x: 34 + (index % columns) * 350,
      y: 34 + Math.floor(index / columns) * 176,
      ...size,
    });
  });
  return finishGraphLayout({ positions, width: 1, height: 1, direction: "TB", engine: "fallback" });
}

function rawFitScale(layout: GraphLayout): number {
  const viewport = getEl("graph-viewport");
  const availableWidth = Math.max(1, (viewport?.clientWidth || 1) - 28);
  const availableHeight = Math.max(1, (viewport?.clientHeight || 1) - 28);
  return Math.min(availableWidth / layout.width, availableHeight / layout.height);
}

function layoutClaimGraph(nodes: MonitorClaimNode[], edges: MonitorClaimEdge[]): GraphLayout {
  const candidates = (["LR", "TB"] as const)
    .map((direction) => dagreLayoutCandidate(nodes, edges, direction))
    .filter((item): item is GraphLayout => item !== null)
    .map(finishGraphLayout);
  if (!candidates.length) return fallbackClaimGraphLayout(nodes);
  candidates.sort((left, right) => rawFitScale(right) - rawFitScale(left));
  return candidates[0];
}

function graphEdgeKind(
  sourceNode: MonitorClaimNode | undefined,
  targetNode: MonitorClaimNode | undefined,
): string {
  if (isCommissioningStage(sourceNode) || isCommissioningStage(targetNode)) {
    const instrument = [sourceNode, targetNode].find((node) => node?.kind === "instrument");
    return instrument ? "instrument" : "stage";
  }
  if (sourceNode && !isScientificClaim(sourceNode)) return sourceNode.kind || "supporting";
  if (targetNode && !isScientificClaim(targetNode)) return targetNode.kind || "supporting";
  return "scientific";
}

function graphEdgeGeometry(source: GraphPoint, target: GraphPoint): {
  path: string;
  labelX: number;
  labelY: number;
} {
  const sourceCenter = source.x + source.width / 2;
  const targetCenter = target.x + target.width / 2;
  const sourceMiddle = source.y + source.height / 2;
  const targetMiddle = target.y + target.height / 2;
  const dx = targetCenter - sourceCenter;
  const dy = targetMiddle - sourceMiddle;
  const horizontal =
    Math.abs(dx) / Math.max(1, (source.width + target.width) / 2) >=
    Math.abs(dy) / Math.max(1, (source.height + target.height) / 2);
  if (horizontal) {
    const forward = dx >= 0;
    const x1 = forward ? source.x + source.width : source.x;
    const y1 = sourceMiddle;
    const x2 = forward ? target.x : target.x + target.width;
    const y2 = targetMiddle;
    const direction = forward ? 1 : -1;
    const bend = Math.max(35, Math.abs(x2 - x1) * 0.46);
    return {
      path: `M ${x1} ${y1} C ${x1 + direction * bend} ${y1}, ${x2 - direction * bend} ${y2}, ${x2} ${y2}`,
      labelX: (x1 + x2) / 2,
      labelY: (y1 + y2) / 2 - 7,
    };
  }
  const downward = dy >= 0;
  const x1 = sourceCenter;
  const y1 = downward ? source.y + source.height : source.y;
  const x2 = targetCenter;
  const y2 = downward ? target.y : target.y + target.height;
  const direction = downward ? 1 : -1;
  const bend = Math.max(30, Math.abs(y2 - y1) * 0.46);
  return {
    path: `M ${x1} ${y1} C ${x1} ${y1 + direction * bend}, ${x2} ${y2 - direction * bend}, ${x2} ${y2}`,
    labelX: (x1 + x2) / 2 + 8,
    labelY: (y1 + y2) / 2 - 5,
  };
}

function flushGraphEdges(): void {
  const layout = activeState().currentGraphLayout;
  if (!layout) return;
  for (const ref of cachedEdgeRefs) {
    const source = layout.positions.get(ref.sourceId);
    const target = layout.positions.get(ref.targetId);
    if (!source || !target) continue;
    const geometry = graphEdgeGeometry(source, target);
    ref.path.setAttribute("d", geometry.path);
    ref.label.setAttribute("x", String(geometry.labelX));
    ref.label.setAttribute("y", String(geometry.labelY));
  }
}

const edgeUpdateRaf = rafCoalesce(flushGraphEdges);

function updateGraphEdges(): void {
  if (typeof requestAnimationFrame === "function") edgeUpdateRaf.schedule();
  else flushGraphEdges();
}

function graphClientToSvg(clientX: number, clientY: number): DOMPoint | null {
  const graph = getEl("claim-graph") as unknown as SVGSVGElement | null;
  if (!graph) return null;
  const matrix = graph.getScreenCTM();
  if (!matrix) return null;
  try {
    const inverse = matrix.inverse();
    const point = graph.createSVGPoint();
    point.x = clientX;
    point.y = clientY;
    return point.matrixTransform(inverse);
  } catch {
    return null;
  }
}

function bindGraphNode(group: SVGGElement, item: MonitorClaimNode, point: GraphPoint): void {
  const st = activeState();
  let pointerId: number | null = null;
  let start: DOMPoint | null = null;
  let origin: { x: number; y: number } | null = null;
  let moved = false;
  let suppressClick = false;
  let dragRaf = 0;
  let pendingClient: { x: number; y: number } | null = null;

  const flushNodeDrag = () => {
    dragRaf = 0;
    if (!pendingClient || !start || !origin) return;
    const { x, y } = pendingClient;
    pendingClient = null;
    const position = graphClientToSvg(x, y);
    if (!position) return;
    const dx = position.x - start.x;
    const dy = position.y - start.y;
    if (!moved && Math.hypot(dx, dy) < 3) return;
    moved = true;
    point.x = Math.max(10, origin.x + dx);
    point.y = Math.max(10, origin.y + dy);
    group.setAttribute("transform", `translate(${point.x} ${point.y})`);
    updateGraphEdges();
  };

  const activate = () => {
    if (isCommissioningStage(item)) selectCommissioningStage(item.id);
    else selectClaim(item.id);
  };
  group.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    const position = graphClientToSvg(event.clientX, event.clientY);
    if (!position) return;
    pointerId = event.pointerId;
    start = position;
    origin = { x: point.x, y: point.y };
    moved = false;
    pendingClient = null;
    st.graphDragging = true;
    group.classList.add("dragging");
    group.setPointerCapture(pointerId);
  });
  group.addEventListener("pointermove", (event) => {
    if (pointerId !== event.pointerId || !start || !origin) return;
    event.preventDefault();
    pendingClient = { x: event.clientX, y: event.clientY };
    if (typeof requestAnimationFrame === "function") {
      if (!dragRaf) dragRaf = requestAnimationFrame(flushNodeDrag);
    } else {
      flushNodeDrag();
    }
  });
  const finishDrag = (event: PointerEvent) => {
    if (pointerId !== event.pointerId) return;
    if (dragRaf && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(dragRaf);
      dragRaf = 0;
    }
    if (pendingClient) flushNodeDrag();
    if (group.hasPointerCapture(pointerId)) group.releasePointerCapture(pointerId);
    group.classList.remove("dragging");
    pointerId = null;
    st.graphDragging = false;
    if (!moved) {
      if (st.graphPendingRender) renderGraph(true);
      return;
    }
    suppressClick = true;
    st.graphPositions.set(item.id, {
      x: Math.round(point.x * 10) / 10,
      y: Math.round(point.y * 10) / 10,
    });
    saveGraphPositions();
    setTimeout(() => renderGraph(true), 0);
  };
  group.addEventListener("pointerup", finishDrag);
  group.addEventListener("pointercancel", finishDrag);
  group.addEventListener("click", () => {
    if (suppressClick) {
      suppressClick = false;
      return;
    }
    activate();
  });
  group.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      activate();
    }
  });
}

function graphLayoutStorageKey(): string | null {
  const campaign = activeState().selectedCampaign;
  return campaign ? `simjecture-graph-layout-v2:${campaign}` : null;
}

export function loadGraphPositions(): void {
  const st = activeState();
  st.graphPositions = new Map();
  const key = graphLayoutStorageKey();
  if (!key) return;
  try {
    const payload = JSON.parse(activeWindow().localStorage.getItem(key) || "{}") as Record<
      string,
      { x?: number; y?: number } | null
    >;
    for (const [nodeId, point] of Object.entries(payload)) {
      if (
        point &&
        Number.isFinite(point.x) &&
        Number.isFinite(point.y) &&
        point.x! >= 0 &&
        point.y! >= 0 &&
        point.x! <= 100_000 &&
        point.y! <= 100_000
      ) {
        st.graphPositions.set(nodeId, { x: point.x!, y: point.y! });
      }
    }
  } catch {
    st.graphPositions = new Map();
  }
}

export function saveGraphPositions(): void {
  const key = graphLayoutStorageKey();
  if (!key) return;
  try {
    activeWindow().localStorage.setItem(
      key,
      JSON.stringify(Object.fromEntries(activeState().graphPositions)),
    );
  } catch {
    // Dragging still works for this page session when local storage is unavailable.
  }
}

export function resetGraphLayout(): void {
  const st = activeState();
  st.graphPositions.clear();
  const key = graphLayoutStorageKey();
  if (key) {
    try {
      activeWindow().localStorage.removeItem(key);
    } catch {
      // In-memory reset is still effective.
    }
  }
  cancelPendingZoom();
  st.currentGraphLayout = null;
  st.graphHasFitted = false;
  renderGraph(false);
}

export function syncGraphSelection(): void {
  const graph = getEl("claim-graph");
  if (!graph) return;
  const st = activeState();
  const activeId = st.selectedStage || st.selectedClaim;
  for (const node of graph.querySelectorAll<SVGGElement>(".graph-node[data-node-id]")) {
    node.classList.toggle("selected", node.dataset.nodeId === activeId);
  }
}

export function selectClaim(claimId: string): void {
  const st = activeState();
  st.selectedClaim = claimId;
  st.selectedStage = null;
  st.inspectorSignature = null;
  syncGraphSelection();
  inspectorNotify();
}

export function selectCommissioningStage(stageId: string): void {
  const st = activeState();
  st.selectedClaim = null;
  st.selectedStage = stageId;
  st.inspectorSignature = null;
  syncGraphSelection();
  inspectorNotify();
}

interface PendingGraphZoom {
  targetZoom: number;
  clientX: number;
  clientY: number;
}

let pendingZoom: PendingGraphZoom | null = null;

function applyGraphZoomImmediate(): void {
  const st = activeState();
  if (!st.currentGraphLayout) return;
  const graph = getEl("claim-graph");
  if (!graph) return;
  graph.setAttribute("width", String(st.currentGraphLayout.width * st.graphZoom));
  graph.setAttribute("height", String(st.currentGraphLayout.height * st.graphZoom));
}

function zoomGraphAtImmediate(nextZoom: number, clientX: number, clientY: number): void {
  const st = activeState();
  if (!st.currentGraphLayout) return;
  const viewport = getEl("graph-viewport");
  const graph = getEl("claim-graph") as unknown as SVGSVGElement | null;
  if (!viewport || !graph) return;
  const anchor = graphClientToSvg(clientX, clientY);
  const bounded = Math.min(3, Math.max(0.01, nextZoom));
  if (Math.abs(bounded - st.graphZoom) < 0.0001) return;
  st.graphZoom = bounded;
  applyGraphZoomImmediate();
  if (!anchor) return;
  const matrix = graph.getScreenCTM();
  if (!matrix) return;
  const anchorPoint = graph.createSVGPoint();
  anchorPoint.x = anchor.x;
  anchorPoint.y = anchor.y;
  const projected = anchorPoint.matrixTransform(matrix);
  viewport.scrollLeft += projected.x - clientX;
  viewport.scrollTop += projected.y - clientY;
}

function flushPendingZoom(): void {
  if (pendingZoom) {
    const { targetZoom, clientX, clientY } = pendingZoom;
    pendingZoom = null;
    zoomGraphAtImmediate(targetZoom, clientX, clientY);
    return;
  }
  applyGraphZoomImmediate();
}

const zoomRaf = rafCoalesce(flushPendingZoom);

function cancelPendingZoom(): void {
  pendingZoom = null;
  zoomRaf.cancel();
}

export function applyGraphZoom(): void {
  pendingZoom = null;
  if (typeof requestAnimationFrame === "function") zoomRaf.schedule();
  else applyGraphZoomImmediate();
}

export function zoomGraphAt(nextZoom: number, clientX: number, clientY: number): void {
  const st = activeState();
  if (!st.currentGraphLayout) return;
  const bounded = Math.min(3, Math.max(0.01, nextZoom));
  pendingZoom = { targetZoom: bounded, clientX, clientY };
  if (typeof requestAnimationFrame === "function") zoomRaf.schedule();
  else flushPendingZoom();
}

export function changeZoom(delta: number): void {
  const viewport = getEl("graph-viewport");
  if (!viewport) return;
  const bounds = viewport.getBoundingClientRect();
  const baseZoom = pendingZoom ? pendingZoom.targetZoom : activeState().graphZoom;
  zoomGraphAt(
    baseZoom + delta,
    bounds.left + bounds.width / 2,
    bounds.top + bounds.height / 2,
  );
}

export function handleGraphWheel(event: WheelEvent): void {
  const st = activeState();
  if (!st.currentGraphLayout) return;
  const viewport = getEl("graph-viewport");
  if (!viewport) return;
  event.preventDefault();
  const unit =
    event.deltaMode === WheelEvent.DOM_DELTA_LINE
      ? 16
      : event.deltaMode === WheelEvent.DOM_DELTA_PAGE
        ? viewport.clientHeight
        : 1;
  const factor = Math.exp(-event.deltaY * unit * 0.0015);
  const baseZoom = pendingZoom ? pendingZoom.targetZoom : st.graphZoom;
  zoomGraphAt(baseZoom * factor, event.clientX, event.clientY);
}

export function bindGraphCanvasPan(): void {
  const viewport = getEl("graph-viewport");
  if (!viewport) return;
  const st = activeState();
  let panRaf = 0;
  let pendingPan: { clientX: number; clientY: number } | null = null;
  const flushPan = () => {
    panRaf = 0;
    const pan = st.graphPan;
    if (!pan || !pendingPan) return;
    const { clientX, clientY } = pendingPan;
    pendingPan = null;
    viewport.scrollLeft = pan.scrollLeft - (clientX - pan.clientX);
    viewport.scrollTop = pan.scrollTop - (clientY - pan.clientY);
  };
  viewport.addEventListener("pointerdown", (event) => {
    const target = event.target as Element | null;
    if (event.button !== 0 || target?.closest?.(".graph-node")) return;
    st.graphPan = {
      pointerId: event.pointerId,
      clientX: event.clientX,
      clientY: event.clientY,
      scrollLeft: viewport.scrollLeft,
      scrollTop: viewport.scrollTop,
    };
    pendingPan = null;
    viewport.classList.add("panning");
    viewport.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  viewport.addEventListener("pointermove", (event) => {
    const pan = st.graphPan;
    if (!pan || pan.pointerId !== event.pointerId) return;
    event.preventDefault();
    pendingPan = { clientX: event.clientX, clientY: event.clientY };
    if (typeof requestAnimationFrame === "function") {
      if (!panRaf) panRaf = requestAnimationFrame(flushPan);
    } else {
      flushPan();
    }
  });
  const finish = (event: PointerEvent) => {
    if (!st.graphPan || st.graphPan.pointerId !== event.pointerId) return;
    if (panRaf && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(panRaf);
      panRaf = 0;
    }
    if (pendingPan) flushPan();
    if (viewport.hasPointerCapture(event.pointerId)) viewport.releasePointerCapture(event.pointerId);
    st.graphPan = null;
    viewport.classList.remove("panning");
    if (st.graphPendingRender) renderGraph(true);
  };
  viewport.addEventListener("pointerup", finish);
  viewport.addEventListener("pointercancel", finish);
}

export function fitZoomForLayout(layout: GraphLayout): number {
  return Math.max(0.01, Math.min(3, rawFitScale(layout)));
}

export function fitGraph(): void {
  const st = activeState();
  if (!st.snapshot) return;
  st.graphHasFitted = false;
  renderGraph(false);
}
// i18n-technical-end
