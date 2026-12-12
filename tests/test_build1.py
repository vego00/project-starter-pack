import json
from zipfile import ZipFile

import pytest

from benchmarks.build1 import evaluate


def test_held_out_review_and_missing_evidence(tmp_path):
    team = tmp_path / "team4"
    team.mkdir()
    (team / "rubric.yaml").write_text(
        "- requirement: 승인\n  evidence: result.txt\n  location: 1쪽"
    )
    assert evaluate(team, tmp_path, False, False)["status"] == "awaiting_reference"
    (team / "reference").mkdir()
    (team / "reference/result.txt").write_text("private reference")
    assert evaluate(team, tmp_path, False, False)["status"] == "awaiting_package"
    with ZipFile(team / "package.zip", "w") as bundle:
        bundle.writestr("project/skills/approve/SKILL.md", "Wait for approval.")
        bundle.writestr("project/BUILD.md", "not graded")
    report = evaluate(team, tmp_path, False, False)
    prompt = (tmp_path / "judge-prompt.txt").read_text()
    assert "private reference" not in prompt and "not graded" not in prompt
    review = {k: report[k] for k in ("package_sha256", "rubric_sha256")}
    review.update(
        grader="fixture", scores=[dict(criterion=1, score=1, quote="approval", reason="partial")]
    )
    file = tmp_path / "team4.json"
    file.write_text(json.dumps(review))
    assert evaluate(team, tmp_path, False, False, tmp_path)["points"] == 1
    review["scores"][0]["quote"] = "not graded"
    file.write_text(json.dumps(review))
    with pytest.raises(ValueError, match="quote"):
        evaluate(team, tmp_path, False, False, tmp_path)
    review["rubric_sha256"] = "stale"
    file.write_text(json.dumps(review))
    with pytest.raises(ValueError, match="fingerprint"):
        evaluate(team, tmp_path, False, False, tmp_path)
