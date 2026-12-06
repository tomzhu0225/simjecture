from __future__ import annotations

import json

from conjecture_solver.models import HypothesisNode
from conjecture_solver.schema_export import PUBLIC_MODELS, export_schemas


def test_schema_export_is_stable_and_checkable(tmp_path) -> None:
    assert not export_schemas(tmp_path)
    assert {path.stem for path in tmp_path.glob("*.json")} == {
        f"{model.__name__}.schema" for model in PUBLIC_MODELS
    }
    one_schema = tmp_path / "HypothesisNode.schema.json"
    document = json.loads(one_schema.read_text())
    assert document["title"] == "HypothesisNode"
    one_schema.write_text("{}\n")
    assert export_schemas(tmp_path, check=True) == [str(one_schema)]


def test_schema_export_check_detects_stale_files(tmp_path) -> None:
    assert not export_schemas(tmp_path, models=(HypothesisNode,))
    assert not export_schemas(tmp_path, check=True, models=(HypothesisNode,))
    stale_schema = tmp_path / "UnexpectedOrphan.schema.json"
    stale_schema.write_text("{}\n")
    assert export_schemas(tmp_path, check=True, models=(HypothesisNode,)) == [
        str(stale_schema)
    ]
    missing_dir = tmp_path / "does-not-exist"
    assert export_schemas(missing_dir, check=True, models=(HypothesisNode,)) == [
        str(missing_dir / "HypothesisNode.schema.json")
    ]

