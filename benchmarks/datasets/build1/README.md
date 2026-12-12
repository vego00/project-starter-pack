# Build1 4팀 스킬 자체 평가

대상은 팀원의 실력이나 제출물 품질이 아니라, 스타터팩 ZIP 안의 SKILL.md만 받은 빌더가 4팀의 결과물을 어디까지 재현하도록 안내받는가이다. BUILD.md와 워크플로 골격은 이 점수에 포함하지 않는다.

목표는 기존 8개 기준을 각각 2점으로 충족하는 16/16점이다.

## 4팀 자료 준비

저장소 밖에 4팀 작업 폴더를 만든다. 4팀의 입력·평가 기준 예시는 이 디렉터리의 team4에 있다.

- input.yaml에는 당시 과제 설명과 확인된 카드 선택만 둔다. 모의 입력에 대한 가정은 주석에 표시한다. 실제 서비스에서는 과제와 당시 제공한 원자료만 입력하고 다운로드한 ZIP을 팀 폴더의 package.zip으로 둔다.
- reference/에는 내려받은 팀 제출물을 둔다. 팀 폴더 안의 rubric.yaml에는 결과물이 실제로 보여 주는 작업마다 requirement, evidence(파일명), location(노트북 절이나 워크플로 노드 등)을 적는다. 추가로 필요한 파일은 also_required로 지정한다. 근거의 의미는 기준 작성 시 확인하고 실행기는 파일 존재 여부를 검사한다.

## 실행

저장소 루트에서 실행한다. 출력 경로는 실행마다 새로 지정한다.

    uv run --locked python benchmarks/build1.py /path/to/team4 reports/build1-preflight
    uv run --locked python benchmarks/build1.py /path/to/team4 reports/build1-mock --mock

첫 명령은 ZIP과 근거를 확인하고 4팀 심사 입력을 만든다. 두 번째는 실제 서비스의 여정과 ZIP 생성 코드를 모의 의존성으로 실행한다. 공개 입력만 전달하며 정답 자료는 여정에 전달하지 않는다. mock.zip을 팀 폴더에 두면 다음 실행에서 재사용한다. package.zip이 있으면 해당 파일이 우선이다.

모델 사용 범위와 비용 확인 후 첫 명령에 --judge를 붙이면 Codex를 1회 호출한다(240초 제한). 각 요구를 없음 0 / 일부 1 / 구체적 절차와 검증 있음 2로 채점한다. 부분·완전 충족은 실제 스킬 원문 인용이 있어야 집계한다.

기존 AI 평가를 재검산하려면 --reviews /path/to/reviews를 사용한다. team4.json에는 사전 실행 results.json에 있는 package_sha256, rubric_sha256과 grader, scores를 넣는다. scores 항목은 criterion(1부터), score, quote, reason이다. 사전 실행의 모의 ZIP을 쓸 때는 그 파일을 그대로 복사한다. 해시 불일치, 기준 누락·중복, 인용 불일치는 오류다.

summary.md에는 4팀의 상태와 점수가, results.json에는 기준별 근거와 인용이 남는다. ZIP과 심사 입력에는 내부 자료가 들어갈 수 있으므로 로컬에서 관리한다. 실제 재현 확인은 새 빌더에게 스킬과 원래 입력만 제공하고, 생성 결과를 원본과 대조한 뒤 작성자 피드백을 별도로 기록한다.
