import base64
import json
import mimetypes
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from pydantic import BaseModel, Field

from db.repository import DatabaseRepository
from src.agent import build_campaign_graph, build_support_graph

router = APIRouter()

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
MAX_HEADER_IMAGE_BYTES = 5 * 1024 * 1024  # Meta WhatsApp Cloud API limit (5 MB)
ALLOWED_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
}

repo = DatabaseRepository()
campaign_checkpointer = MemorySaver()
support_checkpointer = MemorySaver()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_text(content: Any) -> str:
    """Normalize LLM message content (str or Gemini-style content block list) to plain text."""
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


def _parse_services(raw_services: Any) -> list[str]:
    if isinstance(raw_services, list):
        return [str(s).strip() for s in raw_services if str(s).strip()]
    if isinstance(raw_services, str):
        text = raw_services.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(s).strip() for s in parsed if str(s).strip()]
        except json.JSONDecodeError:
            pass
        return [part.strip() for part in text.split(",") if part.strip()]
    return []


# ---------------------------------------------------------------------------
# Request / Response Schemas
# ---------------------------------------------------------------------------

class RecordVisitRequest(BaseModel):
    phone: str
    name: str
    services: list[str]
    total_amount: float
    payment_method: str
    visit_date: Optional[str] = None
    email: Optional[str] = None
    gender: Optional[str] = None
    consent: bool = True


class DraftCampaignRequest(BaseModel):
    cutoff_date: str = Field(..., examples=["2026-12-01T00:00:00"])
    thread_id: Optional[str] = None


class OfferDecision(BaseModel):
    message_id: int
    status: Literal["approved", "rejected"]


class OfferStatusUpdateRequest(BaseModel):
    status: Literal["pending", "approved", "rejected"]


class ThankYouStatusUpdateRequest(BaseModel):
    status: Literal["pending", "sent"]


class ApproveCampaignRequest(BaseModel):
    decisions: list[OfferDecision]
    header_image_url: Optional[str] = None


class SendApprovedBatchRequest(BaseModel):
    header_image_url: Optional[str] = None


class HeaderImageUploadRequest(BaseModel):
    filename: str
    data_url: str


class HeaderImageUrlRequest(BaseModel):
    header_image_url: Optional[str] = None


class SupportChatRequest(BaseModel):
    verified_phone: str
    message: str


class SchedulerSettingsRequest(BaseModel):
    enabled: bool = False
    interval_minutes: int = Field(default=1440, ge=1)
    inactive_days: int = Field(default=30, ge=0)
    cutoff_date_override: Optional[str] = None
    cooldown_days: int = Field(default=14, ge=0)
    max_visits_per_client: int = Field(default=3, ge=1)


# ---------------------------------------------------------------------------
# Health & Dashboard Summary Endpoints
# ---------------------------------------------------------------------------

