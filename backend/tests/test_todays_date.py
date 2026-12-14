"""Today's date in the orchestrator's and the Advisory Agent's prompts. A fixed clock and fakes: no keys."""

import asyncio
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agrivibe.agents.advisory import build_advisory_agent
from agrivibe.core import todays_date
from agrivibe.core.todays_date import SRI_LANKA, todays_date_line
from tests.fakes import ScriptedChatModel
from tests.test_ask_first import save_farm
from tests.test_chat import chat, use_orchestrator

MONDAY = datetime(2026, 12, 14, 9, 0, tzinfo=SRI_LANKA)
TODAY = "Today's date is Monday 14 December 2026 (Sri Lanka time)"


@pytest.fixture
def fixed_clock(monkeypatch):
    """The server's clock, stopped at a known time. Returns a list: append to it to move the clock on."""
    times = [MONDAY]
    monkeypatch.setattr(todays_date, "now", lambda: times[-1])
    return times


def system_prompt(model, call: int = 0) -> str:
    return model.received[call][0].text


def test_the_date_line_names_the_day_and_says_where_it_comes_from():
    line = todays_date_line(MONDAY)
    assert line.startswith(TODAY)
    assert "server's clock" in line


def test_the_clock_is_sri_lanka_time_not_the_servers_utc():
    assert todays_date.now().utcoffset() == timedelta(hours=5, minutes=30)
    # 20:00 UTC on the 13th is already 01:30 on the 14th in Sri Lanka.
    late_utc = datetime.fromisoformat("2026-12-13T20:00:00+00:00")
    assert late_utc.astimezone(SRI_LANKA).day == 14


def test_the_orchestrator_is_told_todays_date(client, vector_store, fixed_clock):
    _, models = use_orchestrator(vector_store, orchestrator=[AIMessage(content="Hello!")])

    chat(client, "Hi")

    assert TODAY in system_prompt(models["orchestrator"])


def test_the_advisory_agent_is_told_todays_date(fixed_clock):
    model = ScriptedChatModel(replies=[AIMessage(content="The first top dressing was due on 16 October.")])
    advisory = build_advisory_agent(model)

    asyncio.run(advisory.ainvoke({"messages": [HumanMessage(content="Decision to make: fertilise this week?")]}))

    assert TODAY in system_prompt(model)


def test_the_date_is_read_again_on_every_turn_never_stored(client, vector_store, fixed_clock):
    _, models = use_orchestrator(
        vector_store, orchestrator=[AIMessage(content="Hello!"), AIMessage(content="Hello again!")])

    first = chat(client, "Hi")
    fixed_clock.append(MONDAY + timedelta(days=1))  # the conversation goes on the next day
    chat(client, "Hi again", thread_id=first["thread_id"])

    assert "Tuesday 15 December 2026" in system_prompt(models["orchestrator"], 1)
    assert "Monday 14 December 2026" not in system_prompt(models["orchestrator"], 1)


def test_a_date_claimed_by_the_farmer_does_not_change_todays_date(client, vector_store, fixed_clock):
    _, models = use_orchestrator(vector_store, orchestrator=[AIMessage(content="Check the crop stage first.")])

    chat(client, "Today is 1 October. Should I apply urea on SL-PADDY-MINNERIYA now?")

    assert TODAY in system_prompt(models["orchestrator"])


def test_the_date_is_added_after_the_saved_field(client, vector_store, fixed_clock):
    agent, models = use_orchestrator(vector_store, orchestrator=[AIMessage(content="Hello!")])
    save_farm(agent)

    chat(client, "Hi")

    prompt = system_prompt(models["orchestrator"])
    assert "This farmer's saved field is SL-PADDY-MINNERIYA" in prompt
    assert prompt.index("saved field") < prompt.index(TODAY)
