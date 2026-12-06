#!/usr/bin/env python3
"""Self-enforcing static CI governance gate for Simjecture (< 5-min & 100% security)."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import math
import re
import subprocess
import sys
import tomllib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, NamedTuple

import yaml

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
ALLOWED_ACTIONS = frozenset(
    {
        "actions/checkout",
        "actions/setup-python",
        "actions/setup-node",
        "actions/cache",
        "actions/cache/restore",
        "actions/cache/save",
        "actions/upload-artifact",
        "actions/download-artifact",
        "actions/configure-pages",
        "actions/upload-pages-artifact",
        "actions/deploy-pages",
        "astral-sh/setup-uv",
        "mamba-org/setup-micromamba",
        "pypa/gh-action-pypi-publish",
    }
)
ALLOWED_RUNNERS = frozenset(
    {
        "ubuntu-latest",
        "ubuntu-24.04",
        "ubuntu-22.04",
        "ubuntu-26.04",
        "windows-latest",
        "windows-2022",
        "windows-2025",
    }
)
FORBIDDEN_TRIGGERS = frozenset({"pull_request_target", "workflow_run", "issue_comment"})
REQUIRED_RULESET_CONTEXTS = frozenset({"documentation", "deterministic-core", "warpx-instrument"})
UNALLOWED_CI_ROOT_JOBS = frozenset({"windows-application-boundary"})
FORBIDDEN_CACHE_KEY_TOKENS = (
    "github.sha",
    "github.run_id",
    "github.run_number",
    "github.attempt",
    "matrix.shard",
    "github.head_ref",
)
FORBIDDEN_CACHE_PATHS = frozenset({".", "./", "/tmp", ".private", ".env", "~/.ssh", "dist"})
FORBIDDEN_CHROMIUM_FLAGS = (
    "--disable-web-security",
    "--allow-running-insecure-content",
    "--disable-site-isolation-trials",
    "--disable-features=IsolateOrigins",
    "--ignore-certificate-errors",
    "--unsafely-treat-insecure-origin-as-secure",
)
CI_TIMEOUT_CEILINGS: dict[str, int] = {
    "windows-application-boundary": 5,
    "documentation": 5,
    "deterministic-core": 5,
    "deterministic-core-integration": 6,
    "deterministic-core-tests": 8,
    "warpx-instrument": 8,
}
DOCS_TIMEOUT_CEILINGS: dict[str, int] = {"build": 6, "deploy": 5}
RELEASE_MAX_TIMEOUT = 10


class Violation(NamedTuple):
    rule_id: str
    severity: str
    path: str
    line: int | None
    message: str
    remediation: str


REQUIRED_INTEGRATION_COMMANDS: tuple[str, ...] = (
    "uv lock --check",
    "ruff check .",
    "scripts/check_web_i18n.py --check",
    "scripts/check_ci_rules.py --verify-pytest-collect",
    "scripts/ci_shard.py verify",
    "uv build",
    "scripts/package_workspace.py",
    "scripts/verify_workspace_install.py",
    "simjecture benchmark kinetic-sufficiency --assert-falsified",
    "simjecture benchmark electrostatic-pic --assert-falsified",
    "simjecture campaign planted",
    "simjecture package verify /tmp/acs-artifact/discovery_package.json",
    "simjecture campaign pic",
    "simjecture package verify /tmp/acs-pic-artifact/discovery_package.json",
    "simjecture search blinded --offline-ai-fixture",
    "simjecture orchestrate blinded --offline-ai-fixture",
    "simjecture schemas --output schemas --check",
    "demos/qin1_multiphysics/verify_record.py",
    "demos/fuze_mesh_solver_diagnostics/verify_record.py",
    "demos/kepler_energy/verify_record.py",
    "demos/resistive_mhd_island_coalescence/verify_minimal_record.py",
    "scripts/verify_research_audit.py demos/resistive_mhd_island_coalescence/sol_medium_record",
    "scripts/verify_research_audit.py demos/flash_warpx_kinetic_patch/record",
    "scripts/verify_research_audit.py demos/flash_warpx_kinetic_patch/continuation_record",
    "scripts/verify_research_audit.py demos/resistive_mhd_island_coalescence/continuation_record",
    "scripts/verify_research_audit.py demos/resistive_mhd_island_coalescence/fresh_v070_record",
    "scripts/verify_research_audit.py demos/flash_warpx_kinetic_patch/fresh_v070_record",
    "demos/resistive_mhd_island_coalescence/postrun_coordinate_check.py",
    "check_bundle('resistive_mhd_island_coalescence')",
    "check_bundle('flash_warpx_kinetic_patch')",
)

REQUIRED_WARPX_COMMANDS: tuple[str, ...] = (
    "simjecture doctor --profile warpx-cpu",
    "scripts/qualify_warpx.py",
    "scripts/qualify_warpx_physics.py",
    "scripts/run_qualified_warpx_campaign.py",
    "simjecture package verify",
)

NATIVE_SUPERVISOR_TESTS: tuple[str, ...] = (
    "test_receipt_write_survives_a_native_windows_reader",
    "test_lock_covers_descendant_cleanup_and_terminal_receipt",
    "test_cancel_terminates_assigned_descendant",
    "test_deadline_terminates_assigned_descendant",
    "test_supervisor_creation_failure_is_terminal",
    "test_duplicate_submission_starts_only_once",
    "test_invalid_request_is_terminal_before_worker_creation",
    "test_cancel_during_verification_does_not_start_worker",
    "test_solidworks_inspection_reads_process_image_without_ownership",
    "test_new_external_process_can_be_adopted_by_named_job",
    "test_existing_process_is_not_adopted_or_killed",
    "test_unknown_external_activation_stop_is_reported_as_interrupted",
    "test_selected_executable_is_checked_after_new_process_adoption",
    "test_frozen_bundle_executes_a_fixture_adapter_end_to_end",
)

PROTECTED_SECURITY_TEST_FILES: tuple[str, ...] = (
    "tests/test_agent_skills.py",
    "tests/test_agent_supervisor.py",
    "tests/test_artifact_stream.py",
    "tests/test_autonomous_research.py",
    "tests/test_benchmark.py",
    "tests/test_brand_assets.py",
    "tests/test_brand_browser.py",
    "tests/test_campaign.py",
    "tests/test_campaign_jobs.py",
    "tests/test_campaign_kernel.py",
    "tests/test_ci_rules.py",
    "tests/test_conversation_refs.py",
    "tests/test_corrective_audit.py",
    "tests/test_cst.py",
    "tests/test_dependency_content_identity.py",
    "tests/test_domain_plugins.py",
    "tests/test_euler_formal.py",
    "tests/test_euler_optimization.py",
    "tests/test_execution_backends.py",
    "tests/test_execution_cpu_budget.py",
    "tests/test_execution_pool.py",
    "tests/test_execution_pool_staging.py",
    "tests/test_execution_transport.py",
    "tests/test_file_viewer.py",
    "tests/test_flash_kinetic_handoff.py",
    "tests/test_flash_path_coordinates.py",
    "tests/test_fuze_demo.py",
    "tests/test_gpu_memory.py",
    "tests/test_gui_workflows.py",
    "tests/test_interactive_subagents.py",
)

PROTECTED_SECURITY_TEST_FILES = PROTECTED_SECURITY_TEST_FILES + (
    "tests/test_lean.py",
    "tests/test_lean_poisson.py",
    "tests/test_ledger.py",
    "tests/test_linked_folders.py",
    "tests/test_mcp_schemas.py",
    "tests/test_mcp_server.py",
    "tests/test_mpi_launch.py",
    "tests/test_mvp_agent.py",
    "tests/test_mvp_claims.py",
    "tests/test_orchestration.py",
    "tests/test_outbox.py",
    "tests/test_pic.py",
    "tests/test_public_deletion.py",
    "tests/test_public_lifecycle.py",
    "tests/test_public_organization.py",
    "tests/test_public_organization_browser.py",
    "tests/test_public_server.py",
    "tests/test_public_workspace.py",
    "tests/test_qe_research_plan.py",
    "tests/test_qin1_demo_record.py",
    "tests/test_quantum_espresso.py",
    "tests/test_quantum_espresso_review.py",
    "tests/test_research_audit_verifier.py",
    "tests/test_research_cancel_retention.py",
    "tests/test_research_closeout.py",
    "tests/test_research_continuation.py",
    "tests/test_research_finalization.py",
    "tests/test_research_guidance.py",
    "tests/test_research_helpers.py",
    "tests/test_research_oversight.py",
    "tests/test_research_receipt_indexes.py",
    "tests/test_research_resource_repairs.py",
    "tests/test_research_service.py",
    "tests/test_research_service_validation.py",
    "tests/test_research_swarm.py",
    "tests/test_research_swarm_lifecycle.py",
    "tests/test_resident_review_documents.py",
    "tests/test_review_backends.py",
    "tests/test_review_dependency_order.py",
    "tests/test_review_evidence.py",
    "tests/test_run_discovery_integrity.py",
    "tests/test_schema_export.py",
    "tests/test_scientific_review.py",
    "tests/test_search.py",
    "tests/test_semantics.py",
    "tests/test_study_btw_chat.py",
    "tests/test_study_files_tab.py",
    "tests/test_study_navigation_browser.py",
    "tests/test_study_navigation_client.py",
    "tests/test_study_tab_live.py",
    "tests/test_study_tab_live_browser.py",
    "tests/test_swarm.py",
    "tests/test_swarm_ui_playwright.py",
    "tests/test_v08_workspace_browser.py",
    "tests/test_warpx.py",
    "tests/test_warpx_analysis.py",
    "tests/test_warpx_campaign.py",
    "tests/test_warpx_openpmd_xz.py",
    "tests/test_warpx_qualification.py",
    "tests/test_warpx_reduced_energy.py",
    "tests/test_web.py",
    "tests/test_web_i18n.py",
    "tests/test_windows_applications.py",
    "tests/test_worker_artifact_inputs.py",
    "tests/test_worker_resident_artifacts.py",
    "tests/test_workspace.py",
    "tests/test_workspace_images.py",
    "tests/test_workspace_installer.py",
    "tests/test_workspace_projects.py",
    "tests/test_writing_api.py",
    "tests/test_writing_engine.py",
)

PROTECTED_TEST_FUNCTIONS: dict[str, tuple[str, ...]] = {
    "tests/test_web.py": (
        "test_web_assets_keep_live_detail_state_and_separate_operator_views",
        "test_web_artifacts_are_contained_and_symlinks_are_rejected",
        "test_read_only_web_application_rejects_mutations",
        "test_create_campaign_rejects_invalid_operator_fields",
        "test_local_http_api_serves_assets_snapshot_and_protects_post",
        "test_web_server_rejects_non_loopback_bind",
    ),
    "tests/test_workspace.py": (
        "test_real_agent_chat_persists_files_brief_and_secret_boundary",
        "test_workspace_http_blocks_mutations_readonly_and_path_escape",
        "test_upload_never_overwrites_existing_inputs",
        "test_connection_rotation_does_not_reuse_key_for_new_endpoint",
        "test_stopping_setup_kills_its_process_group_and_is_not_a_failure",
        "test_delete_conversation_removes_owned_folders_only",
        "test_delete_refuses_live_owner_and_linked_project",
        "test_delete_refuses_live_autonomous_supervisor",
    ),
}

PROTECTED_TEST_FUNCTIONS.update(
    {
        "tests/test_public_server.py": (
            "test_visitors_cannot_read_or_cancel_other_jobs",
            "test_csrf_origin_and_private_operator_endpoints",
            "test_input_and_body_limits",
            "test_www_uses_canonical_origin_and_preserves_path_and_query",
            "test_provider_connection_requires_explicit_public_enablement",
            "test_duplicate_and_daily_admission",
            "test_public_model_uses_native_calls_and_no_hidden_sdk_retries",
            "test_transient_retry_is_visible_and_preserves_native_request",
            "test_real_recorded_numerical_job_and_verified_artifacts",
        ),
        "tests/test_public_workspace.py": (
            "test_hosted_solver_permission_cannot_be_expanded_by_the_client",
            "test_hosted_reviewer_backend_is_managed_by_the_host",
            "test_shared_assets_and_hosted_bootstrap_never_expose_credentials",
            "test_every_admin_mutation_is_rejected_even_without_ui",
            "test_projects_messages_and_studies_are_tenant_scoped",
            "test_hosted_benchmarks_expose_only_shipped_public_results",
            "test_login_preserves_projects_across_devices_but_not_across_accounts",
            "test_github_flow_checks_state_pkce_verified_identity_and_never_saves_secret",
            "test_owner_requires_verified_github_id_and_has_unbounded_runtime",
            "test_ephemeral_oauth_inlet_does_not_write_credentials",
        ),
        "tests/test_public_organization.py": (
            "test_guest_keeps_conversations_but_saved_organization_requires_signin",
            "test_workspaces_collections_and_conversations_are_account_scoped",
            "test_disabled_sources_stale_revisions_and_host_paths_are_rejected",
            "test_rename_conversation_enforces_account_and_workspace_ownership",
        ),
        "tests/test_public_deletion.py": (
            "test_delete_checks_confirmation_ownership_and_account_aliases",
        ),
        "tests/test_public_lifecycle.py": (
            "test_last_guest_tab_erases_scientific_content_and_revokes_cookie",
            "test_signed_in_upload_is_private_and_click_defaults_to_download",
            "test_invalid_guest_time_budgets_never_become_unbounded",
            "test_private_gateway_required_for_general_execution",
            "test_executor_never_collects_symlinks_or_hardlinks",
            "test_console_reads_open_descriptor_after_job_replaces_path",
        ),
        "tests/test_study_files_tab.py": (
            "test_is_visible_study_file_allowlist_and_plumbing_rejections",
            "test_study_files_listing_sorting_inline_viewer_and_plumbing_blocked",
            "test_study_files_security_isolation_symlinks_and_readonly_writes",
            "test_multiple_studies_labels_dedup_no_starvation_and_no_study_baseline",
        ),
        "tests/test_study_tab_live.py": (
            "test_study_experiment_console_truncation_live_tail_and_errors",
            "test_study_guidance_queue_delivery_and_readonly_guard",
            "test_cli_auto_attach_blocked_when_readonly",
            "test_hosted_workspace_study_live_projection_experiment_and_guards",
        ),
        "tests/test_study_btw_chat.py": (
            "test_cli_attached_zero_turn_study_btw_is_readonly_and_nonblocking",
            "test_security_cross_conversation_campaign_never_leaks",
            "test_security_symlinks_ignored_for_study_dir_and_json_files",
            "test_http_api_btw_create_passes_application_and_readonly_hosted_reject",
        ),
        "tests/test_writing_api.py": (
            "test_seed_compile_pdf_pages_snapshot_diff_and_file_viewer",
            "test_writing_api_security_auth_and_traversal_rejection",
            "test_writing_plugin_toggle_persistence_and_catalogue_card",
        ),
        "tests/test_writing_engine.py": (
            "test_resolve_writing_path_blocks_traversal_hidden_and_symlinks",
            "test_seed_compile_render_snapshot_and_diff_end_to_end",
        ),
        "tests/test_file_viewer.py": (
            "test_resolve_safe_file_enforces_containment_and_rejects_symlinks",
            "test_file_content_http_endpoint_and_hosted_isolation",
        ),
        "tests/test_linked_folders.py": (
            "test_folder_registry_validation_optional_label_and_derived_membership",
            "test_adhoc_also_editing_os_ro_403_and_conflict_409",
        ),
        "tests/test_conversation_refs.py": (
            "test_verified_artifact_promotion_happy_path_conflicts_ro_403_and_provenance",
        ),
        "tests/test_gui_workflows.py": ("test_new_shared_assets_are_served_with_existing_csp",),
        "tests/test_v08_workspace_browser.py": (
            "test_integrated_file_viewer_diff_xss_and_responsive_layout",
        ),
    }
)

PROTECTED_TEST_FUNCTIONS.update(
    {
        "tests/test_study_tab_live_browser.py": (
            "test_study_tab_readonly_and_hosted_hide_controls",
            "test_study_tab_followup_continue_investigation_from_chat_and_readonly_guards",
            "test_study_files_appear_in_files_tab_and_open_in_inline_viewer",
        ),
        "tests/test_swarm_ui_playwright.py": (
            "test_hosted_workspace_hides_and_omits_study_swarm_controls",
        ),
        "tests/test_study_navigation_client.py": (
            "test_study_selection_retains_owned_history_and_rejects_foreign_campaign",
            "test_monitor_return_and_action_links_use_server_ownership_and_respect_readonly",
        ),
        "tests/test_study_navigation_browser.py": (
            "test_direct_cli_evidence_is_standalone_and_readonly_safe",
        ),
        "tests/test_brand_browser.py": (
            "test_brand_images_load_fit_and_follow_theme_through_reload",
        ),
        "tests/test_public_organization_browser.py": (
            "test_member_workspaces_projects_and_knowledge_in_browser",
        ),
        "tests/test_web_i18n.py": (
            "test_translation_catalog_and_static_routes",
            "test_open_tabs_share_language_and_storage_removal",
            "test_language_switch_works_when_storage_is_blocked",
        ),
        "tests/test_mvp_agent.py": (
            "test_sandbox_cannot_see_host_home_credentials_or_network",
            "test_sandbox_exposes_scientific_python_without_exposing_home",
            "test_capability_preserves_sandbox_isolation_and_read_only_runtime",
            "test_sandbox_bounds_output_timeout_and_workspace",
        ),
        "tests/test_execution_backends.py": (
            "test_cooperative_execution_seals_inputs_clears_environment_and_times_out",
            "test_parent_death_cleans_up_experiment_descendants",
        ),
        "tests/test_execution_pool.py": (
            "test_coordinator_process_restart_reattaches_existing_remote_job",
            "test_worker_protocol_rejects_changed_requests_and_unsafe_chunks",
            "test_passwords_remain_private_and_outside_public_metadata",
        ),
        "tests/test_research_swarm.py": (
            "test_supervisor_sigkill_triggers_swarm_worker_self_exit",
        ),
        "tests/test_agent_supervisor.py": (
            "test_host_turn_timeout_is_a_checkpoint_not_provider_failure",
        ),
        "tests/test_artifact_stream.py": (
            "test_hardlinked_or_nonprivate_partial_is_never_modified",
            "test_tampered_partial_and_changed_identity_never_import",
        ),
        "tests/test_windows_applications.py": (
            "test_complete_snapshot_inventory_detects_queued_changes",
            "test_changed_adapter_is_refused_before_import",
            "test_frozen_runtime_is_launched_and_contains_all_adapter_files",
        ),
        "tests/test_cst.py": (
            "test_model_symlink_is_rejected_before_windows_submission",
            "test_supervisor_holds_lock_through_cleanup_and_receipt",
            "test_cleanup_failure_is_unconfirmed_under_the_lock",
        ),
        "tests/test_campaign_jobs.py": ("test_campaign_cancel_cascades_to_verified_detached_job",),
        "tests/test_research_cancel_retention.py": (
            "test_cancel_retains_native_partial_artifacts",
        ),
        "tests/test_campaign.py": ("test_discovery_package_round_trip_detects_tampering",),
        "tests/test_workspace_installer.py": ("test_download_checksum_failure_does_not_install",),
        "tests/test_worker_artifact_inputs.py": (
            "test_changed_source_same_size_and_symlink_never_staged",
            "test_existing_hardlinked_upload_cannot_alias_producer",
            "test_linked_upload_is_never_followed",
            "test_interrupted_copy_replays_verified_chunks_and_does_not_hardlink",
        ),
        "tests/test_dependency_content_identity.py": ("test_manifest_rejects_external_symlink",),
        "tests/test_run_discovery_integrity.py": (
            "test_discovery_isolates_guidance_integrity_failures",
        ),
        "tests/test_ledger.py": (
            "test_concurrent_writers_preserve_chain_and_idempotency",
            "test_idempotency_key_reuse_with_changed_payload_is_rejected",
        ),
        "tests/test_corrective_audit.py": ("test_corrective_audit_detects_tampering",),
        "tests/test_research_receipt_indexes.py": (
            "test_wrong_inventory_hash_or_missing_entry_cannot_be_substituted",
        ),
        "tests/test_review_evidence.py": (
            "test_retrieval_preserves_hash_and_scope_and_rejects_mutation",
        ),
        "tests/test_review_dependency_order.py": (
            "test_parent_is_reviewed_before_earlier_child_request",
        ),
        "tests/test_schema_export.py": ("test_schema_export_is_stable_and_checkable",),
        "tests/test_mcp_schemas.py": ("test_artifact_inputs_require_both_path_and_hash",),
        "tests/test_search.py": ("test_model_receives_blinded_bounds_and_no_prior_results",),
        "tests/test_research_audit_verifier.py": (
            "test_modified_artifact_cannot_be_resealed_by_export_manifest",
            "test_export_manifest_cannot_reach_outside_record",
        ),
        "tests/test_qin1_demo_record.py": (
            "test_qin1_verifier_rejects_inconsistent_record_with_updated_hash",
        ),
        "tests/test_fuze_demo.py": ("test_rehashed_inconsistent_audit_is_rejected",),
        "tests/test_euler_formal.py": (
            "test_formal_cache_record_matches_checked_sources_and_audits",
        ),
        "tests/test_lean_poisson.py": ("test_record_matches_proofs_and_executed_sources",),
    }
)


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


_TEXT_CACHE: dict[tuple[str, int, int], str] = {}
_AST_CACHE: dict[tuple[str, int, int], tuple[ast.Module | None, str]] = {}
_PLAYWRIGHT_CACHE: dict[tuple[str, int, int], bool] = {}
_PLAYWRIGHT_KEYWORDS = (
    "playwright",
    "chromium_browser",
    "browser_context",
    "make_context",
    "page_expect",
)


def _read_text_cached(path: Path) -> tuple[str | None, tuple[str, int, int] | None]:
    try:
        st = path.stat()
    except OSError:
        return None, None
    key = (str(path), st.st_mtime_ns, st.st_size)
    text = _TEXT_CACHE.get(key)
    if text is None:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None, key
        _TEXT_CACHE[key] = text
    return text, key


def _load_ci_shard(root: Path) -> Any:
    candidate = root / "scripts/ci_shard.py"
    if not candidate.is_file():
        candidate = Path(__file__).resolve().parent / "ci_shard.py"
    spec = importlib.util.spec_from_file_location("_simjecture_ci_shard", candidate)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    orig_imports_pw = module.imports_playwright

    def _fast_imports_playwright(path: Path) -> bool:
        name = path.name
        if name.endswith("_browser.py") or "playwright" in name:
            return True
        text, key = _read_text_cached(path)
        if text is None or key is None:
            return False
        cached = _PLAYWRIGHT_CACHE.get(key)
        if cached is not None:
            return cached
        if not any(kw in text for kw in _PLAYWRIGHT_KEYWORDS):
            _PLAYWRIGHT_CACHE[key] = False
            return False
        result = bool(orig_imports_pw(path))
        _PLAYWRIGHT_CACHE[key] = result
        return result

    module.imports_playwright = _fast_imports_playwright
    return module


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_WORKFLOW_CACHE: dict[tuple[str, int, int], tuple[dict[str, Any], str]] = {}
_BROWSER_ISO_RE = re.compile(
    r"\.(?:new_context|new_page|add_cookies|route|set_extra_http_headers"
    r"|launch_persistent_context|launch)\s*\(|\.contexts\s*\[|\.on\s*\(\s*['\"]page['\"]"
    r"|create_server\s*\("
)
_LINT_FAST_RE = re.compile(
    r"\bsleep\s*\(|wait_for_timeout\s*\(|chromium\.launch\s*\(|sync_playwright\s*\(|\bchdir\s*\("
)
_TMP_WRITE_FAST_RE = re.compile(
    r"\b(?:open|mkdir|makedirs|write_text|write_bytes|touch|unlink|rmdir)\s*\("
)


def _load_workflow(path: Path) -> tuple[dict[str, Any], str]:
    raw, key = _read_text_cached(path)
    if raw is None or key is None:
        return {}, ""
    cached = _WORKFLOW_CACHE.get(key)
    if cached is not None:
        return cached
    loaded = yaml.load(raw, Loader=_YAML_LOADER)
    result: tuple[dict[str, Any], str] = (loaded if isinstance(loaded, dict) else {}, raw)
    _WORKFLOW_CACHE[key] = result
    return result


def _workflow_triggers(doc: dict[str, Any]) -> Any:
    if "on" in doc:
        return doc["on"]
    return doc.get(True)


def _iter_workflows(root: Path) -> list[tuple[str, dict[str, Any], str]]:
    wf_dir = root / ".github/workflows"
    if not wf_dir.is_dir():
        return []
    out: list[tuple[str, dict[str, Any], str]] = []
    for path in sorted([*wf_dir.glob("*.yml"), *wf_dir.glob("*.yaml")]):
        doc, raw = _load_workflow(path)
        out.append((path.relative_to(root).as_posix(), doc, raw))
    return out


def _job_run_text(job: dict[str, Any]) -> str:
    parts = [
        str(step.get("run", ""))
        for step in (job.get("steps") or [])
        if isinstance(step, dict) and step.get("run")
    ]
    return "\n".join(parts)


def _parse_ci_shard_topology(ci_doc: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    jobs = ci_doc.get("jobs") if isinstance(ci_doc.get("jobs"), dict) else {}
    test_job = jobs.get("deterministic-core-tests")
    if not isinstance(test_job, dict):
        return 4, 3, None
    matrix = (test_job.get("strategy") or {}).get("matrix") or {}
    includes = matrix.get("include") if isinstance(matrix, dict) else None
    if isinstance(includes, list) and includes:
        core_idxs = [
            int(item["index"])
            for item in includes
            if isinstance(item, dict) and item.get("pool") == "core"
        ]
        browser_idxs = [
            int(item["index"])
            for item in includes
            if isinstance(item, dict) and item.get("pool") == "browser"
        ]
        if core_idxs and browser_idxs:
            return len(core_idxs), len(browser_idxs), None
    shards = matrix.get("shard") if isinstance(matrix, dict) else None
    if isinstance(shards, list) and shards:
        return None, None, len(shards)
    return 4, 3, None


def _call_name(node: ast.Call) -> str:
    func = node.func
    parts: list[str] = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        parts.append(func.id)
    return ".".join(reversed(parts))


def _numeric_literal(node: ast.AST) -> float | None:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd):
        return _numeric_literal(node.operand)
    return None


def _has_opt_out(lines: list[str], lineno: int, tag: str) -> bool:
    pattern = re.compile(rf"#\s*ci-rule:\s*{re.escape(tag)}\s+reason=\S")
    for idx in (lineno - 1, lineno - 2):
        if 0 <= idx < len(lines) and pattern.search(lines[idx]):
            return True
    return False


def _parse_ast(path: Path) -> tuple[ast.Module | None, str]:
    text, key = _read_text_cached(path)
    if text is None or key is None:
        return None, ""
    cached = _AST_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        result: tuple[ast.Module | None, str] = (ast.parse(text, filename=str(path)), text)
    except SyntaxError:
        result = (None, "")
    _AST_CACHE[key] = result
    return result


def _add(
    violations: list[Violation],
    rule_id: str,
    path: str,
    message: str,
    remediation: str,
    *,
    severity: str = "error",
    line: int | None = None,
) -> None:
    violations.append(
        Violation(
            rule_id=rule_id,
            severity=severity,
            path=path,
            line=line,
            message=message,
            remediation=remediation,
        )
    )


def check_coverage_rules(
    root: Path,
    *,
    verify_pytest_collect: bool = False,
    ci_shard: Any | None = None,
) -> list[Violation]:
    violations: list[Violation] = []
    sharder = ci_shard or _load_ci_shard(root)
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        _add(
            violations,
            "CI-COV-001",
            "pyproject.toml",
            "Missing pyproject.toml",
            "Restore pyproject.toml with [tool.pytest.ini_options].testpaths.",
        )
        return violations

    testpaths = sharder.read_testpaths(root)
    required_paths = {"tests"}
    for pkg_tests in sorted(root.glob("packages/*/tests")):
        if pkg_tests.is_dir():
            required_paths.add(pkg_tests.relative_to(root).as_posix())
    missing_tp = sorted(required_paths - set(testpaths))
    if missing_tp:
        _add(
            violations,
            "CI-COV-001",
            "pyproject.toml",
            f"testpaths missing required test directories: {missing_tp}",
            "Include 'tests' and every 'packages/*/tests' directory in testpaths.",
        )

    suffix_tests, stray_tests = sharder.find_nonstandard_test_files(root)
    for rel in suffix_tests:
        _add(
            violations,
            "CI-COV-002",
            rel,
            f"Disallowed *_test.py naming: {rel}",
            "Rename file to test_*.py so ci_shard.py discovers and schedules it.",
        )
    for rel in stray_tests:
        _add(
            violations,
            "CI-COV-002",
            rel,
            f"Stray test_*.py outside pyproject.toml testpaths: {rel}",
            "Move file under a configured testpaths root or add its root to testpaths.",
        )

    ci_path = root / ".github/workflows/ci.yml"
    core_n, browser_n, uniform_n = (
        _parse_ci_shard_topology(_load_workflow(ci_path)[0]) if ci_path.is_file() else (4, 3, None)
    )
    res = sharder.verify_partitions(
        root,
        core_shards=core_n,
        browser_shards=browser_n,
        uniform_shards=uniform_n,
        timings_path=root / "ci/test_timings.json",
        verify_pytest_collect=verify_pytest_collect,
    )
    for err in res["errors"]:
        rid = "CI-COV-004" if "pytest" in err.lower() else "CI-COV-003"
        _add(
            violations,
            rid,
            "scripts/ci_shard.py",
            err,
            "Ensure 100% disjoint shard union matching pytest --collect-only.",
        )

    if (root / ".git").exists():
        proc = subprocess.run(
            ["git", "ls-files"], cwd=root, capture_output=True, text=True, check=False
        )
        if proc.returncode == 0:
            for tracked in proc.stdout.splitlines():
                if tracked == ".service.lock" or tracked.endswith("/.service.lock"):
                    _add(
                        violations,
                        "CI-COV-005",
                        tracked,
                        f"Git-tracked .service.lock artifact detected: {tracked}",
                        "Remove tracked .service.lock files from Git and keep tests in tmp_path.",
                    )
    return violations


def _check_wf_permissions_and_triggers(
    rel: str, doc: dict[str, Any], raw: str, violations: list[Violation]
) -> None:
    if doc.get("permissions") != {"contents": "read"}:
        _add(
            violations,
            "CI-SEC-WF-001",
            rel,
            f"Top-level permissions must be {{contents: read}}, got {doc.get('permissions')!r}",
            "Set top-level `permissions: { contents: read }` on every workflow.",
        )
    env = doc.get("env")
    if not isinstance(env, dict) or str(env.get("UV_FROZEN", "")) != "1":
        _add(
            violations,
            "CI-SEC-WF-001",
            rel,
            "Top-level env must set UV_FROZEN: '1'",
            "Set top-level `env: { UV_FROZEN: '1' }` to prevent unlocked resolution.",
        )

    triggers = _workflow_triggers(doc)
    trigger_keys: set[str] = set()
    if isinstance(triggers, (dict, list)):
        trigger_keys = {str(k) for k in triggers}
    elif isinstance(triggers, str):
        trigger_keys = {triggers}

    bad_triggers = sorted(trigger_keys & FORBIDDEN_TRIGGERS)
    if bad_triggers:
        _add(
            violations,
            "CI-SEC-WF-002",
            rel,
            f"Forbidden workflow trigger(s): {bad_triggers}",
            "Never use pull_request_target, workflow_run, or issue_comment triggers.",
        )

    jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
    wf_name = Path(rel).name
    if wf_name == "ci.yml":
        if re.search(r"\bsecrets\.", raw):
            _add(
                violations,
                "CI-SEC-WF-001",
                rel,
                "ci.yml must not reference secrets.*",
                "Keep PR CI completely offline without secret references.",
            )
        for jid, job in jobs.items():
            if not isinstance(job, dict):
                continue
            jperm = job.get("permissions")
            if jperm is not None and jperm != {"contents": "read"}:
                _add(
                    violations,
                    "CI-SEC-WF-001",
                    rel,
                    f"Job '{jid}' escalates permissions in ci.yml: {jperm!r}",
                    "Remove write/elevated permissions from ci.yml jobs.",
                )
        if (
            not isinstance(triggers, dict)
            or "pull_request" not in triggers
            or "push" not in triggers
        ):
            _add(
                violations,
                "CI-SEC-WF-002",
                rel,
                "ci.yml must trigger on both pull_request and push",
                "Restore pull_request and push triggers on main.",
            )
        else:
            push_cfg = triggers.get("push") or {}
            pr_cfg = triggers.get("pull_request") or {}
            branches = push_cfg.get("branches") if isinstance(push_cfg, dict) else []
            if "main" not in (branches or []):
                _add(
                    violations,
                    "CI-SEC-WF-002",
                    rel,
                    "ci.yml push.branches must include 'main'",
                    "Include main under on.push.branches.",
                )
            for tname, cfg in (("pull_request", pr_cfg), ("push", push_cfg)):
                if isinstance(cfg, dict) and ("paths" in cfg or "paths-ignore" in cfg):
                    _add(
                        violations,
                        "CI-SEC-WF-002",
                        rel,
                        f"ci.yml on.{tname} must not declare paths/paths-ignore filters",
                        "Remove path filters to prevent ruleset merge deadlocks.",
                    )
    elif wf_name == "docs.yml":
        if not trigger_keys or not trigger_keys <= {"push", "workflow_dispatch"}:
            _add(
                violations,
                "CI-SEC-WF-002",
                rel,
                f"docs.yml has unexpected triggers: {sorted(trigger_keys)}",
                "Restrict docs.yml triggers to push(main) and workflow_dispatch.",
            )
        deploy = jobs.get("deploy")
        if (
            not isinstance(deploy, dict)
            or (deploy.get("environment") or {}).get("name") != "github-pages"
        ):
            _add(
                violations,
                "CI-SEC-WF-001",
                rel,
                "docs.yml deploy job must target environment 'github-pages'",
                "Preserve github-pages deployment boundary in docs.yml.",
            )
        elif "refs/heads/main" not in str(deploy.get("if", "")):
            _add(
                violations,
                "CI-SEC-WF-001",
                rel,
                "docs.yml deploy job must guard `if: github.ref == 'refs/heads/main'`",
                "Restrict docs deployment strictly to refs/heads/main.",
            )
    elif wf_name == "release.yml":
        rel_cfg = triggers.get("release") if isinstance(triggers, dict) else None
        if (
            trigger_keys != {"release"}
            or not isinstance(rel_cfg, dict)
            or rel_cfg.get("types") != ["published"]
        ):
            _add(
                violations,
                "CI-SEC-WF-002",
                rel,
                f"release.yml must trigger only on release: types: [published], got {triggers!r}",
                "Restrict release.yml trigger strictly to published releases.",
            )
        for jid, job in jobs.items():
            if not isinstance(job, dict):
                continue
            jperm = job.get("permissions")
            if jid != "publish-pypi" and jperm is not None and jperm != {"contents": "read"}:
                _add(
                    violations,
                    "CI-SEC-WF-001",
                    rel,
                    f"Non-publish job '{jid}' in release.yml must be read-only, got {jperm!r}",
                    "Keep release-tests/lint jobs unprivileged (contents: read).",
                )
        pub = jobs.get("publish-pypi")
        if not isinstance(pub, dict) or (pub.get("environment") or {}).get("name") != "pypi":
            _add(
                violations,
                "CI-SEC-WF-001",
                rel,
                "release.yml publish-pypi must use environment 'pypi' OIDC publishing",
                "Preserve PyPI Trusted Publishing environment boundary.",
            )
        if re.search(r"\b(PYPI_API_TOKEN|TWINE_PASSWORD)\b", raw):
            _add(
                violations,
                "CI-SEC-WF-001",
                rel,
                "release.yml must use OIDC Trusted Publishing, not static PyPI tokens",
                "Use pypa/gh-action-pypi-publish with id-token: write.",
            )


def _check_wf_actions_and_uv(rel: str, doc: dict[str, Any], violations: list[Violation]) -> None:
    wf_name = Path(rel).name
    jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
    for jid, job in jobs.items():
        if not isinstance(job, dict):
            continue
        runner = job.get("runs-on")
        if not isinstance(runner, str) or runner not in ALLOWED_RUNNERS:
            _add(
                violations,
                "CI-SEC-WF-003",
                rel,
                f"Job '{jid}' uses unallowlisted runner: {runner!r}",
                f"Use only GitHub-hosted runners in {sorted(ALLOWED_RUNNERS)}.",
            )
        if job.get("continue-on-error") is True:
            _add(
                violations,
                "CI-SEC-WF-008",
                rel,
                f"Job '{jid}' sets continue-on-error: true",
                "Remove continue-on-error: true from all CI jobs.",
            )
        defaults_shell = ((job.get("defaults") or {}).get("run") or {}).get("shell")
        if defaults_shell == "sh":
            _add(
                violations,
                "CI-SEC-WF-008",
                rel,
                f"Job '{jid}' sets bare shell: sh",
                "Use default bash (-eo pipefail) or bash -leo pipefail {0}.",
            )
        for idx, step in enumerate(job.get("steps") or []):
            if not isinstance(step, dict):
                continue
            _check_step_security(rel, wf_name, jid, idx, step, violations)


def _check_step_security(
    rel: str,
    wf_name: str,
    jid: str,
    idx: int,
    step: dict[str, Any],
    violations: list[Violation],
) -> None:
    if step.get("continue-on-error") is True:
        _add(
            violations,
            "CI-SEC-WF-008",
            rel,
            f"Job '{jid}' step #{idx + 1} sets continue-on-error: true",
            "Remove continue-on-error: true from all workflow steps.",
        )
    if step.get("shell") == "sh":
        _add(
            violations,
            "CI-SEC-WF-008",
            rel,
            f"Job '{jid}' step #{idx + 1} sets bare shell: sh",
            "Use bash with pipefail instead of bare sh.",
        )
    uses = step.get("uses")
    with_cfg = step.get("with") if isinstance(step.get("with"), dict) else {}
    if isinstance(uses, str):
        _check_uses_step(rel, wf_name, jid, uses, with_cfg, step, violations)
    run_cmd = step.get("run")
    if isinstance(run_cmd, str):
        _check_run_block(rel, jid, idx, run_cmd, violations)


def _check_uses_step(
    rel: str,
    wf_name: str,
    jid: str,
    uses: str,
    with_cfg: dict[str, Any],
    step: dict[str, Any],
    violations: list[Violation],
) -> None:
    if "@" not in uses:
        _add(
            violations,
            "CI-SEC-WF-003",
            rel,
            f"Job '{jid}' uses unpinned action: {uses}",
            "Pin every `uses:` action to a 40-char commit SHA from ALLOWED_ACTIONS.",
        )
        return
    repo, ref = uses.rsplit("@", 1)
    if repo not in ALLOWED_ACTIONS:
        _add(
            violations,
            "CI-SEC-WF-003",
            rel,
            f"Job '{jid}' uses unallowlisted action '{repo}'",
            f"Restrict `uses:` to vetted actions: {sorted(ALLOWED_ACTIONS)}.",
        )
    if not SHA40_RE.match(ref):
        _add(
            violations,
            "CI-SEC-WF-003",
            rel,
            f"Job '{jid}' action '{uses}' is not pinned to a 40-char commit SHA",
            "Pin action to full 40-char hex commit SHA with `# vX.Y.Z` comment.",
        )

    if repo == "actions/checkout":
        if with_cfg.get("persist-credentials") is not False:
            _add(
                violations,
                "CI-SEC-WF-003",
                rel,
                f"Job '{jid}' actions/checkout missing `persist-credentials: false`",
                "Set `persist-credentials: false` on every actions/checkout step.",
            )
        if "pull_request.head" in str(with_cfg.get("ref", "")):
            _add(
                violations,
                "CI-SEC-WF-003",
                rel,
                f"Job '{jid}' actions/checkout checks out dynamic PR head ref",
                "Never checkout untrusted PR head ref in a workflow.",
            )
    elif repo == "actions/setup-python":
        if not with_cfg.get("python-version"):
            _add(
                violations,
                "CI-SEC-WF-003",
                rel,
                f"Job '{jid}' actions/setup-python missing explicit python-version",
                "Pin explicit python-version on actions/setup-python.",
            )
        if wf_name == "release.yml" and with_cfg.get("cache"):
            _add(
                violations,
                "CI-SEC-WF-005",
                rel,
                f"release.yml job '{jid}' enables cache on setup-python",
                "Disable all caching in release.yml (SEC4-13).",
            )
    elif repo == "actions/setup-node":
        node_ver = str(with_cfg.get("node-version", ""))
        if not re.match(r"^\d+\.\d+\.\d+$", node_ver):
            _add(
                violations,
                "CI-SEC-WF-003",
                rel,
                f"Job '{jid}' setup-node must pin exact X.Y.Z version, got {node_ver!r}",
                "Pin exact patch version (e.g. '22.23.1') on actions/setup-node.",
            )
    elif repo == "astral-sh/setup-uv":
        if not with_cfg.get("version"):
            _add(
                violations,
                "CI-SEC-WF-003",
                rel,
                f"Job '{jid}' setup-uv missing explicit version pin",
                "Pin explicit uv version on astral-sh/setup-uv.",
            )
        if wf_name == "release.yml" and with_cfg.get("enable-cache") is True:
            _add(
                violations,
                "CI-SEC-WF-005",
                rel,
                f"release.yml job '{jid}' enables setup-uv cache",
                "Set `enable-cache: false` in release.yml (SEC4-13).",
            )
    _check_cache_and_artifact_uses(rel, wf_name, jid, repo, with_cfg, step, violations)


def _check_cache_key_safety(
    rel: str, jid: str, label: str, key: str, violations: list[Violation]
) -> None:
    if "runner.os" not in key or "hashFiles(" not in key:
        _add(
            violations,
            "CI-SEC-WF-005",
            rel,
            f"Job '{jid}' {label} must include runner.os and hashFiles(...): {key!r}",
            "Key caches by runner.os + lockfile/manifest hashFiles(...).",
        )
    for bad in FORBIDDEN_CACHE_KEY_TOKENS:
        if bad in key:
            _add(
                violations,
                "CI-SEC-WF-005",
                rel,
                f"Job '{jid}' {label} contains volatile/high-cardinality token '{bad}'",
                "Remove volatile tokens from cache keys to prevent cache flooding.",
            )


def _check_cache_and_artifact_uses(
    rel: str,
    wf_name: str,
    jid: str,
    repo: str,
    with_cfg: dict[str, Any],
    step: dict[str, Any],
    violations: list[Violation],
) -> None:
    if repo.startswith("actions/cache"):
        if wf_name == "release.yml":
            _add(
                violations,
                "CI-SEC-WF-005",
                rel,
                f"release.yml job '{jid}' must not use {repo}",
                "Remove all caching from release.yml (SEC4-13).",
            )
            return
        _check_cache_key_safety(rel, jid, "cache key", str(with_cfg.get("key", "")), violations)
        path_val = str(with_cfg.get("path", "")).strip()
        for line in path_val.splitlines():
            p = line.strip()
            if p in FORBIDDEN_CACHE_PATHS:
                _add(
                    violations,
                    "CI-SEC-WF-005",
                    rel,
                    f"Job '{jid}' caches forbidden path {p!r}",
                    "Restrict cache paths to tool cache directories only.",
                )
        if with_cfg.get("restore-keys") and any(
            tok in path_val for tok in ("ms-playwright", "micromamba", ".venv", "apt")
        ):
            _add(
                violations,
                "CI-SEC-WF-005",
                rel,
                f"Job '{jid}' sets restore-keys on binary cache path {path_val!r}",
                "Use exact-key match only on executable/binary caches (SEC4-15).",
            )
        if repo == "actions/cache/save" and "refs/heads/main" not in str(step.get("if", "")):
            _add(
                violations,
                "CI-SEC-WF-005",
                rel,
                f"Job '{jid}' actions/cache/save must gate writes to refs/heads/main",
                "Gate actions/cache/save to push on refs/heads/main.",
            )
    elif repo == "mamba-org/setup-micromamba":
        if with_cfg.get("environment-file") != "environments/warpx-cpu.yml":
            _add(
                violations,
                "CI-SEC-WF-003",
                rel,
                f"Job '{jid}' setup-micromamba must use environments/warpx-cpu.yml",
                "Keep environments/warpx-cpu.yml as single pinned WarpX source of truth.",
            )
        if with_cfg.get("cache-environment"):
            _check_cache_key_safety(
                rel,
                jid,
                "cache-environment-key",
                str(with_cfg.get("cache-environment-key", "")),
                violations,
            )
        if with_cfg.get("cache-downloads"):
            _check_cache_key_safety(
                rel,
                jid,
                "cache-downloads-key",
                str(with_cfg.get("cache-downloads-key", "")),
                violations,
            )
    elif repo == "actions/upload-artifact":
        if with_cfg.get("if-no-files-found") != "error":
            _add(
                violations,
                "CI-SEC-WF-006",
                rel,
                f"Job '{jid}' upload-artifact missing `if-no-files-found: error`",
                "Set `if-no-files-found: error` on every actions/upload-artifact.",
            )
        ret = with_cfg.get("retention-days")
        name = str(with_cfg.get("name", ""))
        max_ret = 7 if ("coverage" in name or "junit" in name) else 30
        if not isinstance(ret, int) or ret < 1 or ret > max_ret:
            _add(
                violations,
                "CI-SEC-WF-006",
                rel,
                f"Job '{jid}' upload-artifact '{name}' retention-days={ret!r} must be 1..{max_ret}",
                f"Set bounded `retention-days` (<= {max_ret}) on upload-artifact.",
            )
        if any(bad in name for bad in ("head_ref", "pull_request.title", "actor")):
            _add(
                violations,
                "CI-SEC-WF-006",
                rel,
                f"Job '{jid}' upload-artifact name uses untrusted PR metadata: {name!r}",
                "Use only static text and trusted matrix keys in artifact names.",
            )
        up_path = str(with_cfg.get("path", "")).strip()
        if up_path in {".", "./", "/tmp", "/tmp/", "artifacts", "artifacts/", ".venv"}:
            _add(
                violations,
                "CI-SEC-WF-006",
                rel,
                f"Job '{jid}' upload-artifact path is too broad: {up_path!r}",
                "Upload only narrow explicit artifact files.",
            )
    elif repo == "actions/download-artifact":
        for bad_key in ("run-id", "github-token", "repository"):
            if bad_key in with_cfg:
                _add(
                    violations,
                    "CI-SEC-WF-006",
                    rel,
                    f"Job '{jid}' download-artifact sets forbidden cross-run key '{bad_key}'",
                    "Download artifacts only from the same workflow run (SEC4-18).",
                )
        dl_path = str(with_cfg.get("path", "")).strip()
        if not dl_path or dl_path in {".", "./"}:
            _add(
                violations,
                "CI-SEC-WF-006",
                rel,
                f"Job '{jid}' download-artifact must extract into isolated non-repo-root path",
                "Set `with.path: /tmp/coverage-artifacts` (never `.`).",
            )


def _check_run_block(
    rel: str, jid: str, idx: int, run_cmd: str, violations: list[Violation]
) -> None:
    if "${{" in run_cmd:
        _add(
            violations,
            "CI-SEC-WF-008",
            rel,
            f"Job '{jid}' step #{idx + 1} interpolates `${{{{` inside `run:` block",
            'Pass dynamic GitHub Actions expressions via step `env:` and quote as `"${VAR}"`.',
        )
    if "--skip-confirmation" in run_cmd:
        _add(
            violations,
            "CI-SEC-SI-001",
            rel,
            f"Job '{jid}' step #{idx + 1} uses forbidden `--skip-confirmation` flag",
            "Remove `--skip-confirmation` so independent PIC confirmation always executes.",
        )
    if re.search(r"(?:curl|wget)[^\n]*\|\s*(?:ba)?sh\b", run_cmd):
        _add(
            violations,
            "CI-SEC-WF-003",
            rel,
            f"Job '{jid}' step #{idx + 1} pipes remote download directly to shell",
            "Never use `curl | sh` or `wget | sh` in CI workflows.",
        )
    if re.search(
        r"(?:curl\s+[^\n]*(?:-k\b|--insecure)|--no-check-certificate"
        r"|UV_INSECURE_HOST|PIP_TRUSTED_HOST|NODE_TLS_REJECT_UNAUTHORIZED=0"
        r"|GIT_SSL_NO_VERIFY=true)",
        run_cmd,
    ):
        _add(
            violations,
            "CI-SEC-WF-003",
            rel,
            f"Job '{jid}' step #{idx + 1} disables TLS/certificate verification",
            "Remove all TLS/hash verification bypasses.",
        )
    if re.search(r"\bdpkg\s+-i\b", run_cmd):
        _add(
            violations,
            "CI-SEC-WF-005",
            rel,
            f"Job '{jid}' step #{idx + 1} runs unverified `dpkg -i`",
            "Use APT-verified `apt-get install` instead of `dpkg -i` (SEC4-15).",
        )
    if re.search(
        r"(?:\buvx\b|\buv\s+tool\s+run\b|\buv\s+pip\s+install\b|\buv\s+run\b[^\n]*--with\b"
        r"|(?:^|[\s;&|])(?:python3?\s+-m\s+)?pip\s+install\b)",
        run_cmd,
        re.MULTILINE,
    ):
        _add(
            violations,
            "CI-SEC-WF-004",
            rel,
            f"Job '{jid}' step #{idx + 1} uses unlocked package install (uvx/pip/uv --with)",
            "Declare dependencies in pyproject.toml + uv.lock and install via `uv sync --frozen`.",
        )
    for line in run_cmd.splitlines():
        if re.search(r"\buv\s+sync\b", line):
            if "--frozen" not in line and "--locked" not in line:
                _add(
                    violations,
                    "CI-SEC-WF-004",
                    rel,
                    f"Job '{jid}' step #{idx + 1} runs `uv sync` without `--frozen`/`--locked`",
                    "Always pass `--frozen` to every `uv sync` invocation.",
                )
            if re.search(r"(?:--upgrade\b|-U\b|--no-verify-hashes\b)", line):
                _add(
                    violations,
                    "CI-SEC-WF-004",
                    rel,
                    f"Job '{jid}' step #{idx + 1} uses forbidden unlocked flag on `uv sync`",
                    "Remove `--upgrade`, `-U`, and `--no-verify-hashes` from `uv sync`.",
                )
    if re.search(r"(?:\|\|\s*(?:true|:)\b|;\s*true\b|\bset\s+\+e\b)", run_cmd):
        _add(
            violations,
            "CI-SEC-WF-008",
            rel,
            f"Job '{jid}' step #{idx + 1} masks command failures (`|| true` / `set +e`)",
            "Remove error masking so every failure breaks CI loudly.",
        )


def _check_wf_concurrency(rel: str, doc: dict[str, Any], violations: list[Violation]) -> None:
    wf_name = Path(rel).name
    conc = doc.get("concurrency")
    if wf_name == "docs.yml":
        if not isinstance(conc, dict) or conc.get("cancel-in-progress") is not False:
            _add(
                violations,
                "CI-SEC-WF-008",
                rel,
                "docs.yml must set `concurrency.cancel-in-progress: false`",
                "Prevent aborting live GitHub Pages deployments.",
            )
    elif wf_name == "release.yml":
        if isinstance(conc, dict) and conc.get("cancel-in-progress") is True:
            _add(
                violations,
                "CI-SEC-WF-008",
                rel,
                "release.yml must not set `cancel-in-progress: true`",
                "Do not cancel in-flight release runs.",
            )
    elif wf_name == "ci.yml" and isinstance(conc, dict) and conc.get("cancel-in-progress") is True:
        _add(
            violations,
            "CI-SEC-WF-008",
            rel,
            "ci.yml concurrency must not unconditionally set `cancel-in-progress: true`",
            "Gate cancellation strictly to PRs: `${{ github.event_name == 'pull_request' }}`.",
        )


def _check_ci_ruleset_and_gate(
    rel: str, ci_doc: dict[str, Any], violations: list[Violation]
) -> None:
    jobs = ci_doc.get("jobs") if isinstance(ci_doc.get("jobs"), dict) else {}
    effective_names = {
        (job.get("name") or jid) for jid, job in jobs.items() if isinstance(job, dict)
    }
    missing_ctx = sorted(REQUIRED_RULESET_CONTEXTS - effective_names)
    if missing_ctx:
        _add(
            violations,
            "CI-SEC-WF-007",
            rel,
            f"Missing required GitHub ruleset #25142472 check context(s): {missing_ctx}",
            "Keep exact job IDs (without renaming `name:`) for required checks.",
        )
    for req_id in sorted(REQUIRED_RULESET_CONTEXTS):
        job = jobs.get(req_id)
        if not isinstance(job, dict):
            continue
        if isinstance(job.get("strategy"), dict) and "matrix" in job["strategy"]:
            _add(
                violations,
                "CI-SEC-WF-007",
                rel,
                f"Required ruleset job '{req_id}' must not declare strategy.matrix",
                "Remove strategy.matrix from required ruleset check jobs.",
            )
        if req_id in {"documentation", "warpx-instrument"} and job.get("if") is not None:
            _add(
                violations,
                "CI-SEC-WF-007",
                rel,
                f"Required ruleset job '{req_id}' must not set `if:` "
                "(skipped checks pass rulesets)",
                "Remove conditional `if:` from required ruleset jobs.",
            )

    gate = jobs.get("deterministic-core")
    if not isinstance(gate, dict):
        return
    if "always()" not in str(gate.get("if", "")):
        _add(
            violations,
            "CI-SEC-WF-007",
            rel,
            "deterministic-core gate job must set `if: always()`",
            "Add `if: always()` so upstream failures cannot turn into a skipped-pass bypass.",
        )
    raw_needs = gate.get("needs")
    needs_list = [raw_needs] if isinstance(raw_needs, str) else list(raw_needs or [])
    needs_set = set(needs_list)
    # Build transitive reachability from deterministic-core.needs
    reachable = set(needs_set)
    queue = list(needs_set)
    while queue:
        cur = queue.pop()
        cur_job = jobs.get(cur)
        if isinstance(cur_job, dict):
            sub_needs = cur_job.get("needs")
            sub_list = [sub_needs] if isinstance(sub_needs, str) else list(sub_needs or [])
            for dep in sub_list:
                if dep not in reachable:
                    reachable.add(dep)
                    queue.append(dep)
    for jid in jobs:
        if jid in REQUIRED_RULESET_CONTEXTS or jid in UNALLOWED_CI_ROOT_JOBS:
            continue
        if jid not in reachable:
            _add(
                violations,
                "CI-SEC-WF-007",
                rel,
                f"Job '{jid}' is not gated by deterministic-core.needs",
                f"Add '{jid}' to deterministic-core.needs so failures block merge.",
            )
    gate_steps = gate.get("steps") or []
    gate_yaml_text = yaml.safe_dump(gate_steps)
    gate_run = _job_run_text(gate)
    for dep in sorted(needs_set):
        if f"needs.{dep}.result" not in gate_yaml_text:
            _add(
                violations,
                "CI-SEC-WF-007",
                rel,
                f"deterministic-core gate does not inspect `needs.{dep}.result`",
                f"Pass `needs.{dep}.result` via env: and require `== 'success'`.",
            )
    if '"success"' not in gate_run and "'success'" not in gate_run:
        _add(
            violations,
            "CI-SEC-WF-007",
            rel,
            "deterministic-core gate must positively require result == 'success'",
            "Check each upstream result positively against 'success' "
            "(reject failure/cancelled/skipped).",
        )
    if (
        "coverage combine" not in gate_run
        or "is_symlink()" not in gate_run
        or "coverage report" not in gate_run
    ):
        _add(
            violations,
            "CI-SEC-WF-006",
            rel,
            "deterministic-core gate must verify regular non-symlink coverage files "
            "and run coverage combine + report",
            "Preserve hardened 7-file pre-combine verification and coverage combine/report.",
        )
    integ = jobs.get("deterministic-core-integration")
    integ_run = _normalize_ws(_job_run_text(integ)) if isinstance(integ, dict) else ""
    if "scripts/check_ci_rules.py" not in integ_run:
        _add(
            violations,
            "CI-SEC-WF-007",
            rel,
            "Self-reference failure: ci.yml deterministic-core-integration "
            "does not invoke scripts/check_ci_rules.py",
            "Keep `uv run --no-sync python scripts/check_ci_rules.py --verify-pytest-collect` "
            "in deterministic-core-integration.",
        )


def check_workflow_security_rules(root: Path) -> list[Violation]:
    violations: list[Violation] = []
    workflows = _iter_workflows(root)
    if not workflows:
        _add(
            violations,
            "CI-SEC-WF-001",
            ".github/workflows",
            "No GitHub Actions workflows found under .github/workflows",
            "Ensure ci.yml, docs.yml, and release.yml exist.",
        )
        return violations

    for rel, doc, raw in workflows:
        _check_wf_permissions_and_triggers(rel, doc, raw, violations)
        _check_wf_actions_and_uv(rel, doc, violations)
        _check_wf_concurrency(rel, doc, violations)
        if Path(rel).name == "ci.yml":
            _check_ci_ruleset_and_gate(rel, doc, violations)
            jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
            tjob = jobs.get("deterministic-core-tests")
            if isinstance(tjob, dict):
                trun = _job_run_text(tjob)
                if "--cov=conjecture_solver" not in trun:
                    _add(
                        violations,
                        "CI-SEC-WF-006",
                        rel,
                        "deterministic-core-tests missing `--cov=conjecture_solver`",
                        "Preserve coverage collection across every test shard.",
                    )
                if "COVERAGE_FILE" not in yaml.safe_dump(tjob.get("steps") or []):
                    _add(
                        violations,
                        "CI-SEC-WF-006",
                        rel,
                        "deterministic-core-tests missing unique per-shard COVERAGE_FILE",
                        "Set unique `COVERAGE_FILE: "
                        ".coverage.shard-${{ matrix.pool }}-${{ matrix.index }}`.",
                    )

    pyproject_path = root / "pyproject.toml"
    if pyproject_path.is_file():
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        excludes = set(
            data.get("tool", {})
            .get("hatch", {})
            .get("build", {})
            .get("targets", {})
            .get("sdist", {})
            .get("exclude", [])
        )
        for req in ("/.private/**", "**/.env", "/.venv/**", "/.runtime/**", "/.coverage*"):
            if req not in excludes:
                _add(
                    violations,
                    "CI-SEC-WF-004",
                    "pyproject.toml",
                    f"sdist exclude missing required secret/runtime pattern {req!r}",
                    "Keep all private/runtime exclusions in "
                    "[tool.hatch.build.targets.sdist].exclude.",
                )
        if not any("sqlite3" in pat for pat in excludes):
            _add(
                violations,
                "CI-SEC-WF-004",
                "pyproject.toml",
                "sdist exclude missing sqlite3 pattern",
                "Keep **/*.sqlite3* exclusions in sdist target.",
            )

    pkg_script = root / "scripts/package_workspace.py"
    if pkg_script.is_file():
        ptxt = pkg_script.read_text(encoding="utf-8")
        for tok in (
            "FORBIDDEN",
            ".private",
            ".runtime",
            ".venv",
            ".env",
            "is_symlink",
            "SHA256SUMS",
        ):
            if tok not in ptxt:
                _add(
                    violations,
                    "CI-SEC-WF-004",
                    "scripts/package_workspace.py",
                    f"package_workspace.py missing required packaging guard {tok!r}",
                    "Restore forbidden-tree, symlink, and SHA256SUMS checks.",
                )
    inst_sh = root / "scripts/install-workspace.sh"
    if inst_sh.is_file() and "sha256sum --check" not in inst_sh.read_text(encoding="utf-8"):
        _add(
            violations,
            "CI-SEC-WF-004",
            "scripts/install-workspace.sh",
            "install-workspace.sh missing `sha256sum --check`",
            "Verify tarball SHA256SUMS before extracting release workspace.",
        )
    return violations


def _check_linux_sandbox_job(
    rel: str, jid: str, job: dict[str, Any], violations: list[Violation], *, require_egl: bool
) -> None:
    if job.get("container") is not None:
        _add(
            violations,
            "CI-SEC-SBX-001",
            rel,
            f"Linux sandbox job '{jid}' declares `container:` (risks root euid==0)",
            "Run sandboxed Linux jobs directly on GitHub-hosted ubuntu runners.",
        )
    steps = [s for s in (job.get("steps") or []) if isinstance(s, dict)]
    full_run = _normalize_ws(_job_run_text(job))
    for req in (
        "bubblewrap",
        "kernel.unprivileged_userns_clone=1",
        "kernel.apparmor_restrict_unprivileged_userns=0",
    ):
        if req not in full_run:
            _add(
                violations,
                "CI-SEC-SBX-001",
                rel,
                f"Job '{jid}' missing required sandbox runtime setup '{req}'",
                "Ensure bubblewrap and both userns sysctls run on every Linux sandbox job.",
            )
    probe_idx: int | None = None
    test_idx: int | None = None
    for idx, step in enumerate(steps):
        rcmd = _normalize_ws(str(step.get("run", "")))
        if (
            "bwrap" in rcmd
            and "--unshare-all" in rcmd
            and "--die-with-parent" in rcmd
            and "/usr/bin/true" in rcmd
        ):
            probe_idx = idx if probe_idx is None else probe_idx
        if any(
            k in rcmd
            for k in ("ci_shard.py run", "pytest", "package_workspace.py", "qualify_warpx.py")
        ):
            test_idx = idx if test_idx is None else test_idx
    if probe_idx is None:
        _add(
            violations,
            "CI-SEC-SBX-001",
            rel,
            f"Job '{jid}' missing fail-closed "
            "`bwrap --unshare-all --die-with-parent ... /usr/bin/true` smoke probe",
            "Add fail-closed bwrap smoke probe before running tests or integration checks.",
        )
    elif test_idx is not None and probe_idx > test_idx:
        _add(
            violations,
            "CI-SEC-SBX-001",
            rel,
            f"Job '{jid}' runs bwrap smoke probe AFTER test/integration execution",
            "Run fail-closed bwrap smoke probe before tests or integration checks.",
        )
    if require_egl:
        for pkg in (
            "libegl1",
            "libegl-mesa0",
            "libgl1-mesa-dri",
            "fontconfig",
            "fonts-dejavu-core",
        ):
            if pkg not in full_run:
                _add(
                    violations,
                    "CI-SEC-SBX-001",
                    rel,
                    f"Test shard job '{jid}' missing EGL/font package '{pkg}'",
                    "Keep guarded EGL/font installation for shards needing headless PyVista/EGL.",
                )
        if re.search(
            r"(?:pytest|ci_shard\.py\s+run)\b[^\n]*(?:\s-k\s|\s--ignore\b|\s--deselect\b|\s-m\s)",
            full_run,
        ):
            _add(
                violations,
                "CI-SEC-SBX-001",
                rel,
                f"Test shard job '{jid}' filters/deselects pytest tests "
                "(-k/--ignore/--deselect/-m)",
                "Run 100% of assigned shard tests without exclusion filters.",
            )


def _check_isolation_primitives_source(root: Path, violations: list[Violation]) -> None:
    def _class_default(rel: str, cls_name: str, field: str) -> Any:
        tree, _ = _parse_ast(root / rel)
        if tree is None:
            return None
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for item in node.body:
                    if (
                        isinstance(item, ast.AnnAssign)
                        and isinstance(item.target, ast.Name)
                        and item.target.id == field
                        and isinstance(item.value, ast.Constant)
                    ):
                        return item.value.value
                    if isinstance(item, ast.Assign):
                        for tgt in item.targets:
                            if (
                                isinstance(tgt, ast.Name)
                                and tgt.id == field
                                and isinstance(item.value, ast.Constant)
                            ):
                                return item.value.value
        return None

    for rel, cls_name in (
        ("src/conjecture_solver/mvp_agent.py", "MVPAgentConfig"),
        ("src/conjecture_solver/worker_protocol.py", "WorkerConfig"),
    ):
        if (root / rel).is_file() and _class_default(
            rel, cls_name, "execution_backend"
        ) != "bubblewrap":
            _add(
                violations,
                "CI-SEC-SBX-003",
                rel,
                f"{cls_name}.execution_backend default is not 'bubblewrap'",
                "Keep 'bubblewrap' as the fail-closed default execution backend (S1-05).",
            )

    required_source_tokens: dict[str, tuple[str, ...]] = {
        "src/conjecture_solver/mvp_agent.py": (
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
        ),
        "src/conjecture_solver/worker_protocol.py": (
            "validate_artifact_receipt",
            "safe_relative",
            "distinct_files",
        ),
        "src/conjecture_solver/process_runner.py": ("prctl", "geteuid", "start_new_session"),
        "src/conjecture_solver/public/confinement.py": ("landlock_abi", "syscall_policy"),
        "src/conjecture_solver/public/lab_child.py": ("setgroups", "setuid", "confine"),
        "src/conjecture_solver/public/lab_broker.py": ("SO_PEERCRED", "stop_uid", "st_nlink"),
        "src/conjecture_solver/execution_pool.py": ("O_NOFOLLOW", "SIMJECTURE_SSH_PASSWORD"),
        "src/conjecture_solver/campaign_jobs.py": ("O_NOFOLLOW",),
        "src/conjecture_solver/research_helper_runtime.py": ("O_NOFOLLOW",),
        "src/conjecture_solver/writing_engine.py": (
            "-no-shell-escape",
            "--untrusted",
            "-dSAFER",
            "shell_escape",
            "_word_diff_html",
            "html.escape",
        ),
        "src/conjecture_solver/windows_runtime.py": (
            "0x2000",
            "AssignProcessToJobObject",
            "QueryInformationJobObject",
            "QueryFullProcessImageNameW",
            "GetProcessTimes",
            '"-I"',
            '"-B"',
            "followlinks",
        ),
    }
    for rel, tokens in required_source_tokens.items():
        fpath = root / rel
        if not fpath.is_file():
            continue
        text = fpath.read_text(encoding="utf-8")
        for tok in tokens:
            if tok not in text:
                _add(
                    violations,
                    "CI-SEC-SBX-003",
                    rel,
                    f"Isolation primitive token {tok!r} missing from {rel}",
                    "Restore removed sandbox/confinement/isolation primitive.",
                )


def check_sandbox_and_windows_rules(root: Path) -> list[Violation]:
    violations: list[Violation] = []
    ci_path = root / ".github/workflows/ci.yml"
    if ci_path.is_file():
        ci_doc, _ = _load_workflow(ci_path)
        jobs = ci_doc.get("jobs") if isinstance(ci_doc.get("jobs"), dict) else {}
        for jid, req_egl in (
            ("deterministic-core-tests", True),
            ("deterministic-core-integration", False),
            ("warpx-instrument", False),
        ):
            job = jobs.get(jid)
            if isinstance(job, dict):
                _check_linux_sandbox_job(
                    ".github/workflows/ci.yml", jid, job, violations, require_egl=req_egl
                )
        win = jobs.get("windows-application-boundary")
        if not isinstance(win, dict):
            _add(
                violations,
                "CI-SEC-SBX-002",
                ".github/workflows/ci.yml",
                "Missing required `windows-application-boundary` job (S1-24)",
                "Restore windows-application-boundary job on windows-latest (Python 3.9 & 3.12).",
            )
        else:
            if win.get("runs-on") != "windows-latest":
                _add(
                    violations,
                    "CI-SEC-SBX-002",
                    ".github/workflows/ci.yml",
                    f"windows-application-boundary must run on windows-latest, "
                    f"got {win.get('runs-on')!r}",
                    "Set `runs-on: windows-latest` on windows-application-boundary.",
                )
            py_vers = {
                str(v)
                for v in (
                    ((win.get("strategy") or {}).get("matrix") or {}).get("python-version") or []
                )
            }
            for req_v in ("3.9", "3.12"):
                if req_v not in py_vers:
                    _add(
                        violations,
                        "CI-SEC-SBX-002",
                        ".github/workflows/ci.yml",
                        f"windows-application-boundary matrix missing Python {req_v}",
                        "Keep both Python '3.9' and '3.12' in windows-application-boundary matrix.",
                    )
            wrun = _normalize_ws(_job_run_text(win))
            for cmd in (
                "python scripts/check_cst_windows.py",
                "python scripts/check_cst_windows.py --runner src/conjecture_solver/cst_windows.py",
            ):
                if cmd not in wrun:
                    _add(
                        violations,
                        "CI-SEC-SBX-002",
                        ".github/workflows/ci.yml",
                        f"windows-application-boundary missing command: {cmd}",
                        "Run both shared and legacy CST Windows boundary checks.",
                    )

    rel_path = root / ".github/workflows/release.yml"
    if rel_path.is_file():
        rel_doc, _ = _load_workflow(rel_path)
        rjobs = rel_doc.get("jobs") if isinstance(rel_doc.get("jobs"), dict) else {}
        for jid, req_egl in (("release-tests", True), ("publish-pypi", False)):
            job = rjobs.get(jid)
            if isinstance(job, dict):
                _check_linux_sandbox_job(
                    ".github/workflows/release.yml", jid, job, violations, require_egl=req_egl
                )

    cst_path = root / "scripts/check_cst_windows.py"
    if cst_path.is_file():
        tree, _ = _parse_ast(cst_path)
        methods: set[str] = set()
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name == "NativeSupervisorTests":
                    methods = {n.name for n in node.body if isinstance(n, ast.FunctionDef)}
        missing_m = sorted(set(NATIVE_SUPERVISOR_TESTS) - methods)
        if missing_m:
            _add(
                violations,
                "CI-SEC-SBX-002",
                "scripts/check_cst_windows.py",
                f"NativeSupervisorTests missing required test method(s): {missing_m}",
                "Keep all 14 Windows process-boundary tests in scripts/check_cst_windows.py.",
            )
    _check_isolation_primitives_source(root, violations)
    return violations


def _extract_module_literal(tree: ast.Module, name: str) -> Any:
    for node in tree.body:
        val_node: ast.AST | None = None
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == name:
                    val_node = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            val_node = node.value
        if val_node is None:
            continue
        if (
            isinstance(val_node, ast.Call)
            and isinstance(val_node.func, ast.Name)
            and val_node.func.id in {"frozenset", "set"}
            and len(val_node.args) == 1
        ):
            try:
                return set(ast.literal_eval(val_node.args[0]))
            except (ValueError, SyntaxError):
                return None
        try:
            return ast.literal_eval(val_node)
        except (ValueError, SyntaxError):
            return None
    return None


def _check_csp_dict(rel: str, label: str, headers: Any, violations: list[Violation]) -> None:
    if not isinstance(headers, dict):
        _add(
            violations,
            "CI-SEC-WEB-002",
            rel,
            f"Missing or non-literal {label} dict",
            f"Preserve static {label} security header mapping.",
        )
        return
    csp = str(headers.get("Content-Security-Policy", ""))
    for directive in (
        "script-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
    ):
        if directive not in csp:
            _add(
                violations,
                "CI-SEC-WEB-002",
                rel,
                f"{label} CSP missing required directive {directive!r}",
                "Keep strict zero-inline-script CSP directives intact (SEC2-15).",
            )
    script_match = re.search(r"script-src\s+([^;]+)", csp)
    if script_match and any(
        bad in script_match.group(1) for bad in ("'unsafe-inline'", "'unsafe-eval'", "*")
    ):
        _add(
            violations,
            "CI-SEC-WEB-002",
            rel,
            f"{label} script-src weakens XSS protection: {script_match.group(0)!r}",
            "Keep `script-src 'self'` with zero unsafe-inline/unsafe-eval.",
        )
    for hdr, expected in (
        ("X-Content-Type-Options", "nosniff"),
        ("X-Frame-Options", "DENY"),
        ("Referrer-Policy", "no-referrer"),
    ):
        if headers.get(hdr) != expected:
            _add(
                violations,
                "CI-SEC-WEB-002",
                rel,
                f"{label}[{hdr!r}] must be {expected!r}, got {headers.get(hdr)!r}",
                f"Restore {hdr}: {expected} in {label}.",
            )


class _StaticHTMLScanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_script = False
        self.script_has_src = False
        self.script_line = 0
        self.inline_scripts: list[int] = []
        self.event_attrs: list[tuple[int, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self.getpos()[0]
        lower_tag = tag.lower()
        attr_map = {k.lower(): v for k, v in attrs}
        for key in attr_map:
            if key.startswith("on"):
                self.event_attrs.append((line, lower_tag, key))
        if lower_tag == "script":
            self.in_script = True
            self.script_line = line
            self.script_has_src = bool(attr_map.get("src"))
            if not self.script_has_src:
                self.inline_scripts.append(line)

    def handle_data(self, data: str) -> None:
        if self.in_script and self.script_has_src and data.strip():
            self.inline_scripts.append(self.script_line)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self.in_script = False
            self.script_has_src = False


def _check_frontend_html_js(root: Path, violations: list[Violation]) -> None:
    static_roots = (
        root / "src/conjecture_solver/web/static",
        root / "src/conjecture_solver/public/static",
    )
    for base in static_roots:
        if not base.is_dir():
            continue
        for html_path in sorted(base.rglob("*.html")):
            if "vendor" in html_path.parts:
                continue
            rel = html_path.relative_to(root).as_posix()
            scanner = _StaticHTMLScanner()
            scanner.feed(html_path.read_text(encoding="utf-8"))
            for ln in scanner.inline_scripts:
                _add(
                    violations,
                    "CI-SEC-WEB-003",
                    rel,
                    f"Inline <script> detected at line {ln} (violates script-src 'self')",
                    "Move scripts to external /assets/*.js files.",
                    line=ln,
                )
            for ln, tag, attr in scanner.event_attrs:
                _add(
                    violations,
                    "CI-SEC-WEB-003",
                    rel,
                    f"Inline event attribute {attr!r} on <{tag}> at line {ln}",
                    "Bind event listeners via addEventListener in external JS.",
                    line=ln,
                )
        for js_path in sorted(base.rglob("*.js")):
            if "vendor" in js_path.parts:
                continue
            rel = js_path.relative_to(root).as_posix()
            text = js_path.read_text(encoding="utf-8")
            lines = text.splitlines()
            for lineno, line in enumerate(lines, 1):
                stripped = line.strip()
                if stripped.startswith("//"):
                    continue
                if re.search(
                    r"(?:\.\s*(?:outerHTML|insertAdjacentHTML)\b|\bdocument\.write(?:ln)?\s*\("
                    r"|\beval\s*\(|\bnew\s+Function\s*\(|\.srcdoc\s*=|['\"`]javascript:)",
                    line,
                ):
                    _add(
                        violations,
                        "CI-SEC-WEB-003",
                        rel,
                        f"Forbidden DOM XSS / code-execution sink at line {lineno}",
                        "Use safe DOM APIs (textContent/createElement) or DOMPurify.sanitize.",
                        line=lineno,
                    )
            for match in re.finditer(r"\.innerHTML\s*=\s*", text):
                lineno = text.count("\n", 0, match.start()) + 1
                if js_path.name in {"workspace-study-live.js", "workspace-refs.js"}:
                    _add(
                        violations,
                        "CI-SEC-WEB-003",
                        rel,
                        f"Unauthorized innerHTML sink in {js_path.name}:{lineno}",
                        "Use DOMPurify RETURN_DOM_FRAGMENT or safe DOM nodes.",
                        line=lineno,
                    )
                    continue
                tail = text[match.end() :]
                if tail.startswith(("safeHtml(", "DOMPurify.sanitize(")):
                    continue
                if tail.startswith("`"):
                    end_tick = tail.find("`", 1)
                    literal = tail[1:end_tick] if end_tick != -1 else tail[1:]
                    if "${" not in literal:
                        continue
                elif re.match(r"""^'(?:\\.|[^'\\])*'\s*;?""", tail) or re.match(
                    r"""^"(?:\\.|[^"\\])*"\s*;?""", tail
                ):
                    continue
                _add(
                    violations,
                    "CI-SEC-WEB-003",
                    rel,
                    f"Unsafe dynamic innerHTML assignment at line {lineno}",
                    "Sanitize via safeHtml()/DOMPurify.sanitize() or use textContent.",
                    line=lineno,
                )

    for rel, required in (
        (
            "src/conjecture_solver/web/static/markdown.js",
            (
                "DOMPurify.sanitize",
                "SANITIZE_NAMED_PROPS",
                "trust: false",
                "FORBID_ATTR",
                "FORBID_TAGS",
                "http:",
                "https:",
                "mailto:",
            ),
        ),
        (
            "src/conjecture_solver/web/static/workspace-study-live.js",
            ("DOMPurify.sanitize", "RETURN_DOM_FRAGMENT", "FORBID_TAGS", "FORBID_ATTR"),
        ),
    ):
        p = root / rel
        if p.is_file():
            txt = p.read_text(encoding="utf-8")
            for tok in required:
                if tok not in txt:
                    _add(
                        violations,
                        "CI-SEC-WEB-003",
                        rel,
                        f"Missing sanitization guardrail {tok!r} in {rel}",
                        "Keep DOMPurify/KaTeX sanitization options intact (SEC2-18).",
                    )


