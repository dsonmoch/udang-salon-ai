"""Isolated, opt-in live WhatsApp demo handler for prospective salon clients.

Never touches the production `data/salon.db` database, global `src.tools.repo`,
or admin panel endpoints. Activates only via:
  1. The dedicated `/webhook/whatsapp/demo` webhook route, OR
  2. Setting `DEMO_MODE=true` in `.env` (routes `/webhook/whatsapp` here).
"""

import json
import os
import re
import threading
from collections import deque
from datetime import date, datetime, timedelta
from typing import Any, Optional

import httpx
from langchain.tools import tool
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from db.repository import DatabaseRepository
from src.agent import SUPPORT_SYSTEM_PROMPT, get_llm

_demo_repo_lock = threading.Lock()
_demo_repo: Optional[DatabaseRepository] = None
_demo_checkpointer = MemorySaver()

_seen_lock = threading.Lock()
_seen_msg_ids: deque[str] = deque(maxlen=1000)

_rate_lock = threading.Lock()
_daily_llm_counts: dict[tuple[str, str], int] = {}

_sessions_lock = threading.Lock()
_demo_sessions: dict[str, datetime] = {}

DEMO_SESSION_HOURS = 24
DEMO_BUTTON_IDS = {"demo_profile", "demo_offers", "demo_ai_offer"}
EXIT_TRIGGERS = {"exit demo", "end demo", "leave demo"}
MENU_TRIGGERS = {"hi", "hello", "hey", "menu", "start", "demo", "help"}


def _is_session_active(verified_phone: str) -> bool:
    now = datetime.now()
    with _sessions_lock:
        for phone in list(_demo_sessions.keys()):
            if _demo_sessions[phone] <= now:
                _demo_sessions.pop(phone, None)
        return verified_phone in _demo_sessions


def activate_demo_session(verified_phone: str) -> None:
    with _sessions_lock:
        _demo_sessions[verified_phone] = datetime.now() + timedelta(hours=DEMO_SESSION_HOURS)


def clear_demo_session(verified_phone: str) -> None:
    with _sessions_lock:
        _demo_sessions.pop(verified_phone, None)


def active_demo_session_count() -> int:
    now = datetime.now()
    with _sessions_lock:
        for phone in list(_demo_sessions.keys()):
            if _demo_sessions[phone] <= now:
                _demo_sessions.pop(phone, None)
        return len(_demo_sessions)


def should_route_to_demo(msg: dict[str, Any], sender_wa: str) -> tuple[bool, bool]:
    """Decide whether a single incoming WhatsApp message belongs to the isolated demo.

    Returns (route_to_demo, handled_exit).
    Real salon customers texting normally always stay on the real salon bot.
    """
    verified_phone = _normalize_phone(sender_wa)
    kind, raw_value = _extract_incoming_action(msg)
    normalized = re.sub(r"\s+", " ", raw_value.lower()).strip()

    if kind == "text" and normalized in EXIT_TRIGGERS:
        if _is_session_active(verified_phone):
            clear_demo_session(verified_phone)
            _send_demo_text(
                sender_wa,
                "You've exited the AI Demo. Text 'Hi' anytime for Udang Unisex Salon support, "
                "or 'DEMO' to launch the demo again!",
            )
            return False, True
        return False, False

    if kind == "text" and normalized == "demo":
        activate_demo_session(verified_phone)
        return True, False

    if kind == "button" and raw_value in DEMO_BUTTON_IDS:
        activate_demo_session(verified_phone)
        return True, False

    if _is_session_active(verified_phone):
        activate_demo_session(verified_phone)
        return True, False

    return False, False


def _is_demo_mode() -> bool:
    return os.getenv("DEMO_MODE", "").strip().lower() in ("1", "true", "yes")


def _daily_llm_limit() -> int:
    try:
        return max(1, int(os.getenv("DEMO_DAILY_LIMIT", "12")))
    except ValueError:
        return 12


