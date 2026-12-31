import json
from typing import Any, Literal, Optional

from langchain.tools import tool

from db.repository import DatabaseRepository

repo = DatabaseRepository()


# ---------------------------------------------------------------------------
# Internal: Client & Visit Management
# ---------------------------------------------------------------------------

@tool
def get_all_clients() -> list[dict[str, Any]]:
    """Retrieve all clients registered in the salon database."""
    return repo.get_all_clients()


@tool
def get_client_by_phone(phone: str) -> dict[str, Any]:
    """Look up a single salon client by their phone number.

    Args:
        phone: Client's phone number (e.g., "9854011223").
    """
    client = repo.get_client_by_phone(phone)
    if client is None:
        return {"found": False, "phone": phone}
    return {"found": True, "client": client}


@tool
def record_visit_by_phone(
    phone: str,
    name: str,
    services: list[str],
    total_amount: float,
    payment_method: str,
    visit_date: Optional[str] = None,
    email: Optional[str] = None,
    gender: Optional[str] = None,
    consent: bool = True,
) -> dict[str, int]:
    """Create or update a client by phone number and record a new salon visit.

    Args:
        phone: Client's unique phone number.
        name: Client's full name.
        services: List of services performed (e.g., ["Haircut", "Beard Trim"]).
        total_amount: Total bill amount for the visit.
        payment_method: Payment method used (e.g., "UPI", "Cash").
        visit_date: Optional ISO-8601 timestamp for the visit; defaults to now.
        email: Optional email address. Existing email is preserved if omitted.
        gender: Optional gender. Existing gender is preserved if omitted.
        consent: Whether the client consents to promotional messages (default True).
    """
    result = repo.record_visit_by_phone(
        phone=phone,
        name=name,
        services=json.dumps(services),
        total_amount=total_amount,
        payment_method=payment_method,
        visit_date=visit_date,
        email=email,
        gender=gender,
        consent=int(consent),
    )
    return result[0]


@tool
def update_client_visit_thank_you_status(
    visit_id: int,
    status: Literal["pending", "sent"],
) -> dict[str, Any]:
    """Update the post-visit thank-you message status for a client visit.

    Args:
        visit_id: ID of the visit record to update.
        status: New thank-you status ("pending" or "sent").
    """
    repo.update_client_visit_thank_you_status(visit_id=visit_id, status=status)
    return {"visit_id": visit_id, "thank_you_status": status, "updated": True}


@tool
def get_pending_thank_you_visits() -> list[dict[str, Any]]:
    """Retrieve visits for opted-in clients that still need a thank-you message."""
    return repo.get_pending_thank_you_visits()


@tool
def get_individual_client_visits(client_id: int) -> list[dict[str, Any]]:
    """Retrieve the complete visit history for a specific client.

    Args:
        client_id: Numeric ID of the client.
    """
    return repo.get_individual_client_visits(client_id=client_id)


# ---------------------------------------------------------------------------
# Internal: Automated Custom Messaging & Campaign Approval
# ---------------------------------------------------------------------------

@tool
def get_campaign_candidates_with_visits(
    cutoff_date: str,
    max_visits_per_client: int = 3,
) -> list[dict[str, Any]]:
    """Retrieve opted-in clients whose last visit was on or before cutoff_date, along with their recent visits.

    Args:
        cutoff_date: ISO-8601 date/timestamp threshold (e.g., "2026-12-01T00:00:00").
        max_visits_per_client: Maximum number of most recent visits to include per client (default 3).
    """
    return repo.get_campaign_canditates_with_visits(
        cutoff_date=cutoff_date,
        max_visits_per_client=max_visits_per_client,
    )


@tool
def get_client_offer_history(client_id: int) -> list[dict[str, Any]]:
    """Retrieve past drafted, approved, rejected, and sent offer messages for a client.

    Use this before drafting a new offer so messages are not repetitive.

    Args:
        client_id: Numeric ID of the client.
    """
    return repo.get_client_offer_history(client_id=client_id)


@tool
def add_offer_message(client_id: int, message_text: str) -> dict[str, Any]:
    """Save a drafted promotional offer message for a client with pending approval.

    Args:
        client_id: Numeric ID of the target client.
        message_text: The personalized offer message text to queue for review.
    """
    message_id = repo.add_offer_message(
        client_id=client_id,
        message_text=message_text,
    )
    return {
        "message_id": message_id,
        "client_id": client_id,
        "approval_status": "pending",
    }


@tool
def get_pending_offer_messages() -> list[dict[str, Any]]:
    """Retrieve all offer messages that are currently pending approval."""
    return repo.get_pending_offer_messages()


