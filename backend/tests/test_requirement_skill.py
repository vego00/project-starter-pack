"""The SKILL.md files must carry procedure, verification and open questions from the design alone."""

import importlib.util
from pathlib import Path

from app.journey.build_plan import plan_build
from app.journey.design import ServiceDesign, Unknown
from app.journey.package import build_package
from app.registry.loader import load_registry

REGISTRY = load_registry()
_spec = importlib.util.spec_from_file_location(
    "validator_fixture", Path(__file__).parent / "test_design_validator.py"
)
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)
PATH = ".claude/skills/requirement-1/SKILL.md"


def make(**changes):
    design = ServiceDesign(**_fixture.valid_design())
    design = design.model_copy(update=changes)
    return build_package(plan_build(design, REGISTRY, "아이디어"))


def section(text, title):
    return text.split(f"## {title}")[1].split("\n## ")[0]


def requirement_edit(**changes):
    design = ServiceDesign(**_fixture.valid_design())
    return make(requirements=[design.requirements[0].model_copy(update=changes)])


def test_procedure_walks_the_requirements_nodes_with_their_ports():
    steps = section(make()[PATH], "구현 절차")

    assert steps.index("\n1. ") < steps.index("\n2. ")
    assert "answer" in steps and "`clean: str`" in steps and "`draft: str`" in steps
    assert "intake" not in steps  # not this requirement's node


def test_verification_provokes_failures_and_limits_and_records_results():
    checks = section(make()[PATH], "검증 절차")

    assert "강의 질문" in checks and "출처가 있다" in checks
    assert "완료 기준" in checks
    assert "실패" in checks and "최대 3회" in checks
    assert "docs/build-notes.md" in checks
    assert "E-2" not in checks  # another requirement's case


def test_uncertainty_is_handled_without_guessing():
    text = section(make()[PATH], "실패와 불확실할 때")

    assert "추측" in text and "사용자" in text


def test_the_skill_lists_what_the_design_does_not_say():
    unknown = Unknown(text="자료의 형식이 정해지지 않았다", blocks_confirmation=False)
    questions = section(make(unknowns=[unknown])[PATH], "설계에 없는 것과 빌더 질문")

    assert "자료의 형식이 정해지지 않았다" in questions
    assert "`draft`" in questions  # a port no state field declares
    assert "`clean`" not in questions  # this one is declared
    assert "샘플" in questions


def test_assumptions_and_missing_cases_are_flagged():
    questions = section(
        requirement_edit(evidence=None, eval_case_ids=[], core=False)[PATH],
        "설계에 없는 것과 빌더 질문",
    )

    assert "가정" in questions and "평가 사례가 없다" in questions


def test_verify_skill_is_a_procedure_with_a_record_per_case():
    verify = make()[".claude/skills/verify-design/SKILL.md"]

    assert "E-2" in verify and "찾지 못했다고 답한다" in verify
    assert "실제 결과" in verify and "통과" in verify and "docs/build-notes.md" in verify
