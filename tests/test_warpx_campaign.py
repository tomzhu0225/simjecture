from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

from conjecture_solver.action_handlers import (
    QUALIFIED_WARPX_CONFIRMATION_ACTION,
    build_qualified_warpx_campaign_graph,
    qualified_warpx_campaign_handlers,
)
from conjecture_solver.adapters.warpx import (
    SubprocessWarpXScheduler,
    WarpXAdapter,
)
from conjecture_solver.control import CampaignControl, CampaignPaused, ControlDirective
from conjecture_solver.ledger import SQLiteEventLedger
from conjecture_solver.models import ClaimDisposition, InterventionType
from conjecture_solver.orchestration import (
    ActionStatus,
    MultiActionCampaignRunner,
    OrchestrationDisposition,
)
from conjecture_solver.outbox import ExternalOutbox, InjectedOutboxCrash, OutboxCrashPoint
from conjecture_solver.search import (
    BlindedSearchRequest,
    offline_ai_fixture_strategy,
    offline_qualified_warpx_fixture_strategy,
)
from conjecture_solver.warpx_campaign import (
    QualifiedWarpXCampaignPackage,
    build_qualified_warpx_campaign_package,
)
from conjecture_solver.warpx_confirmation import (
    InjectedWarpXConfirmationCrash,
    WarpXConfirmationCrashPoint,
    WarpXConfirmationDisposition,
    WarpXConfirmationRunner,
    default_warpx_confirmation_design,
    register_qualified_warpx_instrument,
)
from tests.test_warpx import FIXTURE_RUNNER
from tests.test_warpx_qualification import passing_qualification


@pytest.fixture(scope="module")
def cached_qualification():
    return passing_qualification()


def qualified_fixture(tmp_path: Path, qualification=None):
    resolved_qualification = qualification or passing_qualification()
    instrument = register_qualified_warpx_instrument(resolved_qualification)
    scheduler = SubprocessWarpXScheduler(
        work_root=tmp_path / "jobs",
        command=(sys.executable, str(FIXTURE_RUNNER)),
        profile=instrument.execution_profile,
        timeout_seconds=10,
    )
    return instrument, WarpXAdapter(scheduler, physics_qualification=resolved_qualification)


def test_integrated_campaign_exports_qualified_evidence_and_claim(
    tmp_path: Path,
    cached_qualification,
) -> None:
    instrument, adapter = qualified_fixture(tmp_path, cached_qualification)
    request = BlindedSearchRequest()
    graph = build_qualified_warpx_campaign_graph(
        request,
        offline_qualified_warpx_fixture_strategy(request),
        instrument,
    )
    campaign_id = "campaign_integrated_qualified_warpx"
    with SQLiteEventLedger(tmp_path / "campaign.sqlite3") as ledger:
        report = MultiActionCampaignRunner(
            campaign_id=campaign_id,
            ledger=ledger,
            graph=graph,
            handlers=qualified_warpx_campaign_handlers(
                instrument=instrument,
                adapter=adapter,
            ),
        ).run()
        package = build_qualified_warpx_campaign_package(
            campaign_id=campaign_id,
            ledger=ledger,
            instrument=instrument,
            campaign_report=report,
        )
        path = package.write(tmp_path / "export")

        assert report.disposition is OrchestrationDisposition.COMPLETED
        assert report.spent_units == 44
        assert report.remaining_units == 0
        assert package.confirmation_report.disposition is WarpXConfirmationDisposition.CONFIRMED
        assert len(package.evidence) == 6
        assert all(item.eligible for item in package.evidence)
        assert package.claim.disposition is ClaimDisposition.REFUTED_WITHIN_MODEL
        assert QualifiedWarpXCampaignPackage.read_verified(path) == package
        assert len(ExternalOutbox(campaign_id=campaign_id, ledger=ledger).projection().intents) == 6
        assert ledger.verify_chain(campaign_id)