def _check_web_source_guards(root: Path, violations: list[Violation]) -> None:
    web_srv = root / "src/conjecture_solver/web/server.py"
    if web_srv.is_file():
        tree, text = _parse_ast(web_srv)
        if tree is not None:
            _check_csp_dict(
                "src/conjecture_solver/web/server.py",
                "SECURITY_HEADERS",
                _extract_module_literal(tree, "SECURITY_HEADERS"),
                violations,
            )
            art = _extract_module_literal(tree, "ARTIFACT_SECURITY_HEADERS")
            if not isinstance(art, dict) or not all(
                tok in str(art.get("Content-Security-Policy", ""))
                for tok in ("default-src 'none'", "script-src 'none'", "sandbox")
            ):
                _add(
                    violations,
                    "CI-SEC-WEB-002",
                    "src/conjecture_solver/web/server.py",
                    "ARTIFACT_SECURITY_HEADERS missing sandboxed default-src/script-src 'none' CSP",
                    "Preserve ARTIFACT_SECURITY_HEADERS sandbox CSP (SEC2-16).",
                )
            danger = _extract_module_literal(tree, "DANGEROUS_INLINE_SUFFIXES")
            if (
                not isinstance(danger, set)
                or not {".htm", ".html", ".js", ".mjs", ".xhtml", ".xml"} <= danger
            ):
                _add(
                    violations,
                    "CI-SEC-WEB-002",
                    "src/conjecture_solver/web/server.py",
                    "DANGEROUS_INLINE_SUFFIXES missing required dangerous extensions",
                    "Force Content-Disposition: attachment for HTML/JS/XML artifacts.",
                )
        for tok in (
            "_validate_loopback",
            "token_urlsafe(32)",
            "_authorize_mutation",
            "_require_mutations",
            "compare_digest",
            "application/json",
            "STUDY_ROOT_PREFIX",
            "_handle_study_writing_get",
            "is_visible_study_file",
            "MAX_REQUEST_BYTES",
        ):
            if tok not in text:
                _add(
                    violations,
                    "CI-SEC-WEB-001",
                    "src/conjecture_solver/web/server.py",
                    f"Missing local web security guard {tok!r}",
                    "Keep loopback, token, CSRF, read-only, and study: RO guards intact.",
                )

    pub_srv = root / "src/conjecture_solver/public/server.py"
    if pub_srv.is_file():
        tree, text = _parse_ast(pub_srv)
        if tree is not None:
            _check_csp_dict(
                "src/conjecture_solver/public/server.py",
                "HEADERS",
                _extract_module_literal(tree, "HEADERS"),
                violations,
            )
        for tok in (
            "docs_url=None",
            "redoc_url=None",
            "openapi_url=None",
            "is_loopback",
            "proxy_headers=False",
            "0o600",
            "httponly=True",
            "cf-connecting-ip",
            "default-src 'none'; sandbox",
            "PermissionError",
        ):
            if tok not in text:
                _add(
                    violations,
                    "CI-SEC-WEB-001",
                    "src/conjecture_solver/public/server.py",
                    f"Missing hosted gateway security guard {tok!r}",
                    "Keep hosted OpenAPI disabled, UDS 0600, cookies, CSRF, and 403 guards.",
                )

    for rel, tokens in (
        (
            "src/conjecture_solver/web/application.py",
            ("_require_mutations", "_reject_symlink_path", "contained_path", "sync_cli_studies"),
        ),
        ("src/conjecture_solver/web/workspace.py", ("private_json", "O_EXCL", "0o600", "save_api")),
        (
            "src/conjecture_solver/linked_folders.py",
            ("study_roots_for_conversation", 'mode="ro"', "build_in_place=False", "is_symlink"),
        ),
        (
            "src/conjecture_solver/web/file_viewer.py",
            ("is_visible_study_file", "resolve_safe_file", "is_symlink"),
        ),
        ("src/conjecture_solver/web/writing_api.py", ("_require_writable", "status=403")),
        ("src/conjecture_solver/conversation_refs.py", ("promote_referenced_artifact", '!= "rw"')),
        (
            "src/conjecture_solver/public/workspace.py",
            ("HostedWorkspace", "PermissionError", "github_id"),
        ),
        (
            "src/conjecture_solver/public/oauth.py",
            ("S256", "SO_PEERCRED", "0o600", "compare_digest"),
        ),
        ("src/conjecture_solver/public/organization.py", ("require_member", "PermissionError")),
    ):
        p = root / rel
        if not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8")
        for tok in tokens:
            if tok not in txt:
                _add(
                    violations,
                    "CI-SEC-WEB-001",
                    rel,
                    f"Missing web/study security guard {tok!r} in {rel}",
                    "Keep auth, 403, read-only study:, and symlink containment guards intact.",
                )


