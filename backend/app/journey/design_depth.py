"""Flags a design whose requirements name work a builder cannot start from the text alone.

Each rule reads what the user asked for (requirements), and when it finds a topic such as joining
data or judging from evidence, looks for the details a builder needs anywhere in the design. These
are warnings: keyword cues can miss, so they prompt the designer to be concrete, never block.
"""

import re

from app.journey.design import ServiceDesign

MIN_EVAL_CASES = 3

# (rule_id, cue in the requirements, details that must appear somewhere, message)
_TOPICS: list[tuple[str, str, tuple[str, ...], str]] = [
    (
        "depth.join_unspecified",
        r"합쳐|합치|병합|결합|조인|join|통합",
        (r"키|key|기준 (?:컬럼|열|필드)", r"중복|결측|정제|형식|표기|정규화|단위"),
        "자료를 합친다고 했는데 무엇을 기준(키)으로 맞추고 어떻게 정제하는지(중복·결측·형식)가 없어요",
    ),
    (
        "depth.calc_not_checked",
        r"계산|집계|합계|평균|비율|산출|수치|건수",
        (r"재계산|검산|교차|대조|일치|독립",),
        "수치를 계산한다고 했는데 모델이 말한 수치를 코드로 계산한 값과 대조하는 단계나 사례가 없어요",
    ),
    (
        "depth.judgement_unbounded",
        r"판단|판정|이상 여부|위험|적합|합격|불량",
        (r"근거|출처|증거", r"보류|확신|불확실|판단하지 않|사람에게 넘"),
        "판단을 한다고 했는데 판단 근거를 남기는 방법과 근거가 약할 때 보류하는 규칙이 없어요",
    ),
    (
        "depth.run_not_traceable",
        r"이력|추적|재현|감사|이전 결과|지난 결과",
        (r"run[_ ]?id|실행 ?(?:id|번호|식별)|버전",),
        "이력을 추적한다고 했는데 실행마다 붙는 식별자(run id)와 입력·결과를 묶는 방법이 없어요",
    ),
]
_REQUIREMENT_FIELDS = ("problem", "success_example", "input", "expected_output", "evidence")
_REPEAT_RULE = r"중복|이미 처리|두 번|한 번만|재제출|멱등|다시 (?:눌|보내|제출)"


def _requirement_text(design: ServiceDesign) -> str:
    return "\n".join(
        str(getattr(req, field) or "")
        for req in design.requirements
        for field in _REQUIREMENT_FIELDS
    )


def _design_text(design: ServiceDesign) -> str:
    parts = [_requirement_text(design)]
    for node in design.nodes:
        ports = [port.name for port in (*node.inputs, *node.outputs)]
        parts += [node.id, node.responsibility, node.done_when, node.on_failure, *ports]
    for task in design.tasks:
        parts += [task.title, task.inputs, task.produces, task.verify_by]
    for case in design.eval_cases:
        parts += [case.given, case.expect]
    parts += [field.name for field in design.state_fields]
    return "\n".join(parts)


def depth_issues(design: ServiceDesign) -> list[tuple[str, str]]:
    """(rule_id, message) pairs; the caller picks the severity."""
    found = []
    wanted = _requirement_text(design)
    everything = _design_text(design)
    for rule_id, cue, details, message in _TOPICS:
        if re.search(cue, wanted, re.IGNORECASE) and not all(
            re.search(detail, everything, re.IGNORECASE) for detail in details
        ):
            found.append((rule_id, message))

    for node in design.nodes:
        if node.kind != "human":
            continue
        own = " ".join([node.responsibility, node.done_when, node.on_failure])
        cases = " ".join(f"{case.given} {case.expect}" for case in design.eval_cases)
        if not re.search(_REPEAT_RULE, f"{own} {cases}"):
            found.append(
                (
                    "depth.approval_repeatable",
                    f"사람 확인 노드 {node.id}에 같은 요청이 두 번 들어오거나 두 번 눌렸을 때 "
                    "어떻게 하는지가 없어요",
                )
            )

    if any(req.core for req in design.requirements) and len(design.eval_cases) < MIN_EVAL_CASES:
        found.append(
            (
                "depth.eval_cases_thin",
                f"평가 사례가 {len(design.eval_cases)}개예요. 정상, 문제가 있는 경우, "
                "애매한 경우를 각각 하나 이상 넣어요",
            )
        )
    return found
