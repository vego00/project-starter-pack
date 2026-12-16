"""Offline tests for the Build 1 multi-team A/B blind benchmark runner."""

import json
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks import build1  # noqa: E402


def _make_team_dir(base: Path, name: str = "team1", *, with_ref: bool = True) -> Path:
    tdir = base / name
    (tdir / "reference").mkdir(parents=True)
    if with_ref:
        (tdir / "reference" / "evidence.ipynb").write_text("{}", encoding="utf-8")
    (tdir / "input.yaml").write_text(
        yaml.safe_dump(
            {
                "spec": {
                    "idea": "세탁기 조립 라인의 정지 기록을 분석해 월간 보고서를 만들고 싶습니다.",
                    "goal": "담당자가 확인된 정지 원인만 보고할 수 있는 상태",
                },
                "selection": {"backend.implementation": "n8n"},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (tdir / "rubric.yaml").write_text(
        yaml.safe_dump(
            [
                {
                    "dimension": "핵심 요구사항 반영",
                    "requirement": "정지 기록을 분류해 월간 보고서를 생성한다.",
                    "evidence": "evidence.ipynb",
                    "location": "셀 1",
                },
                {
                    "dimension": "예외 처리 및 실패 대응",
                    "requirement": "빈칸이나 중복 기록을 감지해 처리한다.",
                    "evidence": "evidence.ipynb",
                    "location": "셀 2",
                },
            ],
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return tdir


def test_missing_reference_and_path_traversal_are_caught(tmp_path):
    missing_dir = _make_team_dir(tmp_path, "team_missing", with_ref=False)
    rec = build1.evaluate_team(
        "team_missing",
        missing_dir,
        tmp_path / "out1",
        ab=True,
        provider="mock",
        decider="mock",
        judge_backend="none",
        skills_only=False,
        settings=build1.Settings(),
    )
    assert rec["status"] == "awaiting_reference"
    assert rec["missing"] == ["evidence.ipynb"]

    bad_crit = [build1.Criterion(requirement="x", evidence="../secret.txt", location="1")]
    with pytest.raises(ValueError, match="invalid evidence path"):
        build1.check_references(missing_dir, bad_crit)


def test_read_bundle_docs_includes_design_and_skills_but_skips_antislop(tmp_path):
    zp = tmp_path / "sample.zip"
    with ZipFile(zp, "w") as archive:
        archive.writestr("starter-pack/BUILD.md", "# Build")
        archive.writestr("starter-pack/AGENTS.md", "# Static rules")
        archive.writestr("starter-pack/docs/multi-agent-design.md", "# Design")
        archive.writestr("starter-pack/agents/analyst.md", "# Analyst")
        archive.writestr("starter-pack/.claude/skills/requirement-1/SKILL.md", "# Req 1")
        archive.writestr("starter-pack/.claude/skills/antislop/SKILL.md", "# Antislop")

    full = build1.read_bundle_docs(zp, skills_only=False)
    assert set(full) == {
        "starter-pack/BUILD.md",
        "starter-pack/docs/multi-agent-design.md",
        "starter-pack/agents/analyst.md",
        "starter-pack/.claude/skills/requirement-1/SKILL.md",
    }
    skills = build1.read_bundle_docs(zp, skills_only=True)
    assert set(skills) == {"starter-pack/.claude/skills/requirement-1/SKILL.md"}


def test_validate_scores_enforces_verbatim_quotes_and_flattens_blind_doc():
    docs = {
        "starter-pack/BUILD.md": "실행마다 run_id를 남기고\n중복 제출을 차단한다.",
        "starter-pack/docs/gates.md": "승인 전에는 외부 메일을 보내지 않는다.",
    }
    flattened = build1.flatten_for_judge(docs)
    assert "starter-pack/" not in flattened
    assert "## 설계 섹션 1" in flattened and "## 설계 섹션 2" in flattened

    ok = build1.validate_scores(
        [
            {
                "criterion": 1,
                "score": 2,
                "quote": "실행마다 run_id를 남기고 중복 제출을 차단한다.",
                "reason": "구체적 절차 명시",
            },
            {"criterion": 2, "score": 0, "quote": "", "reason": "누락"},
        ],
        count=2,
        docs=docs,
    )
    assert ok[0]["files"] == ["starter-pack/BUILD.md"]
    assert ok[1]["files"] == []

    with pytest.raises(ValueError, match="absent from candidate text"):
        build1.validate_scores(
            [
                {"criterion": 1, "score": 1, "quote": "문서에 없는 허위 인용", "reason": "거짓"},
                {"criterion": 2, "score": 0, "quote": "", "reason": "없음"},
            ],
            count=2,
            docs=docs,
        )


def test_format_baseline_prompt_passes_all_non_empty_spec_fields():
    prompt = build1.format_baseline_prompt(
        {
            "spec": {
                "idea": "라인 정지 분석",
                "budget": "무료로만",
                "has_gpu": False,
                "data_traits": ["개인정보 포함"],
            },
            "selection": {"backend.implementation": "n8n"},
        }
    )
    assert "무료로만" in prompt
    assert "has_gpu: False" in prompt
    assert "개인정보 포함" in prompt
    assert "backend.implementation: n8n" in prompt


def test_mock_ab_preflight_writes_blind_prompts_and_summary(tmp_path):
    root = tmp_path / "eval_root"
    _make_team_dir(root, "team1")
    out = tmp_path / "report"

    rc = build1.main([str(root), str(out), "--ab", "--mock"])
    assert rc == 0
    results = json.loads((out / "results.json").read_text("utf-8"))
    assert results["meta"]["ab"] is True
    assert len(results["teams"]) == 1
    team = results["teams"][0]
    assert team["status"] == "awaiting_judge"
    assert set(team["arms"]) == {"baseline", "psp"}
    assert (out / "team1" / "psp.zip").is_file()
    assert (out / "team1" / "baseline.md").is_file()
    blind = json.loads((out / "team1" / "blind-key.json").read_text("utf-8"))
    assert set(blind) == {"baseline", "psp"}
    for blind_id in blind.values():
        prompt = (out / "team1" / f"judge-prompt-{blind_id}.txt").read_text("utf-8")
        assert "starter-pack/" not in prompt
        assert "baseline.md" not in prompt


def test_render_summary_aggregates_ab_scores_by_team_and_dimension():
    meta = {
        "provider": "gemini",
        "decider": "jev",
        "model": "gemini-3.8-flash",
        "judge_backend": "gemini",
        "judge_model": "gemini-3.8-flash",
        "ab": True,
        "skills_only": False,
    }
    records = [
        {
            "team": "team1",
            "status": "scored",
            "criteria": [
                {"dimension": "핵심 요구사항 반영", "requirement": "r1"},
                {"dimension": "검증 가능성", "requirement": "r2"},
            ],
            "arms": {
                "baseline": {
                    "points": 2,
                    "maximum": 4,
                    "scores": [{"criterion": 1, "score": 2}, {"criterion": 2, "score": 0}],
                    "meta": {},
                },
                "psp": {
                    "points": 4,
                    "maximum": 4,
                    "scores": [{"criterion": 1, "score": 2}, {"criterion": 2, "score": 2}],
                    "meta": {"design_source": "model"},
                },
            },
        }
    ]
    md = build1.render_summary(meta, records)
    assert "| team1 | dev | scored | 2/4 | 4/4 | +2 | model |" in md
    assert "| **DEV 소계 (1팀)** | dev | scored | **2/4** | **4/4** | **+2** | - |" in md
    assert "| 검증 가능성 | 0/2 | 2/2 | +2 |" in md