def _fixture_scope(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Call):
            cname = _call_name(dec)
            if cname in {"pytest.fixture", "fixture"}:
                for kw in dec.keywords:
                    if (
                        kw.arg == "scope"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        return kw.value.value
                if (
                    dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and isinstance(dec.args[0].value, str)
                ):
                    return dec.args[0].value
                return "function"
        elif (
            isinstance(dec, ast.Attribute)
            and dec.attr == "fixture"
            or isinstance(dec, ast.Name)
            and dec.id == "fixture"
        ):
            return "function"
    return None


def _check_conftest_browser_isolation(root: Path, violations: list[Violation]) -> None:
    conftest = root / "tests/conftest.py"
    if not conftest.is_file():
        _add(
            violations,
            "CI-SEC-WEB-004",
            "tests/conftest.py",
            "Missing tests/conftest.py session Chromium & isolation fixtures",
            "Restore tests/conftest.py with isolated function-scoped browser contexts.",
        )
        return
    tree, text = _parse_ast(conftest)
    if tree is None:
        return
    funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    cb = funcs.get("chromium_browser")
    if cb is None or _fixture_scope(cb) != "session":
        _add(
            violations,
            "CI-SEC-WEB-004",
            "tests/conftest.py",
            "tests/conftest.py must define session-scoped `chromium_browser` fixture",
            "Keep `@pytest.fixture(scope='session') def chromium_browser()`.",
        )
    else:
        cb_src = ast.unparse(cb)
        if 'os.environ.get("CI")' not in cb_src and "os.environ.get('CI')" not in cb_src:
            _add(
                violations,
                "CI-SEC-WEB-004",
                "tests/conftest.py",
                "chromium_browser must fail closed when CI env is set (SEC2-29)",
                "Check `os.environ.get('CI')` and raise RuntimeError if Chromium is missing.",
            )
        if "RuntimeError" not in cb_src:
            _add(
                violations,
                "CI-SEC-WEB-004",
                "tests/conftest.py",
                "chromium_browser must raise RuntimeError (not pytest.skip) "
                "when Chromium is missing in CI",
                "Raise RuntimeError under CI=true when Playwright Chromium is absent.",
            )
    for fname in ("browser_context", "make_context", "page_expect"):
        fn = funcs.get(fname)
        if fn is None or _fixture_scope(fn) != "function":
            _add(
                violations,
                "CI-SEC-WEB-004",
                "tests/conftest.py",
                f"tests/conftest.py must define function-scoped `{fname}` fixture",
                f"Keep `{fname}` function-scoped so BrowserContext is never shared across tests.",
            )
            continue
        has_new_ctx = any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "new_context"
            for n in ast.walk(fn)
        )
        has_finally_close = any(
            isinstance(n, ast.Try)
            and any(
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == "close"
                for stmt in n.finalbody
                for sub in ast.walk(stmt)
            )
            for n in ast.walk(fn)
        )
        if not has_new_ctx or not has_finally_close:
            _add(
                violations,
                "CI-SEC-WEB-004",
                "tests/conftest.py",
                f"Fixture `{fname}` must call `.new_context()` and `.close()` inside `finally:`",
                "Guarantee isolated BrowserContext creation and unconditional "
                "teardown (SEC2-24/27).",
            )
        if fname in {"browser_context", "page_expect"} and "pageerror" not in ast.unparse(fn):
            _add(
                violations,
                "CI-SEC-WEB-004",
                "tests/conftest.py",
                f"Fixture `{fname}` missing per-test `pageerror` capture",
                "Attach per-test `pageerror` listener and assert zero uncaught page errors.",
            )
    for flag in FORBIDDEN_CHROMIUM_FLAGS:
        if flag in text:
            _add(
                violations,
                "CI-SEC-WEB-004",
                "tests/conftest.py",
                f"Forbidden security-weakening Chromium flag {flag!r} in tests/conftest.py",
                "Remove security-weakening Chromium launch flags (SEC2-26).",
            )


