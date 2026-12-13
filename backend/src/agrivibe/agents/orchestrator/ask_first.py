"""Ask First: what each kind of question needs, and the check that asks for what is missing.

"Should I spray?" from a new farmer gives AgriVibe nothing to work on: no field, no problem. Without this
step the orchestrator guesses, or runs every specialist on almost nothing. AskFirst runs before the
orchestrator's model, after the guardrails:

1. A small intake model reads the conversation and returns its kind and the details given (`Intake`).
2. `NEEDS` says what that kind needs. The field also counts as known when the farmer has a saved field,
   this thread already saved one, or the farmer named one earlier in this thread (`named_field`, kept in
   the state, so it is remembered after it leaves the transcript).
3. If a detail is missing, the turn ends with one short question (`QUESTIONS`) and no specialist runs.
   `/chat` then answers with `status: "needs_clarification"`.
4. The farmer's reply on the same thread is read together with the earlier messages, so nothing they
   already said is asked again. After `MAX_QUESTIONS` questions in a row, the orchestrator goes ahead
   with what it has, and is told what is still missing so it answers instead of asking a third time.

The decision of *what* to ask is code (`NEEDS`, `QUESTIONS`); the model only reads the farmer's words.
"""

from typing import Any, Literal

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest, hook_config
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from agrivibe.core.guardrails import redact_pii

QuestionKind = Literal["decision", "field_state", "knowledge", "other"]

# What each kind of question needs before a specialist can work on it.
NEEDS: dict[str, tuple[str, ...]] = {
    "decision": ("field", "problem"),  # "Should I spray?": which field, and what for
    "field_state": ("field",),  # "Is my field stressed?": which field
    "knowledge": (),  # "When is the first top dressing due?": the guides answer it
    "other": (),  # greetings, thanks, anything else
}
# One short question per missing detail, asked in this order.
QUESTIONS = {
    "field": "Which field is this about?",
    "problem": "What problem are you seeing, for example a pest, a disease or weeds?",
}
MAX_QUESTIONS = 2  # never more than two questions in a row
# Added to the orchestrator's prompt when the farmer still has not given a detail after two questions.
MISSING_NAMES = {"field": "which field this is about", "problem": "what problem they are seeing"}
GAVE_UP = (
    "The farmer has already been asked two questions and still has not said {missing}. Do not ask again, "
    "do not ask them to choose and do not ask them to tell you anything: answer now in general terms, "
    "without a dose or any claim about a specific field. End with one sentence that states what was "
    "missing, as a statement and not a request, for example: 'Without the field and the problem, this is "
    "general advice only.'"
)
TRANSCRIPT_MESSAGES = 6  # how much of the conversation the intake model reads

INTAKE_PROMPT = """You read a farmer's conversation with AgriVibe, a farming assistant in Sri Lanka. \
You say what the farmer's latest request is and which details they have given. You never answer the farmer.

kind:
- decision: whether or when to do something on their field, such as spray, fertilise, irrigate, plant or harvest.
- field_state: the condition of their own field, such as its health, stress, growth or the rain on it.
- knowledge: a general question about a crop, variety, practice, rate, schedule, policy or subsidy.
- other: greetings, thanks and anything else.

field: the field the farmer named anywhere in the conversation, as they wrote it, for example "Minneriya" \
or "SL-PADDY-MINNERIYA". null if they never named one. "my field" is not a name.

problem: for a decision, what it is about: the pest, disease or weed, or what they want to apply, for \
example "leaf blast", "brown planthopper", "weeds", "fungicide" or "urea top dressing". Fertilising, \
irrigating, planting and harvesting already say what the decision is about: use the action itself, for \
example "fertiliser" for "Should I fertilise?". null only for spraying or treating with nothing named to \
spray or treat for, such as "Should I spray?".

Classify the latest request. When the latest message only answers AgriVibe's question, the request is \
still the one that question was about, and the answer adds a detail."""


