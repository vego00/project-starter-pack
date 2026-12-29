"""Runs journeys for the API: one graph, per-journey ordering, and a view for clients."""

from threading import Lock
from time import perf_counter
from typing import Any, Literal
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

from langgraph.types import Checkpointer, StateSnapshot
from pydantic import BaseModel

from app.journey.blueprint import Blueprint, BlueprintExample, blueprint_examples, build_blueprint
from app.journey.build_plan import BuildSpec, plan_build
from app.journey.composers.summary import ARTIFACT_KEY
from app.journey.controller import AGENT_STAGE
from app.journey.design import DesignState, ServiceDesign
from app.journey.design_constraints import derive_design_constraints
from app.journey.design_edit import (
    DesignEdit,
    DesignEditError,
    apply_design_edit,
    compose_renames,
)
from app.journey.graph import _jsonable, build_graph, journey_config, journey_input
from app.journey.modules import (
    ModuleChange,
    ModuleNote,
    ModulePlan,
    ModuleTurn,
    apply_module_changes,
    build_module_plan,
)
from app.journey.nodes import resume_command
from app.journey.package import build_package, package_zip
from app.journey.services import JourneyDeps, StartFailure
from app.journey.start import FIELDS as START_FIELD_MAP
from app.journey.start import (
    GCB_NAMES,
    MAX_TEXT,
    NOTHING,
    START_FIELDS,
    StartChange,
    StartSource,
    StartTurn,
    StartValue,
    answer_text,
    apply_start_changes,
    asked_field,
    display,
    missing,
    reply_text,
    to_spec,
)
from app.journey.state import (
    BUILD_ANSWERS,
    AcceptRecommendationAction,
    BuildFinishAction,
    BuildPrepAction,
    ClarifyAction,
    Decision,
    DesignAction,
    EndHereAction,
    GcbAction,
    JourneyAction,
    JourneyState,
    KeepAction,
    NodeEvent,
    PlanDeployAction,
    PrepareAction,
    ProjectSpec,
    ReopenAction,
    ReviseAction,
)
from app.registry.loader import Registry
from app.registry.modules import default_module_rules

NO_MODEL_NOTICE = (
    "모델 미연결 상태입니다. 추천은 카드의 기본값이며 내 프로젝트를 분석한 결과가 아닙니다."
)
MAX_MODULE_MESSAGES = 30  # Provisional cost ceiling for the build-order conversation.
MAX_MODULE_UNDO = 20
MAX_START_MESSAGES = 20  # Provisional cost ceiling for the start-screen conversation.
FILLED = "빈칸 {}칸을 채웠어요. 사실과 다른 칸은 눌러서 고쳐 주세요."
MOCK_RECOMMENDATION_NOTICE = (
    "선택지 설명은 AI가 쓰지만, 추천은 아직 카드의 기본값이며 내 프로젝트를 분석한 결과가 아닙니다."
)


class JourneyError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


class CardStatus(BaseModel):
    card_id: str
    layer: str
    stage: int
    title: str
    question: str
    # "unplanned": a system card left undecided by ending at the agent design (ADR-024).
    state: Literal["decided", "implied", "deferred", "current", "pending", "skipped", "unplanned"]
    needs_review: bool = False
    editing: bool = False
    option_id: str | None = None
    option_name: str | None = None
    by: Literal["user", "recommended", "implied"] | None = None
    rationale: str = ""
    # How sure the decider was that a skipped card is not needed.
    skip_confidence: float | None = None


class DesignNodeView(BaseModel):
    id: str
    kind: str
    responsibility: str


class DesignView(BaseModel):
    status: str
    source: str
    error: str | None
    nodes: list[DesignNodeView]
    first_task: str
    first_task_check: str
    unknowns: list[str]
    warnings: list[str]
    files: list[str]


class StartChoiceView(BaseModel):
    value: str
    label: str


class StartFieldView(BaseModel):
    name: str
    label: str
    kind: Literal["text", "choice", "multi"]
    choices: list[StartChoiceView]
    free_text: bool
    # Card rules read this field as a fact, so the screen sets it apart.
    rule_read: bool
    # What "빈칸은 알아서 채워 주세요" would put here; the choices mark it.
    default: str | list[str] | None
    value: str | list[str] | None
    display: str | None
    source: StartSource | None
    why: str | None
    # The first card that asks this signal when it is left blank; None for the GCB.
    asked_in: str | None


