# 프로젝트 스타터팩 · Project Starter Pack

> 만들고 싶은 AI 서비스를 설명하면 에이전트 구성을 결정 카드로 비교해 고르고, 결정 이유가 담긴 첫 구현용 설계 문서를 내려받는 서비스입니다.

- **라이브 데모**: [pjstarter.duckdns.org](https://pjstarter.duckdns.org) (`데모로 둘러보기` 버튼으로 로그인 없이 체험 가능)
- **프로젝트 상세 정리**: [배기헌 포트폴리오 (Notion)](https://baegiheon.notion.site/39b96199efb380d7aa4bc0557cc98a01)

![결정 카드 화면. 왼쪽은 단계별로 채워지는 시스템 구성도, 오른쪽은 LLM 호출 경로를 고르는 카드와 선택지별 장단점](.github/assets/decision-card.png)

## 왜 만드는가

막연한 아이디어를 실제로 개발하고 검증할 수 있는 프로젝트로 옮기는 과정을 돕습니다.
문서 개수나 에이전트 개수를 늘리는 것보다, 사용자가 다음 개발 행동을 근거와 함께 결정할 수 있는지가 중요합니다.

## 핵심 설계와 검증 결과

- **판단과 실행의 분리**: 다음 카드 선택과 카드 간 의존·충돌 판정은 결정론적 코드가 맡고, LLM은 선택지별 추천 근거와 설계 초안 생성만 담당합니다.
- **상태 중단·재개(Human-in-the-loop)**: 사용자 결정이 필요한 지점에서 LangGraph가 실행을 멈추고, PostgreSQL에 상태를 저장해 다음 방문에서 이어받습니다. 앞선 선택을 바꾸면 의존 카드에만 재확인 표시를 붙입니다.
- **고정 사례 회귀 평가 (4사례 × 3회)**: 승인 규칙 강화 전후를 반복 실행해 승인 전 외부 기록 오류를 `1/12 → 0/12`로 줄였고, 첫 초안 통과율 변화(`11/12 → 9/12`) 트레이드오프를 함께 추적했습니다.
- **검수 중 발견한 상태 불일치 수정**: 사용자가 선택을 바꾼 직후 이전 설계 파일이 내려받아지는 오류를 발견해, 서버가 최신 설계 상태를 확인한 뒤에만 파일을 생성하도록 수정했습니다.

## 방향

- **확정**: 사용자가 결정 카드를 비교해 직접 고릅니다. 시스템은 추천과 근거, 영향 범위를 보여 줍니다.
- **확정**: 오케스트레이션은 LangGraph, 다음 카드와 충돌 판정은 결정론적 코드로 처리합니다.
- **제안**: 첫 MVP는 결정 여정과 검증 가능한 설계 패키지 생성에 집중합니다.
- **후속 검토**: 생성한 에이전트 실행, 코드 생성, 저장소 구성, 사용자 프로젝트의 인프라 생성 및 배포.

이 저장소는 스타터팩을 생성하는 서비스 자체의 코드와 설계를 담습니다.

## 저장소 구조

| 경로 | 용도 |
| --- | --- |
| `pyproject.toml`, `uv.lock` | uv 워크스페이스, 공통 개발 도구, 의존성 잠금 |
| `compose.yaml` | Frontend · Backend · PostgreSQL 로컬 컨테이너 실행 |
| `compose.prod.yaml` | 운영 환경용 덮어쓰기 (Frontend Nginx 정적 서빙) |
| `frontend/` | 사용자 웹 UI (React / Vite) |
| `backend/` | FastAPI API, LangGraph 여정 오케스트레이션, PostgreSQL 상태 저장 |
| `benchmarks/` | 평가 데이터셋 및 평가기 공간 |
| `infrastructure/` | Docker · Nginx · oauth2-proxy 배포 구성 |
| `reports/` | 자동 생성 평가 결과 |
| `tests/` | 백엔드·여정 테스트 |

`agents/`, `infrastructure/kubernetes/`처럼 `.gitkeep`만 있는 폴더는 준비 구조이며, 기능 구현이나 도입 확정을 뜻하지 않습니다. `experiments/` 폴더는 실험 브랜치에서만 다루며, 검증된 결과만 제품 경로로 옮겨 `main`에 반영합니다.

## 로컬 실행

기본값은 외부 API 키 없이 동작하는 `mock` 모드입니다. 실제 모델을 연결하려면 `.env`에 키를 넣고 `APP_PROVIDER=gemini`, `APP_DECIDER=jev`로 설정합니다.

```bash
# 로컬 개발 실행 (uv, Node.js 22+)
uv sync
npm --prefix frontend ci
cp .env.example .env
docker compose up -d postgres
./scripts/dev.sh

# 컨테이너 전체 실행
docker compose up --build

# 운영 정적 빌드(Nginx) 확인
docker compose -f compose.yaml -f compose.prod.yaml up --build
```

- 웹 UI: `http://127.0.0.1:5173`
- API 문서: `http://127.0.0.1:8000/docs`

## 배포 개요

`main` 머지 시 GitHub Actions가 컨테이너 이미지를 GHCR(`ghcr.io/vego00/project-starter-pack/{backend,frontend}`)에 빌드·푸시하며, 수동 승인 워크플로우(`Deploy`)로 GCP VM에 배포합니다. 배포 스크립트는 새 이미지 교체 후 `/health`를 확인하고 실패 시 직전 배포 SHA로 자동 롤백합니다.

## 작업 원칙

1. 사실·해석·가정·제안을 구분한다.
2. 모델과 프레임워크보다 사용자 문제와 결과물 계약을 먼저 정한다.
3. 생성 시스템의 역할과 생성되는 에이전트의 역할을 구분한다.
4. 기술 스택은 선택 이유와 도입 조건을 기록한다.
5. 현재 문서의 제안은 구현 완료나 성능 검증을 의미하지 않는다.