def _check_test_files_browser_isolation(
    root: Path, test_files: list[str], violations: list[Violation]
) -> None:
    targets = ["tests/conftest.py", *test_files]
    forbidden_scoped_attrs = {
        "new_context",
        "new_page",
        "add_cookies",
        "route",
        "set_extra_http_headers",
    }
    for rel in targets:
        path = root / rel
        text, _ = _read_text_cached(path)
        if text is None or not _BROWSER_ISO_RE.search(text):
            continue
        tree, _ = _parse_ast(path)
        if tree is None:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = _fixture_scope(node)
                if scope in {"session", "package", "module", "class"}:
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                            if sub.func.attr in forbidden_scoped_attrs:
                                _add(
                                    violations,
                                    "CI-SEC-WEB-004",
                                    rel,
                                    f"Non-function fixture '{node.name}' "
                                    f"(scope={scope!r}) calls .{sub.func.attr}()",
                                    "Never share BrowserContext/Page/cookies/routes "
                                    "across tests (SEC2-24).",
                                    line=sub.lineno,
                                )
                            elif (
                                sub.func.attr == "on"
                                and sub.args
                                and isinstance(sub.args[0], ast.Constant)
                                and sub.args[0].value == "page"
                            ):
                                _add(
                                    violations,
                                    "CI-SEC-WEB-004",
                                    rel,
                                    f"Non-function fixture '{node.name}' "
                                    "attaches `.on('page', ...)` listener",
                                    "Attach pageerror listeners only inside "
                                    "function-scoped fixtures (SEC2-27).",
                                    line=sub.lineno,
                                )
        if not any(
            tok in text
            for tok in (".contexts", "launch_persistent_context", ".launch(", "create_server")
        ):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript):
                if isinstance(node.value, ast.Attribute) and node.value.attr == "contexts":
                    _add(
                        violations,
                        "CI-SEC-WEB-004",
                        rel,
                        "Forbidden `.contexts[...]` reuse detected",
                        "Create a fresh context via `browser.new_context()` per test (SEC2-24).",
                        line=node.lineno,
                    )
            elif isinstance(node, ast.Call):
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "launch_persistent_context"
                ):
                    _add(
                        violations,
                        "CI-SEC-WEB-004",
                        rel,
                        "Forbidden `launch_persistent_context()` call detected",
                        "Use ephemeral `browser.new_context()` instead of "
                        "persistent profiles (SEC2-25).",
                        line=node.lineno,
                    )
                if isinstance(node.func, ast.Attribute) and node.func.attr == "launch":
                    for kw in node.keywords:
                        if (
                            kw.arg == "headless"
                            and isinstance(kw.value, ast.Constant)
                            and kw.value.value is False
                        ):
                            _add(
                                violations,
                                "CI-SEC-WEB-004",
                                rel,
                                "Headed Chromium launch (`headless=False`) forbidden in tests",
                                "Keep `headless=True` for deterministic CI "
                                "browser tests (SEC2-26).",
                                line=node.lineno,
                            )
                        if kw.arg == "args":
                            arg_src = ast.unparse(kw.value)
                            for flag in FORBIDDEN_CHROMIUM_FLAGS:
                                if flag in arg_src:
                                    _add(
                                        violations,
                                        "CI-SEC-WEB-004",
                                        rel,
                                        f"Forbidden Chromium flag {flag!r} passed to .launch()",
                                        "Never weaken SOP/CSP/site-isolation in "
                                        "Chromium launch args (SEC2-26).",
                                        line=node.lineno,
                                    )
                cn = _call_name(node)
                if cn == "create_server" or cn.endswith(".create_server"):
                    for kw in node.keywords:
                        if kw.arg == "port":
                            pval = _numeric_literal(kw.value)
                            if pval is not None and pval != 0:
                                _add(
                                    violations,
                                    "CI-SEC-WEB-004",
                                    rel,
                                    f"Hardcoded non-zero port={int(pval)} in create_server()",
                                    "Always bind ephemeral `port=0` in tests (SEC2-28).",
                                    line=node.lineno,
                                )


