import { scrollIntoViewSafe } from "../shared/motion.ts";
import { selectClaim } from "./claim-graph.ts";
import { renderExecutions } from "./executions.ts";
import {
  activeState,
  artifactUrl,
  capitalize,
  clear,
  element,
  getEl,
  markdownBlock,
  paragraph,
  persistentDetails,
  setBadge,
  type MonitorClaimDetail,
  type MonitorClaimNode,
  type MonitorCommissioningStage,
  type MonitorEvidenceRecord,
} from "./state.ts";

export function claimGraphNode(claimId: string | null): MonitorClaimNode | null {
  const st = activeState();
  if (!st.snapshot || !claimId) return null;
  return (st.snapshot.claim_graph?.nodes || []).find((item) => item.id === claimId) || null;
}

export function commissioningStageById(stageId: string | null): MonitorCommissioningStage | null {
  const st = activeState();
  if (!st.snapshot || !stageId) return null;
  return (st.snapshot.commissioning?.stages || []).find((item) => item.id === stageId) || null;
}

export function inspectorSection(title: unknown, copy: unknown = null): HTMLElement {
  const section = element("section", "inspector-section");
  section.append(element("h3", null, title));
  if (copy) section.append(markdownBlock(copy));
  return section;
}

export function claimLinkCard(
  claim: Pick<MonitorClaimNode, "id" | "status" | "statement">,
  label: unknown,
): HTMLButtonElement {
  const card = element("button", "linked-claim-card");
  card.type = "button";
  const header = element("header");
  header.append(element("strong", null, label));
  const badge = element("span", "status-badge");
  setBadge(badge, claim.status, claim.status);
  header.append(badge);
  card.append(
    header,
    markdownBlock(claim.statement || claim.id, "linked-claim-copy", { autoMath: true }),
  );
  card.addEventListener("click", () => selectClaim(claim.id));
  return card;
}

export function evidenceCard(evidence: MonitorEvidenceRecord, keyPrefix: string): HTMLElement {
  const card = element("article", "evidence-card");
  const header = element("header");
  const path = evidence.artifact_path || evidence.path;
  if (evidence.artifact_path) {
    const link = element("a", null, evidence.path || evidence.artifact_path);
    link.href = artifactUrl(evidence.artifact_path);
    link.target = "_blank";
    link.rel = "noopener";
    header.append(link);
  } else {
    header.append(
      element(
        "strong",
        null,
        SimjectureI18n.live(() => path || SimjectureI18n.t("ui.evidence-record")),
      ),
    );
  }
  const sufficient = evidence.observation_sufficient;
  if (typeof sufficient === "boolean") {
    const badge = element("span", "status-badge");
    setBadge(
      badge,
      sufficient ? "supported" : "unresolved",
      sufficient ? "sufficient" : "limited",
    );
    header.append(badge);
  }
  card.append(header);
  if (evidence.note) card.append(markdownBlock(evidence.note));
  if (evidence.observation_note) {
    card.append(
      persistentDetails(
        `evidence:${keyPrefix}:assessment`,
        SimjectureI18n.live(() => SimjectureI18n.t("ui.observation-assessment")),
        evidence.observation_note,
      ),
    );
  }
  return card;
}