@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/dashboard/summary")
def dashboard_summary() -> dict[str, Any]:
    clients = repo.get_all_clients()
    visits = repo.get_all_visits()
    offers = repo.get_all_offer_messages()

    total_clients = len(clients)
    opted_in_clients = sum(1 for c in clients if c.get("consent") == 1)
    active_clients = sum(1 for c in clients if (c.get("visit_count") or 0) > 0)
    repeat_clients = sum(1 for c in clients if (c.get("visit_count") or 0) >= 2)
    male_clients = sum(1 for c in clients if (c.get("gender") or "").lower() == "male")
    female_clients = sum(1 for c in clients if (c.get("gender") or "").lower() == "female")

    total_visits = len(visits)
    total_revenue = round(sum(float(v.get("total_amount") or 0.0) for v in visits), 2)
    avg_ticket = round(total_revenue / total_visits, 2) if total_visits else 0.0
    upi_visits = sum(1 for v in visits if (v.get("payment_method") or "").upper() == "UPI")
    cash_visits = sum(1 for v in visits if (v.get("payment_method") or "").upper() == "CASH")
    pending_thank_yous = sum(1 for v in visits if v.get("thank_you_status") == "pending")

    pending_offers = sum(1 for o in offers if o.get("approval_status") == "pending")
    approved_unsent_offers = sum(
        1 for o in offers if o.get("approval_status") == "approved" and not o.get("sent_at")
    )
    sent_offers = sum(1 for o in offers if o.get("sent_at"))

    service_counts: Counter[str] = Counter()
    service_revenue: defaultdict[str, float] = defaultdict(float)
    monthly_map: dict[str, dict[str, Any]] = {}

    for v in visits:
        services = _parse_services(v.get("services"))
        amount = float(v.get("total_amount") or 0.0)
        per_service = (amount / len(services)) if services else 0.0
        for svc in services:
            service_counts[svc] += 1
            service_revenue[svc] += per_service

        visit_date = str(v.get("visit_date") or "")
        month_key = visit_date[:7] if len(visit_date) >= 7 else "Unknown"
        if month_key not in monthly_map:
            label = month_key
            try:
                label = datetime.strptime(month_key, "%Y-%m").strftime("%b")
            except ValueError:
                pass
            monthly_map[month_key] = {
                "month": month_key,
                "label": label,
                "revenue": 0.0,
                "visits": 0,
                "upi_amount": 0.0,
                "cash_amount": 0.0,
            }
        entry = monthly_map[month_key]
        entry["revenue"] = round(entry["revenue"] + amount, 2)
        entry["visits"] += 1
        if (v.get("payment_method") or "").upper() == "UPI":
            entry["upi_amount"] = round(entry["upi_amount"] + amount, 2)
        else:
            entry["cash_amount"] = round(entry["cash_amount"] + amount, 2)

    total_services_sold = sum(service_counts.values())
    service_stats = [
        {
            "service": svc,
            "count": count,
            "revenue": round(service_revenue[svc], 2),
            "share_pct": round((count / total_services_sold) * 100, 1) if total_services_sold else 0.0,
        }
        for svc, count in service_counts.most_common()
    ]

    monthly_habits = [monthly_map[k] for k in sorted(monthly_map.keys())][-6:]

    def _pct(num: int, den: int) -> int:
        return round((num / den) * 100) if den else 0

    return {
        "kpis": {
            "total_revenue": total_revenue,
            "total_visits": total_visits,
            "total_clients": total_clients,
            "total_services_sold": total_services_sold,
            "avg_ticket": avg_ticket,
            "opted_in_clients": opted_in_clients,
            "pending_offers": pending_offers,
            "approved_unsent_offers": approved_unsent_offers,
            "sent_offers": sent_offers,
            "pending_thank_yous": pending_thank_yous,
        },
        "monthly_habits": monthly_habits,
        "service_stats": service_stats,
        "client_insights": {
            "opted_in_pct": _pct(opted_in_clients, total_clients),
            "active_pct": _pct(active_clients, total_clients),
            "repeat_pct": _pct(repeat_clients, active_clients),
            "upi_pct": _pct(upi_visits, total_visits),
            "cash_pct": _pct(cash_visits, total_visits),
            "male_pct": _pct(male_clients, total_clients),
            "female_pct": _pct(female_clients, total_clients),
            "opted_in_count": opted_in_clients,
            "active_count": active_clients,
            "repeat_count": repeat_clients,
            "upi_count": upi_visits,
            "cash_count": cash_visits,
            "male_count": male_clients,
            "female_count": female_clients,
        },
    }


# ---------------------------------------------------------------------------
# Client & Visit Endpoints
# ---------------------------------------------------------------------------

@router.get("/clients")
def list_clients() -> list[dict[str, Any]]:
    return repo.get_all_clients()


@router.get("/clients/{phone}")
def get_client(phone: str) -> dict[str, Any]:
    client = repo.get_client_by_phone(phone)
    if client is None:
        raise HTTPException(status_code=404, detail="Client not found")
    return client


@router.get("/clients/{client_id}/visits")
def get_client_visits(client_id: int) -> list[dict[str, Any]]:
    return repo.get_individual_client_visits(client_id)


