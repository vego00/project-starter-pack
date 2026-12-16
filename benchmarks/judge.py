"""Scores saved designs against each case's review criteria with Codex, blind.

Usage: uv run --locked python benchmarks/judge.py <picks.json> <out dir> [--parallel 4]

picks.json maps a label to {"case": id, "report": report dir name, "run": n}. Each design gets a
random ID; the judge sees only the case input, the card choices, the criteria, the design text
and the build files assembled from it, never the label, report or prompt version. Each call runs
`codex exec` in an empty folder, read-only, without saving the session, user config or rules, and
its answer must match a schema.
Results go to <out dir>/judge-<ID>.json; <out dir>/judge-key.json maps IDs back to labels. Scores
are not printed, so they can stay sealed until a person has scored the same designs.
"""

import argparse
import concurrent.futures as cf
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from app.journey.build_plan import plan_build  # noqa: E402
from app.journey.design import ServiceDesign  # noqa: E402
from app.journey.package import build_package  # noqa: E402
from app.registry.loader import load_registry  # noqa: E402

from benchmarks.codex_settings import JUDGE_EFFORT, JUDGE_MODEL, codex_model_args  # noqa: E402
from benchmarks.design_view import render_design  # noqa: E402
from benchmarks.replay_to_app import saved_design  # noqa: E402
from benchmarks.run import load_cases  # noqa: E402

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["scores", "builder_questions", "overall"],
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["criterion", "score", "quote", "reason"],
                "properties": {
                    "criterion": {"type": "integer"},
                    "score": {"type": "integer", "enum": [0, 1, 2]},
                    "quote": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
        },
        "builder_questions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["question", "kind"],
                "properties": {
                    "question": {"type": "string"},
                    "kind": {"type": "string", "enum": ["human_only", "in_unknowns", "missing"]},
                },
            },
        },
        "overall": {"type": "string"},
    },
}

INSTRUCTIONS = """당신은 서비스 설계를 채점하는 평가자다. 아래의 사용자 요구, 카드 선택, 채점 기준, 설계, 빌드 파일만 보고 채점한다.
빌드 파일은 설계와 카드 선택으로 만든, 코딩 에이전트가 받는 파일이다. 여기 보이지 않는 AGENTS.md, docs/lessons.md, build-service skill과 위 설계를 담은 docs/multi-agent-design.md도 묶음에 함께 들어 있다.

규칙:
- 기준마다 0(없음), 1(일부 충족), 2(충족) 중 하나를 준다. criterion에는 기준 번호를 쓴다.
- quote에는 근거가 된 설계나 빌드 파일 문장을 그대로 옮긴다. 근거가 없으면 빈 문자열로 둔다.
- reason에는 왜 그 점수인지 한 문장으로 쓴다.
- 설계에 적히지 않은 것을 있다고 가정하지 않는다.
- builder_questions에는 빌드 파일을 받은 코딩 에이전트가 되어, 구현을 시작하기 전이나 도중에 사용자에게 물어야 할 질문을 모두 적는다. 기술 스택·버전·모델·저장소·출력 양식처럼 정해지지 않았거나 파일끼리 맞지 않아 멈추게 되는 곳도 질문으로 적는다. kind는 셋 중 하나다. 비밀값 입력, 계정 발급, 결제·비용 한도 설정, 프로그램 설치처럼 사람 손으로만 할 수 있는 일이면 human_only. 승인 요청, 데이터를 써도 되는 범위 같은 판단은 human_only가 아니다. 설계의 미확인 사항(unknowns)에 같은 내용의 질문이 이미 있으면 in_unknowns. 설계가 정하지도 않았고 미확인 사항으로 묻지도 않았으면 missing. 물을 것이 없으면 빈 배열로 둔다.
- overall에는 이 설계를 실제로 쓸 수 있을지와 가장 큰 문제를 한두 문장으로 쓴다.
- 이 설계를 만든 방법이나 버전은 알려 주지 않는다. 파일을 읽거나 명령을 실행하지 말고 바로 답한다.
"""

