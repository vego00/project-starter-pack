import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from app.journey.deciders.base import DeciderResult
from app.journey.deciders.mock import MockDecider
from app.journey.design_constraints import derive_design_constraints
from app.journey.graph import OwnershipError, _guarded, build_graph, journey_config, journey_input
from app.journey.nodes import build_nodes, resume_command
from app.journey.prompts import design_user, project_context
from app.journey.services import JourneyDeps, MockAdvisor
from app.journey.start import StartValue
from app.journey.state import (
    MAX_QUESTIONS_PER_CARD,
    Advice,
    Decision,
    GcbDraft,
    JourneyState,
    ProjectSpec,
)
from app.registry.loader import Registry, load_registry
from langgraph.checkpoint.memory import InMemorySaver

# Rule-bearing cards only, so each test states exactly the cards it walks through.
# Data cards added by ADR-018 are left out too: their own tests walk them.
S2_CARDS_ONLY = {
    "agent.topology",
    "data.primary_db",
    "data.vector_store",
    "product.surface",
    "ops.tracing",
}
REGISTRY = Registry(card for card in load_registry().cards if card.card_id not in S2_CARDS_ONLY)
IDEA = "민감한고객문의내용을 처리하는 멀티 에이전트 서비스"
GOAL = "수강생이 근거와 함께 답을 찾을 수 있는 상태"
COMPLETE_SPEC = {
    "idea": IDEA,
    "goal": GOAL,
    "team_size": 4,
    "duration_weeks": 8,
    "budget": "월 5만원",
    "expected_users": 20,
    "weekly_hours": 20,
    "data_traits": ["문서 검색"],
    "deployment_target": "small_group",
    "has_gpu": False,
}


class Journey:
    """Drives a journey the way an API would: start once, then answer each interrupt.
    By default the fork after the agent design goes on to the deployment cards, and a card
    shown with its options only is prepared at once, and the design is asked for once every
    decision is in, as the screen does."""

    def __init__(
        self,
        spec=None,
        deps=None,
        checkpointer=None,
        at_fork="plan",
        prepare=True,
        design=True,
        finish_build=True,
    ):
        self.id = uuid4()
        self.at_fork = at_fork
        self.auto_prepare = prepare
        self.auto_design = design
        self.auto_finish_build = finish_build
        self.saver = checkpointer or InMemorySaver()
        self.graph = build_graph(REGISTRY, checkpointer=self.saver, deps=deps)
        self.config = journey_config(self.id)
        project = ProjectSpec(**(spec or COMPLETE_SPEC))
        self.result = self.graph.invoke(journey_input(self.id, project), self.config)
        self._past_fork()

    def _past_fork(self):
        waiting = self.waiting
        if self.at_fork == "plan" and waiting is not None and waiting["type"] == "fork":
            self.result = self.graph.invoke(resume_command({"action": "plan_deploy"}), self.config)
        waiting = self.waiting
        if self.auto_prepare and waiting and waiting["type"] == "decision":
            if waiting["card"]["preparing"]:
                self.result = self.graph.invoke(resume_command({"action": "prepare"}), self.config)
        waiting = self.waiting
        if self.auto_design and waiting and waiting["type"] == "designing":
            self.result = self.graph.invoke(resume_command({"action": "design"}), self.config)
        waiting = self.waiting
        # Build preparation is passed at once, unless a test is about it.
        if self.auto_finish_build and waiting and waiting["type"] == "build":
            self.result = self.graph.invoke(resume_command({"action": "build_finish"}), self.config)

    @property
    def waiting(self):
        interrupts = self.result.get("__interrupt__")
        return interrupts[0].value if interrupts else None

    @property
    def prompt(self):
        """What a user must answer. A finished journey only waits for an optional reopen."""
        waiting = self.waiting
        return None if waiting is None or waiting["type"] == "done" else waiting

    @property
    def card_id(self):
        return self.prompt["card"]["card_id"]

    @property
    def state(self) -> JourneyState:
        return JourneyState.model_validate(self.graph.get_state(self.config).values)

    def send(self, payload):
        self.result = self.graph.invoke(resume_command(payload), self.config)
        self._past_fork()
        return self

    def select(self, option_id):
        return self.send({"action": "select", "option_id": option_id})

    def choose_defaults(self):
        while self.prompt:
            self.select(self.prompt["card"]["recommendation"]["option_id"])
        return self


def test_full_journey_completes_with_every_card_decided_by_the_user():
    journey = Journey().choose_defaults()

    state = journey.state
    assert journey.prompt is None
    assert state.status == "completed"
    assert set(state.decisions) == set(REGISTRY.card_ids)
    assert {d.by for d in state.decisions.values()} == {"user"}
    assert state.pending_cards == []


def test_cards_arrive_in_layer_order_with_preparation_merged():
    journey = Journey()
    seen = []
    while journey.prompt:
        card = journey.prompt["card"]
        seen.append(card["card_id"])
        assert card["recommendation"]["decider"] == "mock"
        assert card["advice_source"] == "mock"
        assert card["evidence"] == []
        assert all(view["note"] for view in card["options"])
        journey.send({"action": "accept_recommendation"})

    assert seen == list(REGISTRY.card_ids)


def test_accepting_a_recommendation_is_recorded_as_such():
    state = Journey().send({"action": "accept_recommendation"}).state

    decision = state.decisions["agent.hitl"]
    assert decision.by == "recommended"
    assert decision.option_id == "none"
    assert decision.card_version == 1
    assert decision.rationale


def test_user_rationale_is_kept():
    journey = Journey().send(
        {"action": "select", "option_id": "approval", "rationale": "외부 쓰기"}
    )

    assert journey.state.decisions["agent.hitl"].rationale == "외부 쓰기"


# Clarify Gate
def test_complete_spec_skips_clarify():
    assert Journey().prompt["type"] == "decision"