@router.delete("/clients/{client_id}")
def delete_client(client_id: int) -> dict[str, Any]:
    deleted = repo.delete_client(client_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Client not found")
    return {"client_id": client_id, "deleted": True}


@router.get("/visits")
def list_visits() -> list[dict[str, Any]]:
    visits = repo.get_all_visits()
    for v in visits:
        v["services_list"] = _parse_services(v.get("services"))
    return visits


@router.post("/visits")
def record_visit(payload: RecordVisitRequest) -> dict[str, int]:
    result = repo.record_visit_by_phone(
        phone=payload.phone,
        name=payload.name,
        services=json.dumps(payload.services),
        total_amount=payload.total_amount,
        payment_method=payload.payment_method,
        visit_date=payload.visit_date,
        email=payload.email,
        gender=payload.gender,
        consent=int(payload.consent),
    )
    return result[0]


@router.patch("/visits/{visit_id}/thank-you-status")
def update_thank_you_status(
    visit_id: int,
    payload: ThankYouStatusUpdateRequest,
) -> dict[str, Any]:
    repo.update_client_visit_thank_you_status(visit_id=visit_id, status=payload.status)
    return {"visit_id": visit_id, "thank_you_status": payload.status, "updated": True}


# ---------------------------------------------------------------------------
# Campaign Drafting & Human-in-the-Loop Approval Endpoints
# ---------------------------------------------------------------------------

@router.post("/campaigns/draft")
def draft_campaign(payload: DraftCampaignRequest) -> dict[str, Any]:
    thread_id = payload.thread_id or f"campaign-{uuid4().hex[:8]}"
    graph = build_campaign_graph(checkpointer=campaign_checkpointer)
    config = {"configurable": {"thread_id": thread_id}}

    try:
        result = graph.invoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Draft re-engagement offers for clients whose last visit "
                            f"was on or before {payload.cutoff_date}."
                        ),
                    }
                ]
            },
            config=config,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Campaign drafting failed: {exc}",
        ) from exc

    if "__interrupt__" in result:
        interrupt_payload = result["__interrupt__"][0].value
        return {
            "status": "interrupted",
            "thread_id": thread_id,
            "pending_offers": interrupt_payload.get("pending_offers", []),
        }

    return {
        "status": "completed",
        "thread_id": thread_id,
        "summary": _extract_text(result["messages"][-1].content),
    }


@router.post("/campaigns/{thread_id}/approve")
def approve_campaign(
    thread_id: str,
    payload: ApproveCampaignRequest,
) -> dict[str, Any]:
    graph = build_campaign_graph(checkpointer=campaign_checkpointer)
    config = {"configurable": {"thread_id": thread_id}}
    decisions = [d.model_dump() for d in payload.decisions]

    result = graph.invoke(Command(resume=decisions), config=config)
    approved_ids = {
        r["message_id"]
        for r in result.get("approval_results", [])
        if r.get("updated") and r.get("approval_status") == "approved"
    }
    delivery = (
        _dispatch_approved_offers(approved_ids, header_image_url=payload.header_image_url)
        if approved_ids
        else {"attempted": 0, "sent_count": 0, "failed_count": 0, "details": []}
    )
    return {
        "status": "completed",
        "thread_id": thread_id,
        "approval_results": result.get("approval_results", []),
        "delivery": delivery,
        "summary": _extract_text(result["messages"][-1].content),
    }


@router.post("/offers/send-approved")
def send_approved_offers_batch(
    payload: Optional[SendApprovedBatchRequest] = None,
) -> dict[str, Any]:
    image_url = payload.header_image_url if payload else None
    return _dispatch_approved_offers(header_image_url=image_url)


@router.get("/offers")
def list_all_offers() -> list[dict[str, Any]]:
    return repo.get_all_offer_messages()


@router.get("/offers/pending")
def list_pending_offers() -> list[dict[str, Any]]:
    return repo.get_pending_offer_messages()


@router.get("/offers/approved-unsent")
def list_approved_unsent_offers() -> list[dict[str, Any]]:
    return repo.get_approved_unsent_offers()


@router.patch("/offers/{message_id}/status")
def update_offer_status(
    message_id: int,
    payload: OfferStatusUpdateRequest,
) -> dict[str, Any]:
    repo.update_offer_message_status(message_id=message_id, status=payload.status)
    return {"message_id": message_id, "approval_status": payload.status, "updated": True}


