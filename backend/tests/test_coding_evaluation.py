import json
import pytest
from coding_evaluation import benchmark, compare


def test_frozen_command_regression():
    results = benchmark()
    assert results["total"] == results["candidate"] == 20
    assert len({r["id"] for r in results["cases"]}) == 20
    assert results["baseline"] < results["candidate"]


def test_pairing_and_unknown_metrics(tmp_path):
    manifest = tmp_path / "pairs.json"
    manifest.write_text(json.dumps([{"id":"a", "baseline":"old", "candidate":"new", "candidate_oracle_pass":False}]))
    data = dict(revision="same",executor="codex",coding_tasks=1,first_pass=1,recovered=0,retried=0,
                status="SUCCESS", seconds=2, context_tokens_estimate=123, cost=None)
    for name in ["new","old"]:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "metrics.json").write_text(json.dumps(dict(data,run_id=name)))
        (folder / "coverage.json").write_text(json.dumps(dict(total=2, verified=1)))
    result = compare(manifest)
    assert result["baseline"]["false_pass_rate"] is None
    assert result["candidate"]["false_pass_rate"] == 1
    assert result["baseline"]["evidence_rate"] == .5
    assert result["candidate"]["cost_per_success"] is None
    assert result["candidate"]["retry_recovery_rate"] is None
    (folder / "metrics.json").write_text(json.dumps(dict(data,run_id="old",revision="other")))
    with pytest.raises(ValueError, match="unmatched"):
        compare(manifest)