@pytest.mark.parametrize("crash_point", list(WarpXConfirmationCrashPoint))
def test_confirmation_matrix_recovers_each_durable_boundary(
    tmp_path: Path,
    crash_point: WarpXConfirmationCrashPoint,
    cached_qualification,
) -> None:
    instrument, adapter = qualified_fixture(tmp_path, cached_qualification)
    design = default_warpx_confirmation_design(instrument.qualification)
    campaign_id = f"campaign_matrix_crash_{crash_point.value}"
    ordinal = (
        None
        if crash_point
        in {
            WarpXConfirmationCrashPoint.AFTER_CONFIRMATION_STARTED,
            WarpXConfirmationCrashPoint.AFTER_CONFIRMATION_COMPLETED,
        }
        else 2
    )
    with SQLiteEventLedger() as ledger:
        with pytest.raises(InjectedWarpXConfirmationCrash):
            WarpXConfirmationRunner(
                campaign_id=campaign_id,
                ledger=ledger,
                instrument=instrument,
                adapter=adapter,
                design=design,
                crash_at=crash_point,
                crash_ordinal=ordinal,
            ).run()
        report = WarpXConfirmationRunner(
            campaign_id=campaign_id,
            ledger=ledger,
            instrument=instrument,
            adapter=adapter,
            design=design,
        ).run()
        event_count = len(ledger.load(campaign_id))
        replay = WarpXConfirmationRunner(
            campaign_id=campaign_id,
            ledger=ledger,
            instrument=instrument,
            adapter=adapter,
            design=design,
        ).run()

        assert report == replay
        assert report.disposition is WarpXConfirmationDisposition.CONFIRMED
        assert len(list((tmp_path / "jobs").iterdir())) == 6
        assert len(ledger.load(campaign_id)) == event_count
        assert ledger.verify_chain(campaign_id)


def test_outbox_unknown_outcome_reattaches_same_warpx_job(
    tmp_path: Path,
    cached_qualification,
) -> None:
    instrument, adapter = qualified_fixture(tmp_path, cached_qualification)
    design = default_warpx_confirmation_design(instrument.qualification)
    campaign_id = "campaign_warpx_outbox_unknown"
    with SQLiteEventLedger() as ledger:
        with pytest.raises(InjectedOutboxCrash):
            WarpXConfirmationRunner(
                campaign_id=campaign_id,
                ledger=ledger,
                instrument=instrument,
                adapter=adapter,
                design=design,
                outbox_crash_at=OutboxCrashPoint.AFTER_EXTERNAL_RESPONSE,
            ).run()
        assert len(list((tmp_path / "jobs").iterdir())) == 1
        report = WarpXConfirmationRunner(
            campaign_id=campaign_id,
            ledger=ledger,
            instrument=instrument,
            adapter=adapter,
            design=design,
        ).run()
        assert report.disposition is WarpXConfirmationDisposition.CONFIRMED
        assert len(list((tmp_path / "jobs").iterdir())) == 6
        states = ExternalOutbox(campaign_id=campaign_id, ledger=ledger).projection().intents
        first = next(state for state in states.values() if len(state.attempts) == 2)
        assert first.receipt is not None


def test_pause_between_matrix_points_preserves_completed_work(
    tmp_path: Path,
    cached_qualification,
) -> None:
    instrument, adapter = qualified_fixture(tmp_path, cached_qualification)
    design = default_warpx_confirmation_design(instrument.qualification)
    campaign_id = "campaign_warpx_pause"
    with SQLiteEventLedger() as ledger:
        with pytest.raises(InjectedWarpXConfirmationCrash):
            WarpXConfirmationRunner(
                campaign_id=campaign_id,
                ledger=ledger,
                instrument=instrument,
                adapter=adapter,
                design=design,
                crash_at=WarpXConfirmationCrashPoint.AFTER_MATRIX_POINT_COMMITTED,
                crash_ordinal=1,
            ).run()
        control = CampaignControl(campaign_id=campaign_id, ledger=ledger)
        control.issue(
            ControlDirective(
                id="pause_warpx_matrix",
                campaign_id=campaign_id,
                actor="human_operator",
                intervention_type=InterventionType.PAUSE,
                reason="inspect first qualified matrix point",
                scope="future_matrix_points",
                expected_revision=0,
            )
        )
        with pytest.raises(CampaignPaused):
            WarpXConfirmationRunner(
                campaign_id=campaign_id,
                ledger=ledger,
                instrument=instrument,
                adapter=adapter,
                design=design,
                control=control,
            ).run()
        assert len(list((tmp_path / "jobs").iterdir())) == 1
        control.issue(
            ControlDirective(
                id="resume_warpx_matrix",
                campaign_id=campaign_id,
                actor="human_operator",
                intervention_type=InterventionType.RESUME,
                reason="continue frozen matrix",
                scope="future_matrix_points",
                expected_revision=1,
            )
        )
        report = WarpXConfirmationRunner(
            campaign_id=campaign_id,
            ledger=ledger,
            instrument=instrument,
            adapter=adapter,
            design=design,
            control=control,
        ).run()
        assert report.disposition is WarpXConfirmationDisposition.CONFIRMED
        assert len(list((tmp_path / "jobs").iterdir())) == 6