@router.post("/offers/{message_id}/mark-sent")
def mark_offer_sent(message_id: int) -> dict[str, Any]:
    updated = repo.mark_offer_message_sent(message_id=message_id)
    if not updated:
        raise HTTPException(
            status_code=400,
            detail="Offer must be approved and not yet sent.",
        )
    return {"message_id": message_id, "sent": True}


@router.delete("/offers/{message_id}")
def delete_offer(message_id: int) -> dict[str, Any]:
    deleted = repo.delete_offer_message(message_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Offer message not found")
    return {"message_id": message_id, "deleted": True}


# ---------------------------------------------------------------------------
# Customer-Facing Help & Support Endpoint
# ---------------------------------------------------------------------------

@router.post("/support/chat")
def support_chat(payload: SupportChatRequest) -> dict[str, str]:
    graph = build_support_graph(
        verified_phone=payload.verified_phone,
        checkpointer=support_checkpointer,
    )
    config = {"configurable": {"thread_id": f"support-{payload.verified_phone}"}}

    try:
        result = graph.invoke(
            {"messages": [{"role": "user", "content": payload.message}]},
            config=config,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Support chat failed: {exc}",
        ) from exc

    return {
        "verified_phone": payload.verified_phone,
        "reply": _extract_text(result["messages"][-1].content),
    }


# ---------------------------------------------------------------------------
# Meta WhatsApp Cloud API Webhook
# ---------------------------------------------------------------------------

def _normalize_phone(wa_phone: str) -> str:
    """Normalize 91-prefixed WhatsApp numbers to 10-digit local format when applicable."""
    digits = "".join(ch for ch in wa_phone if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    return digits


def _format_wa_recipient(phone: str) -> str:
    """Format 10-digit local numbers with 91 country code for Meta Cloud API."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) == 10:
        return f"91{digits}"
    return digits


def _upload_whatsapp_media(
    file_path: Path,
    mime_type: str,
) -> tuple[Optional[str], Optional[str]]:
    """Upload a local image directly to Meta's WhatsApp Media API and return media_id."""
    token = os.getenv("WHATSAPP_TOKEN", "").strip()
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    if not token or not phone_id:
        return None, "WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID is not configured."

    url = f"https://graph.facebook.com/v22.0/{phone_id}/media"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        content = file_path.read_bytes()
        resp = httpx.post(
            url,
            headers=headers,
            data={"messaging_product": "whatsapp", "type": mime_type},
            files={"file": (file_path.name, content, mime_type)},
            timeout=30.0,
        )
    except (OSError, httpx.HTTPError) as exc:
        return None, str(exc)

    if 200 <= resp.status_code < 300:
        media_id = resp.json().get("id")
        if media_id:
            return str(media_id), None
        return None, f"Meta media upload succeeded without returning an ID: {resp.text}"
    return None, f"Meta media upload failed (HTTP {resp.status_code}): {resp.text}"


def _is_media_id_fresh(
    uploaded_at: Optional[str],
    stored_phone_id: Optional[str],
    current_phone_id: str,
) -> bool:
    if not uploaded_at or not stored_phone_id or stored_phone_id != current_phone_id:
        return False
    try:
        ts = datetime.strptime(uploaded_at, "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return False
    age_days = (datetime.now(timezone.utc) - ts).total_seconds() / 86400
    return age_days < 25


def _build_header_status() -> dict[str, Any]:
    settings = repo.get_scheduler_settings()
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    env_media_id = os.getenv("WHATSAPP_OFFER_HEADER_MEDIA_ID", "").strip()
    env_url = os.getenv("WHATSAPP_OFFER_HEADER_IMAGE_URL", "").strip()

    image_path_str = settings.get("header_image_path") or ""
    image_path = Path(image_path_str) if image_path_str else None
    local_exists = bool(image_path and image_path.is_file())
    preview_url = (
        f"/static/{image_path.name}?v={int(image_path.stat().st_mtime)}"
        if local_exists
        else (settings.get("header_image_url") or env_url or None)
    )

    saved_media_id = settings.get("header_media_id")
    saved_url = settings.get("header_image_url")
    media_fresh = bool(
        saved_media_id
        and _is_media_id_fresh(
            settings.get("header_media_uploaded_at"),
            settings.get("header_media_phone_id"),
            phone_id,
        )
    )

    if env_media_id:
        source = "env_id"
    elif env_url:
        source = "env_url"
    elif media_fresh:
        source = "media_id"
    elif local_exists:
        source = "local_file"
    elif saved_url:
        source = "url"
    else:
        source = "none"

    return {
        "has_image": source != "none",
        "source": source,
        "preview_url": preview_url,
        "filename": image_path.name if local_exists else None,
        "header_image_url": saved_url or None,
        "header_media_id": saved_media_id if media_fresh else None,
        "header_media_uploaded_at": settings.get("header_media_uploaded_at"),
    }


def _resolve_offer_header_component(
    header_image_url: Optional[str] = None,
    force_reupload: bool = False,
) -> tuple[Optional[dict[str, Any]], bool, Optional[str]]:
    """Resolve the WhatsApp template IMAGE header component.

    Returns (header_component, used_cached_media_id, error_message).
    """
    explicit_url = (header_image_url or "").strip()
    if explicit_url and not force_reupload:
        return (
            {"type": "header", "parameters": [{"type": "image", "image": {"link": explicit_url}}]},
            False,
            None,
        )

    env_media_id = os.getenv("WHATSAPP_OFFER_HEADER_MEDIA_ID", "").strip()
    if env_media_id and not force_reupload:
        return (
            {"type": "header", "parameters": [{"type": "image", "image": {"id": env_media_id}}]},
            False,
            None,
        )

    env_url = os.getenv("WHATSAPP_OFFER_HEADER_IMAGE_URL", "").strip()
    if env_url and not force_reupload:
        return (
            {"type": "header", "parameters": [{"type": "image", "image": {"link": env_url}}]},
            False,
            None,
        )

    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    settings = repo.get_scheduler_settings()
    saved_media_id = settings.get("header_media_id")
    if (
        saved_media_id
        and not force_reupload
        and _is_media_id_fresh(
            settings.get("header_media_uploaded_at"),
            settings.get("header_media_phone_id"),
            phone_id,
        )
    ):
        return (
            {"type": "header", "parameters": [{"type": "image", "image": {"id": saved_media_id}}]},
            True,
            None,
        )

    image_path_str = settings.get("header_image_path") or ""
    image_path = Path(image_path_str) if image_path_str else None
    if image_path and image_path.is_file():
        guessed_mime, _ = mimetypes.guess_type(str(image_path))
        mime = guessed_mime if guessed_mime in ("image/jpeg", "image/png") else "image/jpeg"
        new_media_id, upload_err = _upload_whatsapp_media(image_path, mime)
        if new_media_id:
            repo.save_header_media(str(image_path), new_media_id, phone_id)
            return (
                {"type": "header", "parameters": [{"type": "image", "image": {"id": new_media_id}}]},
                False,
                None,
            )
        return None, False, upload_err

    saved_url = (settings.get("header_image_url") or "").strip()
    if saved_url:
        return (
            {"type": "header", "parameters": [{"type": "image", "image": {"link": saved_url}}]},
            False,
            None,
        )

    return (
        None,
        False,
        "Missing header image: your WhatsApp template requires an IMAGE header. "
        "Upload a JPG/PNG image in AI Campaigns -> Template Header Image (no domain needed).",
    )


def _send_whatsapp_offer(
    to_phone: str,
    client_name: str,
    message_text: str,
    header_image_url: Optional[str] = None,
) -> tuple[bool, Optional[str]]:
    token = os.getenv("WHATSAPP_TOKEN", "").strip()
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    if not token or not phone_id:
        return False, "WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID is not configured."

    template_name = os.getenv("WHATSAPP_OFFER_TEMPLATE", "salon_custom_offer").strip()
    template_lang = os.getenv("WHATSAPP_OFFER_TEMPLATE_LANG", "en").strip()

    url = f"https://graph.facebook.com/v22.0/{phone_id}/messages"
    headers = {"Authorization": f"Bearer {token}"}
    recipient = _format_wa_recipient(to_phone)

    if template_name.lower() == "text":
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "text",
            "text": {"body": message_text},
        }
        used_cached_media_id = False
    elif template_name.lower() == "hello_world":
        payload = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": template_lang or "en_US"},
            },
        }
        used_cached_media_id = False
    else:
        header_comp, used_cached_media_id, header_err = _resolve_offer_header_component(
            header_image_url=header_image_url
        )
        if header_err:
            return False, header_err

        components: list[dict[str, Any]] = []
        if header_comp:
            components.append(header_comp)
        components.append(
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": client_name},
                    {"type": "text", "text": message_text},
                ],
            }
        )
        payload = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": template_lang},
                "components": components,
            },
        }

    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=15.0)
    except httpx.HTTPError as exc:
        return False, str(exc)

    if 200 <= resp.status_code < 300:
        return True, None

    # If a cached Meta media_id expired or belonged to another account, re-upload once.
    if (
        resp.status_code == 400
        and used_cached_media_id
        and template_name.lower() not in ("text", "hello_world")
    ):
        err_lower = resp.text.lower()
        if any(marker in err_lower for marker in ("media", "131053", "132012", "not found")):
            new_header, _, reupload_err = _resolve_offer_header_component(
                header_image_url=header_image_url,
                force_reupload=True,
            )
            if not reupload_err and new_header:
                payload["template"]["components"][0] = new_header
                try:
                    retry_resp = httpx.post(url, headers=headers, json=payload, timeout=15.0)
                except httpx.HTTPError as exc:
                    return False, str(exc)
                if 200 <= retry_resp.status_code < 300:
                    return True, None
                return False, f"HTTP {retry_resp.status_code}: {retry_resp.text}"

    return False, f"HTTP {resp.status_code}: {resp.text}"


