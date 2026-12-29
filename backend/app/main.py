import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from google.genai import errors as genai_errors
from langgraph.types import Checkpointer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import Settings
from app.journey.blueprint import BlueprintExample
from app.journey.design import ServiceDesign
from app.journey.design_edit import DesignEdit
from app.journey.llm import BYOK_PROVIDERS, ByokConfig
from app.journey.modules import ModuleChange
from app.journey.persistence import open_checkpointer
from app.journey.service import JourneyError, JourneyService, JourneyView
from app.journey.services import JourneyDeps, build_deps, verify_byok_connection, with_byok
from app.journey.start import StartChange
from app.journey.state import JourneyAction, ProjectSpec
from app.owners import MemoryOwners, OwnerStore, PostgresOwners
from app.registry.loader import Registry, load_registry
from app.registry.provider_models import default_provider_models

logger = logging.getLogger(__name__)


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class ActionRequest(BaseModel):
    revision: int
    action: JourneyAction


class ModuleMessageRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    revision: int
    text: str = Field(min_length=1, max_length=2000)


class ModuleEditRequest(BaseModel):
    revision: int
    change: ModuleChange


class ModuleUndoRequest(BaseModel):
    revision: int


class StartMessageRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    revision: int
    text: str = Field(min_length=1, max_length=2000)
    focus: str | None = Field(default=None, max_length=40)


class StartEditRequest(BaseModel):
    revision: int
    change: StartChange


class StartFillRequest(BaseModel):
    revision: int


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _guarded[T](journey_id: UUID | None, run: Callable[[], T]) -> T:
    try:
        return run()
    except JourneyError:
        raise
    except Exception as exc:  # noqa: BLE001 - never expose input or internals to the client
        logger.error("Journey step failed journey_id=%s type=%s", journey_id, type(exc).__name__)
        raise JourneyError(
            503, "journey_failed", "지금은 처리하지 못했어요. 잠시 후 다시 시도해 주세요."
        ) from None


BYOK_HEADERS = (
    "X-LLM-Provider",
    "X-LLM-Model",
    "X-LLM-Api-Key",
    "X-LLM-Design-Model",
)
BYOK_LABELS = {
    "gemini": "Google Gemini",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "exaone": "LG K-EXAONE",
}


class LlmProviderInfo(BaseModel):
    id: str
    label: str
    recommended_models: list[str]
    note: str = ""
    source: str | None = None
    checked_at: str | None = None


class LlmProvidersResponse(BaseModel):
    providers: list[LlmProviderInfo]
    server_default_configured: bool


class LlmTestResponse(BaseModel):
    ok: bool
    provider: str
    model_id: str


def _byok_from_request(request: Request, *, required: bool = False) -> ByokConfig | None:
    provider = request.headers.get("x-llm-provider", "").strip().lower()
    model = request.headers.get("x-llm-model", "").strip()
    api_key = request.headers.get("x-llm-api-key", "").strip()
    design_model = request.headers.get("x-llm-design-model", "").strip() or None
    if not any((provider, model, api_key, design_model)):
        if required:
            raise JourneyError(
                422, "invalid_llm_config", "제공자, 모델, API 키를 모두 입력해 주세요."
            )
        return None
    if provider not in BYOK_PROVIDERS:
        raise JourneyError(
            422,
            "invalid_llm_config",
            "지원하지 않는 제공자예요. Gemini, OpenAI, OpenRouter, K-EXAONE 중에서 골라 주세요.",
        )
    if not model or not api_key or len(model) > 120 or len(api_key) > 512:
        raise JourneyError(422, "invalid_llm_config", "모델 ID와 API 키를 올바르게 입력해 주세요.")
    if design_model is not None and len(design_model) > 120:
        raise JourneyError(422, "invalid_llm_config", "설계 모델 ID가 너무 길어요.")
    return ByokConfig(provider=provider, model=model, api_key=api_key, design_model=design_model)


def _llm_test_error(exc: Exception) -> JourneyError:
    status: int | None = None
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    elif isinstance(exc, genai_errors.APIError):
        status = exc.code
    if status in (401, 403):
        return JourneyError(400, "llm_auth_failed", "API 키가 올바르지 않거나 권한이 없어요.")
    if status == 404:
        return JourneyError(
            400, "llm_model_not_found", "모델 ID를 찾을 수 없어요. 모델 이름을 확인해 주세요."
        )
    if status == 429:
        return JourneyError(
            429, "llm_rate_limited", "요청 한도를 초과했어요. 잠시 후 다시 시도해 주세요."
        )
    if isinstance(exc, httpx.TimeoutException):
        return JourneyError(504, "llm_timeout", "모델 응답 시간이 초과됐어요. 다시 시도해 주세요.")
    if isinstance(exc, ValidationError):
        return JourneyError(
            502,
            "llm_invalid_response",
            "모델이 구조화 응답 형식을 지키지 못했어요. 다른 모델을 선택해 주세요.",
        )
    return JourneyError(
        502, "llm_connection_failed", "모델 연결에 실패했어요. 키와 모델 이름을 확인해 주세요."
    )