# Every case gets these after its own criteria. They come from the author's C1 build trial
# (2026-11-23): the builder stopped on files that disagreed, so the judge has to see the files.
COMMON_CRITERIA = [
    "설계와 빌드 파일이 같은 대상(저장소, 검색 방식, 문서 양식, 모델)을 서로 다르게 쓰지 않는다",
    "미확인으로 남긴 사항을 다른 곳에서 정해진 것처럼 쓰지 않는다",
    "모델 제공자와 모델 서빙을 둘 다 골랐으면 각각 무엇에 쓰는지 정하거나 사용자에게 고를 질문을 "
    "남긴다 (하나만 골랐으면 충족)",
    # Author goal (2026-11-24/25): the service may ask many questions, but after the user answers
    # them the builder should have nothing left to ask but secrets. A question the design already
    # lists in unknowns can be asked in the service, so only questions it neither settles nor
    # lists count.
    "코딩 에이전트가 물어야 할 질문은 설계가 정했거나 미확인 사항으로 이미 묻고 있다 "
    "(builder_questions의 missing이 0~2개면 2, 3~6개면 1, 7개 이상이면 0)",
]
# The files built from the design and the cards. AGENTS.md, CLAUDE.md, settings and the
# templates are the same for every design, and the design document repeats the design text.
BUILD_FILES = [
    "BUILD.md",
    "docs/infrastructure.md",
    "docs/gates.md",
    ".claude/skills/verify-design/SKILL.md",
]


def build_files(case: dict, design: dict) -> str:
    files = build_package(
        plan_build(ServiceDesign(**design), load_registry(), case["spec"]["idea"])
    )
    # Fenced, so the files' own headings do not read as sections of this prompt.
    return "\n\n".join(f"### {name}\n\n~~~~\n{files[name].strip()}\n~~~~" for name in BUILD_FILES)


def build_prompt(case: dict, design: dict) -> str:
    spec = {k: v for k, v in case["spec"].items() if v not in (None, [], "")}
    items = case["human_review"] + COMMON_CRITERIA
    criteria = "\n".join(f"{i}. {c}" for i, c in enumerate(items, 1))
    return "\n\n".join(
        [
            INSTRUCTIONS,
            "## 사용자 요구\n\n" + json.dumps(spec, ensure_ascii=False, indent=1),
            "## 카드 선택\n\n" + json.dumps(case["selection"], ensure_ascii=False, indent=1),
            "## 채점 기준\n\n" + criteria,
            "## 설계\n\n" + render_design(design, "설계"),
            "## 빌드 파일\n\n" + build_files(case, design),
        ]
    )


def judge_one(prompt: str, timeout_s: int = 900) -> dict:
    with tempfile.TemporaryDirectory(prefix="judge-") as folder:
        schema = Path(folder, "schema.json")
        schema.write_text(json.dumps(SCHEMA), "utf-8")
        answer = Path(folder, "answer.json")
        done = subprocess.run(
            [
                shutil.which("codex.cmd") or shutil.which("codex") or "codex",
                "exec",
                "-",
                "--skip-git-repo-check",
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
                "-s",
                "read-only",
                "--output-schema",
                str(schema),
                "-o",
                str(answer),
                *codex_model_args(JUDGE_MODEL, JUDGE_EFFORT),
            ],  # fmt: skip
            input=prompt,
            cwd=folder,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_s,
        )
        if done.returncode != 0 or not answer.exists():
            return {"error": f"exit {done.returncode}", "stderr_tail": done.stderr[-500:]}
        return {"result": json.loads(answer.read_text("utf-8"))}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("picks")
    parser.add_argument("out")
    parser.add_argument("--parallel", type=int, default=4)
    args = parser.parse_args(argv)
    picks = json.loads(Path(args.picks).read_text("utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    key_file = out / "judge-key.json"
    key = json.loads(key_file.read_text("utf-8")) if key_file.exists() else {}
    jobs = []
    for label, pick in picks.items():
        if label in key.values():
            continue  # already judged
        jid = f"J-{secrets.token_hex(3).upper()}"
        key[jid] = label
        case = load_cases([pick["case"]])[0]
        design = saved_design(pick["report"], pick["case"], pick["run"])
        jobs.append((jid, case["id"], build_prompt(case, design)))
    key_file.write_text(json.dumps(key, ensure_ascii=False, indent=1), "utf-8")

    def run(job):
        jid, case_id, prompt = job
        print(f"start: {jid}", flush=True)
        result = {"id": jid, "case": case_id, "model": JUDGE_MODEL, "effort": JUDGE_EFFORT}
        result.update(prompt=prompt, **judge_one(prompt))
        (out / f"judge-{jid}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=1), "utf-8"
        )
        print(f"{'FAILED' if 'error' in result else 'done'}: {jid}", flush=True)

    with cf.ThreadPoolExecutor(args.parallel) as pool:
        list(pool.map(run, jobs))
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