def test_candidate_outside_instrument_scope_fails_before_warpx_dispatch(
    tmp_path: Path,
    cached_qualification,
) -> None:
    instrument, adapter = qualified_fixture(tmp_path, cached_qualification)
    request = BlindedSearchRequest()
    graph = build_qualified_warpx_campaign_graph(
        request,
        # This fixture's best candidate is not the exact calibrated 0.95/0.95 pair.
        offline_ai_fixture_strategy(request),
        instrument,
    )
    with SQLiteEventLedger() as ledger:
        report = MultiActionCampaignRunner(
            campaign_id="campaign_scope_mismatch",
            ledger=ledger,
            graph=graph,
            handlers=qualified_warpx_campaign_handlers(
                instrument=instrument,
                adapter=adapter,
            ),
        ).run()
    confirmation = next(
        state
        for state in report.action_states
        if state.action.action_type == QUALIFIED_WARPX_CONFIRMATION_ACTION
    )
    assert confirmation.status is ActionStatus.FAILED
    assert "outside the exact qualified WarpX scope" in confirmation.failure.detail
    assert not (tmp_path / "jobs").exists()


def test_nonconverged_matrix_points_consume_budget_but_never_become_evidence(
    tmp_path: Path,
    cached_qualification,
) -> None:
    qualification = cached_qualification
    instrument = register_qualified_warpx_instrument(qualification)
    scheduler = SubprocessWarpXScheduler(
        work_root=tmp_path / "jobs",
        command=("/bin/sh", "-c", "exit 2"),
        profile=instrument.execution_profile,
        timeout_seconds=10,
    )
    adapter = WarpXAdapter(scheduler, physics_qualification=qualification)
    request = BlindedSearchRequest()
    graph = build_qualified_warpx_campaign_graph(
        request,
        offline_qualified_warpx_fixture_strategy(request),
        instrument,
    )
    campaign_id = "campaign_nonconverged_warpx_matrix"
    with SQLiteEventLedger() as ledger:
        report = MultiActionCampaignRunner(
            campaign_id=campaign_id,
            ledger=ledger,
            graph=graph,
            handlers=qualified_warpx_campaign_handlers(
                instrument=instrument,
                adapter=adapter,
            ),
        ).run()
        package = build_qualified_warpx_campaign_package(
            campaign_id=campaign_id,
            ledger=ledger,
            instrument=instrument,
            campaign_report=report,
        )

    assert report.disposition is OrchestrationDisposition.COMPLETED
    assert report.spent_units == 44
    assert package.confirmation_report.disposition is WarpXConfirmationDisposition.INCONCLUSIVE
    assert len(package.confirmation_report.failures) == 6
    assert len(package.evidence) == 6
    assert not any(item.eligible for item in package.evidence)
    assert package.claim.disposition is ClaimDisposition.UNRESOLVED


def test_parallel_warpx_confirmation_matches_sequential_package_and_ledger(
    tmp_path: Path,
    cached_qualification,
) -> None:
    def _run_campaign(subdir: str, max_workers: int):
        root = tmp_path / subdir
        root.mkdir(parents=True, exist_ok=True)
        instrument, adapter = qualified_fixture(root, cached_qualification)
        request = BlindedSearchRequest()
        graph = build_qualified_warpx_campaign_graph(
            request,
            offline_qualified_warpx_fixture_strategy(request),
            instrument,
        )
        campaign_id = "campaign_parallel_vs_sequential_warpx"
        with SQLiteEventLedger(root / "campaign.sqlite3") as ledger:
            report = MultiActionCampaignRunner(
                campaign_id=campaign_id,
                ledger=ledger,
                graph=graph,
                handlers=qualified_warpx_campaign_handlers(
                    instrument=instrument,
                    adapter=adapter,
                    max_workers=max_workers,
                ),
            ).run()
            package = build_qualified_warpx_campaign_package(
                campaign_id=campaign_id,
                ledger=ledger,
                instrument=instrument,
                campaign_report=report,
            )
            path = package.write(root / "export")
            verified = QualifiedWarpXCampaignPackage.read_verified(path)
            events = ledger.load(campaign_id)
            intents = ExternalOutbox(campaign_id=campaign_id, ledger=ledger).projection().intents
            chain_ok = ledger.verify_chain(campaign_id)
        return package, verified, events, intents, chain_ok

    seq_pkg, seq_verified, seq_events, seq_intents, seq_chain = _run_campaign("seq", 1)
    par_pkg, par_verified, par_events, par_intents, par_chain = _run_campaign("par", 4)

    assert seq_verified == seq_pkg
    assert par_verified == par_pkg
    assert seq_chain is True
    assert par_chain is True
    assert len(par_intents) == 6
    assert {iid: state.intent for iid, state in par_intents.items()} == {
        iid: state.intent for iid, state in seq_intents.items()
    }
    assert {
        iid: state.receipt.response
        for iid, state in par_intents.items()
        if state.receipt is not None
    } == {
        iid: state.receipt.response
        for iid, state in seq_intents.items()
        if state.receipt is not None
    }
    assert par_pkg.confirmation_report == seq_pkg.confirmation_report
    assert par_pkg.evidence == seq_pkg.evidence
    assert par_pkg.search_report == seq_pkg.search_report
    assert par_pkg.instrument == seq_pkg.instrument
    assert par_pkg.hypothesis == seq_pkg.hypothesis
    assert par_pkg.claim.model_dump(exclude={"created_at"}) == seq_pkg.claim.model_dump(
        exclude={"created_at"}
    )
    assert par_pkg.campaign_report.disposition == seq_pkg.campaign_report.disposition
    assert par_pkg.campaign_report.spent_units == seq_pkg.campaign_report.spent_units
    assert par_pkg.campaign_report.remaining_units == seq_pkg.campaign_report.remaining_units
    assert len(par_events) == len(seq_events)
    seq_attempts = [
        (event.aggregate_id, event.payload)
        for event in seq_events
        if event.event_type == "qualified_warpx_confirmation_attempt_completed"
    ]
    par_attempts = [
        (event.aggregate_id, event.payload)
        for event in par_events
        if event.event_type == "qualified_warpx_confirmation_attempt_completed"
    ]
    assert par_attempts == seq_attempts