@tool
def update_offer_message_status(
    message_id: int,
    status: Literal["pending", "approved", "rejected"],
) -> dict[str, Any]:
    """Update the approval status of a queued offer message.

    Args:
        message_id: Numeric ID of the offer message.
        status: New approval status ("pending", "approved", or "rejected").
    """
    repo.update_offer_message_status(message_id=message_id, status=status)
    return {"message_id": message_id, "approval_status": status, "updated": True}


@tool
def get_approved_unsent_offers() -> list[dict[str, Any]]:
    """Retrieve approved offer messages for opted-in clients that have not been sent yet."""
    return repo.get_approved_unsent_offers()


@tool
def mark_offer_message_sent(message_id: int) -> dict[str, Any]:
    """Mark an approved, unsent offer message as sent with the current timestamp.

    Args:
        message_id: Numeric ID of the offer message.
    """
    updated = repo.mark_offer_message_sent(message_id=message_id)
    return {"message_id": message_id, "sent": updated}


# ---------------------------------------------------------------------------
# Customer-Facing Help & Support (scoped to the verified caller's phone)
# ---------------------------------------------------------------------------

def create_customer_support_tools(verified_phone: str) -> list:
    """Create customer-facing support tools scoped to a single verified phone number.

    Pass the sender's phone number from the trusted transport layer (e.g., WhatsApp
    webhook) so the LLM can never query or modify another customer's data.
    """

    @tool
    def get_my_profile() -> dict[str, Any]:
        """Get the current customer's profile summary (name, visit count, last visit, promo consent)."""
        client = repo.get_client_by_phone(verified_phone)
        if client is None:
            return {"found": False, "message": "No salon profile found for this phone number."}
        return {
            "found": True,
            "name": client["name"],
            "visit_count": client["visit_count"],
            "last_visit_at": client["last_visit_at"],
            "promotional_consent": bool(client["consent"]),
        }

    @tool
    def get_my_visit_history() -> dict[str, Any]:
        """Get the current customer's past salon visits, services received, and amounts paid."""
        client = repo.get_client_by_phone(verified_phone)
        if client is None:
            return {"found": False, "visits": []}
        visits = repo.get_individual_client_visits(client["id"])
        public_visits = [
            {
                "visit_date": v["visit_date"],
                "services": v["services"],
                "total_amount": v["total_amount"],
                "payment_method": v["payment_method"],
            }
            for v in visits
        ]
        return {"found": True, "visits": public_visits}

    @tool
    def update_my_promotional_consent(consent: bool) -> dict[str, Any]:
        """Opt the current customer in or out of promotional WhatsApp messages.

        Args:
            consent: False to opt out (e.g., user says STOP), True to opt back in.
        """
        client = repo.get_client_by_phone(verified_phone)
        if client is None:
            return {"updated": False, "message": "No salon profile found for this phone number."}
        repo.update_client_consent(client["id"], int(consent))
        return {"updated": True, "promotional_consent": consent}

    @tool
    def get_active_offers() -> list[dict[str, Any]]:
        """Get all currently active, non-expired salon offers and discounts.

        Use this whenever the customer asks about current offers, deals, discounts, or promotions.
        """
        offers = repo.get_active_promo_offers()
        return [
            {
                "title": o["title"],
                "discount": o.get("discount_label"),
                "description": o["description"],
                "expires_at": o.get("expires_at"),
            }
            for o in offers
        ]

    @tool
    def search_salon_knowledge(query: str) -> dict[str, Any]:
        """Search uploaded salon PDF/Markdown documents (services, prices, timings, address, FAQs, policies).

        Args:
            query: Customer's question or topic to look up (e.g., "haircut price", "opening hours").
        """
        from src.rag import search_knowledge

        matches = search_knowledge(query, top_k=4)
        if not matches:
            return {"found": False, "matches": []}
        return {"found": True, "matches": matches}

    return [
        get_my_profile,
        get_my_visit_history,
        update_my_promotional_consent,
        get_active_offers,
        search_salon_knowledge,
    ]


# ---------------------------------------------------------------------------
# Tool groups by workflow
# ---------------------------------------------------------------------------

# Automated offer drafting agent: can read history & queue pending drafts only.
CAMPAIGN_TOOLS = [
    get_campaign_candidates_with_visits,
    get_individual_client_visits,
    get_client_offer_history,
    add_offer_message,
]

# Internal admin / reception / scheduler operations (never expose to customers).
ADMIN_TOOLS = [
    get_all_clients,
    get_client_by_phone,
    record_visit_by_phone,
    update_client_visit_thank_you_status,
    get_pending_thank_you_visits,
    get_pending_offer_messages,
    update_offer_message_status,
    get_approved_unsent_offers,
    mark_offer_message_sent,
]

# Internal full list (for customer-facing support, use create_customer_support_tools).
ALL_TOOLS = CAMPAIGN_TOOLS + ADMIN_TOOLS