def _normalize_phone(wa_phone: str) -> str:
    digits = "".join(ch for ch in wa_phone if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    return digits


def _extract_plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content.replace("**", "")
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "\n".join(p for p in parts if p).strip().replace("**", "")
    return str(content or "").replace("**", "")


def get_demo_repo() -> DatabaseRepository:
    """Return the isolated demo DatabaseRepository (never data/salon.db)."""
    global _demo_repo
    with _demo_repo_lock:
        if _demo_repo is None:
            demo_path = os.getenv("DEMO_DATABASE_PATH", "data/demo_salon.db").strip()
            repo = DatabaseRepository(db_path=demo_path)
            if not repo.get_active_promo_offers():
                expires = (datetime.now() + timedelta(days=30)).isoformat(timespec="seconds")
                repo.create_promo_offer(
                    title="Welcome Glow Offer",
                    discount_label="20% OFF",
                    description=(
                        "Enjoy 20% off Hair Spa, Facial, and Cleanup on weekday visits "
                        "at Udang Unisex Salon."
                    ),
                    expires_at=expires,
                    enabled=True,
                )
            _demo_repo = repo
        return _demo_repo


def _mark_and_check_duplicate(msg_id: str) -> bool:
    """Return True if msg_id was already processed (deduplicates Meta retries)."""
    if not msg_id:
        return False
    with _seen_lock:
        if msg_id in _seen_msg_ids:
            return True
        _seen_msg_ids.append(msg_id)
        return False


def _consume_llm_quota(verified_phone: str) -> bool:
    """Enforce per-phone daily LLM call limit to protect API quota."""
    today = date.today().isoformat()
    key = (today, verified_phone)
    limit = _daily_llm_limit()
    with _rate_lock:
        # Prune stale date keys occasionally
        for k in list(_daily_llm_counts.keys()):
            if k[0] != today:
                _daily_llm_counts.pop(k, None)
        used = _daily_llm_counts.get(key, 0)
        if used >= limit:
            return False
        _daily_llm_counts[key] = used + 1
        return True


def _ensure_demo_client(
    repo: DatabaseRepository,
    verified_phone: str,
    contact_name: str,
) -> tuple[dict[str, Any], bool]:
    """Ensure the prospect has an isolated sample profile with 2 realistic visits."""
    existing = repo.get_client_by_phone(verified_phone)
    if existing:
        return existing, False

    display_name = (contact_name or "Demo Guest").strip()[:60]
    visit_1_date = (datetime.now() - timedelta(days=45)).isoformat(timespec="seconds")
    visit_2_date = (datetime.now() - timedelta(days=18)).isoformat(timespec="seconds")

    repo.record_visit_by_phone(
        phone=verified_phone,
        name=display_name,
        services=json.dumps(["Haircut", "Beard Trim"]),
        total_amount=350.0,
        payment_method="UPI",
        visit_date=visit_1_date,
        consent=1,
    )
    repo.record_visit_by_phone(
        phone=verified_phone,
        name=display_name,
        services=json.dumps(["Hair Spa", "Head Massage"]),
        total_amount=950.0,
        payment_method="UPI",
        visit_date=visit_2_date,
        consent=1,
    )
    return repo.get_client_by_phone(verified_phone) or {}, True


# ---------------------------------------------------------------------------
# Meta Cloud API Senders (within 24-hour customer reply window)
# ---------------------------------------------------------------------------

def _post_wa_payload(payload: dict[str, Any]) -> tuple[bool, Optional[str]]:
    token = os.getenv("WHATSAPP_TOKEN", "").strip()
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    if not token or not phone_id:
        return False, "WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID is not configured."

    url = f"https://graph.facebook.com/v22.0/{phone_id}/messages"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=15.0)
    except httpx.HTTPError as exc:
        print(f"[WA DEMO SEND ERR] {exc}")
        return False, str(exc)

    print(f"[WA DEMO SEND] to={payload.get('to')} type={payload.get('type')} status={resp.status_code}")
    if 200 <= resp.status_code < 300:
        return True, None
    return False, f"HTTP {resp.status_code}: {resp.text}"