def test_parallel_confirmation_runner_enforces_lpt_omp_and_failure_isolation(
    tmp_path: Path,
    cached_qualification,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instrument, base_adapter = qualified_fixture(tmp_path / "lpt", cached_qualification)
    design = default_warpx_confirmation_design(instrument.qualification)
    refined_barrier = threading.Barrier(3, timeout=5.0)
    observed_omp: list[str | None] = []
    omp_lock = threading.Lock()

    class _RecordingAdapter:
        def __init__(self, inner: WarpXAdapter, *, fail_experiment_id: str | None = None) -> None:
            self._inner = inner
            self._fail_experiment_id = fail_experiment_id

        def capabilities(self):
            return self._inner.capabilities()

        def validate(self, experiment):
            return self._inner.validate(experiment)

        def estimate_cost(self, experiment):
            return self._inner.estimate_cost(experiment)

        def compile_input(self, experiment):
            return self._inner.compile_input(experiment)

        def submit(self, run, *, idempotency_key: str):
            with omp_lock:
                observed_omp.append(os.environ.get("OMP_NUM_THREADS"))
            if self._fail_experiment_id and run.experiment_id == self._fail_experiment_id:
                raise RuntimeError("injected parallel submit failure")
            if "_refined_" in run.experiment_id:
                refined_barrier.wait()
            return self._inner.submit(run, idempotency_key=idempotency_key)

        def monitor(self, job):
            return self._inner.monitor(job)

        def retrieve(self, job):
            return self._inner.retrieve(job)

        def normalize(self, result):
            return self._inner.normalize(result)

        def cancel(self, job):
            return self._inner.cancel(job)

    monkeypatch.setenv("OMP_NUM_THREADS", "7")
    with SQLiteEventLedger() as ledger:
        report = WarpXConfirmationRunner(
            campaign_id="campaign_parallel_lpt_runner",
            ledger=ledger,
            instrument=instrument,
            adapter=_RecordingAdapter(base_adapter),
            design=design,
            max_workers=3,
        ).run()
        assert report.disposition is WarpXConfirmationDisposition.CONFIRMED
        assert len(report.attempts) == 6
        outbox_intents = ExternalOutbox(
            campaign_id="campaign_parallel_lpt_runner",
            ledger=ledger,
        ).projection().intents
        assert len(outbox_intents) == 6
        assert ledger.verify_chain("campaign_parallel_lpt_runner")
    assert observed_omp == ["1"] * 6
    assert os.environ.get("OMP_NUM_THREADS") == "7"

    _, fail_base = qualified_fixture(tmp_path / "fail", cached_qualification)
    refined_barrier.reset()
    with SQLiteEventLedger() as ledger:
        failed_report = WarpXConfirmationRunner(
            campaign_id="campaign_parallel_submit_failure",
            ledger=ledger,
            instrument=instrument,
            adapter=_RecordingAdapter(
                fail_base,
                fail_experiment_id="warpx_confirmation_coarse_seed_307_v1",
            ),
            design=design,
            max_workers=4,
        ).run()
        assert failed_report.disposition is WarpXConfirmationDisposition.INCONCLUSIVE
        assert len(failed_report.attempts) == 5
        assert len(failed_report.failures) == 1
        assert failed_report.failures[0].seed == 307
        assert failed_report.failures[0].resolution_id == "coarse"
        assert ledger.verify_chain("campaign_parallel_submit_failure")
