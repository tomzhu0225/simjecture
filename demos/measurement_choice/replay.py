"""Check two competing measurement plans with local, untracked evidence."""

import json
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from conjecture_solver.mvp_claims import (
    ClaimEvidenceProvenance,
    ClaimEvidenceValidationCheck,
    ClaimKind,
    ClaimRelation,
    MVPClaimLedgerStore,
)

# Two settings at two operating conditions. A setting needs both conditions to pass.
WORLDS = tuple(product((False, True), repeat=4))
REFERENCE = (0, 1, 1)
CANDIDATES = {"keep": (1, 2, 0), "trade": (2, 0, 3)}


def success(world):
    a, b, c, d = world
    return (a and b) or (c and d)


def certified(plan, world):
    """The first result chooses the second measurement. Check all compatible worlds."""
    first, if_fail, if_pass = plan
    second = if_pass if world[first] else if_fail
    possible = {
        success(other)
        for other in WORLDS
        if other[first] == world[first] and other[second] == world[second]
    }
    return len(possible) == 1


def report(plan):
    resolved = [w for w in WORLDS if certified(plan, w)]
    losses = [w for w in WORLDS if certified(REFERENCE, w) and w not in resolved]
    return {
        "reference": list(REFERENCE),
        "plan": list(plan),
        "budget": 2,
        "resolved": len(resolved),
        "lost": len(losses),
        "first_loss": losses[0] if losses else None,
    }


def check(root):
    path = root / "ledger.json"
    title = "Can a replacement preserve every definite verdict within two measurements?"
    ledger = MVPClaimLedgerStore(path, root_hypothesis=title)
    claim = "claim_preservation"
    ledger.register(
        claim_id=claim,
        statement="A proposed plan preserves every verdict available under the reference plan.",
        kind=ClaimKind.SCIENTIFIC,
        relation=ClaimRelation.REFINES,
        parent_id="claim_root",
        rationale="An average improvement could hide a lost verdict in one operating condition.",
        iteration=1,
    )
    checks = (
        ClaimEvidenceValidationCheck(json_path="budget", expected_value=2),
        ClaimEvidenceValidationCheck(json_path="lost", expected_value=0),
    )
    ledger.register_evidence_contract(
        claim_id=claim,
        observable="Count of previously resolvable tables left open by a new plan.",
        expected_outcomes="Zero lost verdicts, or a concrete table where a verdict was lost.",
        decision_rule="Check the comparison against the fixed reference after two readings.",
        required_observation="Recompute the decision on every possible table.",
        uncertainty_criterion="All sixteen binary tables are admissible.",
        inconclusive_conditions="An incomplete enumeration cannot establish preservation.",
        validation_checks=checks,
        iteration=2,
    )
    for i, (name, plan) in enumerate(CANDIDATES.items()):
        data = report(plan)
        body = (json.dumps(data, sort_keys=True) + "\n").encode()
        file = root / f"{name}.json"
        file.write_bytes(body)
        ledger.link_evidence(
            claim_id=claim,
            path=file.name,
            note="Illustrative enumeration generated outside the study runner.",
            observation_sufficient=False,
            observation_note="Leave this uncommissioned example open for independent review.",
            provenance=ClaimEvidenceProvenance(
                sha256=sha256(body).hexdigest(), bytes=len(body), tracked=False
            ),
            evidence_document=data,
            iteration=3 + i,
        )

    saved = MVPClaimLedgerStore(path, root_hypothesis=title).ledger.by_id()[claim]
    results = []
    for item in saved.evidence:
        body = (root / item.path).read_bytes()
        if sha256(body).hexdigest() != item.provenance.sha256:
            raise ValueError("Evidence bytes changed")
        data = json.loads(body)
        results.append((item.path, data["resolved"], data["lost"], item.validation_passed))
    if saved.status.value != "open" or any(link.observation_sufficient for link in saved.evidence):
        raise ValueError("Untracked examples must remain open")
    return results


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        records = check(Path(folder))
    if records != [("keep.json", 8, 0, True), ("trade.json", 8, 3, False)]:
        raise ValueError(records)
    for name, resolved, lost, passed in records:
        print(f"{name}  resolved={resolved}/16  lost={lost}  contract={passed}")