def test_missing_signals_are_asked_at_most_three_per_round():
    journey = Journey({"idea": IDEA, "goal": GOAL})

    assert journey.prompt["type"] == "clarify"
    assert journey.prompt["round"] == 1
    assert [q["field"] for q in journey.prompt["questions"]] == [
        "deployment_target",
        "has_gpu",
        "expected_users",
    ]


def test_clarify_answers_update_spec_and_are_not_asked_again():
    journey = Journey({"idea": IDEA, "goal": GOAL})
    journey.send({"deployment_target": "local_demo", "has_gpu": False, "expected_users": 3})

    assert journey.state.project_spec.deployment_target == "local_demo"
    assert journey.state.project_spec.has_gpu is False
    assert [q["field"] for q in journey.prompt["questions"]] == [
        "budget",
        "team_size",
        "duration_weeks",
    ]


def test_clarify_stops_after_two_rounds_even_if_unanswered():
    journey = Journey({"idea": IDEA, "goal": GOAL})
    journey.send({})
    assert journey.prompt["round"] == 2
    journey.send({})

    assert journey.prompt["type"] == "decision"
    assert journey.state.clarify_rounds == 2


@pytest.mark.parametrize("payload", ["모름", None, ["x"], {}])
def test_clarify_tolerates_non_object_answers(payload):
    journey = Journey({"idea": IDEA, "goal": GOAL}).send(payload)

    assert journey.prompt["round"] == 2


def test_invalid_clarify_answer_is_dropped_and_asked_again():
    journey = Journey({"idea": IDEA, "goal": GOAL})
    journey.send({"deployment_target": "mars", "has_gpu": "maybe", "expected_users": 3, "x": 1})

    state = journey.state
    assert state.project_spec.deployment_target is None
    assert [qa.field for qa in state.clarifications] == ["expected_users"]
    assert journey.prompt["questions"][0]["field"] == "deployment_target"


def test_decider_saying_sufficient_passes_clarify_despite_missing_signals():
    decider = MockDecider({"clarify.sufficient": DeciderResult(answer="yes", confidence=0.95)})

    assert (
        Journey({"idea": IDEA, "goal": GOAL}, JourneyDeps(decider=decider)).prompt["type"]
        == "decision"
    )


@pytest.mark.parametrize(
    "override",
    [RuntimeError("down"), DeciderResult(answer="yes", confidence=0.2)],
)
def test_clarify_asks_when_decider_is_unusable(override):
    decider = MockDecider({"clarify.sufficient": override})

    assert (
        Journey({"idea": IDEA, "goal": GOAL}, JourneyDeps(decider=decider)).prompt["type"]
        == "clarify"
    )


# Recommender
@pytest.mark.parametrize(
    "override",
    [
        DeciderResult(answer="question", confidence=0.69),
        DeciderResult(answer="not-an-option", confidence=0.99),
        RuntimeError("down"),
    ],
)
def test_unusable_recommendation_becomes_needs_comparison(override):
    decider = MockDecider({"recommend.agent.hitl": override})
    journey = Journey(deps=JourneyDeps(decider=decider))

    recommendation = journey.prompt["card"]["recommendation"]
    assert recommendation["status"] == "needs_comparison"
    assert recommendation["option_id"] is None

    journey.send({"action": "accept_recommendation"})
    assert "추천이 없습니다" in journey.prompt["error"]
    assert "agent.hitl" not in journey.state.decisions


def test_confidence_at_threshold_is_recommended():
    result = DeciderResult(answer="approval", confidence=0.7)
    decider = MockDecider({"recommend.agent.hitl": result})

    recommendation = Journey(deps=JourneyDeps(decider=decider)).prompt["card"]["recommendation"]

    assert recommendation["option_id"] == "approval"
    assert recommendation["reason"] == ""  # The card's reason explains its default, not this.


def test_blocked_option_is_never_recommended():
    journey = Journey()
    journey.select("approval")
    journey.select("gemini")
    journey.select("memory")
    journey.select("code")
    journey.select("sync")
    journey.select("none")
    journey.select("external_api")

    card = journey.prompt["card"]
    assert card["card_id"] == "cloud.target"
    assert card["recommendation"]["option_id"] == "local"
    blocked = {v["option"]["id"] for v in card["options"] if v["blocked_reason"]}
    assert blocked == {"gcp", "aws"}


def test_recommendation_falls_back_when_the_default_is_blocked():
    journey = Journey()
    journey.select("none")
    journey.select("gemini")
    journey.select("postgres")
    journey.select("code")
    journey.select("sync")
    journey.select("managed_k8s")
    journey.select("external_api")

    recommendation = journey.prompt["card"]["recommendation"]
    assert journey.card_id == "cloud.target"
    assert recommendation["status"] == "needs_comparison"


# Decision Gate
@pytest.mark.parametrize(
    "payload",
    [
        {"action": "select", "option_id": "missing"},
        {"action": "explode"},
        "아무거나",
        None,
    ],
)
def test_invalid_gate_input_reasks_the_same_card_without_recording(payload):
    journey = Journey().send(payload)

    assert journey.card_id == "agent.hitl"
    assert journey.prompt["error"]
    assert journey.state.decisions == {}


def test_gate_error_clears_after_a_valid_action():
    journey = Journey().send({"action": "explode"}).select("none")

    assert journey.prompt["error"] is None


def test_blocked_option_is_rejected_with_reason():
    journey = Journey().select("question")
    journey.select("gemini")
    journey.select("memory")
    journey.select("code")
    journey.select("sync")
    journey.select("none")
    journey.select("external_api")

    journey.select("gcp")

    assert journey.card_id == "cloud.target"
    assert "체크포인터" in journey.prompt["error"]
    assert "cloud.target" not in journey.state.decisions


def test_option_preview_shows_what_comes_with_it():
    journey = Journey().select("none")

    views = {v["option"]["id"]: v for v in journey.prompt["card"]["options"]}
    assert views["ollama"]["implies"] == {"mlops.model_serving": "ollama"}
    assert views["gemini"]["implies"] == {}