def _send_demo_text(to_phone: str, body: str) -> None:
    _post_wa_payload(
        {
            "messaging_product": "whatsapp",
            "to": to_phone,
            "type": "text",
            "text": {"body": body},
        }
    )


def _send_demo_menu(to_phone: str, client_name: str, is_new: bool) -> None:
    intro = (
        f"Welcome to the Udang Unisex Salon AI Demo, {client_name}!\n"
        "We created a sample profile with 2 demo visits so you can try everything safely.\n\n"
        "Tap an option below, or type any question (send 'EXIT DEMO' anytime to leave):"
        if is_new
        else f"Hi {client_name}! Tap an option below to explore the demo, or type any question ('EXIT DEMO' to leave):"
    )
    _post_wa_payload(
        {
            "messaging_product": "whatsapp",
            "to": to_phone,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": intro},
                "action": {
                    "buttons": [
                        {"type": "reply", "reply": {"id": "demo_profile", "title": "My Profile & Visits"}},
                        {"type": "reply", "reply": {"id": "demo_offers", "title": "Current Offers"}},
                        {"type": "reply", "reply": {"id": "demo_ai_offer", "title": "Try AI Offer"}},
                    ]
                },
            },
        }
    )


def _resolve_demo_banner_image() -> Optional[dict[str, str]]:
    """Use configured banner image URL or cached Meta media_id if available (optional)."""
    env_media_id = os.getenv("WHATSAPP_OFFER_HEADER_MEDIA_ID", "").strip()
    if env_media_id:
        return {"id": env_media_id}
    env_url = os.getenv("WHATSAPP_OFFER_HEADER_IMAGE_URL", "").strip()
    if env_url:
        return {"link": env_url}

    # Read-only peek at production settings ONLY to reuse an already-uploaded Meta media ID/URL.
    prod_path = os.getenv("DATABASE_PATH", "data/salon.db").strip()
    if prod_path and os.path.exists(prod_path):
        try:
            prod_repo = DatabaseRepository(db_path=prod_path)
            settings = prod_repo.get_scheduler_settings()
            phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
            if (
                settings.get("header_media_id")
                and settings.get("header_media_phone_id") == phone_id
            ):
                return {"id": str(settings["header_media_id"])}
            if settings.get("header_image_url"):
                return {"link": str(settings["header_image_url"]).strip()}
        except Exception:
            pass
    return None


def _send_demo_ai_offer(
    repo: DatabaseRepository,
    sender_wa: str,
    client: dict[str, Any],
) -> None:
    verified_phone = client["phone"]
    if not _consume_llm_quota(verified_phone):
        _send_demo_text(
            sender_wa,
            "You've reached today's demo AI message limit. Please try again tomorrow!",
        )
        return

    visits = repo.get_individual_client_visits(client["id"])
    active_offers = repo.get_active_promo_offers()
    offer = active_offers[0] if active_offers else None

    offer_context = (
        f"Active Offer: {offer['title']} ({offer.get('discount_label') or ''}) — {offer['description']}"
        if offer
        else "Offer: 15% off your next salon visit."
    )
    prompt = (
        f"Client Name: {client['name']}\n"
        f"Demo Visit History: {visits}\n"
        f"{offer_context}\n\n"
        "Write a warm, concise 2-sentence personalized WhatsApp offer referencing their past services. "
        "Plain text only, no Markdown (**), no quotes."
    )
    llm = get_llm(temperature=0.3)
    response = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are the customer retention AI for Udang Unisex Salon. "
                    "Return only the personalized message text."
                )
            ),
            HumanMessage(content=prompt),
        ]
    )
    caption = _extract_plain_text(response.content).strip()
    banner = _resolve_demo_banner_image()

    if banner:
        ok, _ = _post_wa_payload(
            {
                "messaging_product": "whatsapp",
                "to": sender_wa,
                "type": "image",
                "image": {**banner, "caption": caption},
            }
        )
        if ok:
            return

    _send_demo_text(sender_wa, caption)


