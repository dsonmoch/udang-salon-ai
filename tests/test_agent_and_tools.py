import json
import os
import tempfile
import unittest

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


class TestSalonAgentAndTools(unittest.TestCase):
    def setUp(self) -> None:
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.original_repo = tools.repo
        self.repo = DatabaseRepository(self.db_path)
        tools.repo = self.repo

        res = self.repo.record_visit_by_phone(
            phone="9854011223",
            name="Rohan Daimary",
            services=json.dumps(["Haircut", "Beard Trim"]),
            total_amount=350.0,
            payment_method="UPI",
            visit_date="2026-09-01T10:00:00",
        )
        self.client_id = res[0]["client_id"]

    def tearDown(self) -> None:
        tools.repo = self.original_repo
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_campaign_hitl_approve_flow(self) -> None:
        fake_llm = FakeLLM(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "add_offer_message",
                            "args": {
                                "client_id": self.client_id,
                                "message_text": "Hi Rohan, enjoy 15% off your next Haircut & Beard Trim!",
                            },
                        }
                    ],
                ),
                AIMessage(content="Drafted 1 offer message for Rohan Daimary."),
            ]
        )

        graph = build_campaign_graph(llm=fake_llm)
        config = {"configurable": {"thread_id": "test-approve-1"}}

        paused = graph.invoke(
            {"messages": [{"role": "user", "content": "Draft offers"}]},
            config=config,
        )
        self.assertIn("__interrupt__", paused)
        pending = paused["__interrupt__"][0].value["pending_offers"]
        self.assertEqual(len(pending), 1)
        message_id = pending[0]["id"]

        final = graph.invoke(
            Command(resume=[{"message_id": message_id, "status": "approved"}]),
            config=config,
        )
        self.assertEqual(final["approval_results"][0]["approval_status"], "approved")

        unsent = self.repo.get_approved_unsent_offers()
        self.assertEqual(len(unsent), 1)
        self.assertTrue(self.repo.mark_offer_message_sent(message_id))
        self.assertFalse(self.repo.mark_offer_message_sent(message_id))
        self.assertEqual(len(self.repo.get_approved_unsent_offers()), 0)

    def test_campaign_hitl_reject_flow(self) -> None:
        fake_llm = FakeLLM(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "add_offer_message",
                            "args": {
                                "client_id": self.client_id,
                                "message_text": "Generic promo",
                            },
                        }
                    ],
                ),
                AIMessage(content="Drafted 1 offer message."),
            ]
        )

        graph = build_campaign_graph(llm=fake_llm)
        config = {"configurable": {"thread_id": "test-reject-1"}}

        paused = graph.invoke(
            {"messages": [{"role": "user", "content": "Draft offers"}]},
            config=config,
        )
        message_id = paused["__interrupt__"][0].value["pending_offers"][0]["id"]

        final = graph.invoke(
            Command(resume=[{"message_id": message_id, "status": "rejected"}]),
            config=config,
        )
        self.assertEqual(final["approval_results"][0]["approval_status"], "rejected")
        self.assertEqual(len(self.repo.get_approved_unsent_offers()), 0)

    def test_customer_support_graph_scoped_tools(self) -> None:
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
            config={"configurable": {"thread_id": "test-support-1"}},
        )

        self.assertIn("opted out", result["messages"][-1].content)
        client = self.repo.get_client_by_phone("9854011223")
        self.assertEqual(client["consent"], 0)


if __name__ == "__main__":
    unittest.main()