def check_web_and_browser_rules(root: Path, *, ci_shard: Any | None = None) -> list[Violation]:
    violations: list[Violation] = []
    _check_web_source_guards(root, violations)
    _check_frontend_html_js(root, violations)
    _check_conftest_browser_isolation(root, violations)
    sharder = ci_shard or _load_ci_shard(root)
    test_files = sharder.discover_test_files(root) if (root / "pyproject.toml").is_file() else []
    _check_test_files_browser_isolation(root, test_files, violations)
    ci_path = root / ".github/workflows/ci.yml"
    if ci_path.is_file():
        ci_doc, _ = _load_workflow(ci_path)
        tjob = (ci_doc.get("jobs") or {}).get("deterministic-core-tests")
        if isinstance(tjob, dict):
            trun = _normalize_ws(_job_run_text(tjob))
            for req in ("--extra public", "--group browser", "playwright install"):
                if req not in trun:
                    _add(
                        violations,
                        "CI-SEC-WEB-004",
                        ".github/workflows/ci.yml",
                        f"deterministic-core-tests missing required hosted/browser setup {req!r}",
                        "Keep --extra public, --group browser, and Chromium "
                        "install in browser shards (SEC2-29).",
                    )
    return violations


def _has_unconditional_skip_or_xfail(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
) -> str | None:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Call):
            cname = _call_name(dec)
        elif isinstance(dec, ast.Attribute):
            parts: list[str] = []
            cur: ast.AST = dec
            while isinstance(cur, ast.Attribute):
                parts.append(cur.attr)
                cur = cur.value
            if isinstance(cur, ast.Name):
                parts.append(cur.id)
            cname = ".".join(reversed(parts))
        else:
            cname = ""
        if cname in {"pytest.mark.skip", "pytest.mark.xfail"}:
            return cname
    return None