# ---------------------------------------------------------------------------
# Isolated Demo Support Agent (bound strictly to demo_repo)
# ---------------------------------------------------------------------------

def _build_demo_support_graph(repo: DatabaseRepository, verified_phone: str):
    @tool
    def get_my_profile() -> dict[str, Any]:
        """Get the current demo customer's profile summary."""
        client = repo.get_client_by_phone(verified_phone)
        if not client:
            return {"found": False}
        return {
            "found": True,
            "name": client["name"],
            "visit_count": client["visit_count"],
            "last_visit_at": client["last_visit_at"],
            "promotional_consent": bool(client["consent"]),
        }

    @tool
    def get_my_visit_history() -> dict[str, Any]:
        """Get the current demo customer's past salon visits."""
        client = repo.get_client_by_phone(verified_phone)
        if not client:
            return {"found": False, "visits": []}
        visits = repo.get_individual_client_visits(client["id"])
        return {
            "found": True,
            "visits": [
                {
                    "visit_date": v["visit_date"],
                    "services": v["services"],
                    "total_amount": v["total_amount"],
                    "payment_method": v["payment_method"],
                }
                for v in visits
            ],
        }

    @tool
    def get_active_offers() -> list[dict[str, Any]]:
        """Get all currently active, non-expired demo salon offers."""
        return [
            {
                "title": o["title"],
                "discount": o.get("discount_label"),
                "description": o["description"],
                "expires_at": o.get("expires_at"),
            }
            for o in repo.get_active_promo_offers()
        ]

    @tool
    def update_my_promotional_consent(consent: bool) -> dict[str, Any]:
        """Opt the current demo customer in or out of promotional messages."""
        client = repo.get_client_by_phone(verified_phone)
        if not client:
            return {"updated": False}
        repo.update_client_consent(client["id"], int(consent))
        return {"updated": True, "promotional_consent": consent}

    @tool
    def search_salon_knowledge(query: str) -> dict[str, Any]:
        """Search uploaded salon PDF/Markdown documents (services, prices, timings, address, FAQs, policies)."""
        from src.rag import search_knowledge

        matches = search_knowledge(query, top_k=4)
        if not matches:
            return {"found": False, "matches": []}
        return {"found": True, "matches": matches}

    demo_tools = [
        get_my_profile,
        get_my_visit_history,
        get_active_offers,
        update_my_promotional_consent,
        search_salon_knowledge,
    ]
    model = get_llm().bind_tools(demo_tools)

    def support_agent(state: MessagesState) -> dict[str, Any]:
        messages = [SystemMessage(content=SUPPORT_SYSTEM_PROMPT), *state["messages"]]
        return {"messages": [model.invoke(messages)]}

    graph = StateGraph(MessagesState)
    graph.add_node("support_agent", support_agent)
    graph.add_node("support_tools", ToolNode(demo_tools))
    graph.add_edge(START, "support_agent")
    graph.add_conditional_edges(
        "support_agent",
        tools_condition,
        {"tools": "support_tools", END: END},
    )
    graph.add_edge("support_tools", "support_agent")
    return graph.compile(checkpointer=_demo_checkpointer)


def _format_profile_and_visits(repo: DatabaseRepository, client: dict[str, Any]) -> str:
    visits = repo.get_individual_client_visits(client["id"])
    lines = [
        f"Demo Profile: {client['name']}",
        f"Total Visits: {client['visit_count']}",
        f"Promo Consent: {'Opted In' if client['consent'] else 'Opted Out'}",
        "",
        "Recent Visits:",
    ]
    for v in visits[-3:]:
        raw_svcs = v.get("services") or "[]"
        try:
            svcs_list = json.loads(raw_svcs)
            svcs = ", ".join(svcs_list) if isinstance(svcs_list, list) else str(raw_svcs)
        except json.JSONDecodeError:
            svcs = str(raw_svcs)
        date_str = str(v.get("visit_date", ""))[:10]
        lines.append(f"- {date_str}: {svcs} (Rs {int(v.get('total_amount') or 0)}, {v.get('payment_method')})")
    lines.append("\nTap 'Try AI Offer' or type any question anytime!")
    return "\n".join(lines)