def test_asking_returns_to_the_same_card_with_the_answer():
    journey = Journey().send({"action": "ask", "question": "interrupt가 뭐예요?"})

    assert journey.card_id == "agent.hitl"
    assert journey.prompt["qa"][0]["question"] == "interrupt가 뭐예요?"
    assert journey.prompt["qa"][0]["answered_by"] == "mock"
    assert journey.state.decisions == {}


def test_questions_per_card_are_limited_then_decision_still_works():
    journey = Journey()
    for _ in range(MAX_QUESTIONS_PER_CARD):
        journey.send({"action": "ask", "question": "질문"})
    journey.send({"action": "ask", "question": "한 번 더"})

    assert len(journey.prompt["qa"]) == MAX_QUESTIONS_PER_CARD
    assert "한도" in journey.prompt["error"]
    assert journey.select("none").card_id == "model.provider"


def test_a_deferred_agent_card_returns_at_the_end_of_the_agent_design():
    journey = Journey().send({"action": "defer"})
    assert journey.card_id == "model.provider"
    assert journey.prompt["progress"]["deferred"] == 1

    journey.send({"action": "accept_recommendation"})
    # Asked again before the fork, not after the deployment cards (ADR-024).
    assert journey.card_id == "agent.hitl"
    journey.select("none")
    seen = []
    while journey.prompt:
        seen.append(journey.card_id)
        journey.send({"action": "accept_recommendation"})

    assert seen == list(REGISTRY.card_ids[2:])
    assert journey.prompt is None
    assert journey.state.status == "completed"
    assert journey.state.deferred_cards == []


def test_deferring_every_remaining_card_rotates_instead_of_sticking():
    journey = Journey()
    for _ in REGISTRY.card_ids[:-2]:
        journey.send({"action": "accept_recommendation"})
    first = journey.card_id
    journey.send({"action": "defer"})
    second = journey.card_id
    journey.send({"action": "defer"})
    assert journey.card_id == first
    journey.send({"action": "defer"})
    assert journey.card_id == second


# Implies
def test_implied_card_is_skipped_and_recorded_separately():
    journey = Journey().select("none").select("ollama")
    seen = []
    for option_id in ("postgres", "code", "sync", "none", "local"):
        seen.append(journey.card_id)
        journey.select(option_id)

    state = journey.state
    assert seen == [
        "data.checkpointer",
        "backend.implementation",
        "backend.execution",
        "devops.orchestration",
        "cloud.target",
    ]
    assert state.implied["mlops.model_serving"].by == "implied"
    assert state.implied["mlops.model_serving"].rationale
    assert "mlops.model_serving" not in state.decisions
    assert state.all_decisions["mlops.model_serving"].option_id == "ollama"
    assert state.status == "completed"


# Reopen
def test_reopening_a_decision_asks_it_again():
    journey = Journey().select("none")
    journey.send({"action": "reopen", "card_id": "agent.hitl"})

    assert journey.card_id == "agent.hitl"
    assert journey.state.decisions == {}


def test_reopening_the_source_reverts_implied_and_reopens_that_card():
    journey = Journey().select("none").select("ollama")
    assert "mlops.model_serving" in journey.state.implied

    journey.send({"action": "reopen", "card_id": "model.provider"})
    assert journey.card_id == "model.provider"
    assert journey.state.implied == {}
    assert "mlops.model_serving" in journey.state.pending_cards


def test_implied_or_undecided_cards_cannot_be_reopened():
    journey = Journey().select("none").select("ollama")

    journey.send({"action": "reopen", "card_id": "mlops.model_serving"})
    assert "앞선 선택" in journey.prompt["error"]
    assert "mlops.model_serving" in journey.state.implied

    journey.send({"action": "reopen", "card_id": "cloud.target"})
    assert "아직 결정" in journey.prompt["error"]


def test_reopen_keeps_decisions_that_are_not_affected():
    journey = Journey().select("question").select("gemini").select("postgres")
    journey.send({"action": "reopen", "card_id": "model.provider"})

    assert set(journey.state.decisions) == {"agent.hitl", "data.checkpointer"}
    assert journey.select("openai").card_id == "backend.implementation"


# Consistency Reviewer
def journey_with_conflict():
    """Serving is chosen first, then the provider changes so a rule contradicts the choice."""
    journey = (
        Journey().select("none").select("gemini").select("postgres").select("code").select("sync")
    )
    journey.select("none").select("external_api")
    journey.send({"action": "reopen", "card_id": "model.provider"})
    journey.select("ollama").select("local")
    return journey


def test_review_stops_on_error_conflict_and_lists_issue():
    journey = journey_with_conflict()

    assert journey.prompt["type"] == "issues"
    assert journey.state.status == "needs_fix"
    issue = journey.prompt["issues"][0]
    assert issue["rule_id"] == "ollama-provider-means-ollama-serving"
    assert issue["card_ids"] == ["model.provider", "mlops.model_serving"]


@pytest.mark.parametrize(
    "payload",
    ["고쳐줘", {"action": "select", "option_id": "x"}, {"action": "reopen", "card_id": "nope"}],
)
def test_issue_gate_rejects_anything_but_reopening_a_decision(payload):
    journey = journey_with_conflict().send(payload)

    assert journey.prompt["type"] == "issues"
    assert journey.prompt["error"]


def test_reopening_the_implied_target_resolves_the_conflict():
    journey = journey_with_conflict()
    journey.send({"action": "reopen", "card_id": "mlops.model_serving"})

    state = journey.state
    assert journey.prompt is None
    assert state.status == "completed"
    assert state.implied["mlops.model_serving"].option_id == "ollama"
    assert state.conflicts == []


def test_reopening_the_source_returns_to_that_card_then_completes():
    journey = journey_with_conflict()
    journey.send({"action": "reopen", "card_id": "model.provider"})

    assert journey.card_id == "model.provider"
    journey.select("gemini")
    assert journey.prompt is None
    assert journey.state.status == "completed"