export function renderInspector(): void {
  const container = getEl("claim-inspector");
  if (!container) return;
  clear(container);
  const st = activeState();
  const statusBadge = getEl("claim-status");
  if (!st.snapshot) {
    container.append(SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.selectClaim"));
    setBadge(statusBadge, "", "\u2014");
    return;
  }
  if (st.selectedStage) {
    const stage = commissioningStageById(st.selectedStage);
    if (stage) {
      renderCommissioningInspector(container, stage);
      return;
    }
  }
  if (!st.selectedClaim) {
    container.append(SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.selectClaim"));
    setBadge(statusBadge, "", "\u2014");
    return;
  }
  const detailsMap = st.snapshot.claim_details || {};
  const detail: MonitorClaimDetail | undefined = detailsMap[st.selectedClaim];
  if (!detail) {
    container.append(
      SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noClaimDetails"),
    );
    return;
  }
  const node = claimGraphNode(st.selectedClaim);
  const kind = detail.kind || (detail.id === "claim_root" ? "scientific" : "unknown");
  const supporting = kind !== "scientific";
  const kindEl = getEl("inspector-kind");
  if (kindEl) {
    SimjectureI18n.bindText(kindEl, () =>
      SimjectureI18n.t("ui.claim-2", { p0: SimjectureI18n.label(kind, capitalize(kind)) }),
    );
  }
  setBadge(statusBadge, detail.status, detail.status);
  container.append(markdownBlock(detail.statement || detail.id, "claim-statement", { autoMath: true }));

  const metadata = element("div", "claim-metadata");
  for (const value of [detail.id, detail.kind, detail.relation]) {
    if (value) {
      metadata.append(
        element(
          "span",
          "metadata-chip",
          value === detail.id
            ? value
            : SimjectureI18n.live(() => SimjectureI18n.label(value, String(value).replaceAll("_", " "))),
        ),
      );
    }
  }
  if (Number.isInteger(detail.created_iteration)) {
    metadata.append(
      element(
        "span",
        "metadata-chip",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.created-iteration", { p0: detail.created_iteration! }),
        ),
      ),
    );
  }
  if (Number.isInteger(detail.updated_iteration)) {
    metadata.append(
      element(
        "span",
        "metadata-chip",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.updated-iteration", { p0: detail.updated_iteration! }),
        ),
      ),
    );
  }
  if (detail.parent_id) {
    const parentId = detail.parent_id;
    const parent = element(
      "button",
      "metadata-chip",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.parent", { p0: parentId })),
    );
    parent.type = "button";
    parent.addEventListener("click", () => selectClaim(parentId));
    metadata.append(parent);
  }
  if (supporting && node?.owner_id) {
    const ownerId = node.owner_id;
    const owner = element(
      "button",
      "metadata-chip",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.scientific-target", { p0: ownerId })),
    );
    owner.type = "button";
    owner.addEventListener("click", () => selectClaim(ownerId));
    metadata.append(owner);
  }
  container.append(metadata);

  if (supporting && node?.owner_id) {
    const target = detailsMap[node.owner_id];
    if (target) {
      const section = inspectorSection(SimjectureI18n.message("ui.scientific-target-2"));
      section.append(
        claimLinkCard(target, SimjectureI18n.message("ui.scientific-claim-qualified-by-this-record")),
      );
      container.append(section);
    }
  }

  if (detail.rationale) {
    container.append(inspectorSection(SimjectureI18n.message("ui.rationale"), detail.rationale));
  }
  if (detail.closed_reason) {
    container.append(inspectorSection(SimjectureI18n.message("ui.closure"), detail.closed_reason));
  }

  const childClaims = (st.snapshot.claim_graph?.nodes || []).filter(
    (item) => item.parent_id === detail.id,
  );
  if (childClaims.length) {
    const section = inspectorSection(
      SimjectureI18n.live(() => SimjectureI18n.t("ui.child-claims", { p0: childClaims.length })),
    );
    for (const child of childClaims) {
      const rel = child.relation || "related";
      section.append(
        claimLinkCard(
          child,
          SimjectureI18n.live(
            () =>
              `${SimjectureI18n.label(child.kind || "unknown")} \u00b7 ${SimjectureI18n.label(rel, rel.replaceAll("_", " "))}`,
          ),
        ),
      );
    }
    container.append(section);
  }

  const contractSection = inspectorSection(
    SimjectureI18n.live(() =>
      SimjectureI18n.t("ui.evidence-contracts", { p0: detail.evidence_contracts?.length || 0 }),
    ),
  );
  if (detail.evidence_contracts?.length) {
    detail.evidence_contracts.forEach((contract, index) => {
      const card = element("div", "contract-card");
      card.append(
        element(
          "strong",
          null,
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.contract-v", { p0: contract.version ?? index + 1 }),
          ),
        ),
      );
      const fields: Array<[string, unknown, string | undefined]> = [
        ["observable", SimjectureI18n.message("ui.observable"), contract.observable],
        ["expected-outcomes", SimjectureI18n.message("ui.expected-outcomes"), contract.expected_outcomes],
        ["decision-rule", SimjectureI18n.message("ui.decision-rule"), contract.decision_rule],
        ["required-observation", SimjectureI18n.message("ui.required-observation"), contract.required_observation],
        ["uncertainty", SimjectureI18n.message("ui.uncertainty"), contract.uncertainty_criterion],
        ["inconclusive-when", SimjectureI18n.message("ui.inconclusive-when"), contract.inconclusive_conditions],
      ];
      for (const [key, label, copy] of fields) {
        if (!copy) continue;
        card.append(persistentDetails(`contract:${detail.id}:${index}:${key}`, label, copy));
      }
      contractSection.append(card);
    });
  } else {
    contractSection.append(
      SimjectureI18n.text(paragraph("inspector-empty", ""), "monitor.noEvidenceContract"),
    );
  }
  container.append(contractSection);

  const evidenceSection = inspectorSection(
    SimjectureI18n.live(() =>
      SimjectureI18n.t("ui.evidence-2", { p0: detail.evidence?.length || 0 }),
    ),
  );
  if (detail.evidence?.length) {
    detail.evidence.forEach((evidence, index) => {
      evidenceSection.append(evidenceCard(evidence, `${detail.id}:${index}`));
    });
  } else {
    evidenceSection.append(
      SimjectureI18n.text(paragraph("inspector-empty", ""), "monitor.noEvidence"),
    );
  }
  container.append(evidenceSection);
}