def get_journeys(request: Request) -> JourneyService:
    service = request.app.state.journeys
    if service is None:
        raise JourneyError(
            503, "persistence_unavailable", "저장소가 연결되어 있지 않아 여정을 시작할 수 없어요."
        )
    byok = _byok_from_request(request)
    if byok is None:
        return service
    return service.with_deps(with_byok(service._deps, service._registry, byok))


Journeys = Annotated[JourneyService, Depends(get_journeys)]
ERROR_RESPONSES = {status: {"model": ErrorResponse} for status in (401, 404, 409, 422, 503)}
LOCAL_USER = "local"


def current_user(request: Request) -> str:
    if request.app.state.settings.auth == "local":
        return LOCAL_USER
    # Nginx overwrites this header with the oauth2-proxy result, so a client cannot set it.
    email = request.headers.get("x-user-email", "").strip().lower()
    if not email:
        raise JourneyError(401, "login_required", "로그인이 필요해요.")
    return email


User = Annotated[str, Depends(current_user)]


def get_owners(request: Request) -> OwnerStore:
    owners = request.app.state.owners
    if owners is None:
        raise JourneyError(
            503, "persistence_unavailable", "저장소가 연결되어 있지 않아 여정을 시작할 수 없어요."
        )
    return owners


Owners = Annotated[OwnerStore, Depends(get_owners)]


def owned_journey(journey_id: UUID, user: User, owners: Owners) -> UUID:
    # Same answer as a missing journey, so other people's journey ids reveal nothing.
    if owners.owner(journey_id) != user:
        raise JourneyError(404, "journey_not_found", "여정을 찾을 수 없어요.")
    return journey_id


OwnedJourney = Annotated[UUID, Depends(owned_journey)]