def test_warning_is_kept_without_stopping_the_journey():
    journey = (
        Journey().select("none").select("gemini").select("postgres").select("code").select("sync")
    )
    journey.select("none").select("ollama").select("gcp")

    state = journey.state
    assert journey.prompt is None
    assert state.status == "completed"
    assert {issue.rule_id for issue in state.review_issues} == {
        "self-serving-on-cloud",
        "api-provider-with-self-serving",
    }


# Persistence and design guarantees
def test_journey_resumes_from_a_new_graph_instance_with_the_same_checkpointer():
    journey = Journey().select("question").select("gemini")

    restarted = build_graph(REGISTRY, checkpointer=journey.saver)
    result = restarted.invoke(
        resume_command({"action": "select", "option_id": "postgres"}), journey.config
    )

    assert result["__interrupt__"][0].value["card"]["card_id"] == "backend.implementation"
    values = restarted.get_state(journey.config).values
    assert set(values["decisions"]) == {"agent.hitl", "model.provider", "data.checkpointer"}


def test_journeys_do_not_share_state():
    saver = InMemorySaver()
    first = Journey(checkpointer=saver).select("approval")
    second = Journey(checkpointer=saver)

    assert second.state.decisions == {}
    assert second.card_id == "agent.hitl"
    assert first.card_id == "model.provider"


def test_checkpoints_store_plain_json_not_python_objects():
    journey = Journey().select("none")

    stored = journey.saver.get(journey.config)["channel_values"]

    assert isinstance(stored["decisions"]["agent.hitl"], dict)
    assert isinstance(stored["current_card"], dict)
    assert isinstance(stored["trace"][0], dict)
    json.dumps({key: stored[key] for key in ("decisions", "current_card", "trace")})


def test_trace_records_deciders_without_user_text():
    journey = Journey().send({"action": "ask", "question": "민감한질문내용"})

    trace = journey.state.trace
    recommender = next(event for event in trace if event.node == "recommender")
    assert recommender.decider == "mock" and recommender.confidence == 0.9
    dump = " ".join(event.model_dump_json() for event in trace)
    assert "민감한" not in dump


def test_failures_do_not_log_user_text(caplog):
    decider = MockDecider({"recommend.agent.hitl": RuntimeError("민감한고객문의내용")})

    Journey(deps=JourneyDeps(decider=decider))

    assert "recommend.agent.hitl" in caplog.text
    assert "민감한" not in caplog.text


def test_node_writing_outside_its_fields_is_rejected():
    state = JourneyState(journey_id=uuid4(), project_spec=ProjectSpec(idea=IDEA))
    node = _guarded("advisor", lambda _: {"decisions": {}})

    with pytest.raises(OwnershipError, match="advisor"):
        node(state)


def test_shipped_registry_starts_at_the_earliest_stage_and_completes():
    saver = InMemorySaver()
    graph = build_graph(load_registry(), checkpointer=saver)
    journey_id = uuid4()
    config = journey_config(journey_id)

    result = graph.invoke(journey_input(journey_id, ProjectSpec(**COMPLETE_SPEC)), config)
    assert result["__interrupt__"][0].value["card"]["card_id"] == "product.surface"

    while (prompt := result["__interrupt__"][0].value)["type"] != "done":
        if prompt["type"] in ("fork", "designing", "build"):
            action = {"fork": "plan_deploy", "designing": "design", "build": "build_finish"}[
                prompt["type"]
            ]
        else:
            action = "prepare" if prompt["card"]["preparing"] else "accept_recommendation"
        result = graph.invoke(resume_command({"action": action}), config)

    state = JourneyState.model_validate(graph.get_state(config).values)
    assert state.status == "completed"
    assert len(state.decisions) == len(load_registry().cards)


def test_tokens_and_prompt_versions_reach_the_trace():
    advice = Advice(
        source="llm",
        notes={},
        model_id="m-1",
        prompt_version="advisor-v1",
        input_tokens=10,
        output_tokens=5,
    )

    class StubAdvisor:
        def advise(self, state, card):
            return advice.model_copy(update={"notes": {o.id: "설명" for o in card.options}})

    journey = Journey(deps=JourneyDeps(advisor=StubAdvisor()))

    event = next(e for e in journey.state.trace if e.node == "advisor")
    assert (event.model_id, event.prompt_version) == ("m-1", "advisor-v1")
    assert (event.input_tokens, event.output_tokens) == (10, 5)
    assert journey.prompt["card"]["advice_source"] == "llm"


def test_real_decider_explains_recommendation_from_card_signals():
    class StubDecider:
        name = "jev"

        def decide(self, state, question):
            return DeciderResult(answer=question.choices[1], confidence=0.9, model_id="jev-x")

    journey = Journey(deps=JourneyDeps(decider=StubDecider()))

    recommendation = journey.prompt["card"]["recommendation"]
    assert recommendation["decider"] == "jev"
    assert recommendation["option_id"] == "question"
    assert recommendation["reason"].startswith("이런 경우에 잘 맞아요")


@pytest.mark.parametrize(
    "card_id,option,field,value,source,matched",
    [
        ("model.provider", "gemini", "has_gpu", "no", "said", "GPU 없음"),
        ("mlops.model_serving", "vllm", "has_gpu", "yes", "picked", "GPU 보유"),
        ("cloud.target", "local", "deployment_target", "local_demo", "picked", "로컬 데모"),
        ("model.provider", "gemini", "has_gpu", "yes", "picked", None),
        ("model.provider", "gemini", "has_gpu", "no", "default", None),
        ("model.provider", "gemini", "has_gpu", "no", "recommended", None),
        ("model.provider", "gemini", "budget", "GPU 없음", "picked", None),
    ],
)
def test_recommendation_distinguishes_explicit_matches_from_general_signals(
    card_id, option, field, value, source, matched
):
    class StubDecider:
        name = "jev"

        def decide(self, state, question):
            return DeciderResult(answer=option, confidence=0.9)

    state = JourneyState(
        journey_id=uuid4(),
        project_spec=ProjectSpec(idea=IDEA),
        current_card_id=card_id,
        start_fields={field: {"value": value, "source": source}},
    )
    nodes = build_nodes(REGISTRY, JourneyDeps(decider=StubDecider()))
    reason = nodes["recommender"](state)["recommendation"].reason
    signals = REGISTRY.card(card_id).signals[option]
    if matched:
        assert reason.startswith(f"입력하신 조건 중 ‘{matched}’에 맞아요.")
    else:
        assert reason.startswith("이런 경우에 잘 맞아요")
    for signal in signals:
        assert reason.count(signal) == 1


