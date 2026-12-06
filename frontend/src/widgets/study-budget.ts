import type { StudyOperatingLimits } from "../../types/api-workspace.d.ts";
import type { StudyBudgetApi, StudyBudgetOpenOptions } from "../../types/window-bridge.d.ts";
import { el, toast } from "../shared/dom.ts";
import { createRequestKey } from "../shared/uuid.ts";

export function createStudyBudget(): StudyBudgetApi {
  const renderSignatures = new WeakMap<HTMLElement, string>();

  const date = (seconds: number): string =>
    new Date(seconds * 1000).toLocaleString(SimjectureI18n.getLanguage());
  const hours = (seconds: number): number => Number((seconds / 3600).toFixed(2));

  function editLimits(options: StudyBudgetOpenOptions): void {
    const dialog = el("dialog", undefined, "study-budget-dialog");
    SimjectureI18n.attribute(dialog, "aria-label", () =>
      SimjectureI18n.t("ui.study-run-settings"),
    );
    const form = el("form");
    form.append(
      el("h2", SimjectureI18n.message("ui.run-settings")),
      el(
        "p",
        SimjectureI18n.message(
          "ui.these-operating-settings-do-not-extend-the-campaign-deadline-or-gran",
        ),
        "field-help",
      ),
    );
    const fields: Record<string, HTMLInputElement> = {};
    const fieldSpecs: Array<[string, unknown, unknown, string, string, string | null]> = [
      [
        "worker_action_limit",
        SimjectureI18n.message("ui.actions-per-worker-turn"),
        SimjectureI18n.message(
          "ui.blank-allows-the-worker-to-continue-within-the-campaign-budget",
        ),
        "1",
        "1",
        null,
      ],
      [
        "worker_checkpoint_seconds",
        SimjectureI18n.message("ui.worker-checkpoint-after-seconds"),
        SimjectureI18n.message(
          "ui.blank-avoids-a-forced-interruption-the-director-reviews-progress-alo",
        ),
        "1",
        "any",
        null,
      ],
      [
        "review_seconds",
        SimjectureI18n.message("ui.review-allowance-seconds"),
        SimjectureI18n.message(
          "ui.blank-uses-the-study-s-recorded-review-or-turn-allowance-every-revie",
        ),
        "1",
        "any",
        null,
      ],
    ];
    if (options.budget?.swarm_enabled !== false) {
      fieldSpecs.push([
        "swarm_workers",
        SimjectureI18n.message("ui.swarm-workers-limit"),
        SimjectureI18n.message("ui.swarm-workers-limit-help"),
        "0",
        "1",
        "workspace.studySwarmCapPlaceholder",
      ]);
    }
    for (const [key, title, help, min, step, placeholderKey] of fieldSpecs) {
      const label = el("label", title);
      const input = el("input");
      input.type = "number";
      input.name = key;
      input.min = min;
      input.step = step;
      if (placeholderKey) {
        SimjectureI18n.attribute(input, "placeholder", () => SimjectureI18n.t(placeholderKey));
      }
      const existingVal = options.budget.operating_limits?.[key];
      input.value = existingVal != null ? String(existingVal) : "";
      label.append(input);
      form.append(label, el("p", help, "field-help"));
      fields[key] = input;
    }
    const why = el("label", SimjectureI18n.message("ui.reason"));
    const reason = el("textarea");
    reason.required = true;
    reason.maxLength = 2400;
    reason.rows = 2;
    why.append(reason);
    form.append(why);
    const error = el("p", "", "form-error");
    error.setAttribute("role", "alert");
    form.append(error);
    const controls = el("div", undefined, "study-controls");
    const cancel = el("button", SimjectureI18n.message("ui.cancel"), "secondary");
    const save = el("button", SimjectureI18n.message("ui.save-settings"), "primary");
    cancel.type = "button";
    save.type = "submit";
    cancel.onclick = () => dialog.close();
    controls.append(cancel, save);
    form.append(controls);

    let busy = false;
    form.onsubmit = async (event: SubmitEvent) => {
      event.preventDefault();
      if (busy) return;
      const trimmedReason = reason.value.trim();
      if (!trimmedReason) {
        reason.focus();
        return;
      }
      const limits: StudyOperatingLimits = {};
      for (const [k, input] of Object.entries(fields)) {
        const include =
          k !== "swarm_workers" ||
          input.value !== "" ||
          options.budget.operating_limits?.swarm_workers != null ||
          options.budget?.swarm_enabled === true;
        if (!include) continue;
        if (input.value === "") {
          limits[k] = null;
        } else {
          const parsed = Number(input.value);
          if (!Number.isFinite(parsed)) {
            input.focus();
            return;
          }
          limits[k] = parsed;
        }
      }
      busy = true;
      save.disabled = true;
      cancel.disabled = true;
      try {
        await options.submitLimits?.({ campaign: options.campaign, limits, reason: trimmedReason });
        dialog.close();
      } catch (e) {
        SimjectureI18n.content(error, e instanceof Error ? e.message : String(e));
        busy = false;
        save.disabled = false;
        cancel.disabled = false;
        return;
      }
      try {
        await (options.onLimitsSaved || options.onSaved)?.();
      } catch (e) {
        toast(e instanceof Error ? e.message : String(e), true);
      }
    };
    dialog.addEventListener("cancel", (event) => {
      if (busy) event.preventDefault();
    });
    const routeChanged = () => {
      if (!busy && dialog.open) dialog.close();
    };
    window.addEventListener("hashchange", routeChanged);
    dialog.addEventListener("close", () => {
      window.removeEventListener("hashchange", routeChanged);
      dialog.remove();
    });
    dialog.append(form);
    document.body.append(dialog);
    dialog.showModal();
    fields.worker_action_limit?.focus();
  }

  function open(options: StudyBudgetOpenOptions): void {
    const { campaign, budget, request, submit, onSaved } = options;
    const dialog = el("dialog", undefined, "study-budget-dialog");
    SimjectureI18n.attribute(dialog, "aria-label", () =>
      SimjectureI18n.t("ui.extend-study-time"),
    );
    const form = el("form");
    form.append(
      el("h2", SimjectureI18n.message("ui.extend-study-time")),
      el(
        "p",
        SimjectureI18n.message(
          "ui.add-time-to-this-investigation-the-agent-keeps-its-context-and-evide",
        ),
        "field-help",
      ),
    );
    const label = el("label", SimjectureI18n.message("ui.additional-hours"));
    const amount = el("input");
    amount.type = "number";
    amount.min = "0.01";
    amount.step = "0.01";
    amount.required = true;
    amount.value = String(request?.hours || 6);
    label.append(amount);
    form.append(label);
    const presets = el("div", undefined, "study-budget-presets");
    for (const value of [1, 6, 12]) {
      const button = el("button", SimjectureI18n.message("ui.plus-hours", { p0: value }), "secondary");
      button.type = "button";
      button.onclick = () => {
        amount.value = String(value);
        preview();
      };
      presets.append(button);
    }
    form.append(presets);
    const summary = el("dl", undefined, "study-budget-preview");
    const old = el("dd", SimjectureI18n.live(() => date(budget.deadline)));
    const next = el("dd");
    summary.append(
      el("dt", SimjectureI18n.message("ui.current-deadline")),
      old,
      el("dt", SimjectureI18n.message("ui.new-deadline")),
      next,
    );
    form.append(summary);
    form.append(
      el(
        "p",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.times-shown-in", {
            p0: Intl.DateTimeFormat().resolvedOptions().timeZone,
          }),
        ),
        "field-help",
      ),
    );
    const reasonLabel = el("label", SimjectureI18n.message("ui.reason-optional"));
    const reason = el("textarea");
    reason.rows = 2;
    reason.maxLength = 2400;
    reason.value = request?.reason || "";
    reasonLabel.append(reason);
    form.append(reasonLabel);
    form.append(
      el(
        "p",
        SimjectureI18n.message(
          "ui.this-adds-wall-time-and-may-use-more-model-credit-and-compute-the-di",
        ),
        "field-help",
      ),
    );

    if (budget.experiment_limits?.length) {
      const limits = el("details");
      limits.append(el("summary", SimjectureI18n.message("ui.active-experiment-limits")));
      for (const experiment of budget.experiment_limits) {
        const deadline =
          experiment.started_at && experiment.timeout
            ? Math.min(
                experiment.started_at + experiment.timeout,
                experiment.execution_deadline || Infinity,
              )
            : experiment.execution_deadline;
        limits.append(
          el(
            "p",
            SimjectureI18n.live(
              () =>
                `${experiment.id}: ${deadline ? date(deadline) : SimjectureI18n.t("ui.recorded-job-limit-unchanged")}`,
            ),
            "field-help",
          ),
        );
      }
      form.append(limits);
    }
    const error = el("p", "", "form-error");
    error.setAttribute("role", "alert");
    form.append(error);
    const controls = el("div", undefined, "study-controls");
    const cancel = el("button", SimjectureI18n.message("ui.cancel"), "secondary");
    cancel.type = "button";
    const confirm = el("button", undefined, "primary");
    confirm.type = "submit";
    cancel.onclick = () => dialog.close();
    controls.append(cancel, confirm);
    form.append(controls);

    function preview(): void {
      const value = Number(amount.value);
      const valid =
        Number.isFinite(value) &&
        value > 0 &&
        Number.isFinite(new Date((budget.deadline + value * 3600) * 1000).getTime());
      SimjectureI18n.bindText(next, () =>
        valid ? date(budget.deadline + value * 3600) : SimjectureI18n.t("ui.choose-additional-time"),
      );
      confirm.disabled = !valid;
      SimjectureI18n.bindText(confirm, () =>
        !valid
          ? SimjectureI18n.t("ui.extend-time-cta")
          : value === 1
            ? SimjectureI18n.t("ui.add-hour")
            : SimjectureI18n.t("ui.add-hours", { p0: value }),
      );
    }
    amount.oninput = preview;
    preview();

    let key = createRequestKey();
    let lastFingerprint = "";
    let busy = false;
    form.onsubmit = async (event: SubmitEvent) => {
      event.preventDefault();
      if (busy) return;
      const numericHours = Number(amount.value);
      if (!Number.isFinite(numericHours) || numericHours <= 0) return;
      const reasonValue = reason.value.trim();
      const fingerprint = `${numericHours}\u0000${reasonValue}`;
      if (lastFingerprint && lastFingerprint !== fingerprint) {
        key = createRequestKey();
      }
      lastFingerprint = fingerprint;
      busy = true;
      confirm.disabled = true;
      cancel.disabled = true;
      let result: unknown;
      try {
        result = await submit({
          campaign,
          hours: numericHours,
          reason: reasonValue,
          request_key: key,
          expected_deadline: budget.deadline,
          ...(request ? { request_id: request.id } : {}),
        });
        dialog.close();
      } catch (e) {
        SimjectureI18n.content(error, e instanceof Error ? e.message : String(e));
        busy = false;
        confirm.disabled = false;
        cancel.disabled = false;
        return;
      }
      try {
        await onSaved?.(result);
      } catch (e) {
        toast(e instanceof Error ? e.message : String(e), true);
      }
    };
    dialog.addEventListener("cancel", (event) => {
      if (busy) event.preventDefault();
    });
    const routeChanged = () => {
      if (!busy && dialog.open) dialog.close();
    };
    window.addEventListener("hashchange", routeChanged);
    dialog.addEventListener("close", () => {
      window.removeEventListener("hashchange", routeChanged);
      dialog.remove();
    });
    dialog.append(form);
    document.body.append(dialog);
    dialog.showModal();
    amount.focus();
  }

  const latestOptions = new WeakMap<HTMLElement, StudyBudgetOpenOptions>();

  function render(container: HTMLElement, options: StudyBudgetOpenOptions): void {
    const { budget, readonly } = options;
    latestOptions.set(container, options);
    if (!budget?.supported) {
      if (renderSignatures.get(container) !== "unsupported") {
        renderSignatures.set(container, "unsupported");
        container.replaceChildren();
      }
      return;
    }
    const { remaining_seconds: remaining, ...stableBudget } = budget;
    const sig = JSON.stringify([
      options.campaign,
      Boolean(readonly),
      Boolean(options.submitLimits),
      Number(remaining) > 0,
      stableBudget,
    ]);
    if (renderSignatures.get(container) === sig && container.childNodes.length > 0) {
      return;
    }
    renderSignatures.set(container, sig);

    const wasOpen = container.querySelector<HTMLDetailsElement>("details[data-budget-history]")?.open;
    container.replaceChildren();
    container.classList.add("study-budget");
    const row = el("div", undefined, "study-budget-heading");
    row.append(
      el(
        "span",
        SimjectureI18n.live(() => SimjectureI18n.t("ui.deadline", { p0: date(budget.deadline) })),
        "field-help",
      ),
    );
    if (!readonly && options.submitLimits && budget.operating_limits && budget.remaining_seconds > 0) {
      const settings = el("button", SimjectureI18n.message("ui.run-settings"), "secondary");
      settings.type = "button";
      settings.onclick = () => editLimits(latestOptions.get(container) || options);
      row.append(settings);
    }
    if (budget.can_extend && !readonly) {
      const extend = el("button", SimjectureI18n.message("ui.extend-time"), "secondary");
      extend.type = "button";
      extend.onclick = () => open(latestOptions.get(container) || options);
      row.append(extend);
    }
    container.append(row);
    for (const request of budget.requests || []) {
      if (request.status !== "pending") continue;
      const line = el("div", undefined, "study-budget-request");
      line.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.requests-more-hours", {
              p0:
                request.requested_by === "director"
                  ? SimjectureI18n.t("ui.director")
                  : SimjectureI18n.t("ui.worker"),
              p1: request.hours,
              p2: request.reason || "",
            }),
          ),
        ),
      );
      if (budget.can_extend && !readonly) {
        const review = el("button", SimjectureI18n.message("ui.review-time-request"), "secondary");
        review.type = "button";
        review.onclick = () => open({ ...(latestOptions.get(container) || options), request });
        line.append(review);
      }
      container.append(line);
    }
    if (budget.extensions?.length) {
      const history = el("details");
      history.dataset.budgetHistory = "";
      history.dataset.key = `budget-${options.campaign}`;
      history.open = Boolean(wasOpen);
      history.append(
        el(
          "summary",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.budget-history", {
              p0: budget.extensions!.length,
              p1:
                budget.extensions!.length === 1
                  ? SimjectureI18n.t("ui.extension")
                  : SimjectureI18n.t("ui.extensions"),
            }),
          ),
        ),
      );
      for (const extension of budget.extensions) {
        history.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.h-deadline", {
                p0: hours(extension.additional_seconds),
                p1: extension.actor || SimjectureI18n.t("ui.operator"),
                p2: date(extension.new_deadline),
                p3: extension.reason ? ` \u00b7 ${extension.reason}` : "",
              }),
            ),
            "field-help",
          ),
        );
      }
      container.append(history);
    }
  }

  return { open, render };
}
