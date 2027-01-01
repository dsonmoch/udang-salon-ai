import os
from typing import Any, Optional

from dotenv import load_dotenv
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import Command, interrupt

from src.tools import (
    CAMPAIGN_TOOLS,
    create_customer_support_tools,
    get_approved_unsent_offers,
    get_pending_offer_messages,
    update_offer_message_status,
)

load_dotenv()

CAMPAIGN_SYSTEM_PROMPT = """You are the customer retention assistant for Udang Unisex Salon.
Your job is to draft personalized, non-repetitive WhatsApp offer messages for inactive opted-in clients.

Steps to follow:
1. Call `get_campaign_candidates_with_visits` with the cutoff date from the user prompt.
2. For each candidate, call `get_client_offer_history` (and `get_individual_client_visits` if you need more history) so you never repeat a previous offer.
3. Draft a warm, concise offer message (2-3 short sentences) tailored to the client's past services and visit pattern.
4. Save each draft using `add_offer_message` so it enters the human approval queue.
5. After saving the drafts, summarize who received a draft and stop.

Rules:
- Never include introduction and name of the client in the offer message I have handled this in whatsapp templete already.
- Never claim a message has already been sent or approved.
- Only draft offers for clients returned by `get_campaign_candidates_with_visits` (they have opted in).
"""

SUPPORT_SYSTEM_PROMPT = """You are the WhatsApp help & support assistant for Udang Unisex Salon.
You can help the current customer check their profile, view their past visits, view active salon offers/discounts, answer salon questions from uploaded documents, and opt in or out of promotional messages.

Rules:
- Keep replies friendly, concise, and easy to read on WhatsApp.
- Do not use Markdown formatting (no `**`, `__`, `#`, or backticks); write plain text only.
- Only use the provided tools to look up or update this customer's data.
- Whenever the customer asks about salon services, pricing, timings, location, policies, packages, or FAQs, call `search_salon_knowledge` with a clear query and answer strictly using the retrieved facts.
- If the customer asks about current offers, discounts, deals, or promotions, call `get_active_offers` and share only the active offers returned. If none are active, politely let them know there are no active offers right now.
- If the customer asks to stop promotional messages (e.g., "STOP"), call `update_my_promotional_consent` with `consent=False`.
- Never invent service prices, salon timings, addresses, or policies that are not returned by your tools.
- Strictly represent Udang Unisex Salon only. If asked about another salon or any unrelated/off-topic subject, politely state that you can only assist with Udang Unisex Salon and do not offer staff assistance for other businesses.
- Udang Unisex Salon question not in docs (e.g., a specific hair treatment not listed): then say "A salon staff member will confirm this for you shortly."
- If a service is explicitly NOT offered, clearly tell the customer Udang Unisex Salon does not offer it (do not say a staff member will confirm) and show the list of the services that is offered by us by calling `search_salon_knowledge`.
- Off-topic / other businesses (e.g., travel, coding, another salon): reply "I can only help with Udang Unisex Salon services, offers, timings, and your visit history." (do not offer a staff follow-up).
"""


def get_llm(temperature: float = 0.0) -> BaseChatModel:
    """Create the chat model from environment variables.

    Uses OPENAI_API_KEY when set, or falls back to GEMINI_API_KEY via
    Google's OpenAI-compatible endpoint.
    """
    # openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    # if openai_key:
    #     return ChatOpenAI(
    #         model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
    #         api_key=openai_key,
    #         temperature=temperature,
    #     )

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key:
        return ChatGoogleGenerativeAI(
            model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash"),
            api_key=gemini_key,
        )

    raise ValueError(
        "No LLM API key found. Set OPENAI_API_KEY or GEMINI_API_KEY in your .env file."
    )


# ---------------------------------------------------------------------------
# 1. Automated Custom Messaging Graph (with Human-in-the-Loop approval)
# ---------------------------------------------------------------------------

class CampaignState(MessagesState):
    pending_offers: list[dict[str, Any]]
    approval_decisions: list[dict[str, Any]]
    approval_results: list[dict[str, Any]]


