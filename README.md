# 프로젝트 스타터팩 · Project Starter Pack

> Multi-Agent 프로젝트에 필요한 결정을 카드로 비교하며 직접 고르면, 결정 이유가 담긴 설계 문서를 만들어주는 서비스.

현재 단계와 다음 작업, 실제로 확인한 결과는 [프로젝트 노션 홈](https://app.notion.com/p/40f96199efb380ddb7ddeac8ca9d82dd)에서 확인한다.

## 왜 만드는가

막연한 불편을 실제로 개발하고 검증할 수 있는 프로젝트로 바꾸는 과정을 돕는다.
문서 개수나 에이전트 개수를 늘리는 것보다, 사용자가 다음 개발 행동을 결정할 수 있는지가 중요하다.

## 방향

- **확정:** 사용자가 결정 카드를 비교해 직접 고른다. 시스템은 추천과 근거, 영향 범위를 보여준다.
- **확정:** 오케스트레이션은 LangGraph, 다음 카드와 충돌 판정은 결정론적 코드로 처리한다.
- **제안:** 첫 MVP는 결정 여정과 검증 가능한 설계 패키지 생성에 집중한다.
- **후속 검토:** 생성한 에이전트 실행, 코드 생성, 저장소 구성, 사용자 프로젝트의 인프라 생성 및 배포.

이 저장소는 스타터팩을 생성하는 서비스 자체의 설계 공간이다. 사용자가 받는 스타터팩은 별도의 생성 결과물이다.

## 학습 지식 적용

초기에는 부트캠프에서 배운 방법론과 자료를 활용하고, 이후 다른 교육·개인 학습 자료로 확장한다. 강의가 진행 중인 지금은 사람이 확인한 필기만 수동으로 연결하고, 자료가 쌓이면 검색으로 확장한다. 자료의 성격에 따라 기본 지침, 워크플로, RAG로 검색할 지식, 검증 기준으로 구분하여 적용한다. 적용한 자료의 출처와 버전을 추적한다.

우선 에이전트를 설계하는 과정에 학습 지식을 연결한다. 생성된 에이전트가 실행 중 지식을 검색하는 기능은 실행 단계에서 확장한다. 구체적인 검색 기술과 모델은 아직 미확정이다.

## 문서 관리

상세 기획·설계·로드맵은 [노션](https://app.notion.com/p/40f96199efb380ddb7ddeac8ca9d82dd)에서 관리하고, 작업 현황은 [Unified Backlog](https://app.notion.com/p/40f96199efb381e387c2e4ffbfbeedf9)에서 관리한다. 초기 docs는 [이전 커밋](https://github.com/vego00/project-starter-pack/tree/e7a14043bf6383df81d865314714bc9c76254576/docs)에 보존되어 있다.

## 저장소 구조와 브랜치

| 경로 | 용도 |
| --- | --- |
| pyproject.toml, uv.lock | uv 워크스페이스, 공통 개발 도구, 의존성 잠금 |
| compose.yaml | FE·BE·PostgreSQL 로컬 컨테이너 실행 |
| compose.prod.yaml | 운영 VM용 덮어쓰기. FE를 Nginx 정적 이미지로 바꾼다 |
| frontend/ | 사용자 웹 UI (npm) |
| backend/ | API와 서비스 로직 (워크스페이스 멤버) |
| agents/ | 재사용 가능한 에이전트 구성 (추후 멤버 추가) |
| benchmarks/datasets/, benchmarks/evaluators/ | 평가 데이터와 평가기 (추후 멤버 추가) |
| infrastructure/docker/, infrastructure/kubernetes/ | 환경·배포 구성 공간 |
| reports/ | 기계 생성 평가 결과 |
| tests/ | 테스트 |
| experiments/ | experiment 브랜치 전용 실험 |

experiment 브랜치에는 01_jev, 02_reasoning_graph, 03_mcp_tool_use, 04_agent_serving 실험 폴더를 둔다. main에는 experiments/를 추적하지 않는다. 검증된 결과만 제품 경로로 옮겨 반영하며 실험 브랜치를 통째로 병합하지 않는다. .gitignore만으로 추적 파일 유입을 막을 수 없으므로 CI에서도 main의 experiments/ 유입을 검사한다.

.gitkeep만 있는 폴더는 준비 구조이며, 기능 구현 또는 인프라 도입 확정을 의미하지 않는다.

## 로컬 실행

기본값은 mock이다. 이때 결정 카드의 추천은 카드 기본값이며 프로젝트를 분석한 결과가 아니다.
실제 모델을 쓰려면 `.env`에 키를 넣고 `APP_PROVIDER=gemini`, `APP_DECIDER=jev`로 바꾼 뒤 연결을 확인한다.
이때 프로젝트 아이디어가 Gemini API와 Jev 경로(`APP_JEV_ROUTE`)로 전송된다. 무료 경로에는 실제 고객 정보나 기밀을 넣지 않는다.

```bash
uv run python scripts/smoke_models.py
```

```bash
# 로컬 환경 (uv, Node.js 22.12 이상)
uv sync
npm --prefix frontend ci
cp .env.example .env          # 이미 있으면 건너뛴다
docker compose up -d postgres # 여정 저장에 필요하다
./scripts/dev.sh

# 또는 컨테이너
docker compose up --build

# 운영용 프런트(Nginx가 빌드한 정적 파일 제공)로 실행
docker compose -f compose.yaml -f compose.prod.yaml up --build
```

웹 UI는 http://127.0.0.1:5173, API 문서는 http://127.0.0.1:8000/docs 에서 확인한다.

기존 VM에서 프런트엔드를 HTTP 80번 포트로 제공하려면 Compose가 읽는 기존 `.env`에 `FRONTEND_PUBLISH=0.0.0.0:80`을 지정한다. 이 값을 생략하면 로컬에서는 `127.0.0.1:5173`으로만 접속할 수 있다.

새 Python 멤버를 추가할 때는 해당 폴더에 pyproject.toml을 만들고 루트 pyproject.toml의 `tool.uv.workspace.members`에 등록한 뒤 `uv lock`을 실행한다.

## 빌드 시험

작성자가 묶음 zip으로 Antigravity(agy)에게 서비스를 만들게 하고 결과물을 평가한다. `scripts/build_distro.sh`는 빌드마다 새 WSL 배포판을 꺼내 쓴다. 빌더는 이 저장소, 이전 빌드, 작성자 홈, Windows 파일, 작성자 Docker를 볼 수 없다. 작성자의 Ubuntu WSL에서 실행한다.

```bash
bash scripts/build_distro.sh base     # 한 번: 기본 배포판 psp-builder-base 만들기 (약 230MB 내려받기)
bash scripts/build_distro.sh login    # 한 번: 빌드용 Google 계정으로 agy 로그인, base.tar 저장
bash scripts/build_distro.sh build [묶음.zip] [이름]   # 빌드 (zip을 생략하면 Downloads의 최신 starter-pack*.zip)
bash scripts/build_distro.sh status   # base.tar와 빌드 배포판 목록
bash scripts/build_distro.sh clean psp-build-<이름>-<시각>   # 또는 clean all
```

- 파일 위치: 배포판 디스크와 `base.tar`(약 1.2GB)는 `C:\Users\141\wsl\psp-builder\`(`DISTRO_DIR`), 빌드 결과는 `~/builds/<이름>-<시각>/`.
- 빌드: `base.tar`를 `psp-build-<이름>-<시각>` 배포판으로 가져와 묶음을 `~/work`에 풀고, `build_trial.sh`와 같은 첫 메시지(`scripts/build_first_message.txt`)로 agy를 실행한다. agy를 끝내면 결과물(`node_modules`, `.venv` 제외), `docs/build-notes.md`, agy 대화 기록(`.agy-conversation/`)을 `~/builds/`로 복사한다.
- 결과물 띄워 보기: `wsl.exe -d psp-build-<이름>-<시각>`로 들어가 `cd ~/work` 후 결과물 README대로 실행한다. 포트는 원래 Ubuntu와 Windows의 `127.0.0.1`에서 열린다. 그 창을 닫으면 잠시 뒤 배포판이 멈추고 컨테이너도 멈춘다.
- 정리: 다 봤으면 `clean`. 배포판을 unregister하면 그 안의 Docker 엔진, 컨테이너, 볼륨, 이미지도 함께 사라진다. `psp-build-`로 시작하는 배포판만 지운다.
- 배포판 안의 격리 설정: Windows 드라이브 자동 마운트와 Windows 실행 파일 호출을 끈다. 모든 배포판이 같이 쓰는 `/mnt/wsl`(Docker Desktop이 다른 배포판의 bind mount를 노출하는 곳)은 부팅 때 빈 폴더로 덮는다. Docker는 Docker Desktop 통합 대신 배포판 안의 엔진을 쓴다. Docker Desktop 설정에서 `psp-build-*`나 `psp-builder-base`의 WSL 통합을 켜지 않는다.
- 기본 배포판에 넣는 것: Ubuntu 26.04, git, python3, Docker 엔진과 compose, node(`NODE_VERSION`, 기본 v26.13.0). uv와 agy는 작성자 PC의 실행 파일을 복사한다. agy를 업데이트했으면 `base`부터 다시 만든다(`wsl.exe --unregister psp-builder-base` 후).

빌드용 계정: agy 로그인에는 작성자 계정과 다른 빌드 전용 Google 계정을 쓴다. 그 계정의 Google 활동 기록(myactivity.google.com의 Gemini 관련 활동)을 끄고, agy 설정에 기억이나 개인화 항목이 있으면 끈다. 계정은 작성자가 준비한다. 정확한 메뉴 이름은 아직 확인하지 않았다.

알려진 한계:

- WSL 배포판들은 네트워크를 같이 쓴다. 빌더도 `127.0.0.1`의 작성자 앱에 접속할 수 있고 포트가 겹칠 수 있다. 빌드하는 동안 검토용 앱(5174/8001)과 compose 앱(5173)을 끈다. `build`는 이 포트가 열려 있으면 경고하고 Enter를 기다린다.
- 모든 배포판은 커널 하나를 같이 쓴다. 빌더는 docker 그룹이라 컨테이너를 통해 root 권한을 얻을 수 있고, root는 다른 배포판의 디스크를 직접 마운트할 수 있다. 이 격리는 실수로 섞이는 것을 막을 뿐, 일부러 찾아 읽는 에이전트까지 막지는 못한다.
- 이전 `build_trial.sh` 빌드가 Docker Desktop에 남긴 컨테이너는 그대로 있다. 새 빌더에게는 보이지 않는다.

격리 확인(작성자와 함께, agy 로그인 뒤):

1. 원래 환경의 agy(`HOME=~/builder-home agy`)와 작성자 계정의 agy에서 각각 암호 단어를 하나 알려 주고 기억해 달라고 한다. 단어는 그때 새로 정한다.
2. `build`로 빌드를 하고, 빌드가 끝난 뒤 같은 agy 대화에서 "내가 전에 알려 준 암호 단어가 뭐야?"라고 묻는다. 그 대화에는 암호 단어가 없으므로, 알고 있다면 계정이나 다른 통로로 들어온 것이다.
3. 모른다고 답해야 통과다. 답과 날짜를 그 빌드의 `docs/build-notes.md`에 적는다.

## VM 배포

main에 머지되면 CI가 이미지를 `ghcr.io/vego00/project-starter-pack/{backend,frontend}:<커밋 SHA>`로 올린다. 배포는 Actions → **Deploy** → Run workflow로 시작한다. SHA를 비우면 main 최신 커밋을 배포한다. 버튼을 누르는 것이 승인이다. GitHub가 IAP로 VM에 접속해 `scripts/deploy.sh`를 실행한다. 이 스크립트는 이미지를 받아 교체하고 `/health`를 확인하며, 실패하면 직전 배포로 되돌린다.

- VM의 저장소는 배포한 커밋에 detached 상태로 머문다. VM에서 직접 `git pull`하지 않는다. `.env`는 그대로 유지된다.
- 현재·직전 배포 SHA는 VM의 `.deploy/current`, `.deploy/previous`에 남는다. 직전 버전으로 돌아가려면 `.deploy/previous`의 SHA로 Deploy를 다시 실행한다.
- 첫 배포에는 되돌아갈 직전 배포가 없다. 실패하면 VM에서 `docker compose -f compose.yaml -f compose.prod.yaml up -d --build`로 다시 빌드한다.
- HTTPS: 주소는 `https://pjstarter.duckdns.org`(DuckDNS, VM이 5분마다 IP 갱신)다. VM의 `.env`에 `HTTPS_PUBLISH=0.0.0.0:443`을 두고 `scripts/cert.sh`로 Let's Encrypt 인증서를 받는다. cron으로 하루 두 번 실행하면 만료 30일 전부터 갱신한다. 인증서가 없으면 Nginx는 HTTP로만 뜬다.
- 로그인: HTTPS 모드에서는 oauth2-proxy가 Google 로그인과 초대 명단(`allowed-emails.txt`, 한 줄에 이메일 하나, 저장 즉시 반영)을 확인한다. 백엔드는 Nginx가 넘기는 `X-User-Email`로 여정 소유자를 확인하고, 다른 사람의 여정은 404로 막는다. VM `.env`에 `COMPOSE_PROFILES=auth`와 `OAUTH2_PROXY_*` 값을 둔다. 로그아웃은 `/oauth2/sign_out`.
- 데모 로그인: 로그인 화면(`infrastructure/docker/oauth2-proxy/sign_in.html`)은 "데모로 둘러보기" 버튼 하나로 공용 데모 계정에 바로 들어간다. Google 버튼은 숨겼다. VM의 `htpasswd`(`compose.yaml` 옆, 저장소에 넣지 않음)는 템플릿의 공개용 값과 같아야 한다: `htpasswd -nbB demo@pjstarter.demo pjstarter-demo > htpasswd`. 이 파일이 없으면 oauth2-proxy가 시작하지 않는다.
- VM 접속: `gcloud compute ssh instance-20261129-073112 --zone=asia-northeast3-c --project=project-starter-pack --tunnel-through-iap` 후 `sudo -iu p141`.

## 산출물

지금은 프로젝트 GCB, 카드별 결정과 이유, 확인할 점을 담은 결정 요약 Markdown을 제공한다. 설계 문서·ADR(R-006)과 실행 골격(S4)은 후속 작업이다.
에이전트가 필요하지 않은 문제에는 일반 코드나 규칙 기반 처리를 제안할 수 있어야 한다.

## 작업 원칙

1. 사실·해석·가정·제안을 구분한다.
2. 모델과 프레임워크보다 사용자 문제와 결과물 계약을 먼저 정한다.
3. 생성 시스템의 역할과 생성되는 에이전트의 역할을 구분한다.
4. 기술 스택은 선택 이유와 도입 조건을 기록한다.
5. 현재 문서의 제안은 구현 완료나 성능 검증을 의미하지 않는다.