def create_app(
    settings: Settings | None = None,
    *,
    checkpointer: Checkpointer = None,
    owners: OwnerStore | None = None,
    deps: JourneyDeps | None = None,
    registry: Registry | None = None,
) -> FastAPI:
    settings = settings or Settings()
    registry = registry or load_registry()
    deps = deps or build_deps(settings, registry)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = settings
        if checkpointer is not None:
            app.state.journeys = JourneyService(registry, checkpointer, deps)
            app.state.owners = owners or MemoryOwners()
            yield
        elif settings.database_url is not None:
            with open_checkpointer(settings.database_url.get_secret_value()) as saver:
                app.state.journeys = JourneyService(registry, saver, deps)
                app.state.owners = PostgresOwners(saver.conn)
                app.state.owners.setup()
                yield
        else:
            app.state.journeys = None
            app.state.owners = None
            yield

    app = FastAPI(title="Project Starter Pack API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", *BYOK_HEADERS],
    )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # Do not return/log the original input, which may contain personal information.
        return _error(422, "invalid_input", "입력 내용을 확인해 주세요.")

    @app.exception_handler(JourneyError)
    async def journey_error(request: Request, exc: JourneyError):
        return _error(exc.status, exc.code, exc.message)

    @app.get("/health")
    def health(request: Request):
        return {
            "status": "ok",
            "provider": settings.provider,
            "decider": settings.decider,
            # Configured, not proven to work: no model is called for a health check.
            "model_configured": settings.provider != "mock",
            "journeys_available": getattr(request.app.state, "journeys", None) is not None,
        }

    @app.get("/api/v1/llm/providers", response_model=LlmProvidersResponse)
    def list_llm_providers():
        table = default_provider_models()
        items: list[LlmProviderInfo] = []
        for provider_id in BYOK_PROVIDERS:
            entry = table.providers.get(provider_id)
            models = list(dict.fromkeys(m for m in (entry.chat, entry.light) if m)) if entry else []
            items.append(
                LlmProviderInfo(
                    id=provider_id,
                    label=BYOK_LABELS[provider_id],
                    recommended_models=models,
                    note=(entry.note or "") if entry else "",
                    source=entry.source if entry else None,
                    checked_at=entry.checked_at.isoformat() if entry else None,
                )
            )
        return LlmProvidersResponse(
            providers=items,
            server_default_configured=settings.provider != "mock",
        )

    @app.post(
        "/api/v1/llm/test",
        response_model=LlmTestResponse,
        responses={status: {"model": ErrorResponse} for status in (400, 422, 429, 502, 504)},
    )
    def verify_llm_connection(request: Request):
        byok = _byok_from_request(request, required=True)
        assert byok is not None
        try:
            model_id = verify_byok_connection(byok)
        except Exception as exc:  # noqa: BLE001 - map to safe client error without logging key
            logger.warning(
                "BYOK test failed provider=%s type=%s", byok.provider, type(exc).__name__
            )
            raise _llm_test_error(exc) from None
        return LlmTestResponse(ok=True, provider=byok.provider, model_id=model_id)

    # Sync routes on purpose: FastAPI runs them in a thread pool and the graph is synchronous.
    @app.post(
        "/api/v1/journeys", status_code=201, response_model=JourneyView, responses=ERROR_RESPONSES
    )
    def create_journey(spec: ProjectSpec, journeys: Journeys, owners: Owners, user: User):
        view = _guarded(None, lambda: journeys.start(spec))
        owners.add(view.journey_id, user)
        return view

    @app.get("/api/v1/journeys/{journey_id}", response_model=JourneyView, responses=ERROR_RESPONSES)
    def get_journey(journey_id: OwnedJourney, journeys: Journeys):
        return _guarded(journey_id, lambda: journeys.get(journey_id))

    @app.post(
        "/api/v1/journeys/{journey_id}/decisions",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def act_on_journey(journey_id: OwnedJourney, payload: ActionRequest, journeys: Journeys):
        return _guarded(
            journey_id, lambda: journeys.act(journey_id, payload.revision, payload.action)
        )

    @app.get("/api/v1/journeys/{journey_id}/summary.md", responses=ERROR_RESPONSES)
    def get_summary(journey_id: OwnedJourney, journeys: Journeys):
        document = _guarded(journey_id, lambda: journeys.summary(journey_id))
        return Response(
            content=document,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="decision-summary.md"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get(
        "/api/v1/journeys/{journey_id}/design",
        response_model=ServiceDesign,
        responses=ERROR_RESPONSES,
    )
    def get_design(journey_id: OwnedJourney, journeys: Journeys):
        return _guarded(journey_id, lambda: journeys.design(journey_id))

    @app.post(
        "/api/v1/journeys/{journey_id}/design",
        response_model=ServiceDesign,
        responses=ERROR_RESPONSES,
    )
    def save_design(journey_id: OwnedJourney, edit: DesignEdit, journeys: Journeys):
        return _guarded(journey_id, lambda: journeys.save_design(journey_id, edit))

    @app.post(
        "/api/v1/journeys/{journey_id}/modules/messages",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def send_module_message(
        journey_id: OwnedJourney, payload: ModuleMessageRequest, journeys: Journeys
    ):
        return _guarded(
            journey_id,
            lambda: journeys.send_module_message(journey_id, payload.revision, payload.text),
        )

    @app.post(
        "/api/v1/journeys/{journey_id}/modules/edits",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def edit_module(journey_id: OwnedJourney, payload: ModuleEditRequest, journeys: Journeys):
        return _guarded(
            journey_id, lambda: journeys.edit_module(journey_id, payload.revision, payload.change)
        )

    @app.post(
        "/api/v1/journeys/{journey_id}/modules/undo",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def undo_module(journey_id: OwnedJourney, payload: ModuleUndoRequest, journeys: Journeys):
        return _guarded(journey_id, lambda: journeys.undo_module(journey_id, payload.revision))

    @app.post(
        "/api/v1/journeys/{journey_id}/start/messages",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def send_start_message(
        journey_id: OwnedJourney, payload: StartMessageRequest, journeys: Journeys
    ):
        return _guarded(
            journey_id,
            lambda: journeys.send_start_message(
                journey_id, payload.revision, payload.text, payload.focus
            ),
        )

    @app.post(
        "/api/v1/journeys/{journey_id}/start/edits",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def edit_start(journey_id: OwnedJourney, payload: StartEditRequest, journeys: Journeys):
        return _guarded(
            journey_id, lambda: journeys.edit_start(journey_id, payload.revision, payload.change)
        )

    @app.post(
        "/api/v1/journeys/{journey_id}/start/answers",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def answer_start(journey_id: OwnedJourney, payload: StartEditRequest, journeys: Journeys):
        return _guarded(
            journey_id, lambda: journeys.answer_start(journey_id, payload.revision, payload.change)
        )

    @app.post(
        "/api/v1/journeys/{journey_id}/start/fill",
        response_model=JourneyView,
        responses=ERROR_RESPONSES,
    )
    def fill_start(journey_id: OwnedJourney, payload: StartFillRequest, journeys: Journeys):
        return _guarded(journey_id, lambda: journeys.fill_start(journey_id, payload.revision))

    @app.get(
        "/api/v1/blueprint/examples",
        response_model=list[BlueprintExample],
        responses=ERROR_RESPONSES,
    )
    def get_blueprint_examples(journeys: Journeys):
        return _guarded(None, journeys.blueprint_examples)

    @app.get("/api/v1/journeys/{journey_id}/package", responses=ERROR_RESPONSES)
    def get_package_files(journey_id: OwnedJourney, journeys: Journeys):
        files = _guarded(journey_id, lambda: journeys.package_files(journey_id))
        return {"files": [{"path": path, "content": files[path]} for path in sorted(files)]}

    @app.get("/api/v1/journeys/{journey_id}/package.zip", responses=ERROR_RESPONSES)
    def get_package(journey_id: OwnedJourney, journeys: Journeys):
        archive = _guarded(journey_id, lambda: journeys.package(journey_id))
        return Response(
            content=archive,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="starter-pack.zip"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    return app


app = create_app()
