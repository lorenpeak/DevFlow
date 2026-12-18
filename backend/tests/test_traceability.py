from types import SimpleNamespace
from coding_engine.services.traceability import matrix, passing_ids
from coding_engine.services.repair import repair_evidence
import json


def test_coverage_is_conservative():
    doc = "## 需求摘要\n" + json.dumps({"mvp_features": [{"name": s} for s in ["登录", "注销", "修改密码"]]})
    t = SimpleNamespace(title="登录与注销", description="", acceptance_criteria=[], id="t", attempts=2, order_index=1,
                        status="PASSED", review_findings=[{"status":"PASSED", "requirement_ids":["REQ-001"]}])
    result = matrix(doc, [t])
    assert result["verified"] == 1 and result["total"] == 3
    assert [row["status"] for row in result["rows"]] == ["VERIFIED", "NO_EVIDENCE", "UNMAPPED"]
    assert "attempt-2" in result["rows"][0]["evidence"][0]
    t.status = "FAILED"
    assert matrix(doc,[t])["verified"] == 0
    assert matrix("", [t])["total"] == 0


def test_evidence_needs_explicit_pass():
    assert passing_ids("ok 1 - REQ-001 # SKIP") == set()
    assert passing_ids("test.py::test_REQ_001_login PASSED [100%]") == {"REQ-001"}
    assert passing_ids("✔ REQ-003 登录") == {"REQ-003"}
    assert not passing_ids("FAILED REQ-001")


def test_repair_stops_repeated_failure():
    msg = "AssertionError: assert 422 == 200"
    first = repair_evidence(msg, None)
    assert first["code"] == "contract" and first["retryable"]
    assert not repair_evidence(msg, first["signature"])["retryable"]
    assert repair_evidence("error TS2322: unexpected", first["signature"])["retryable"]
    assert repair_evidence("normal", None) is None
