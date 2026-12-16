# Build 1 5개 팀 기준 A/B 설계 품질 평가

실제 교육 프로젝트 5개 팀의 구현 결과물을 기준 답안(Reference)으로 삼아, 동일한 Day-0 요구사항을 입력했을 때 **일반 LLM 직접 설계(Arm A)**와 **프로젝트 스타터팩 설계·빌드 묶음(Arm B)**이 기술적 해결 과제를 얼마나 반영하는지 블라인드 비교한다.

평가 기준은 공통 8개 항목(각 0/1/2점, 팀당 16점, 5팀 합계 80점)이며, **Dev 3팀(`team1`, `team4`, `team5`)**과 **Hold-out 2팀(`team2`, `team3`)**으로 분리해 개선 과적합을 방지한다.

## 자료 준비 (저장소 외부 관리)

팀 원자료, Day-0 입력, 루브릭, 참고 제출물은 저작권·데이터 누수 방지를 위해 **저장소 밖 로컬 폴더**에 둔다. 이 저장소에는 `team1`~`team5`의 원문이나 루브릭 파일을 추적하지 않는다.

```text
<local-dataset-root>/
  team1/ ... team5/
    input.yaml      # 프로젝트 시작 시점의 요구사항·제약만 포함 (결과물 혼합 금지)
    rubric.yaml     # 공통 8개 항목 기준과 reference 내 근거 파일 위치
    reference/      # 실제 팀 최종 구현·발표 자료 (실행 중 PSP/일반 LLM에 비노출)
```

## 실행

저장소 루트에서 실행한다.

```bash
# 1) 모의(mock) 사전 검증 (비용 없음)
uv run --locked python benchmarks/build1.py /path/to/build1-eval /tmp/out-mock --ab --mock

# 2) 실제 모델 A/B 블라인드 평가 (Dev 또는 전체, 비용/제공자 확인 후 실행)
uv run --locked python benchmarks/build1.py /path/to/build1-eval /tmp/out-ab \
  --ab --split all --provider agy --decider jev --judge --judge-backend codex

# 3) 기존 Arm A 기준선 유지 + Arm B 재평가
uv run --locked python benchmarks/build1.py /path/to/build1-eval /tmp/out-stage3 \
  --ab --split all --provider agy --decider jev --judge --judge-backend codex \
  --reuse-baseline /path/to/prior-baseline-run
```

- `summary.md`에는 팀별·Dev/Hold-out 소계·8개 항목별 비교 요약이 저장되고, `results.json`에는 블라인드 매핑과 원문 인용(`quote`)이 남는다.
- 원문 인용은 생성된 아티팩트(`psp.zip` 평탄화 텍스트 또는 `baseline.md`)에 실제로 존재하는지 코드로 검증하며, 해시·기준 누락·인용 불일치는 오류로 차단한다.
- AI 블라인드 설계 채점, 독립 코딩 에이전트 오프라인 구현, 실제 사람 평가는 항상 별도로 구분해 기록한다.
