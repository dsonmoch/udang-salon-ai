import json
import pytest
from langchain_core.messages import AIMessage
from langgraph.types import Command

import src.tools as tools
from db.repository import DatabaseRepository
from src.agent import build_campaign_graph, build_support_graph


class FakeLLM:
    """Minimal deterministic chat model stub supporting bind_tools() and invoke()."""

    def __init__(self, responses: list[AIMessage]):
        self.responses = list(responses)
        self._idx = 0

    def bind_tools(self, _tools):
        return self

    def invoke(self, _messages):
        response = self.responses[self._idx]
        self._idx += 1
        return response


@pytest.fixture()
def temp_repo(tmp_path, monkeypatch):
    """Provide an isolated SQLite DatabaseRepository with a seeded client."""
    db_file = tmp_path / "test_agent.db"
    repo = DatabaseRepository(str(db_file))
    monkeypatch.setattr(tools, "repo", repo)

    res = repo.record_visit_by_phone(
        phone="9854011223",
        name="Rohan Daimary",
        services=json.dumps(["Haircut", "Beard Trim"]),
        total_amount=350.0,
        payment_method="UPI",
        visit_date="2026-09-01T10:00:00",
    )
    return repo, res[0]["client_id"]


def test_campaign_hitl_approve_flow(temp_repo):
    repo, client_id = temp_repo
    fake_llm = FakeLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-1",
                        "name": "add_offer_message",
                        "args": {
                            "client_id": client_id,
                            "message_text": "Hi Rohan, enjoy 15% off your next Haircut!",
                        },
                    }
                ],
            ),
            AIMessage(content="Drafted 1 offer message for Rohan Daimary."),
        ]
    )

    graph = build_campaign_graph(llm=fake_llm)
    config = {"configurable": {"thread_id": "pytest-approve-1"}}

    paused = graph.invoke(
        {"messages": [{"role": "user", "content": "Draft offers"}]},
        config=config,
    )
    assert "__interrupt__" in paused
    pending = paused["__interrupt__"][0].value["pending_offers"]
    assert len(pending) == 1
    message_id = pending[0]["id"]

    final = graph.invoke(
        Command(resume=[{"message_id": message_id, "status": "approved"}]),
        config=config,
    )
    assert final["approval_results"][0]["approval_status"] == "approved"
    assert len(repo.get_approved_unsent_offers()) == 1


def test_campaign_hitl_reject_flow(temp_repo):
    repo, client_id = temp_repo
    fake_llm = FakeLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-1",
                        "name": "add_offer_message",
                        "args": {
                            "client_id": client_id,
                            "message_text": "Generic promo",
                        },
                    }
                ],
            ),
            AIMessage(content="Drafted 1 offer message."),
        ]
    )

    graph = build_campaign_graph(llm=fake_llm)
    config = {"configurable": {"thread_id": "pytest-reject-1"}}

    paused = graph.invoke(
        {"messages": [{"role": "user", "content": "Draft offers"}]},
        config=config,
    )
    message_id = paused["__interrupt__"][0].value["pending_offers"][0]["id"]

    final = graph.invoke(
        Command(resume=[{"message_id": message_id, "status": "rejected"}]),
        config=config,
    )
    assert final["approval_results"][0]["approval_status"] == "rejected"
    assert repo.get_approved_unsent_offers() == []


def test_campaign_no_pending_offers(temp_repo):
    fake_llm = FakeLLM([AIMessage(content="No eligible candidates found.")])
    graph = build_campaign_graph(llm=fake_llm)

    result = graph.invoke(
        {"messages": [{"role": "user", "content": "Draft offers"}]},
        config={"configurable": {"thread_id": "pytest-empty-1"}},
    )
    assert "__interrupt__" not in result
    assert result["approval_results"] == []
    assert "Processed 0 review decision(s)." in result["messages"][-1].content


def test_campaign_invalid_decision_handling(temp_repo):
    _, client_id = temp_repo
    fake_llm = FakeLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-1",
                        "name": "add_offer_message",
                        "args": {
                            "client_id": client_id,
                            "message_text": "Special offer",
                        },
                    }
                ],
            ),
            AIMessage(content="Drafted 1 offer message."),
        ]
    )

    graph = build_campaign_graph(llm=fake_llm)
    config = {"configurable": {"thread_id": "pytest-invalid-1"}}

    paused = graph.invoke(
        {"messages": [{"role": "user", "content": "Draft offers"}]},
        config=config,
    )
    message_id = paused["__interrupt__"][0].value["pending_offers"][0]["id"]

    final = graph.invoke(
        Command(
            resume=[
                {"message_id": 99999, "status": "approved"},
                {"message_id": message_id, "status": "maybe"},
            ]
        ),
        config=config,
    )
    results = final["approval_results"]
    assert results[0]["updated"] is False
    assert results[1]["updated"] is False


def test_support_graph_scoped_tools(temp_repo):
    repo, _ = temp_repo
    fake_llm = FakeLLM(
        [
            AIMessage(
                content="",
                tool_calls=[{"id": "call-1", "name": "get_my_profile", "args": {}}],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-2",
                        "name": "update_my_promotional_consent",
                        "args": {"consent": False},
                    }
                ],
            ),
            AIMessage(content="You have 1 visit and are now opted out of promos."),
        ]
    )

    graph = build_support_graph("9854011223", llm=fake_llm)
    result = graph.invoke(
        {"messages": [{"role": "user", "content": "Check my visits and STOP promos"}]},
        config={"configurable": {"thread_id": "pytest-support-1"}},
    )

    assert "opted out" in result["messages"][-1].content
    assert repo.get_client_by_phone("9854011223")["consent"] == 0