def test_project_context_preserves_input_sources_and_user_decision_notes():
    now = datetime.now(UTC)
    assumed = JourneyState(
        journey_id=uuid4(),
        project_spec=ProjectSpec(idea=IDEA, goal="목표", has_gpu=False),
        start_fields={
            "has_gpu": {"value": "no", "source": "default"},
            "goal": {"value": "목표", "source": "recommended"},
            "boundary": {"value": "따로 없음", "source": "recommended"},
        },
        decisions={
            "model.provider": Decision(
                card_id="model.provider",
                card_version=1,
                option_id="gemini",
                by="user",
                rationale="  비식별된 입력만 외부로 전송  ",
                at=now,
            ),
            "cloud.target": Decision(
                card_id="cloud.target",
                card_version=1,
                option_id="local",
                by="recommended",
                rationale="이런 경우에 잘 맞아요: 로컬 데모",
                at=now,
            ),
        },
    )
    explicit = assumed.model_copy(
        update={
            "start_fields": {
                "has_gpu": StartValue(value="no", source="picked"),
                "goal": StartValue(value="목표", source="said"),
            }
        }
    )

    assumed_ctx = project_context(assumed, REGISTRY)
    explicit_ctx = project_context(explicit, REGISTRY)

    assert assumed_ctx["project"] == explicit_ctx["project"]
    assert assumed_ctx["input_sources"] == {"has_gpu": "default", "goal": "recommended"}
    assert explicit_ctx["input_sources"] == {"has_gpu": "picked", "goal": "said"}
    assert "boundary" not in assumed_ctx["input_sources"]
    assert assumed_ctx["decision_notes"] == {"model.provider": "비식별된 입력만 외부로 전송"}

    prompt = design_user(assumed, derive_design_constraints(assumed, REGISTRY), REGISTRY, [])
    assert '"input_sources"' in prompt
    assert '"decision_notes"' in prompt
    assert prompt.find("비식별된 입력만 외부로 전송") != -1
    assert "이런 경우에 잘 맞아요" not in prompt


def test_recommender_passes_option_tradeoffs_and_cost_to_decider():
    seen = {}

    class CapturingDecider:
        name = "jev"

        def decide(self, state, question):
            seen["criteria"] = question.criteria
            return DeciderResult(answer="exaone", confidence=0.9)

    state = JourneyState(
        journey_id=uuid4(),
        project_spec=ProjectSpec(idea=IDEA, budget="무료로만"),
        current_card_id="model.provider",
    )
    nodes = build_nodes(REGISTRY, JourneyDeps(decider=CapturingDecider()))
    nodes["recommender"](state)

    assert "지금은 무료" in seen["criteria"]["exaone"]
    assert "호출량 기반" in seen["criteria"]["gemini"]
    assert "데이터를 외부로 보내지 않습니다" in seen["criteria"]["ollama"]
    assert seen["criteria"]["exaone"] != seen["criteria"]["gemini"]


def test_needs_comparison_names_unconfirmed_card_inputs_and_refreshes_locally():
    class LowConfidenceDecider:
        name = "jev"

        def __init__(self):
            self.calls = 0

        def decide(self, state, question):
            self.calls += question.id.startswith("recommend.")
            return DeciderResult(answer=question.choices[0], confidence=0.4)

    advisor = CountingAdvisor()
    decider = LowConfidenceDecider()
    spec = {k: v for k, v in COMPLETE_SPEC.items() if k not in BLANK}
    journey = Journey(spec, JourneyDeps(advisor=advisor, decider=decider))
    while journey.prompt["type"] == "clarify":
        journey.send({})
    while journey.card_id != "model.provider":
        journey.select(journey.prompt["card"]["options"][0]["option"]["id"])

    rec = journey.prompt["card"]["recommendation"]
    assert rec["status"] == "needs_comparison"
    assert rec["option_id"] is None
    assert "GPU 장비" in rec["reason"] and "예산" in rec["reason"]

    before = advisor.calls + decider.calls
    journey.send({"action": "signal", "field": "has_gpu", "value": "no"})
    assert advisor.calls + decider.calls == before
    updated_reason = journey.prompt["card"]["recommendation"]["reason"]
    assert "GPU 장비" not in updated_reason and "예산" in updated_reason


# GCB
def test_idea_only_starts_at_gcb_with_an_empty_form_when_no_model_is_connected():
    journey = Journey({"idea": IDEA})

    assert journey.prompt["type"] == "gcb"
    assert journey.prompt["source"] == "none"
    assert journey.prompt["draft"] == {"goal": "", "context": "", "boundary": ""}


def test_confirmed_gcb_reaches_the_spec_and_the_next_step():
    journey = Journey({"idea": IDEA})

    journey.send({"action": "gcb", "goal": "  목표 상태  ", "context": "상황", "boundary": ""})

    spec = journey.state.project_spec
    assert (spec.goal, spec.context, spec.boundary) == ("목표 상태", "상황", None)
    assert journey.prompt["type"] == "clarify"


def test_gcb_can_be_left_blank_without_asking_again():
    journey = Journey({"idea": IDEA}).send({"action": "gcb"})

    assert journey.state.project_spec.goal is None
    assert journey.prompt["type"] == "clarify"
    journey.send({"deployment_target": "local_demo"})
    assert journey.prompt["round"] == 2


@pytest.mark.parametrize(
    "payload",
    ["그냥 넘어가", None, {"action": "select"}, {"action": "gcb", "goal": "가" * 1001}],
)
def test_invalid_gcb_input_reasks_with_a_message(payload):
    journey = Journey({"idea": IDEA}).send(payload)

    assert journey.prompt["type"] == "gcb"
    assert journey.prompt["error"]
    assert journey.state.project_spec.goal is None