def _format_active_offers(repo: DatabaseRepository) -> str:
    offers = repo.get_active_promo_offers()
    if not offers:
        return "There are no active demo offers right now."
    lines = ["Current Demo Offers at Udang Unisex Salon:"]
    for o in offers:
        badge = f" ({o['discount_label']})" if o.get("discount_label") else ""
        exp = f" | Valid till {str(o['expires_at'])[:10]}" if o.get("expires_at") else ""
        lines.append(f"- {o['title']}{badge}: {o['description']}{exp}")
    lines.append("\nReply 'Try AI Offer' to get a personalized offer message based on your visit history!")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry Point (called via FastAPI BackgroundTasks)
# ---------------------------------------------------------------------------

def _extract_incoming_action(msg: dict[str, Any]) -> tuple[str, str]:
    """Return (kind, value) where kind is 'button' or 'text'."""
    msg_type = msg.get("type")
    if msg_type == "text":
        return "text", (msg.get("text") or {}).get("body", "").strip()
    if msg_type == "interactive":
        interactive = msg.get("interactive") or {}
        if interactive.get("type") == "button_reply":
            return "button", (interactive.get("button_reply") or {}).get("id", "").strip()
        if interactive.get("type") == "list_reply":
            return "button", (interactive.get("list_reply") or {}).get("id", "").strip()
    return "", ""


def process_demo_webhook_payload(body: dict[str, Any]) -> None:
    """Process Meta WhatsApp webhook payload against the isolated demo DB."""
    repo = get_demo_repo()

    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = value.get("contacts") or []
            contact_name = ""
            if contacts and isinstance(contacts[0], dict):
                contact_name = (contacts[0].get("profile") or {}).get("name", "")

            for msg in value.get("messages", []):
                msg_id = str(msg.get("id") or "")
                if _mark_and_check_duplicate(msg_id):
                    continue

                sender_wa = str(msg.get("from") or "")
                kind, raw_value = _extract_incoming_action(msg)
                if not sender_wa or not raw_value:
                    continue

                verified_phone = _normalize_phone(sender_wa)
                client, is_new = _ensure_demo_client(repo, verified_phone, contact_name)
                normalized_cmd = re.sub(r"\s+", " ", raw_value.lower()).strip()

                try:
                    if is_new or normalized_cmd in MENU_TRIGGERS:
                        _send_demo_menu(sender_wa, client.get("name", "Guest"), is_new)
                        continue

                    if raw_value == "demo_profile" or normalized_cmd == "1":
                        _send_demo_text(sender_wa, _format_profile_and_visits(repo, client))
                        continue

                    if raw_value == "demo_offers" or normalized_cmd == "2":
                        _send_demo_text(sender_wa, _format_active_offers(repo))
                        continue

                    if raw_value == "demo_ai_offer" or normalized_cmd in ("3", "try ai offer", "offer demo"):
                        _send_demo_ai_offer(repo, sender_wa, client)
                        continue

                    # Free-text fallback -> isolated demo LangGraph support agent
                    if not _consume_llm_quota(verified_phone):
                        _send_demo_text(
                            sender_wa,
                            "You've reached today's demo AI message limit. Please try again tomorrow!",
                        )
                        continue

                    graph = _build_demo_support_graph(repo, verified_phone)
                    config = {"configurable": {"thread_id": f"demo-support-{verified_phone}"}}
                    result = graph.invoke(
                        {"messages": [{"role": "user", "content": raw_value}]},
                        config=config,
                    )
                    reply = _extract_plain_text(result["messages"][-1].content)
                    _send_demo_text(sender_wa, reply)
                except Exception as exc:
                    print(f"[WA DEMO ERR] {exc}")