def _dispatch_approved_offers(
    message_ids: Optional[set[int]] = None,
    header_image_url: Optional[str] = None,
) -> dict[str, Any]:
    offers = repo.get_approved_unsent_offers()
    if message_ids is not None:
        offers = [o for o in offers if o["message_id"] in message_ids]

    sent_count = 0
    failed_count = 0
    details: list[dict[str, Any]] = []

    for offer in offers:
        ok, err = _send_whatsapp_offer(
            to_phone=offer["phone"],
            client_name=offer["name"],
            message_text=offer["message_text"],
            header_image_url=header_image_url,
        )
        if ok:
            repo.mark_offer_message_sent(offer["message_id"])
            sent_count += 1
            details.append({"message_id": offer["message_id"], "phone": offer["phone"], "sent": True})
        else:
            failed_count += 1
            details.append(
                {
                    "message_id": offer["message_id"],
                    "phone": offer["phone"],
                    "sent": False,
                    "error": err,
                }
            )

    return {
        "attempted": len(offers),
        "sent_count": sent_count,
        "failed_count": failed_count,
        "details": details,
    }


def _send_whatsapp_text(to_phone: str, body: str) -> None:
    token = os.getenv("WHATSAPP_TOKEN", "").strip()
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    if not token or not phone_id:
        return

    url = f"https://graph.facebook.com/v22.0/{phone_id}/messages"
    headers = {"Authorization": f"Bearer {token}"}
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "text",
        "text": {"body": body},
    }
    resp = httpx.post(url, headers=headers, json=payload, timeout=15.0)
    print(f"[WA SEND] to={to_phone} status={resp.status_code} body={resp.text}")