class Intake(BaseModel):
    """What the farmer is asking and which details they have given."""

    kind: QuestionKind = Field(description="The kind of the farmer's latest request.")
    field: str | None = Field(default=None, description="The field the farmer named, as written. null if none.")
    problem: str | None = Field(default=None, description="For a decision: the pest, disease, weed or input. null if none.")


def build_intake_agent(model: BaseChatModel):
    """The intake model: no tools, one structured answer (`Intake`)."""
    return create_agent(model, tools=[], system_prompt=INTAKE_PROMPT, response_format=Intake, name="intake")


def transcript(messages: list[BaseMessage]) -> str:
    """The last few farmer and AgriVibe messages, as text. Tool calls and results are left out.

    Redacted: the guardrails' PII redaction runs before each model call, after this step reads the state.
    """
    lines = []
    for message in messages:
        if isinstance(message, HumanMessage):
            lines.append(f"Farmer: {message.text}")
        elif isinstance(message, AIMessage) and message.text and not message.tool_calls:
            lines.append(f"AgriVibe: {message.text[:300]}")
    return redact_pii("\n".join(lines[-TRANSCRIPT_MESSAGES:]))


def missing_details(intake: Intake, field_known: bool) -> list[str]:
    """The details this kind of question needs that the farmer has not given, in asking order."""
    have = {"field": field_known or intake.field is not None, "problem": intake.problem is not None}
    return [need for need in NEEDS[intake.kind] if not have[need]]


class AskFirst(AgentMiddleware):
    """Before the orchestrator's model: asks one short question when the farmer's request is missing a detail.

    Args:
        intake: Built by `build_intake_agent`.
    """

    def __init__(self, intake):
        super().__init__()
        self.intake = intake

    async def saved_field(self, runtime) -> bool:
        """True when the farmer has a field in long-term memory (see save_requirements)."""
        store = runtime.store
        if store is None:
            return False
        return await store.aget(("farmers", runtime.context.user_id), "farm") is not None

    @hook_config(can_jump_to=["end"])
    async def abefore_agent(self, state: AgentState, runtime) -> dict[str, Any] | None:
        if not any(isinstance(m, HumanMessage) for m in state["messages"]):
            return None
        result = await self.intake.ainvoke({"messages": [{"role": "user", "content": transcript(state["messages"])}]})
        intake: Intake = result["structured_response"]
        # A field named in this thread is kept in the state: the transcript only holds the last few messages.
        named_field = intake.field or state.get("named_field")
        field_known = (
            named_field is not None
            or bool((state.get("requirements") or {}).get("field_id"))
            or await self.saved_field(runtime)
        )
        missing = missing_details(intake, field_known)
        asked = state.get("questions_asked") or 0
        if not missing:
            return {"questions_asked": 0, "named_field": named_field, "still_missing": []}
        if asked >= MAX_QUESTIONS:
            # Two questions and still not clear: go ahead, and tell the orchestrator what it has to do without.
            return {"questions_asked": 0, "named_field": named_field, "still_missing": missing}
        question = QUESTIONS[missing[0]]
        return {
            "messages": [AIMessage(content=question)],
            "clarification": question,
            "questions_asked": asked + 1,
            "named_field": named_field,
            "still_missing": [],
            "jump_to": "end",
        }

    async def awrap_model_call(self, request: ModelRequest, handler):
        """After two unanswered questions: tells the orchestrator's model not to ask a third, in code.

        The orchestrator's prompt says so too, but on its own the model still asked the farmer to choose
        a field. A note naming exactly what is missing, added on that turn only, is followed reliably.
        """
        missing = request.state.get("still_missing")
        if not missing:
            return await handler(request)
        note = GAVE_UP.format(missing=" and ".join(MISSING_NAMES[m] for m in missing))
        prompt = (request.system_prompt or "") + "\n\n" + note
        return await handler(request.override(system_message=SystemMessage(content=prompt)))