def _check_demos_dynamic_audits(root: Path, integ_run: str, violations: list[Violation]) -> None:
    for script in sorted(
        [*root.glob("demos/*/verify_*.py"), *root.glob("demos/*/postrun_coordinate_check.py")]
    ):
        rel = script.relative_to(root).as_posix()
        if rel not in integ_run:
            _add(
                violations,
                "CI-SEC-SI-001",
                ".github/workflows/ci.yml",
                f"Recorded-study verifier '{rel}' is not invoked in deterministic-core-integration",
                f"Wire `uv run --no-sync python {rel}` into "
                "deterministic-core-integration (SI-20).",
            )
    for manifest in sorted(root.glob("demos/*/*/manifest.json")):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and {"files", "experiments", "recorded_completed"} <= set(data):
            rec_dir = manifest.parent.relative_to(root).as_posix()
            expected_cmd = f"scripts/verify_research_audit.py {rec_dir}"
            if expected_cmd not in integ_run:
                _add(
                    violations,
                    "CI-SEC-SI-001",
                    ".github/workflows/ci.yml",
                    f"Compact recorded study '{rec_dir}' is not verified "
                    "in deterministic-core-integration",
                    f"Add `uv run --no-sync python {expected_cmd}` to ci.yml (SI-20).",
                )
    for verifier in sorted(
        [root / "scripts/verify_research_audit.py", *root.glob("demos/*/verify_*.py")]
    ):
        if not verifier.is_file():
            continue
        rel = verifier.relative_to(root).as_posix()
        txt = verifier.read_text(encoding="utf-8")
        if "sha256" not in txt or "is_relative_to" not in txt:
            _add(
                violations,
                "CI-SEC-SI-001",
                rel,
                f"Recorded-study verifier {rel} missing sha256 or is_relative_to containment check",
                "Keep SHA-256 cross-checks and path containment in every verifier (SI-21).",
            )
        if "allow_pickle=True" in txt:
            _add(
                violations,
                "CI-SEC-SI-001",
                rel,
                f"Unsafe `allow_pickle=True` in recorded-study verifier {rel}",
                "Always pass `allow_pickle=False` when deserializing numpy records.",
            )