export function renderCommissioningInspector(
  container: HTMLElement,
  stage: MonitorCommissioningStage,
): void {
  const st = activeState();
  const detailsMap = st.snapshot?.claim_details || {};
  const target = detailsMap[stage.scientific_claim_id];
  const guided = st.snapshot?.commissioning?.guided || { available: false };
  const claimIds = stage.claim_ids || [];
  const kindEl = getEl("inspector-kind");
  if (kindEl) {
    SimjectureI18n.bindText(kindEl, () => SimjectureI18n.t("ui.workflow-stage"));
  }
  setBadge(getEl("claim-status"), stage.status, stage.status);
  container.append(
    markdownBlock(
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.commissioning-gate-for", { p0: stage.scientific_claim_id }),
      ),
      "claim-statement",
    ),
  );

  const metadata = element("div", "claim-metadata");
  metadata.append(
    element("span", "metadata-chip", SimjectureI18n.message("status.commissioning")),
    element(
      "span",
      "metadata-chip",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.instrument-claims", { p0: claimIds.length })),
    ),
    element(
      "span",
      "metadata-chip",
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.bound-programs", { p0: stage.binding_count ?? 0 }),
      ),
    ),
  );
  container.append(metadata);

  if (target) {
    const section = inspectorSection(SimjectureI18n.message("ui.scientific-target-2"));
    section.append(claimLinkCard(target, SimjectureI18n.message("ui.scientific-claim")));
    container.append(section);
  }

  if (stage.guided_available && guided.available) {
    const section = inspectorSection(SimjectureI18n.message("ui.guided-starting-point"));
    if (guided.name) section.append(element("strong", null, guided.name));
    if (guided.description) section.append(markdownBlock(guided.description));
    const chips = element("div", "claim-metadata compact");
    for (const value of [guided.capability, guided.program_path, guided.protocol_path, guided.policy]) {
      if (value) chips.append(element("span", "metadata-chip", value));
    }
    if (chips.childElementCount) section.append(chips);
    if (guided.operator_validation) {
      section.append(
        persistentDetails(
          `stage:${stage.id}:operator-validation`,
          SimjectureI18n.live(() => SimjectureI18n.t("ui.operator-validation")),
          guided.operator_validation,
        ),
      );
    }
    if (guided.limitations?.length) {
      const limitations = element("ul", "markdown-list");
      for (const limitation of guided.limitations) {
        const item = element("li");
        item.append(markdownBlock(limitation));
        limitations.append(item);
      }
      section.append(
        element("h4", null, SimjectureI18n.message("ui.starting-point-limitations")),
        limitations,
      );
    }
    container.append(section);
  }

  const claimSection = inspectorSection(
    SimjectureI18n.live(() => SimjectureI18n.t("ui.commissioning-claims", { p0: claimIds.length })),
  );
  if (claimIds.length) {
    for (const claimId of claimIds) {
      const claim = detailsMap[claimId];
      if (claim) {
        claimSection.append(
          claimLinkCard(
            claim,
            SimjectureI18n.live(
              () => `${SimjectureI18n.label("instrument")} \u00b7 ${SimjectureI18n.t("status.instrument_of")}`,
            ),
          ),
        );
      }
    }
  } else {
    claimSection.append(
      paragraph(
        "inspector-empty",
        SimjectureI18n.message("ui.no-campaign-generated-instrument-claim-has-been-registered-for-this-"),
      ),
    );
  }
  container.append(claimSection);

  const executions = (st.snapshot?.executions?.items || []).filter((item) =>
    item.active_claim_id ? claimIds.includes(item.active_claim_id) : false,
  );
  const executionSection = inspectorSection(
    SimjectureI18n.live(() => SimjectureI18n.t("ui.bound-executions", { p0: executions.length })),
  );
  if (executions.length) {
    for (const execution of executions) {
      const button = element("button", "linked-claim-card");
      button.type = "button";
      const header = element("header");
      header.append(element("strong", null, execution.label || execution.id));
      const badge = element("span", "status-badge");
      setBadge(badge, execution.status, execution.status);
      header.append(badge);
      button.append(
        header,
        paragraph(
          null,
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.iteration", {
              p0: execution.iteration,
              p1: execution.active_claim_id || "",
            }),
          ),
        ),
      );
      button.addEventListener("click", () => {
        st.selectedExecution = execution.id;
        renderExecutions();
        scrollIntoViewSafe(getEl("execution-console"), { behavior: "smooth", block: "nearest" });
      });
      executionSection.append(button);
    }
  } else {
    executionSection.append(
      paragraph(
        "inspector-empty",
        SimjectureI18n.message("ui.no-recorded-capability-execution-is-bound-to-these-commissioning-cla"),
      ),
    );
  }
  container.append(executionSection);
}