def build_campaign_graph(
    llm: Optional[BaseChatModel] = None,
    checkpointer: Optional[Any] = None,
):
    """Build the LangGraph workflow for drafting and human-approving offer messages.

    Flow:
        START -> draft_agent <-> campaign_tools -> human_review -> apply_approvals -> END

    When `human_review` finds pending offer messages, it calls `interrupt(...)`
    so a human can approve or reject each draft before resuming with:
        graph.invoke(Command(resume=[{"message_id": 1, "status": "approved"}]), config=config)
    """
    model = (llm or get_llm()).bind_tools(CAMPAIGN_TOOLS)

    def draft_agent(state: CampaignState) -> dict[str, Any]:
        messages = [SystemMessage(content=CAMPAIGN_SYSTEM_PROMPT), *state["messages"]]
        response = model.invoke(messages)
        return {"messages": [response]}

    def route_after_agent(state: CampaignState) -> str:
        if tools_condition(state) == "tools":
            return "campaign_tools"
        return "human_review"

    def human_review(state: CampaignState) -> dict[str, Any]:
        pending = get_pending_offer_messages.invoke({})
        if not pending:
            return {
                "pending_offers": [],
                "approval_decisions": [],
                "messages": [AIMessage(content="No pending offer messages require approval.")],
            }

        decisions = interrupt(
            {
                "message": "Review pending offer messages and approve or reject each one.",
                "pending_offers": pending,
                "expected_format": [
                    {"message_id": offer["id"], "status": "approved | rejected"}
                    for offer in pending
                ],
            }
        )
        return {
            "pending_offers": pending,
            "approval_decisions": decisions if isinstance(decisions, list) else [],
        }

    def apply_approvals(state: CampaignState) -> dict[str, Any]:
        pending_ids = {offer["id"] for offer in state.get("pending_offers", [])}
        results: list[dict[str, Any]] = []

        for item in state.get("approval_decisions", []):
            message_id = item.get("message_id")
            status = item.get("status")

            if message_id not in pending_ids:
                results.append(
                    {
                        "message_id": message_id,
                        "updated": False,
                        "reason": "Message ID is not in the pending review batch.",
                    }
                )
                continue

            if status not in ("approved", "rejected"):
                results.append(
                    {
                        "message_id": message_id,
                        "updated": False,
                        "reason": f"Invalid status '{status}'. Must be 'approved' or 'rejected'.",
                    }
                )
                continue

            res = update_offer_message_status.invoke(
                {"message_id": message_id, "status": status}
            )
            results.append(res)

        approved_ready = get_approved_unsent_offers.invoke({})
        summary = (
            f"Processed {len(results)} review decision(s). "
            f"{len(approved_ready)} approved offer(s) are ready to send."
        )
        return {
            "approval_results": results,
            "messages": [AIMessage(content=summary)],
        }

    graph = StateGraph(CampaignState)
    graph.add_node("draft_agent", draft_agent)
    graph.add_node("campaign_tools", ToolNode(CAMPAIGN_TOOLS))
    graph.add_node("human_review", human_review)
    graph.add_node("apply_approvals", apply_approvals)

    graph.add_edge(START, "draft_agent")
    graph.add_conditional_edges(
        "draft_agent",
        route_after_agent,
        {"campaign_tools": "campaign_tools", "human_review": "human_review"},
    )
    graph.add_edge("campaign_tools", "draft_agent")
    graph.add_edge("human_review", "apply_approvals")
    graph.add_edge("apply_approvals", END)

    return graph.compile(checkpointer=checkpointer or MemorySaver())


# ---------------------------------------------------------------------------
# 2. Customer-Facing Help & Support Graph (scoped to verified phone number)
# ---------------------------------------------------------------------------

def build_support_graph(
    verified_phone: str,
    llm: Optional[BaseChatModel] = None,
    checkpointer: Optional[Any] = None,
):
    """Build a customer-facing support agent scoped to a single verified phone number."""
    customer_tools = create_customer_support_tools(verified_phone)
    model = (llm or get_llm()).bind_tools(customer_tools)

    def support_agent(state: MessagesState) -> dict[str, Any]:
        messages = [SystemMessage(content=SUPPORT_SYSTEM_PROMPT), *state["messages"]]
        response = model.invoke(messages)
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("support_agent", support_agent)
    graph.add_node("support_tools", ToolNode(customer_tools))

    graph.add_edge(START, "support_agent")
    graph.add_conditional_edges(
        "support_agent",
        tools_condition,
        {"tools": "support_tools", END: END},
    )
    graph.add_edge("support_tools", "support_agent")

    return graph.compile(checkpointer=checkpointer or MemorySaver())


if __name__ == "__main__":
    campaign_graph = build_campaign_graph()
    config = {"configurable": {"thread_id": "campaign-run-1"}}

    print("Drafting campaign offers...")
    result = campaign_graph.invoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "Draft re-engagement offers for clients whose last visit was on or before 2026-12-01T00:00:00.",
                }
            ]
        },
        config=config,
    )

    if "__interrupt__" in result:
        payload = result["__interrupt__"][0].value
        print("\n--- HUMAN APPROVAL REQUIRED ---")
        decisions = []
        for offer in payload["pending_offers"]:
            print(f"\nOffer ID: {offer['id']} | Client ID: {offer['client_id']}")
            print(f"Message: {offer['message_text']}")
            choice = input("Approve this message? (a=approve / r=reject): ").strip().lower()
            status = "approved" if choice in ("a", "approve", "y", "yes") else "rejected"
            decisions.append({"message_id": offer["id"], "status": status})

        final_result = campaign_graph.invoke(Command(resume=decisions), config=config)
        print("\n--- FINAL SUMMARY ---")
        print(final_result["messages"][-1].content)
        print("Results:", final_result.get("approval_results", []))
    else:
        print(result["messages"][-1].content)