class RecordingDrafter:
    def __init__(self):
        self.calls = 0

    def draft(self, state):
        self.calls += 1
        return GcbDraft(
            goal="초안 목표",
            context="초안 상황",
            source="llm",
            model_id="m-1",
            prompt_version="gcb-v1",
            input_tokens=10,
            output_tokens=5,
        )


def test_draft_is_offered_but_only_the_users_answer_counts():
    drafter = RecordingDrafter()
    journey = Journey({"idea": IDEA}, JourneyDeps(drafter=drafter))
    assert journey.prompt["draft"]["goal"] == "초안 목표"
    assert journey.prompt["source"] == "llm"

    journey.send({"action": "gcb", "goal": "사용자가 고친 목표"})

    spec = journey.state.project_spec
    assert (spec.goal, spec.context) == ("사용자가 고친 목표", None)


def test_model_drafts_once_even_after_invalid_input_and_clarify_rounds():
    drafter = RecordingDrafter()
    journey = Journey({"idea": IDEA}, JourneyDeps(drafter=drafter))

    journey.send("잘못된 입력")
    journey.send({"action": "gcb", "goal": "목표"})
    journey.send({})
    journey.send({})

    assert drafter.calls == 1
    event = next(e for e in journey.state.trace if e.node == "gcb_drafter")
    assert (event.model_id, event.prompt_version) == ("m-1", "gcb-v1")
    assert journey.prompt["type"] == "decision"


def test_supplied_goal_skips_the_gcb_step():
    drafter = RecordingDrafter()

    journey = Journey(deps=JourneyDeps(drafter=drafter))

    assert drafter.calls == 0
    assert journey.prompt["type"] == "decision"


def test_gcb_reaches_what_models_read():
    seen = {}

    class StubDecider:
        name = "jev"

        def decide(self, state, question):
            seen["project"] = project_context(state, REGISTRY)["project"]
            return DeciderResult(answer=question.choices[0], confidence=0.9)

    spec = {**COMPLETE_SPEC, "goal": "목표", "boundary": "외부 전송 금지"}
    Journey(spec, JourneyDeps(decider=StubDecider()))

    assert (seen["project"]["goal"], seen["project"]["boundary"]) == ("목표", "외부 전송 금지")


# Project info asked on the card that uses it (ADR-024)
BLANK = ("has_gpu", "budget", "team_size")


def at_model_provider(spec=None):
    """Signals in BLANK left out, clarify rounds skipped, agent card accepted."""
    spec = spec or {k: v for k, v in COMPLETE_SPEC.items() if k not in BLANK}
    journey = Journey(spec)
    while journey.prompt["type"] == "clarify":
        journey.send({})
    journey.send({"action": "accept_recommendation"})
    assert journey.card_id == "model.provider"
    return journey


def signals_of(journey):
    return {s["name"]: s for s in journey.prompt["card"]["signals"]}


def recommender_runs(journey):
    return sum(1 for event in journey.state.trace if event.node == "recommender")


def test_card_open_fills_blank_used_signals():
    journey = at_model_provider()

    spec = journey.state.project_spec
    assert (spec.has_gpu, spec.budget) == (False, "무료로만")
    signals = signals_of(journey)
    assert list(signals) == ["has_gpu", "budget"]
    assert signals["has_gpu"]["value"] == "no"
    assert signals["has_gpu"]["display"] == "없어요"
    assert {s["source"] for s in signals.values()} == {"default"}


def test_defaults_only_for_current_card():
    assert at_model_provider().state.project_spec.team_size is None


def test_old_journey_keeps_filled_signals():
    journey = at_model_provider(COMPLETE_SPEC)

    spec = journey.state.project_spec
    assert (spec.has_gpu, spec.budget) == (False, "월 5만원")
    signals = signals_of(journey)
    assert signals["budget"]["value"] == "월 5만원"
    assert signals["budget"]["source"] is None


def test_signal_action_updates_spec_and_reprepares():
    journey = at_model_provider()
    before = recommender_runs(journey)

    journey.send({"action": "signal", "field": "has_gpu", "value": "yes"})

    assert journey.card_id == "model.provider"
    assert journey.state.project_spec.has_gpu is True
    assert signals_of(journey)["has_gpu"]["source"] == "picked"
    assert recommender_runs(journey) == before + 1
    assert journey.prompt["error"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"action": "signal", "field": "team_size", "value": "혼자"},
        {"action": "signal", "field": "has_gpu", "value": "maybe"},
    ],
)
def test_signal_outside_the_card_or_invalid_is_rejected(payload):
    journey = at_model_provider()

    journey.send(payload)

    assert journey.card_id == "model.provider"
    assert journey.prompt["error"]
    assert journey.state.project_spec.has_gpu is False
    assert journey.state.project_spec.team_size is None


def advance_to(journey, card_id):
    while journey.card_id != card_id:
        journey.send({"action": "accept_recommendation"})
    return journey


def runs(journey, node):
    return sum(1 for event in journey.state.trace if event.node == node)


def test_free_text_the_spec_refuses_is_rejected_not_crashed():
    journey = advance_to(at_model_provider(), "backend.execution")

    journey.send({"action": "signal", "field": "team_size", "value": "0"})

    assert journey.card_id == "backend.execution"
    assert journey.prompt["error"] == "개발 인원: 고를 수 있는 값이 아니라 그대로 뒀어요."
    # The default it took when the card opened stays.
    assert journey.state.project_spec.team_size == "혼자"


def test_changing_shared_info_drops_every_brief_that_read_it():
    journey = at_model_provider()
    journey.send({"action": "accept_recommendation"})
    advance_to(journey, "mlops.model_serving")
    assert "model.provider" in journey.state.card_briefs

    journey.send({"action": "signal", "field": "has_gpu", "value": "yes"})

    assert "model.provider" not in journey.state.card_briefs