class StartView(BaseModel):
    mode: Literal["model", "form"]
    fields: list[StartFieldView]
    chat: list[StartTurn]
    revision: int
    missing: list[str]
    # The action that starts the journey, built here so the screen sends checked values only.
    submit: dict[str, Any]


class BuildItemView(BaseModel):
    id: str
    title: str
    question: str
    recommendation: str | None = None
    options: list[str] = []
    status: Literal["open", "held", "recheck", "answered"]
    value: str | None = None
    by: Literal["user", "recommended"] | None = None
    previous: str | None = None
    reason: str | None = None


class BuildPrepView(BaseModel):
    """Build preparation (ADR-026 ③): what the bundle still leaves to ask, and what is set."""

    remaining: int
    items: list[BuildItemView]
    human_tasks: list[str]


class JourneyView(BaseModel):
    journey_id: UUID
    # Echoed back on each action, so a double click or stale tab cannot answer the wrong card.
    revision: int
    status: Literal["in_progress", "needs_fix", "completed"]
    idea: str
    prompt: dict[str, Any] | None
    cards: list[CardStatus]
    warnings: list[str]
    notice: str | None
    design: DesignView | None = None
    build: BuildPrepView | None = None
    blueprint: Blueprint
    modules: list[ModulePlan] = []
    # "closed" until every decision is made; "form" when no model can hold the conversation.
    module_mode: Literal["model", "form", "closed"] = "closed"
    module_chat: list[ModuleTurn] = []
    module_revision: int = 0
    module_undo_count: int = 0
    # Only while the start screen is open (ADR-023).
    start: StartView | None = None
    # Finished journeys made before the end wait existed cannot change a decision.
    can_reopen: bool = False
    # Ended at the agent design with system cards left: they can still be planned.
    can_plan_deploy: bool = False


def _pending_prompt(snapshot: StateSnapshot) -> dict[str, Any] | None:
    for task in snapshot.tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


# What one `prepare` adds to the trace after the gate: the card's models, then the card.
PREPARED_NODES = {"advisor", "recommender", "retriever", "present"}


def _answers_prepared_card(
    trace: list[dict[str, Any]], revision: int, action: JourneyAction
) -> bool:
    """A choice made while the card was being prepared still answers that card, as long as only
    the preparation happened since. A recommendation the sender never saw is not accepted."""
    if isinstance(action, PrepareAction | AcceptRecommendationAction) or revision < 0:
        return False
    nodes = [event["node"] for event in trace[revision:]]
    return (
        len(nodes) > 1
        and nodes[0] == "decision_gate"
        and set(nodes[1:]) <= PREPARED_NODES
        and nodes[-1] == "present"
    )


def _resume_payload(action: JourneyAction) -> Any:
    if isinstance(action, ClarifyAction):
        return action.answers
    return action.model_dump(mode="json")


DESIGNING = "설계를 만드는 중이에요. 설계가 끝나면 결정을 바꿀 수 있어요."


def _in_designer(snapshot: StateSnapshot) -> bool:
    """Past the design gate and not done: a design runs now, or one stopped midway."""
    return tuple(snapshot.next) == ("designer",) and _pending_prompt(snapshot) is None


END_ACTIONS = (ReopenAction, ReviseAction, KeepAction, PlanDeployAction)
BUILD_ACTIONS = (*BUILD_ANSWERS, BuildFinishAction, BuildPrepAction)


def _at_end(prompt: dict[str, Any] | None) -> bool:
    """Waiting after the design: in build preparation or finished. Both show the design."""
    return prompt is not None and prompt["type"] in ("build", "done")


def _allowed(prompt_type: str, action: JourneyAction) -> bool:
    if prompt_type == "designing":
        return isinstance(action, DesignAction)
    if prompt_type == "build":
        return isinstance(action, (*END_ACTIONS, *BUILD_ANSWERS, BuildFinishAction))
    if prompt_type == "done":
        return isinstance(action, (*END_ACTIONS, BuildPrepAction))
    if prompt_type == "fork":
        return isinstance(action, EndHereAction | PlanDeployAction | ReviseAction)
    if prompt_type == "clarify":
        return isinstance(action, ClarifyAction)
    if prompt_type == "gcb":
        return isinstance(action, GcbAction)
    if prompt_type == "issues":
        return isinstance(action, ReopenAction)
    return not isinstance(
        action,
        (ClarifyAction, GcbAction, EndHereAction, PlanDeployAction, DesignAction, *BUILD_ACTIONS),
    )