def _check_ci_and_release_scientific_commands(root: Path, violations: list[Violation]) -> None:
    ci_path = root / ".github/workflows/ci.yml"
    if ci_path.is_file():
        ci_doc, _ = _load_workflow(ci_path)
        jobs = ci_doc.get("jobs") if isinstance(ci_doc.get("jobs"), dict) else {}
        integ = jobs.get("deterministic-core-integration")
        integ_run = _normalize_ws(_job_run_text(integ)) if isinstance(integ, dict) else ""
        for cmd in REQUIRED_INTEGRATION_COMMANDS:
            if cmd not in integ_run:
                _add(
                    violations,
                    "CI-SEC-SI-001",
                    ".github/workflows/ci.yml",
                    f"deterministic-core-integration missing required integrity command: {cmd}",
                    f"Restore `{cmd}` unconditionally inside deterministic-core-integration.",
                )
        if isinstance(integ, dict):
            for step in integ.get("steps") or []:
                if not isinstance(step, dict):
                    continue
                srun = str(step.get("run", ""))
                senv = step.get("env") if isinstance(step.get("env"), dict) else {}
                if "verify_workspace_install.py" in srun and (
                    "SIMJECTURE_SOURCE_DIR" in srun or "SIMJECTURE_SOURCE_DIR" in senv
                ):
                    _add(
                        violations,
                        "CI-SEC-SI-001",
                        ".github/workflows/ci.yml",
                        "verify_workspace_install.py step must not set SIMJECTURE_SOURCE_DIR",
                        "Remove SIMJECTURE_SOURCE_DIR so tarball download "
                        "& SHA256SUMS run (SI-02).",
                    )
        _check_demos_dynamic_audits(root, integ_run, violations)
        docs_job = jobs.get("documentation")
        docs_run = _normalize_ws(_job_run_text(docs_job)) if isinstance(docs_job, dict) else ""
        if (
            "sphinx-build" not in docs_run
            or " -W " not in f" {docs_run} "
            or "scripts/check_docs_links.py" not in docs_run
        ):
            _add(
                violations,
                "CI-SEC-SI-001",
                ".github/workflows/ci.yml",
                "documentation job must run `sphinx-build ... -W` "
                "and `scripts/check_docs_links.py`",
                "Restore warning-as-error Sphinx build and doc link validation.",
            )
        warpx = jobs.get("warpx-instrument")
        warpx_run = _normalize_ws(_job_run_text(warpx)) if isinstance(warpx, dict) else ""
        for cmd in REQUIRED_WARPX_COMMANDS:
            if cmd not in warpx_run:
                _add(
                    violations,
                    "CI-SEC-SI-001",
                    ".github/workflows/ci.yml",
                    f"warpx-instrument missing required command: {cmd}",
                    f"Keep `{cmd}` in warpx-instrument (SI-17).",
                )

    docs_wf = root / ".github/workflows/docs.yml"
    if docs_wf.is_file():
        ddoc, _ = _load_workflow(docs_wf)
        dbuild = (ddoc.get("jobs") or {}).get("build")
        drun = _normalize_ws(_job_run_text(dbuild)) if isinstance(dbuild, dict) else ""
        if (
            "sphinx-build" not in drun
            or " -W " not in f" {drun} "
            or "scripts/check_docs_links.py" not in drun
        ):
            _add(
                violations,
                "CI-SEC-SI-001",
                ".github/workflows/docs.yml",
                "docs.yml build job missing `sphinx-build -W` or `scripts/check_docs_links.py`",
                "Keep Sphinx -W and doc link validation before Pages deploy.",
            )
    rel_wf = root / ".github/workflows/release.yml"
    if rel_wf.is_file():
        rdoc, rraw = _load_workflow(rel_wf)
        rjobs = rdoc.get("jobs") if isinstance(rdoc.get("jobs"), dict) else {}
        all_rel_run = _normalize_ws(
            "\n".join(_job_run_text(j) for j in rjobs.values() if isinstance(j, dict))
        )
        for tok in (
            "ruff check .",
            "scripts/ci_shard.py run",
            "GITHUB_REF_NAME",
            "uv build",
            "scripts/package_workspace.py",
            "scripts/verify_workspace_install.py",
            "dist/SHA256SUMS",
        ):
            if tok not in all_rel_run:
                _add(
                    violations,
                    "CI-SEC-SI-001",
                    ".github/workflows/release.yml",
                    f"release.yml missing required release verification step: {tok}",
                    f"Preserve `{tok}` in release.yml before publishing (SEC4-05 / SI-25).",
                )
        if "pypa/gh-action-pypi-publish" not in rraw:
            _add(
                violations,
                "CI-SEC-SI-001",
                ".github/workflows/release.yml",
                "release.yml missing pypa/gh-action-pypi-publish OIDC publishing step",
                "Publish via SHA-pinned pypa/gh-action-pypi-publish.",
            )


def check_scientific_integrity_rules(root: Path, *, ci_shard: Any | None = None) -> list[Violation]:
    violations: list[Violation] = []
    _check_ci_and_release_scientific_commands(root, violations)

    for rel in ("src/conjecture_solver/cli.py", "scripts/run_qualified_warpx_campaign.py"):
        p = root / rel
        if p.is_file() and "verify_chain(" not in p.read_text(encoding="utf-8"):
            _add(
                violations,
                "CI-SEC-SI-001",
                rel,
                f"Missing `verify_chain(` provenance ledger verification in {rel}",
                "Keep SQLite event ledger chain verification intact (SI-08).",
            )

    sharder = ci_shard or _load_ci_shard(root)
    discovered = (
        set(sharder.discover_test_files(root)) if (root / "pyproject.toml").is_file() else set()
    )
    for rel in PROTECTED_SECURITY_TEST_FILES:
        if rel not in discovered:
            _add(
                violations,
                "CI-SEC-SI-002",
                rel,
                f"Protected security/integrity test file missing from discovered testpaths: {rel}",
                "Restore protected test file; never delete or exclude security/integrity tests.",
            )

    for rel, required_fns in PROTECTED_TEST_FUNCTIONS.items():
        path = root / rel
        if not path.is_file():
            continue
        tree, _ = _parse_ast(path)
        if tree is None:
            continue
        defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs[node.name] = node
            elif isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        defs[sub.name] = sub
        for fn_name in required_fns:
            fn_node = defs.get(fn_name)
            if fn_node is None:
                _add(
                    violations,
                    "CI-SEC-SI-002",
                    rel,
                    f"Protected security/tamper test `{fn_name}` missing from {rel}",
                    "Never remove protected security or tamper-control test functions.",
                )
            else:
                skip_marker = _has_unconditional_skip_or_xfail(fn_node)
                if skip_marker:
                    _add(
                        violations,
                        "CI-SEC-SI-002",
                        rel,
                        f"Protected test `{fn_name}` has unconditional @{skip_marker}",
                        "Remove unconditional skip/xfail from security/integrity tests.",
                        line=fn_node.lineno,
                    )

    for rel in sorted(discovered):
        path = root / rel
        text, _ = _read_text_cached(path)
        if text is None or ("mark.skip" not in text and "mark.xfail" not in text):
            continue
        tree, _ = _parse_ast(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                marker = _has_unconditional_skip_or_xfail(node)
                if marker:
                    _add(
                        violations,
                        "CI-SEC-SI-002",
                        rel,
                        f"Unconditional @{marker} on `{node.name}` in {rel}",
                        "Use guarded skipif/runtime checks only for optional "
                        "host tools, never unconditional skips.",
                        line=node.lineno,
                    )
    return violations


def _check_perf_workflows(root: Path, violations: list[Violation]) -> None:
    for rel, doc, _ in _iter_workflows(root):
        wf_name = Path(rel).name
        jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
        for jid, job in jobs.items():
            if not isinstance(job, dict):
                continue
            timeout = job.get("timeout-minutes")
            if wf_name == "ci.yml":
                ceiling = CI_TIMEOUT_CEILINGS.get(jid, 8)
            elif wf_name == "docs.yml":
                ceiling = DOCS_TIMEOUT_CEILINGS.get(jid, 6)
            elif wf_name == "release.yml":
                ceiling = RELEASE_MAX_TIMEOUT
            else:
                ceiling = 10
            if (
                not isinstance(timeout, int)
                or isinstance(timeout, bool)
                or timeout < 1
                or timeout > ceiling
            ):
                _add(
                    violations,
                    "CI-PERF-001",
                    rel,
                    f"Job '{jid}' timeout-minutes={timeout!r} must be an integer in 1..{ceiling}",
                    f"Set `timeout-minutes: <= {ceiling}` on '{jid}' "
                    "to enforce < 5-min CI ceiling.",
                )
            strategy = job.get("strategy")
            if (
                isinstance(strategy, dict)
                and "matrix" in strategy
                and strategy.get("fail-fast") is not False
            ):
                _add(
                    violations,
                    "CI-PERF-006",
                    rel,
                    f"Matrix job '{jid}' must set `strategy.fail-fast: false`",
                    "Set `fail-fast: false` so every shard emits full "
                    "diagnostics and JUnit timings.",
                )
            if (wf_name == "ci.yml" and jid == "deterministic-core-tests") or (
                wf_name == "release.yml" and jid == "release-tests"
            ):
                run_txt = _normalize_ws(_job_run_text(job))
                job_yaml = yaml.safe_dump(job)
                for req in (
                    "scripts/ci_shard.py capabilities",
                    "scripts/ci_shard.py run",
                    "--junitxml",
                    "--ci-strict",
                ):
                    if req not in run_txt:
                        _add(
                            violations,
                            "CI-PERF-002",
                            rel,
                            f"Sharded test job '{jid}' missing required sharder wiring: {req!r}",
                            f"Wire `{req}` into '{jid}' for LPT sharding "
                            "and live JUnit enforcement.",
                        )
                if (
                    "COVERAGE_CORE: sysmon" not in job_yaml
                    and "COVERAGE_CORE: 'sysmon'" not in job_yaml
                ):
                    _add(
                        violations,
                        "CI-PERF-002",
                        rel,
                        f"Sharded test job '{jid}' missing `COVERAGE_CORE: sysmon`",
                        "Set `COVERAGE_CORE: sysmon` to eliminate ctrace coverage overhead.",
                    )
                if re.search(r"\bi\s*%\s*(?:\d+|total|shards)\b", run_txt):
                    _add(
                        violations,
                        "CI-PERF-002",
                        rel,
                        f"Job '{jid}' appears to use inline modulo round-robin sharding",
                        "Use deterministic LPT sharding via scripts/ci_shard.py.",
                    )


def _check_timings_and_lpt(root: Path, sharder: Any, violations: list[Violation]) -> None:
    tpath = root / "ci/test_timings.json"
    if not tpath.is_file():
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            "Missing ci/test_timings.json timing manifest",
            "Create ci/test_timings.json via `scripts/ci_shard.py refresh`.",
        )
        return
    try:
        raw_manifest = json.loads(tpath.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            f"Invalid JSON in ci/test_timings.json: {exc}",
            "Fix JSON syntax in ci/test_timings.json.",
        )
        return

    if not isinstance(raw_manifest, dict) or raw_manifest.get("schema_version") != 1:
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            "ci/test_timings.json must be a JSON object with schema_version == 1",
            "Restore schema_version: 1 in ci/test_timings.json.",
        )
        return

    files_map = raw_manifest.get("files")
    if not isinstance(files_map, dict):
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            "ci/test_timings.json `files` field must be an object",
            "Restore `files` mapping in ci/test_timings.json.",
        )
        return
    file_keys = list(files_map.keys())
    if file_keys != sorted(file_keys):
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            "ci/test_timings.json `files` keys are not canonically sorted",
            "Re-save via `scripts/ci_shard.py refresh` so keys stay sorted.",
        )

    discovered = (
        set(sharder.discover_test_files(root)) if (root / "pyproject.toml").is_file() else set()
    )
    stale = sorted(set(file_keys) - discovered)
    if stale:
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            f"Stale deleted/renamed test path(s) in ci/test_timings.json: {stale}",
            "Prune stale entries via `scripts/ci_shard.py refresh --prune-missing`.",
        )
    unrecorded = sorted(discovered - set(file_keys))
    if len(unrecorded) > 10:
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            f"{len(unrecorded)} discovered test files missing from ci/test_timings.json (limit 10)",
            "Refresh ci/test_timings.json from CI JUnit XMLs.",
        )
    elif unrecorded:
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            f"{len(unrecorded)} new test file(s) not yet recorded in "
            f"ci/test_timings.json: {unrecorded[:5]}",
            "Run `scripts/ci_shard.py refresh` after CI JUnit XMLs land.",
            severity="warning",
        )

    budgets = raw_manifest.get("budgets") if isinstance(raw_manifest.get("budgets"), dict) else {}
    overrides = raw_manifest.get("budget_overrides")
    if not isinstance(overrides, dict):
        overrides = {}
        _add(
            violations,
            "CI-PERF-005",
            "ci/test_timings.json",
            "ci/test_timings.json `budget_overrides` must be an object",
            "Set `budget_overrides: {}` in ci/test_timings.json.",
        )

    max_unit = float(budgets.get("max_unit_file_seconds", 45.0))
    max_browser = float(budgets.get("max_browser_file_seconds", 60.0))
    max_cap = float(budgets.get("max_override_cap_seconds", 120.0))
    max_wall = float(budgets.get("max_projected_ci_wall_seconds", 270.0))
    max_skew = float(budgets.get("max_lpt_skew_ratio", 1.20))

    for ov_path, ov in sorted(overrides.items()):
        if ov_path not in files_map:
            _add(
                violations,
                "CI-PERF-004",
                "ci/test_timings.json",
                f"Orphaned budget_overrides entry for unrecorded/deleted file: {ov_path}",
                "Delete unused budget_overrides entries (auto-ratchet).",
            )
            continue
        if (
            not isinstance(ov, dict)
            or not isinstance(ov.get("max_seconds"), (int, float))
            or isinstance(ov.get("max_seconds"), bool)
            or not isinstance(ov.get("reason"), str)
            or not ov["reason"].strip()
        ):
            _add(
                violations,
                "CI-PERF-004",
                "ci/test_timings.json",
                f"Invalid budget_overrides entry for {ov_path}: "
                "requires numeric max_seconds & reason",
                "Provide `{max_seconds: <= 120, reason: '...'}` or remove the override.",
            )
        elif float(ov["max_seconds"]) > max_cap:
            _add(
                violations,
                "CI-PERF-004",
                "ci/test_timings.json",
                f"budget_overrides[{ov_path!r}].max_seconds="
                f"{ov['max_seconds']} exceeds cap {max_cap}s",
                f"Keep temporary overrides <= {max_cap}s and refactor/split the file.",
            )

    for rel, raw_val in sorted(files_map.items()):
        if (
            not isinstance(raw_val, (int, float))
            or isinstance(raw_val, bool)
            or not math.isfinite(raw_val)
            or raw_val < 0
        ):
            _add(
                violations,
                "CI-PERF-005",
                "ci/test_timings.json",
                f"Non-finite or negative duration for {rel}: {raw_val!r}",
                "Store finite non-negative float durations in ci/test_timings.json.",
            )
            continue
        dur = float(raw_val)
        is_br = sharder.is_browser_test(rel, root)
        std_limit = max_browser if is_br else max_unit
        ov = overrides.get(rel)
        if isinstance(ov, dict) and isinstance(ov.get("max_seconds"), (int, float)):
            if dur <= std_limit:
                _add(
                    violations,
                    "CI-PERF-004",
                    "ci/test_timings.json",
                    f"Orphaned budget_override for {rel}: {dur:.2f}s "
                    f"already <= standard {std_limit:.1f}s",
                    "Remove the obsolete budget_override so the file "
                    "cannot regress (auto-ratchet).",
                )
            elif dur > min(float(ov["max_seconds"]), max_cap):
                _add(
                    violations,
                    "CI-PERF-004",
                    "ci/test_timings.json",
                    f"File {rel} duration {dur:.2f}s exceeds override ceiling {ov['max_seconds']}s",
                    "Optimize or split the slow test file.",
                )
        elif dur > std_limit:
            _add(
                violations,
                "CI-PERF-004",
                "ci/test_timings.json",
                f"File {rel} duration {dur:.2f}s exceeds "
                f"{'browser' if is_br else 'core'} ceiling {std_limit:.1f}s",
                f"Optimize or split {rel} under {std_limit:.1f}s.",
            )

    if discovered:
        ci_path = root / ".github/workflows/ci.yml"
        core_n, browser_n, uniform_n = (
            _parse_ci_shard_topology(_load_workflow(ci_path)[0])
            if ci_path.is_file()
            else (4, 3, None)
        )
        plan = sharder.build_plan(
            root,
            core_shards=core_n,
            browser_shards=browser_n,
            uniform_shards=uniform_n,
            timings_path=tpath,
        )
        if plan["projected_ci_wall_seconds"] > max_wall:
            _add(
                violations,
                "CI-PERF-003",
                "ci/test_timings.json",
                f"Projected CI wall {plan['projected_ci_wall_seconds']:.2f}s "
                f"exceeds ceiling {max_wall:.1f}s",
                "Optimize slow test files or rebalance shards to stay under 270s projected wall.",
            )
        if plan["max_skew_ratio"] > max_skew:
            _add(
                violations,
                "CI-PERF-003",
                "ci/test_timings.json",
                f"LPT shard skew ratio {plan['max_skew_ratio']:.4f}x "
                f"exceeds ceiling {max_skew:.2f}x",
                "Split oversized test files so LPT skew stays <= 1.20x.",
            )