def test_changed_info_with_the_same_answer_rebuilds_a_finished_result():
    journey = at_model_provider().choose_defaults()
    assert journey.state.status == "completed"
    composed = runs(journey, "composer")
    held = journey.state.decisions["model.provider"].option_id

    journey.send({"action": "revise", "card_id": "model.provider"})
    journey.send({"action": "signal", "field": "has_gpu", "value": "yes"})
    journey.select(held)

    assert journey.state.project_spec.has_gpu is True
    assert runs(journey, "composer") == composed + 1


class CountingAdvisor(MockAdvisor):
    def __init__(self):
        self.calls = 0

    def advise(self, state, card):
        self.calls += 1
        return super().advise(state, card)


class CountingDecider(MockDecider):
    """Counts recommendation questions only; card selection asks the decider too."""

    def __init__(self):
        super().__init__()
        self.calls = 0

    def decide(self, state, question):
        self.calls += question.id.startswith("recommend.")
        return super().decide(state, question)


def counted():
    advisor, decider = CountingAdvisor(), CountingDecider()
    spec = {k: v for k, v in COMPLETE_SPEC.items() if k not in BLANK}
    journey = Journey(spec, JourneyDeps(advisor=advisor, decider=decider))
    while journey.prompt["type"] == "clarify":
        journey.send({})
    return journey, lambda: advisor.calls + decider.calls


def other_option(journey):
    held = journey.state.decisions[journey.card_id].option_id
    return next(
        view["option"]["id"]
        for view in journey.prompt["card"]["options"]
        if view["option"]["id"] != held and not view["blocked_reason"]
    )


def test_opening_a_finished_card_again_calls_no_model():
    journey, calls = counted()
    journey.choose_defaults()
    before = calls()

    for card_id in sorted(journey.state.decisions):
        journey.send({"action": "revise", "card_id": card_id})
        assert journey.card_id == card_id
        journey.send({"action": "defer"})

    assert calls() == before


def test_a_card_to_review_is_prepared_once_then_reused():
    journey, calls = counted()
    journey.choose_defaults()
    journey.send({"action": "revise", "card_id": "model.provider"})
    journey.select(other_option(journey))
    later = journey.state.needs_review[0]

    before = calls()
    journey.send({"action": "revise", "card_id": later})
    # An earlier answer it read changed, so it is explained and recommended again.
    assert calls() == before + 2
    journey.send({"action": "defer"})
    journey.send({"action": "revise", "card_id": later})

    assert calls() == before + 2
    assert later in journey.state.needs_review


def test_a_card_shown_before_and_left_open_is_not_prepared_again():
    journey, calls = counted()
    first = journey.card_id
    other = next(c for c in journey.state.pending_cards if c != first)
    journey.send({"action": "focus", "card_id": other})
    before = calls()

    journey.send({"action": "focus", "card_id": first})

    assert journey.card_id == first
    assert calls() == before


def test_changed_info_prepares_the_card_again():
    journey, calls = counted()
    advance_to(journey, "model.provider")
    journey.send({"action": "accept_recommendation"})
    journey.send({"action": "revise", "card_id": "model.provider"})
    before = calls()

    journey.send({"action": "signal", "field": "has_gpu", "value": "yes"})

    assert calls() == before + 2


def test_picking_the_value_a_card_already_has_changes_nothing():
    journey, calls = counted()
    journey.choose_defaults()
    composed = runs(journey, "composer")
    journey.send({"action": "revise", "card_id": "model.provider"})
    held = journey.state.project_spec.has_gpu
    before = calls()

    journey.send({"action": "signal", "field": "has_gpu", "value": "yes" if held else "no"})
    journey.send({"action": "defer"})

    assert calls() == before
    assert journey.state.info_changed is False
    assert runs(journey, "composer") == composed


def test_confirming_default_signal_refreshes_recommendation_reason_without_model_call():
    advisor = CountingAdvisor()

    class CountingJev:
        name = "jev"

        def __init__(self):
            self.calls = 0

        def decide(self, state, question):
            self.calls += question.id.startswith("recommend.")
            return DeciderResult(answer=question.choices[0], confidence=0.9)

    decider = CountingJev()
    spec = {k: v for k, v in COMPLETE_SPEC.items() if k not in BLANK}
    journey = Journey(spec, JourneyDeps(advisor=advisor, decider=decider))
    while journey.prompt["type"] == "clarify":
        journey.send({})
    while journey.card_id != "model.provider":
        journey.select(journey.prompt["card"]["options"][0]["option"]["id"])
    assert journey.state.start_fields["has_gpu"].source == "default"
    assert journey.prompt["card"]["recommendation"]["reason"].startswith("이런 경우에 잘 맞아요")
    before = advisor.calls + decider.calls

    journey.send({"action": "signal", "field": "has_gpu", "value": "no"})

    assert advisor.calls + decider.calls == before
    assert journey.state.info_changed is False
    assert journey.state.start_fields["has_gpu"].source == "picked"
    assert journey.prompt["card"]["recommendation"]["reason"].startswith(
        "입력하신 조건 중 ‘GPU 없음’에 맞아요."
    )


def test_adding_new_non_default_project_info_invalidates_saved_brief():
    advisor, decider = CountingAdvisor(), CountingDecider()
    spec = {k: v for k, v in COMPLETE_SPEC.items() if k not in (*BLANK, "data_traits")}
    journey = Journey(spec, JourneyDeps(advisor=advisor, decider=decider))
    while journey.prompt["type"] == "clarify":
        journey.send({})
    while journey.card_id != "model.provider":
        journey.select(journey.prompt["card"]["options"][0]["option"]["id"])
    journey.send({"action": "accept_recommendation"})
    assert "model.provider" in journey.state.card_briefs

    # New explicit privacy constraint arrives later (not a card default).
    updated_spec = journey.state.project_spec.model_copy(update={"data_traits": ["개인정보 포함"]})
    updated_fields = {
        **{k: v.model_dump(mode="json") for k, v in journey.state.start_fields.items()},
        "data_traits": {"value": ["개인정보 포함"], "source": "picked"},
    }
    journey.graph.update_state(
        journey.config,
        {"project_spec": updated_spec.model_dump(mode="json"), "start_fields": updated_fields},
    )

    before = advisor.calls + decider.calls
    journey.send({"action": "revise", "card_id": "model.provider"})

    assert advisor.calls + decider.calls == before + 2


