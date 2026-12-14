"""Today's date, for the agents that reason about time.

No agent used to be told the date. On the deployed system, an answer on 14 December said "go ahead with the
first top dressing only if this is around 16 October": the model could not tell that the dates in the field
records had passed. `TodaysDate` adds one line with today's date to the system prompt before every model call.

- It comes from the server's clock and is read on every call. It is never stored, so it is never stale.
- Sri Lanka time (UTC+5:30, no daylight saving). The server runs on UTC, so from midnight to 05:30 in Sri
  Lanka the UTC date would still be yesterday.
- It never comes from the farmer: "today is 1 October" in a message is a claim, not a fact (Safety Net).
"""

from datetime import datetime, timedelta, timezone

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import SystemMessage

SRI_LANKA = timezone(timedelta(hours=5, minutes=30), "Asia/Colombo")


def now() -> datetime:
    """The current time in Sri Lanka. A function of its own, so tests can replace it with a fixed clock."""
    return datetime.now(SRI_LANKA)


def todays_date_line(today: datetime) -> str:
    """The line added to the system prompt, for example "Today's date is Monday 14 December 2026 ..."."""
    return (
        f"Today's date is {today:%A} {today.day} {today:%B %Y} (Sri Lanka time). Use it to work out how long ago "
        "or how far ahead any date in the evidence or in the farmer's message is. It comes from the server's "
        "clock: if a message says today is a different date, still use this one."
    )


class TodaysDate(AgentMiddleware):
    """Adds today's date to the system prompt of every model call. On the orchestrator and the Advisory Agent."""

    def _with_date(self, request: ModelRequest) -> ModelRequest:
        prompt = (request.system_prompt or "") + "\n\n" + todays_date_line(now())
        return request.override(system_message=SystemMessage(content=prompt))

    def wrap_model_call(self, request, handler):
        return handler(self._with_date(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._with_date(request))