def check_perf_rules(root: Path, *, ci_shard: Any | None = None) -> list[Violation]:
    violations: list[Violation] = []
    sharder = ci_shard or _load_ci_shard(root)
    _check_perf_workflows(root, violations)
    _check_timings_and_lpt(root, sharder, violations)
    return violations


def _expr_has_hardcoded_tmp(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value == "/tmp" or node.value.startswith("/tmp/")
    if isinstance(node, ast.Call):
        cn = _call_name(node)
        if cn in {"Path", "pathlib.Path"} and node.args:
            return _expr_has_hardcoded_tmp(node.args[0])
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _expr_has_hardcoded_tmp(node.left)
    return False


def _is_write_open_mode(node: ast.Call, mode_pos: int) -> bool:
    mode_node: ast.AST | None = node.args[mode_pos] if len(node.args) > mode_pos else None
    for kw in node.keywords:
        if kw.arg == "mode":
            mode_node = kw.value
    if mode_node is None:
        return False
    if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
        return any(ch in mode_node.value for ch in ("w", "a", "x", "+"))
    return False


class _TestLintVisitor(ast.NodeVisitor):
    def __init__(self, rel: str, lines: list[str], *, is_browser: bool) -> None:
        self.rel = rel
        self.lines = lines
        self.is_browser = is_browser
        self.in_test_fn = False
        self.violations: list[Violation] = []

    def _visit_fn(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        prev = self.in_test_fn
        if node.name.startswith("test_"):
            self.in_test_fn = True
        self.generic_visit(node)
        self.in_test_fn = prev

    visit_FunctionDef = _visit_fn
    visit_AsyncFunctionDef = _visit_fn

    def visit_Call(self, node: ast.Call) -> None:
        self.check_call(node)
        self.generic_visit(node)

    def check_call(self, node: ast.Call) -> None:
        cn = _call_name(node)
        ln = node.lineno
        if cn in {"time.sleep", "sleep", "asyncio.sleep"}:
            arg_val = _numeric_literal(node.args[0]) if node.args else None
            if self.is_browser and self.in_test_fn:
                if not _has_opt_out(self.lines, ln, "allow-sleep"):
                    _add(
                        self.violations,
                        "CI-LINT-001",
                        self.rel,
                        f"Forbidden `{cn}(...)` inside browser test function",
                        "Use Playwright web-first assertions "
                        "(`expect(...)`, `wait_for_function()`).",
                        line=ln,
                    )
            elif (
                arg_val is not None
                and arg_val > 0.25
                and not _has_opt_out(self.lines, ln, "allow-sleep")
            ):
                _add(
                    self.violations,
                    "CI-LINT-004",
                    self.rel,
                    f"Long fixed sleep `{cn}({arg_val})` (> 0.25s) in test AST",
                    "Use event/condition polling or annotate `# ci-rule: allow-sleep reason=...`.",
                    line=ln,
                )
        if isinstance(node.func, ast.Attribute) and node.func.attr == "wait_for_timeout":
            ms = _numeric_literal(node.args[0]) if node.args else None
            allowed = (
                ms is not None
                and ms <= 250.0
                and _has_opt_out(self.lines, ln, "allow-wait-for-timeout")
            )
            if not allowed:
                _add(
                    self.violations,
                    "CI-LINT-002",
                    self.rel,
                    f"Forbidden `.wait_for_timeout(...)` call (ms={ms!r})",
                    "Replace with Playwright `expect(...)` / `wait_for_function()` "
                    "(<=250ms only with `# ci-rule: allow-wait-for-timeout reason=...`).",
                    line=ln,
                )
        if (
            cn.endswith("chromium.launch")
            or cn == "sync_playwright"
            or cn.endswith(".sync_playwright")
        ) and not _has_opt_out(self.lines, ln, "allow-dedicated-browser"):
            _add(
                self.violations,
                "CI-LINT-003",
                self.rel,
                f"Direct `{cn}(...)` outside tests/conftest.py",
                "Use shared `chromium_browser` / `browser_context` / "
                "`page_expect` from tests/conftest.py.",
                line=ln,
            )
        if cn == "os.chdir":
            _add(
                self.violations,
                "CI-LINT-005",
                self.rel,
                "Direct `os.chdir(...)` call breaks parallel/test isolation",
                "Use pytest's `monkeypatch.chdir(...)` fixture instead.",
                line=ln,
            )
        self._check_tmp_write(node, cn, ln)

    def _check_tmp_write(self, node: ast.Call, cn: str, ln: int) -> None:
        is_tmp_write = False
        if (
            cn == "open"
            and node.args
            and _expr_has_hardcoded_tmp(node.args[0])
            and _is_write_open_mode(node, 1)
            or cn in {"os.mkdir", "os.makedirs"}
            and node.args
            and _expr_has_hardcoded_tmp(node.args[0])
        ):
            is_tmp_write = True
        elif isinstance(node.func, ast.Attribute) and _expr_has_hardcoded_tmp(node.func.value):
            attr = node.func.attr
            if (
                attr in {"write_text", "write_bytes", "mkdir", "touch", "unlink", "rmdir"}
                or attr == "open"
                and _is_write_open_mode(node, 0)
            ):
                is_tmp_write = True
        if is_tmp_write and not _has_opt_out(self.lines, ln, "allow-tmp"):
            _add(
                self.violations,
                "CI-LINT-005",
                self.rel,
                "Hardcoded `/tmp/` filesystem write outside tests/conftest.py",
                "Write inside pytest `tmp_path` (or annotate `# ci-rule: allow-tmp reason=...`).",
                line=ln,
            )


def check_test_lint_rules(root: Path, *, ci_shard: Any | None = None) -> list[Violation]:
    violations: list[Violation] = []
    sharder = ci_shard or _load_ci_shard(root)
    if not (root / "pyproject.toml").is_file():
        return violations
    for rel in sharder.discover_test_files(root):
        if rel == "tests/conftest.py":
            continue
        path = root / rel
        text, _ = _read_text_cached(path)
        if text is None:
            continue
        if not _LINT_FAST_RE.search(text) and not (
            "/tmp" in text and _TMP_WRITE_FAST_RE.search(text)
        ):
            continue
        tree, _ = _parse_ast(path)
        if tree is None:
            continue
        is_browser = sharder.is_browser_test(rel, root)
        visitor = _TestLintVisitor(rel, text.splitlines(), is_browser=is_browser)
        if is_browser:
            visitor.visit(tree)
        else:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    visitor.check_call(node)
        violations.extend(visitor.violations)
    return violations


def check_repo(
    root: Path | None = None,
    *,
    verify_pytest_collect: bool = False,
) -> dict[str, Any]:
    repo_root = (root or default_repo_root()).resolve()
    sharder = _load_ci_shard(repo_root)
    all_violations: list[Violation] = []
    all_violations.extend(
        check_coverage_rules(
            repo_root, verify_pytest_collect=verify_pytest_collect, ci_shard=sharder
        )
    )
    all_violations.extend(check_workflow_security_rules(repo_root))
    all_violations.extend(check_sandbox_and_windows_rules(repo_root))
    all_violations.extend(check_web_and_browser_rules(repo_root, ci_shard=sharder))
    all_violations.extend(check_scientific_integrity_rules(repo_root, ci_shard=sharder))
    all_violations.extend(check_perf_rules(repo_root, ci_shard=sharder))
    all_violations.extend(check_test_lint_rules(repo_root, ci_shard=sharder))

    errors = [v for v in all_violations if v.severity == "error"]
    warnings = [v for v in all_violations if v.severity != "error"]
    return {
        "ok": not errors,
        "root": str(repo_root),
        "errors": errors,
        "warnings": warnings,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_ci_rules.py",
        description="Self-enforcing CI governance gate (< 5-min budget & 100% security/integrity).",
    )
    parser.add_argument("--root", default=None, help="Repository root path (default: auto)")
    parser.add_argument("--check", action="store_true", help="Exit non-zero on error (default)")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report")
    parser.add_argument(
        "--verify-pytest-collect",
        action="store_true",
        help="Verify exact file parity against `pytest --collect-only -q`",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve() if args.root else default_repo_root()
    report = check_repo(root, verify_pytest_collect=args.verify_pytest_collect)
    if args.json:
        payload = {
            "ok": report["ok"],
            "root": report["root"],
            "error_count": len(report["errors"]),
            "warning_count": len(report["warnings"]),
            "errors": [v._asdict() for v in report["errors"]],
            "warnings": [v._asdict() for v in report["warnings"]],
        }
        print(json.dumps(payload, indent=2))
    else:
        for warn in report["warnings"]:
            loc = f"{warn.path}:{warn.line}" if warn.line else warn.path
            print(f"WARNING [{warn.rule_id}] {loc}: {warn.message}", file=sys.stderr)
        for err in report["errors"]:
            loc = f"{err.path}:{err.line}" if err.line else err.path
            print(
                f"ERROR [{err.rule_id}] {loc}: {err.message} (Fix: {err.remediation})",
                file=sys.stderr,
            )
        if report["ok"]:
            print(
                f"CI governance gate OK (0 errors, {len(report['warnings'])} warnings, "
                f"verify_pytest_collect={args.verify_pytest_collect})."
            )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