def test_a_brief_saved_without_its_inputs_keeps_the_old_rule():
    journey, calls = counted()
    journey.choose_defaults()
    briefs = {
        k: v.model_copy(update={"inputs": None}) for k, v in journey.state.card_briefs.items()
    }
    journey.graph.update_state(journey.config, {"card_briefs": briefs})
    before = calls()

    journey.send({"action": "revise", "card_id": "model.provider"})

    assert calls() == before


def test_a_card_with_a_usable_brief_comes_whole():
    journey, calls = counted()
    journey.choose_defaults()
    journey.auto_prepare = False
    before = calls()

    journey.send({"action": "revise", "card_id": "model.provider"})

    assert journey.prompt["card"]["preparing"] is False
    assert journey.prompt["card"]["recommendation"]["option_id"]
    assert calls() == before


def test_changed_info_shows_the_options_then_prepares():
    journey, calls = counted()
    journey.choose_defaults()
    journey.send({"action": "revise", "card_id": "model.provider"})
    journey.auto_prepare = False
    before = calls()

    journey.send({"action": "signal", "field": "has_gpu", "value": "yes"})
    assert journey.prompt["card"]["preparing"] is True
    assert calls() == before
    journey.send({"action": "prepare"})

    assert journey.prompt["card"]["preparing"] is False
    assert calls() == before + 2


def test_signal_in_revise_mode_stays_editing():
    journey = at_model_provider()
    journey.send({"action": "accept_recommendation"})
    journey.send({"action": "revise", "card_id": "model.provider"})
    review = journey.state.needs_review

    journey.send({"action": "signal", "field": "budget", "value": "월 5만원 이하"})

    assert journey.state.editing_card == "model.provider"
    assert journey.card_id == "model.provider"
    assert journey.state.needs_review == review
    assert journey.state.project_spec.budget == "월 5만원 이하"


# Fork after the agent design (ADR-024)
AGENT_CARDS = ["agent.hitl", "model.provider"]


def at_fork():
    journey = Journey(at_fork="ask")
    for _ in AGENT_CARDS:
        journey.send({"action": "accept_recommendation"})
    return journey


def test_the_fork_follows_the_agent_design_and_lists_what_is_left():
    journey = at_fork()

    fork = journey.prompt
    assert fork["type"] == "fork"
    later = [c for c in REGISTRY.card_ids if c not in AGENT_CARDS]
    assert sorted(item["card_id"] for item in fork["remaining"]) == sorted(later)
    assert all(item["title"] for item in fork["remaining"])
    assert set(journey.state.decisions) == set(AGENT_CARDS)


def test_ending_at_the_fork_builds_the_design_with_the_system_left_open():
    journey = at_fork().send({"action": "end_here"})

    state = journey.state
    assert journey.waiting["type"] == "done"
    assert state.status == "completed"
    assert state.plan_scope == "agent"
    assert set(state.decisions) == set(AGENT_CARDS)
    design = state.design.current
    assert design is not None
    open_ones = [u for u in design.unknowns if u.text.startswith("아직 정하지 않은 결정")]
    assert open_ones and not any(u.blocks_confirmation for u in open_ones)


def test_after_ending_the_deployment_cards_can_still_be_planned():
    journey = at_fork().send({"action": "end_here"}).send({"action": "plan_deploy"})

    assert journey.prompt["type"] == "decision"
    seen = []
    while journey.prompt:
        assert journey.prompt["type"] == "decision"
        seen.append(journey.card_id)
        journey.send({"action": "accept_recommendation"})
    assert set(journey.state.decisions) | set(journey.state.implied) == set(REGISTRY.card_ids)
    assert journey.state.plan_scope == "full"


def test_planning_from_the_end_can_start_at_a_chosen_card():
    journey = at_fork().send({"action": "end_here"})
    target = journey.state.pending_cards[-1]

    journey.send({"action": "plan_deploy", "card_id": target})

    assert journey.card_id == target


def test_planning_rejects_a_card_that_is_not_a_deployment_card():
    journey = at_fork().send({"action": "plan_deploy", "card_id": "agent.hitl"})

    assert journey.prompt["type"] == "fork"
    assert journey.prompt["error"]


def test_choosing_to_plan_asks_the_deployment_cards_without_a_second_fork():
    journey = at_fork().send({"action": "plan_deploy"})

    while journey.prompt:
        assert journey.prompt["type"] == "decision"
        journey.send({"action": "accept_recommendation"})
    assert journey.state.status == "completed"


def test_an_agent_decision_can_be_revised_at_the_fork_and_the_fork_returns():
    journey = at_fork().send({"action": "revise", "card_id": "agent.hitl"})
    assert journey.card_id == "agent.hitl"
    held = journey.state.decisions["agent.hitl"].option_id

    journey.select(held)

    assert journey.prompt["type"] == "fork"


@pytest.mark.parametrize("payload", [{"action": "select", "option_id": "x"}, {}, "end"])
def test_anything_else_at_the_fork_asks_again(payload):
    journey = at_fork().send(payload)

    assert journey.prompt["type"] == "fork"
    assert journey.prompt["error"]
    assert journey.state.plan_scope is None


def test_a_system_card_decided_early_means_the_fork_is_not_shown():
    # Like journeys saved before the fork existed: a decided system card passed it already.
    journey = Journey(at_fork="ask")
    target = next(c for c in REGISTRY.card_ids if c not in AGENT_CARDS)
    journey.send({"action": "focus", "card_id": target})
    assert journey.card_id == target
    journey.send({"action": "accept_recommendation"})

    while journey.prompt:
        assert journey.prompt["type"] == "decision"
        journey.send({"action": "accept_recommendation"})
    assert journey.state.status == "completed"