@router.get("/webhook/whatsapp")
def verify_whatsapp_webhook(
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    expected_token = os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip()
    if (
        hub_mode == "subscribe"
        and expected_token
        and hub_verify_token == expected_token
        and hub_challenge is not None
    ):
        return PlainTextResponse(content=hub_challenge)
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@router.post("/webhook/whatsapp")
async def receive_whatsapp_webhook(request: Request) -> dict[str, str]:
    body = await request.json()
    print("[WA WEBHOOK] payload received")
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue
                sender_wa = msg.get("from", "")
                text = (msg.get("text") or {}).get("body", "").strip()
                if not sender_wa or not text:
                    continue

                verified_phone = _normalize_phone(sender_wa)
                print(f"[WA MSG] from={sender_wa} (normalized={verified_phone}) text={text!r}")
                graph = build_support_graph(
                    verified_phone=verified_phone,
                    checkpointer=support_checkpointer,
                )
                config = {"configurable": {"thread_id": f"support-{verified_phone}"}}
                try:
                    result = graph.invoke(
                        {"messages": [{"role": "user", "content": text}]},
                        config=config,
                    )
                    reply = _extract_text(result["messages"][-1].content)
                    print(f"[WA REPLY] {reply!r}")
                    _send_whatsapp_text(sender_wa, reply)
                except Exception as exc:
                    print(f"[WA ERROR] {exc}")
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Auto-Campaign Scheduler Endpoints
# ---------------------------------------------------------------------------

@router.get("/scheduler/settings")
def get_scheduler_settings() -> dict[str, Any]:
    return repo.get_scheduler_settings()


@router.put("/scheduler/settings")
def update_scheduler_settings(payload: SchedulerSettingsRequest) -> dict[str, Any]:
    from src.scheduler import sync_scheduler_job

    updated = repo.update_scheduler_settings(
        enabled=payload.enabled,
        interval_minutes=payload.interval_minutes,
        inactive_days=payload.inactive_days,
        cutoff_date_override=payload.cutoff_date_override,
        cooldown_days=payload.cooldown_days,
        max_visits_per_client=payload.max_visits_per_client,
    )
    sync_scheduler_job()
    return updated


@router.post("/scheduler/run-now")
def run_scheduler_now() -> dict[str, Any]:
    from src.scheduler import run_automated_campaign_job

    return run_automated_campaign_job()


# ---------------------------------------------------------------------------
# Campaign Template Header Image Endpoints (no public domain required)
# ---------------------------------------------------------------------------

@router.get("/campaigns/header-image")
def get_campaign_header_image() -> dict[str, Any]:
    return _build_header_status()


@router.post("/campaigns/header-image/upload")
def upload_campaign_header_image(payload: HeaderImageUploadRequest) -> dict[str, Any]:
    data_url = payload.data_url.strip()
    if "," not in data_url or not data_url.startswith("data:"):
        raise HTTPException(status_code=400, detail="Invalid image data URL.")

    header, b64_data = data_url.split(",", 1)
    mime_type = header.split(";")[0][5:].lower().strip()
    ext = ALLOWED_IMAGE_TYPES.get(mime_type)
    if not ext:
        raise HTTPException(
            status_code=400,
            detail="Only JPG and PNG images are supported by WhatsApp templates.",
        )
    normalized_mime = "image/jpeg" if ext == ".jpg" else "image/png"

    try:
        raw_bytes = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not decode base64 image.") from exc

    if not raw_bytes or len(raw_bytes) > MAX_HEADER_IMAGE_BYTES:
        raise HTTPException(
            status_code=400,
            detail="Image must be non-empty and 5 MB or smaller.",
        )

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    for old_ext in (".jpg", ".png"):
        old_file = STATIC_DIR / f"campaign_header{old_ext}"
        if old_file.exists() and old_ext != ext:
            old_file.unlink()

    target_path = STATIC_DIR / f"campaign_header{ext}"
    target_path.write_bytes(raw_bytes)

    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    media_id, upload_err = _upload_whatsapp_media(target_path, normalized_mime)
    repo.save_header_media(str(target_path), media_id, phone_id if media_id else None)

    if upload_err:
        raise HTTPException(
            status_code=502,
            detail=f"Image saved locally, but Meta upload failed: {upload_err}",
        )

    return _build_header_status()


@router.put("/campaigns/header-image/url")
def save_campaign_header_image_url(payload: HeaderImageUrlRequest) -> dict[str, Any]:
    url = (payload.header_image_url or "").strip() or None
    if url and not (url.startswith("https://") or url.startswith("http://")):
        raise HTTPException(status_code=400, detail="Header image URL must start with https:// or http://.")
    repo.save_header_image_url(url)
    return _build_header_status()


@router.delete("/campaigns/header-image")
def delete_campaign_header_image() -> dict[str, Any]:
    settings = repo.get_scheduler_settings()
    image_path_str = settings.get("header_image_path") or ""
    if image_path_str:
        p = Path(image_path_str)
        if p.is_file() and p.parent.resolve() == STATIC_DIR.resolve():
            p.unlink()
    repo.clear_header_media()
    return _build_header_status()