class JourneyService:
    def __init__(
        self, registry: Registry, checkpointer: Checkpointer, deps: JourneyDeps | None = None
    ):
        self._registry = registry
        self._checkpointer = checkpointer
        self._module_rules = default_module_rules()
        self._deps = deps or JourneyDeps()
        self._graph = build_graph(registry, checkpointer=checkpointer, deps=self._deps)
        # Orders actions within this process. More than one backend instance needs a DB lock.
        self._locks: WeakValueDictionary[UUID, Any] = WeakValueDictionary()
        self._locks_guard = Lock()

    def with_deps(self, deps: JourneyDeps) -> "JourneyService":
        """Returns a request-scoped service sharing persistence and per-journey locks."""
        clone = object.__new__(JourneyService)
        clone._registry = self._registry
        clone._checkpointer = self._checkpointer
        clone._module_rules = self._module_rules
        clone._deps = deps
        clone._graph = build_graph(self._registry, checkpointer=self._checkpointer, deps=deps)
        clone._locks = self._locks
        clone._locks_guard = self._locks_guard
        return clone

    def start(self, spec: ProjectSpec) -> JourneyView:
        journey_id = uuid4()
        with self._lock(journey_id):
            self._graph.invoke(journey_input(journey_id, spec), journey_config(journey_id))
            return self._view(journey_id, self._snapshot(journey_id))

    def get(self, journey_id: UUID) -> JourneyView:
        """Read-only, so it does not wait for a running action: it shows the last stop."""
        snapshot = self._read(journey_id)
        if snapshot.next and _pending_prompt(snapshot) is None:
            lock = self._lock(journey_id)
            if lock.locked() or _in_designer(snapshot):
                # A design is not made inside a read: `design` continues one that stopped.
                snapshot = self._last_stop(journey_id)
            else:
                # No run holds it, so an earlier one failed midway and is continued here.
                with lock:
                    snapshot = self._snapshot(journey_id)
        return self._view(journey_id, snapshot)

    def act(self, journey_id: UUID, revision: int, action: JourneyAction) -> JourneyView:
        lock = self._lock(journey_id)
        if lock.locked() and _in_designer(self._read(journey_id)):
            # Answered at once, so a second `design` or a change does not wait minutes for it.
            raise JourneyError(409, "designing", DESIGNING)
        with lock:
            snapshot = self._snapshot(journey_id)
            config = journey_config(journey_id)
            if _in_designer(snapshot):
                if not isinstance(action, DesignAction):
                    raise JourneyError(409, "designing", DESIGNING)
                self._graph.invoke(None, config)
                return self._view(journey_id, self._snapshot(journey_id))
            prompt = _pending_prompt(snapshot)
            if prompt and prompt["type"] == "designing" and not isinstance(action, DesignAction):
                raise JourneyError(409, "designing", DESIGNING)
            trace = snapshot.values.get("trace", [])
            if len(trace) != revision and not _answers_prepared_card(trace, revision, action):
                raise JourneyError(
                    409, "stale_revision", "화면이 최신 상태가 아니에요. 최신 내용을 불러왔어요."
                )
            finished = prompt is None or prompt["type"] == "done"
            if finished and not (
                prompt is not None and isinstance(action, (*END_ACTIONS, BuildPrepAction))
            ):
                raise JourneyError(409, "journey_finished", "이미 끝난 여정이에요.")
            if not _allowed(prompt["type"], action):
                raise JourneyError(
                    409, "action_not_allowed", "지금 단계에서 할 수 없는 동작이에요."
                )
            if _at_end(prompt) and isinstance(action, ReopenAction | ReviseAction):
                self._check_reopen(JourneyState.model_validate(snapshot.values), action)
            if _at_end(prompt) and isinstance(action, PlanDeployAction):
                self._check_plan_deploy(JourneyState.model_validate(snapshot.values), action)
            self._graph.invoke(resume_command(_resume_payload(action)), config)
            return self._view(journey_id, self._snapshot(journey_id))

    def summary(self, journey_id: UUID) -> str:
        with self._lock(journey_id):
            values = self._snapshot(journey_id).values
        document = values.get("artifacts", {}).get(ARTIFACT_KEY)
        if document is None:
            raise JourneyError(409, "summary_unavailable", "결정을 모두 마치면 받을 수 있어요.")
        return document

    def design(self, journey_id: UUID) -> ServiceDesign:
        with self._lock(journey_id):
            state = JourneyState.model_validate(self._snapshot(journey_id).values)
        if state.design.current is None:
            raise JourneyError(409, "design_unavailable", "결정을 모두 마치면 볼 수 있어요.")
        return state.design.current

    def save_design(self, journey_id: UUID, edit: DesignEdit) -> ServiceDesign:
        """Saves graph edits as a new revision; the download then follows the edited design."""
        with self._lock(journey_id):
            snapshot = self._snapshot(journey_id)
            state = JourneyState.model_validate(snapshot.values)
            current = state.design.current
            if current is None:
                raise JourneyError(409, "design_unavailable", "결정을 모두 마치면 고칠 수 있어요.")
            prompt = _pending_prompt(snapshot)
            if not _at_end(prompt):
                raise JourneyError(409, "design_not_editable", "지금은 설계를 고칠 수 없어요.")
            if edit.design_revision != current.design_revision:
                raise JourneyError(
                    409, "stale_design", "설계가 그새 바뀌었어요. 다시 불러온 뒤 고쳐 주세요."
                )
            constraints = derive_design_constraints(state, self._registry)
            try:
                saved = apply_design_edit(current, edit, constraints)
            except DesignEditError as exc:
                raise JourneyError(422, "design_has_errors", " / ".join(exc.problems)) from None
            history = state.design.confirmed_history
            status = state.design.status
            if status == "confirmed":
                history, status = [*history, current], "review_required"
            design = DesignState(
                status=status,
                current=saved,
                confirmed_history=history,
                error=state.design.error,
                generated=state.design.generated or current,
                human_renames=compose_renames(state.design.human_renames, edit.renames),
            )
            self._write_at_end(journey_id, {"design": design.model_dump(mode="json")})
            self._snapshot(journey_id)
            return saved

    def blueprint_examples(self) -> list[BlueprintExample]:
        return blueprint_examples(self._registry)

    def package(self, journey_id: UUID) -> bytes:
        return package_zip(self.package_files(journey_id))

    def package_files(self, journey_id: UUID) -> dict[str, str]:
        """The build bundle as path to content: what package.zip holds, for viewing."""
        with self._lock(journey_id):
            snapshot = self._snapshot(journey_id)
            state = JourneyState.model_validate(snapshot.values)
            prompt = _pending_prompt(snapshot)
        # While a new design is being made, the saved one belongs to the decisions before it.
        if prompt is not None and prompt["type"] == "designing":
            raise JourneyError(
                409, "designing", "설계를 만드는 중이에요. 끝나면 묶음을 받을 수 있어요."
            )
        if state.design.current is None:
            raise JourneyError(409, "package_unavailable", "결정을 모두 마치면 받을 수 있어요.")
        return build_package(self._build_spec(state))

    def _build_spec(self, state: JourneyState) -> BuildSpec:
        return plan_build(
            state.design.current,
            self._registry,
            state.project_spec.idea,
            state.module_notes,
            project=state.project_spec,
            answers=state.build_answers,
        )

    def _build_view(self, state: JourneyState) -> BuildPrepView | None:
        if state.design.current is None:
            return None
        spec = self._build_spec(state)
        items = [
            BuildItemView(
                id=i.id,
                title=i.title,
                question=i.question,
                recommendation=i.recommendation,
                options=list(i.options),
                status=i.status,
                previous=i.previous,
                reason=i.reason,
            )  # fmt: skip
            for i in spec.open
        ] + [
            BuildItemView(
                id=i.id,
                title=i.title,
                question=i.question,
                recommendation=i.recommendation,
                options=list(i.options),
                status="answered",
                value=i.value,
                by=i.by,
            )  # fmt: skip
            for i in spec.answered
        ]
        return BuildPrepView(remaining=len(spec.open), items=items,
                             human_tasks=list(spec.human_tasks))  # fmt: skip

    def _design_view(self, state: JourneyState) -> DesignView | None:
        design: ServiceDesign | None = state.design.current
        if design is None:
            return None
        files = build_package(self._build_spec(state))
        issues = [i.message for i in design.validation or [] if i.severity == "warning"]
        return DesignView(
            status=state.design.status,
            source=design.provenance.source,
            error=state.design.error,
            nodes=[
                DesignNodeView(id=node.id, kind=node.kind, responsibility=node.responsibility)
                for node in design.nodes
            ],
            first_task=design.tasks[0].title,
            first_task_check=design.tasks[0].verify_by,
            unknowns=[unknown.text for unknown in design.unknowns],
            warnings=[*design.warnings, *issues],
            files=sorted(files),
        )

    def _check_reopen(self, state: JourneyState, action: ReopenAction | ReviseAction) -> None:
        """Rejects before the graph runs, so a finished journey never shows a refusal as a step."""
        if action.card_id in state.skipped:
            return
        if action.card_id in state.implied:
            raise JourneyError(
                409,
                "reopen_rejected",
                "자동으로 정해진 결정이에요. 이 결정을 만든 앞선 선택을 바꿔 주세요.",
            )
        if action.card_id not in state.decisions:
            raise JourneyError(409, "reopen_rejected", "정하지 않은 카드는 다시 고를 수 없어요.")

    def _unplanned(self, state: JourneyState) -> list[str]:
        if state.plan_scope != "agent":
            return []
        return [
            card_id
            for card_id in state.pending_cards
            if self._registry.card(card_id).stage > AGENT_STAGE
        ]

    def _check_plan_deploy(self, state: JourneyState, action: PlanDeployAction) -> None:
        unplanned = self._unplanned(state)
        if not unplanned or (action.card_id is not None and action.card_id not in unplanned):
            raise JourneyError(409, "plan_deploy_rejected", "더 정할 배포 카드가 없어요.")

    def _lock(self, journey_id: UUID) -> Any:
        with self._locks_guard:
            lock = self._locks.get(journey_id)
            if lock is None:
                lock = Lock()
                self._locks[journey_id] = lock
            return lock

    def _read(self, journey_id: UUID) -> StateSnapshot:
        snapshot = self._graph.get_state(journey_config(journey_id))
        if not snapshot.values:
            raise JourneyError(404, "journey_not_found", "여정을 찾을 수 없어요.")
        return snapshot

    def _last_stop(self, journey_id: UUID) -> StateSnapshot:
        """The newest checkpoint that waits for the user, before the run in progress."""
        for snapshot in self._graph.get_state_history(journey_config(journey_id)):
            if _pending_prompt(snapshot) is not None:
                return snapshot
        return self._read(journey_id)

    def _snapshot(self, journey_id: UUID) -> StateSnapshot:
        config = journey_config(journey_id)
        snapshot = self._read(journey_id)
        if snapshot.next and _pending_prompt(snapshot) is None and not _in_designer(snapshot):
            # A run failed between two interrupts: continue from the last saved step.
            self._graph.invoke(None, config)
            snapshot = self._graph.get_state(config)
        return snapshot

    def _card_statuses(self, state: JourneyState) -> list[CardStatus]:
        decided: dict[str, Decision] = state.all_decisions
        skipped = state.skipped
        unplanned = set(self._unplanned(state))
        statuses = []
        for card in self._registry.cards:
            decision = decided.get(card.card_id)
            option = card.option(decision.option_id) if decision else None
            if decision is not None:
                kind = "implied" if decision.by == "implied" else "decided"
            elif card.card_id == state.current_card_id:
                kind = "current"
            elif card.card_id in state.deferred_cards:
                kind = "deferred"
            elif card.card_id in skipped:
                kind = "skipped"
            elif card.card_id in unplanned:
                kind = "unplanned"
            else:
                kind = "pending"
            statuses.append(
                CardStatus(
                    card_id=card.card_id,
                    layer=card.layer,
                    stage=card.stage,
                    title=card.title,
                    question=card.question,
                    state=kind,
                    needs_review=card.card_id in state.needs_review,
                    editing=card.card_id == state.editing_card,
                    option_id=decision.option_id if decision else None,
                    option_name=option.name if option else None,
                    by=decision.by if decision else None,
                    rationale=decision.rationale if decision else "",
                    skip_confidence=(
                        state.skipped_cards[card.card_id].confidence if kind == "skipped" else None
                    ),
                )
            )
        return statuses

    def _notice(self) -> str | None:
        if not self._deps.recommendations_are_mock:
            return None
        return NO_MODEL_NOTICE if self._deps.explanations_are_mock else MOCK_RECOMMENDATION_NOTICE

    def _view(self, journey_id: UUID, snapshot: StateSnapshot) -> JourneyView:
        state = JourneyState.model_validate(snapshot.values)
        prompt = _pending_prompt(snapshot)
        waiting_at_end = _at_end(prompt)
        status = state.status
        designing = prompt is not None and prompt["type"] == "designing"
        if prompt is not None and prompt["type"] in ("gcb", "clarify", "decision", "fork"):
            # A reopened card is asked again after the reviewer last said "completed".
            status = "in_progress"
        if designing:
            status = "in_progress"  # Not complete until the design exists.
        return JourneyView(
            journey_id=journey_id,
            revision=len(state.trace),
            status=status,
            idea=state.project_spec.idea,
            # Build preparation keeps its prompt so the screen knows to show the questions.
            prompt=None if prompt is not None and prompt["type"] == "done" else prompt,
            cards=self._card_statuses(state),
            warnings=[c.message for c in state.conflicts if c.severity == "warning"],
            notice=self._notice(),
            # While a new one is made, the last design no longer matches the decisions.
            design=None if designing else self._design_view(state),
            build=None if designing else self._build_view(state),
            blueprint=build_blueprint(state, self._registry),
            modules=self._plan(state),
            module_mode=self._module_mode(waiting_at_end),
            module_chat=state.module_chat,
            module_revision=state.module_revision,
            module_undo_count=len(state.module_undo),
            start=self._start_view(state) if prompt and prompt["type"] == "gcb" else None,
            can_reopen=waiting_at_end,
            can_plan_deploy=waiting_at_end and bool(self._unplanned(state)),
        )

    def _plan(self, state: JourneyState) -> list[ModulePlan]:
        choices = {card_id: d.option_id for card_id, d in state.all_decisions.items()}
        return build_module_plan(self._registry, self._module_rules, choices, state.module_notes)

    def _module_mode(self, waiting_at_end: bool) -> Literal["model", "form", "closed"]:
        if not waiting_at_end:
            return "closed"
        return "model" if self._deps.module_writer is not None else "form"

    def send_module_message(self, journey_id: UUID, revision: int, text: str) -> JourneyView:
        """A failed reply changes nothing, so the screen can keep the text and send it again."""
        with self._lock(journey_id):
            state = self._module_state(journey_id, revision)
            writer = self._deps.module_writer
            if writer is None:
                raise JourneyError(409, "module_chat_unavailable", "모델이 없어 대화할 수 없어요.")
            if sum(turn.role == "user" for turn in state.module_chat) >= MAX_MODULE_MESSAGES:
                raise JourneyError(
                    409, "module_chat_full", "대화 횟수를 다 썼어요. 칸을 직접 고쳐 주세요."
                )
            plan = self._plan(state)
            started = perf_counter()
            reply = writer.write(plan, state.module_chat, text)
            if reply is None:
                raise JourneyError(
                    503, "module_reply_failed", "답을 만들지 못했어요. 잠시 후 다시 보내 주세요."
                )
            notes, applied, rejected = apply_module_changes(plan, state.module_notes, reply.changes)
            turns = [
                ModuleTurn(role="user", text=text),
                ModuleTurn(role="assistant", text=reply.reply, changes=applied, rejected=rejected),
            ]
            event = NodeEvent(
                node="module_writer",
                latency_ms=(perf_counter() - started) * 1000,
                model_id=reply.model_id,
                prompt_version=reply.prompt_version,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
            )
            return self._save_modules(journey_id, state, notes if applied else None, turns, [event])

    def edit_module(self, journey_id: UUID, revision: int, change: ModuleChange) -> JourneyView:
        with self._lock(journey_id):
            state = self._module_state(journey_id, revision)
            notes, applied, rejected = apply_module_changes(
                self._plan(state), state.module_notes, [change]
            )
            if not applied:
                raise JourneyError(422, "module_edit_rejected", " / ".join(rejected))
            return self._save_modules(journey_id, state, notes)

    def undo_module(self, journey_id: UUID, revision: int) -> JourneyView:
        with self._lock(journey_id):
            state = self._module_state(journey_id, revision)
            if not state.module_undo:
                raise JourneyError(409, "module_undo_empty", "되돌릴 변경이 없어요.")
            update = {
                "module_notes": _jsonable(state.module_undo[-1]),
                "module_undo": _jsonable(state.module_undo[:-1]),
                "module_revision": state.module_revision + 1,
            }
            self._write_at_end(journey_id, update)
            return self._view(journey_id, self._snapshot(journey_id))

    def send_start_message(
        self, journey_id: UUID, revision: int, text: str, focus: str | None
    ) -> JourneyView:
        """A failed reply changes nothing, so the screen can keep the text and send it again."""
        with self._lock(journey_id):
            state = self._start_state(journey_id, revision)
            writer = self._deps.start_writer
            if writer is None:
                raise JourneyError(409, "start_chat_unavailable", "모델이 없어 대화할 수 없어요.")
            if focus is not None and focus not in START_FIELD_MAP:
                raise JourneyError(422, "invalid_input", "입력 내용을 확인해 주세요.")
            typed = sum(turn.role == "user" and not turn.picked for turn in state.start_chat)
            if typed >= MAX_START_MESSAGES:
                raise JourneyError(
                    409, "start_chat_full", "대화 횟수를 다 썼어요. 칸을 눌러 직접 골라 주세요."
                )
            started = perf_counter()
            reply = writer.write(state.start_fields, state.start_chat, text, focus)
            if isinstance(reply, StartFailure):
                raise JourneyError(503, "start_reply_failed", reply.reason)
            fields, applied, rejected = apply_start_changes(
                state.start_fields, reply.changes, "said", focus, text
            )
            trace = [self._model_event(reply, started)]
            said = StartTurn(role="user", text=text)
            if reply.action == "fill":
                # Asked in words, the same as the button: every filled field stays editable.
                fields, filled, more = self._fill_blanks(fields, [*state.start_chat, said])
                trace += more
                answer = StartTurn(
                    role="assistant",
                    text=FILLED.format(len(filled)) if filled else "채울 빈칸이 없어요.",
                    changes=[*applied, *filled],
                    rejected=rejected,
                )
            else:
                answer = StartTurn(
                    role="assistant",
                    text=reply_text(applied, fields, focus),
                    changes=applied,
                    rejected=rejected,
                    asks=asked_field(fields),
                )
            return self._save_start(journey_id, state, fields, [said, answer], trace)

    def edit_start(self, journey_id: UUID, revision: int, change: StartChange) -> JourneyView:
        with self._lock(journey_id):
            state = self._start_state(journey_id, revision)
            fields, applied, rejected = apply_start_changes(state.start_fields, [change], "picked")
            if not applied:
                raise JourneyError(422, "start_edit_rejected", " / ".join(rejected))
            return self._save_start(journey_id, state, fields)

    def answer_start(self, journey_id: UUID, revision: int, change: StartChange) -> JourneyView:
        """A choice tapped under the bot's question: saved as a pick, kept in the chat as a turn,
        and answered by code, so no model is called."""
        with self._lock(journey_id):
            state = self._start_state(journey_id, revision)
            fields, applied, rejected = apply_start_changes(state.start_fields, [change], "picked")
            if not applied:
                raise JourneyError(422, "start_edit_rejected", " / ".join(rejected))
            field = START_FIELD_MAP[change.field]
            turns = [
                StartTurn(
                    role="user", text=display(field, fields[change.field].value), picked=True
                ),
                StartTurn(
                    role="assistant",
                    text=answer_text(change.field, fields),
                    changes=applied,
                    asks=asked_field(fields),
                ),
            ]
            return self._save_start(journey_id, state, fields, turns)

    def fill_start(self, journey_id: UUID, revision: int) -> JourneyView:
        """Blank goal fields are recommended once, else "따로 없음". Signals stay blank."""
        with self._lock(journey_id):
            state = self._start_state(journey_id, revision)
            fields, filled, trace = self._fill_blanks(state.start_fields, state.start_chat)
            if not filled:
                raise JourneyError(409, "start_nothing_blank", "채울 빈칸이 없어요.")
            answer = StartTurn(role="assistant", text=FILLED.format(len(filled)), changes=filled)
            return self._save_start(journey_id, state, fields, [answer], trace)

    def _fill_blanks(
        self, current: dict[str, StartValue], chat: list[StartTurn]
    ) -> tuple[dict[str, StartValue], list[str], list[NodeEvent]]:
        # Only the GCB is filled; blank signals wait for the cards that use them (ADR-024).
        fields, filled = dict(current), []
        blank = [name for name in GCB_NAMES if name not in fields]
        trace = []
        writer = self._deps.start_writer
        if blank and writer is not None:
            started = perf_counter()
            recommendation = writer.recommend_gcb(fields, chat, blank)
            if recommendation is not None:
                trace.append(self._model_event(recommendation, started))
                for pick in recommendation.picks:
                    text, why = " ".join(pick.value.split()), " ".join(pick.why.split())
                    if pick.field in blank and pick.field not in fields and text and why:
                        fields[pick.field] = StartValue(
                            value=text[:MAX_TEXT], source="recommended", why=why[:200]
                        )
                        filled.append(START_FIELD_MAP[pick.field].name_in_text)
        for name in blank:
            if name not in fields:
                why = "근거를 찾지 못해 비워 둔 것으로 채웠어요."
                fields[name] = StartValue(value=NOTHING, source="recommended", why=why)
                filled.append(START_FIELD_MAP[name].name_in_text)
        return fields, filled, trace

    def _model_event(self, use: Any, started: float) -> NodeEvent:
        return NodeEvent(
            node="start_writer",
            latency_ms=(perf_counter() - started) * 1000,
            model_id=use.model_id,
            prompt_version=use.prompt_version,
            input_tokens=use.input_tokens,
            output_tokens=use.output_tokens,
        )

    def _start_state(self, journey_id: UUID, revision: int) -> JourneyState:
        snapshot = self._snapshot(journey_id)
        prompt = _pending_prompt(snapshot)
        if prompt is None or prompt["type"] != "gcb":
            raise JourneyError(
                409, "start_closed", "결정을 시작한 뒤에는 시작 정보를 바꿀 수 없어요."
            )
        state = JourneyState.model_validate(snapshot.values)
        if state.start_revision != revision:
            raise JourneyError(
                409, "stale_revision", "화면이 최신 상태가 아니에요. 최신 내용을 불러왔어요."
            )
        return state

    def _save_start(
        self,
        journey_id: UUID,
        state: JourneyState,
        fields: dict[str, StartValue],
        turns: list[StartTurn] | None = None,
        trace: list[NodeEvent] | None = None,
    ) -> JourneyView:
        """Written as the drafter, so the start screen is asked again with the new fields."""
        update: dict[str, Any] = {
            "start_fields": fields,
            "start_revision": state.start_revision + 1,
        }
        if turns:
            update["start_chat"] = [*state.start_chat, *turns]
        if trace:
            update["trace"] = trace
        config = journey_config(journey_id)
        self._graph.update_state(config, _jsonable(update), as_node="gcb_drafter")
        return self._view(journey_id, self._snapshot(journey_id))

    def _start_view(self, state: JourneyState) -> StartView:
        fields = []
        in_journey_order = sorted(self._registry.cards, key=lambda card: card.stage)
        for field in START_FIELDS:
            held = state.start_fields.get(field.name)
            asked_in = next((c.title for c in in_journey_order if field.name in c.uses), None)
            fields.append(
                StartFieldView(
                    asked_in=asked_in,
                    name=field.name,
                    label=field.label,
                    kind=field.kind,
                    choices=[StartChoiceView(value=c.value, label=c.label) for c in field.choices],
                    free_text=field.free_text,
                    rule_read=field.rule_read,
                    default=list(field.default)
                    if isinstance(field.default, tuple)
                    else field.default,
                    value=held.value if held else None,
                    display=display(field, held.value) if held else None,
                    source=held.source if held else None,
                    why=held.why if held else None,
                )
            )
        return StartView(
            mode="model" if self._deps.start_writer is not None else "form",
            fields=fields,
            chat=state.start_chat,
            revision=state.start_revision,
            missing=missing(state.start_fields),
            submit=to_spec(state.start_fields),
        )

    def _module_state(self, journey_id: UUID, revision: int) -> JourneyState:
        snapshot = self._snapshot(journey_id)
        prompt = _pending_prompt(snapshot)
        if not _at_end(prompt):
            raise JourneyError(409, "modules_closed", "결정을 모두 마치면 채울 수 있어요.")
        state = JourneyState.model_validate(snapshot.values)
        if state.module_revision != revision:
            raise JourneyError(
                409, "stale_revision", "화면이 최신 상태가 아니에요. 최신 내용을 불러왔어요."
            )
        return state

    def _save_modules(
        self,
        journey_id: UUID,
        state: JourneyState,
        notes: dict[str, ModuleNote] | None,
        turns: list[ModuleTurn] | None = None,
        trace: list[NodeEvent] | None = None,
    ) -> JourneyView:
        """Written as the designer, like design edits, so the journey keeps waiting at the end."""
        update: dict[str, Any] = {"module_revision": state.module_revision + 1}
        if notes is not None:
            update["module_notes"] = notes
            update["module_undo"] = [*state.module_undo, state.module_notes][-MAX_MODULE_UNDO:]
        if turns:
            update["module_chat"] = [*state.module_chat, *turns]
        if trace:
            update["trace"] = trace
        self._write_at_end(journey_id, _jsonable(update))
        return self._view(journey_id, self._snapshot(journey_id))

    def _write_at_end(self, journey_id: UUID, update: dict[str, Any]) -> None:
        """Saves an edit made after the design and keeps the journey where it waits: written as
        the designer it would go to build preparation, so a finished journey is written as build
        preparation finishing, which leads back to the end."""
        config = journey_config(journey_id)
        prompt = _pending_prompt(self._graph.get_state(config))
        if prompt is not None and prompt["type"] == "done":
            self._graph.update_state(
                config, {**update, "gate_outcome": "finish"}, as_node="build_gate"
            )
        else:
            self._graph.update_state(config, update, as_node="designer")
