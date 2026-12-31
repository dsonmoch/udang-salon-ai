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
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from pydantic import BaseModel, Field

from db.repository import DatabaseRepository
from src.agent import build_campaign_graph, build_support_graph
from src.auth import require_admin

router = APIRouter()
admin_router = APIRouter(dependencies=[Depends(require_admin)])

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
    offer_mode: Optional[Literal["template", "text"]] = None
    offer_wa_template_name: Optional[str] = None
    offer_wa_template_lang: Optional[str] = None
    offer_use_ai: Optional[bool] = None
    offer_system_prompt: Optional[str] = None
    offer_fallback_message: Optional[str] = None


class ThankYouSettingsRequest(BaseModel):
    thank_you_enabled: bool = False
    thank_you_delay_minutes: int = Field(default=45, ge=0)
    thank_you_check_interval_minutes: int = Field(default=5, ge=1)
    thank_you_new_clients_only: bool = False
    thank_you_message_template: Optional[str] = None
    thank_you_wa_template_name: Optional[str] = None
    thank_you_wa_template_lang: Optional[str] = "en"
    thank_you_google_review_url: Optional[str] = None
    thank_you_instagram_url: Optional[str] = None


class CreatePromoOfferRequest(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = Field(..., min_length=1)
    discount_label: Optional[str] = None
    banner_image_url: Optional[str] = None
    banner_filename: Optional[str] = None
    banner_data_url: Optional[str] = None
    expires_at: Optional[str] = None
    interval_minutes: int = Field(default=1440, ge=1)
    cooldown_days: int = Field(default=14, ge=0)
    inactive_days: int = Field(default=0, ge=0)
    use_ai: bool = True
    enabled: bool = True


# ---------------------------------------------------------------------------
# Health & Dashboard Summary Endpoints
# ---------------------------------------------------------------------------

@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@admin_router.get("/dashboard/summary")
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

    from src.scheduler import get_scheduler_status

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
        "scheduler": get_scheduler_status(),
    }


# ---------------------------------------------------------------------------
# Client & Visit Endpoints
# ---------------------------------------------------------------------------

@admin_router.get("/clients")
def list_clients() -> list[dict[str, Any]]:
    return repo.get_all_clients()


@admin_router.get("/clients/{phone}")
def get_client(phone: str) -> dict[str, Any]:
    client = repo.get_client_by_phone(phone)
    if client is None:
        raise HTTPException(status_code=404, detail="Client not found")
    return client


@admin_router.get("/clients/{client_id}/visits")
def get_client_visits(client_id: int) -> list[dict[str, Any]]:
    return repo.get_individual_client_visits(client_id)


@admin_router.delete("/clients/{client_id}")
def delete_client(client_id: int) -> dict[str, Any]:
    deleted = repo.delete_client(client_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Client not found")
    return {"client_id": client_id, "deleted": True}


@admin_router.get("/visits")
def list_visits() -> list[dict[str, Any]]:
    visits = repo.get_all_visits()
    for v in visits:
        v["services_list"] = _parse_services(v.get("services"))
    return visits


@admin_router.post("/visits")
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


@admin_router.patch("/visits/{visit_id}/thank-you-status")
def update_thank_you_status(
    visit_id: int,
    payload: ThankYouStatusUpdateRequest,
) -> dict[str, Any]:
    repo.update_client_visit_thank_you_status(visit_id=visit_id, status=payload.status)
    return {"visit_id": visit_id, "thank_you_status": payload.status, "updated": True}


# ---------------------------------------------------------------------------
# Campaign Drafting & Human-in-the-Loop Approval Endpoints
# ---------------------------------------------------------------------------

@admin_router.post("/campaigns/draft")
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


@admin_router.post("/campaigns/{thread_id}/approve")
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


@admin_router.post("/offers/send-approved")
def send_approved_offers_batch(
    payload: Optional[SendApprovedBatchRequest] = None,
) -> dict[str, Any]:
    image_url = payload.header_image_url if payload else None
    return _dispatch_approved_offers(header_image_url=image_url)


@admin_router.get("/offers")
def list_all_offers() -> list[dict[str, Any]]:
    return repo.get_all_offer_messages()


@admin_router.get("/offers/pending")
def list_pending_offers() -> list[dict[str, Any]]:
    return repo.get_pending_offer_messages()


@admin_router.get("/offers/approved-unsent")
def list_approved_unsent_offers() -> list[dict[str, Any]]:
    return repo.get_approved_unsent_offers()


@admin_router.patch("/offers/{message_id}/status")
def update_offer_status(
    message_id: int,
    payload: OfferStatusUpdateRequest,
) -> dict[str, Any]:
    repo.update_offer_message_status(message_id=message_id, status=payload.status)
    return {"message_id": message_id, "approval_status": payload.status, "updated": True}


@admin_router.post("/offers/{message_id}/mark-sent")
def mark_offer_sent(message_id: int) -> dict[str, Any]:
    updated = repo.mark_offer_message_sent(message_id=message_id)
    if not updated:
        raise HTTPException(
            status_code=400,
            detail="Offer must be approved and not yet sent.",
        )
    return {"message_id": message_id, "sent": True}


@admin_router.delete("/offers/{message_id}")
def delete_offer(message_id: int) -> dict[str, Any]:
    deleted = repo.delete_offer_message(message_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Offer message not found")
    return {"message_id": message_id, "deleted": True}


# ---------------------------------------------------------------------------
# Customer-Facing Help & Support Endpoint
# ---------------------------------------------------------------------------

@admin_router.post("/support/chat")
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


def _resolve_promo_offer_header_component(
    promo_offer_id: int,
    fallback_url: Optional[str] = None,
    force_reupload: bool = False,
) -> tuple[Optional[dict[str, Any]], bool, Optional[str]]:
    """Resolve an individual promo offer's banner image, falling back to global header."""
    offer = repo.get_promo_offer(promo_offer_id)
    if offer:
        phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
        saved_media_id = offer.get("banner_media_id")
        if (
            saved_media_id
            and not force_reupload
            and _is_media_id_fresh(
                offer.get("banner_media_uploaded_at"),
                offer.get("banner_media_phone_id"),
                phone_id,
            )
        ):
            return (
                {"type": "header", "parameters": [{"type": "image", "image": {"id": saved_media_id}}]},
                True,
                None,
            )

        banner_path_str = offer.get("banner_image_path") or ""
        banner_path = Path(banner_path_str) if banner_path_str else None
        if banner_path and banner_path.is_file():
            guessed_mime, _ = mimetypes.guess_type(str(banner_path))
            mime = guessed_mime if guessed_mime in ("image/jpeg", "image/png") else "image/jpeg"
            new_media_id, upload_err = _upload_whatsapp_media(banner_path, mime)
            if new_media_id:
                repo.update_promo_offer_banner(promo_offer_id, str(banner_path), new_media_id, phone_id)
                return (
                    {"type": "header", "parameters": [{"type": "image", "image": {"id": new_media_id}}]},
                    False,
                    None,
                )
            return None, False, upload_err

        banner_url = (offer.get("banner_image_url") or fallback_url or "").strip()
        if banner_url and not force_reupload:
            return (
                {"type": "header", "parameters": [{"type": "image", "image": {"link": banner_url}}]},
                False,
                None,
            )

    return _resolve_offer_header_component(
        header_image_url=fallback_url,
        force_reupload=force_reupload,
    )


def _send_whatsapp_offer(
    to_phone: str,
    client_name: str,
    message_text: str,
    header_image_url: Optional[str] = None,
    promo_offer_id: Optional[int] = None,
) -> tuple[bool, Optional[str]]:
    token = os.getenv("WHATSAPP_TOKEN", "").strip()
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    if not token or not phone_id:
        return False, "WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID is not configured."

    settings = repo.get_scheduler_settings()
    offer_mode = (settings.get("offer_mode") or "").strip().lower()
    env_template = os.getenv("WHATSAPP_OFFER_TEMPLATE", "").strip()
    saved_template = (settings.get("offer_wa_template_name") or "").strip()

    if offer_mode == "text" or (not offer_mode and env_template.lower() == "text"):
        template_name = "text"
    else:
        template_name = saved_template or env_template or "salon_custom_offer"

    template_lang = (
        settings.get("offer_wa_template_lang")
        or os.getenv("WHATSAPP_OFFER_TEMPLATE_LANG", "en")
    ).strip()

    url = f"https://graph.facebook.com/v22.0/{phone_id}/messages"
    headers = {"Authorization": f"Bearer {token}"}
    recipient = _format_wa_recipient(to_phone)

    if template_name.lower() == "text":
        body_text = message_text.strip()
        lower_start = body_text.lower()
        if client_name and not lower_start.startswith(("hi ", "hi,", "hello", "hey ")):
            body_text = f"Hi {client_name},\n\n{body_text}"
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "text",
            "text": {"body": body_text},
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
        import re

        if promo_offer_id is not None:
            header_comp, used_cached_media_id, header_err = _resolve_promo_offer_header_component(
                promo_offer_id=promo_offer_id,
                fallback_url=header_image_url,
            )
        else:
            header_comp, used_cached_media_id, header_err = _resolve_offer_header_component(
                header_image_url=header_image_url
            )
        if header_err:
            return False, header_err

        # Meta rejects newlines, tabs, or >4 consecutive spaces in template body params (#132018).
        clean_param_text = re.sub(r"\s+", " ", message_text).strip()

        components: list[dict[str, Any]] = []
        if header_comp:
            components.append(header_comp)
        components.append(
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": client_name},
                    {"type": "text", "text": clean_param_text},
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
            if promo_offer_id is not None:
                new_header, _, reupload_err = _resolve_promo_offer_header_component(
                    promo_offer_id=promo_offer_id,
                    fallback_url=header_image_url,
                    force_reupload=True,
                )
            else:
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
async def receive_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> dict[str, str]:
    from src.demo_whatsapp import process_demo_webhook_payload, should_route_to_demo

    body = await request.json()
    if os.getenv("DEMO_MODE", "").strip().lower() in ("1", "true", "yes"):
        background_tasks.add_task(process_demo_webhook_payload, body)
        return {"status": "ok"}

    print("[WA WEBHOOK] payload received")
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = value.get("contacts") or []
            for msg in value.get("messages", []):
                sender_wa = msg.get("from", "")
                if not sender_wa:
                    continue

                route_demo, exited_demo = should_route_to_demo(msg, sender_wa)
                if exited_demo:
                    continue
                if route_demo:
                    single_payload = {
                        "entry": [
                            {
                                "changes": [
                                    {
                                        "value": {
                                            "contacts": contacts,
                                            "messages": [msg],
                                        }
                                    }
                                ]
                            }
                        ]
                    }
                    background_tasks.add_task(process_demo_webhook_payload, single_payload)
                    continue

                if msg.get("type") != "text":
                    continue
                text = (msg.get("text") or {}).get("body", "").strip()
                if not text:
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


@router.get("/webhook/whatsapp/demo")
def verify_demo_whatsapp_webhook(
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    expected_token = (
        os.getenv("DEMO_WHATSAPP_VERIFY_TOKEN")
        or os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    ).strip()
    if (
        hub_mode == "subscribe"
        and expected_token
        and hub_verify_token == expected_token
        and hub_challenge is not None
    ):
        return PlainTextResponse(content=hub_challenge)
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@router.post("/webhook/whatsapp/demo")
async def receive_demo_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> dict[str, str]:
    from src.demo_whatsapp import process_demo_webhook_payload

    body = await request.json()
    background_tasks.add_task(process_demo_webhook_payload, body)
    return {"status": "ok"}


def _send_whatsapp_thank_you(
    to_phone: str,
    client_name: str,
    rendered_text: str,
    google_review_url: str,
    instagram_url: str,
    wa_template_name: Optional[str] = None,
    wa_template_lang: str = "en",
) -> tuple[bool, Optional[str]]:
    token = os.getenv("WHATSAPP_TOKEN", "").strip()
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    if not token or not phone_id:
        return False, "WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID is not configured."

    url = f"https://graph.facebook.com/v22.0/{phone_id}/messages"
    headers = {"Authorization": f"Bearer {token}"}
    recipient = _format_wa_recipient(to_phone)

    if wa_template_name:
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "template",
            "template": {
                "name": wa_template_name,
                "language": {"code": wa_template_lang or "en"},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": client_name or "valued client"},
                            {"type": "text", "text": google_review_url or "-"},
                            {"type": "text", "text": instagram_url or "-"},
                        ],
                    }
                ],
            },
        }
    else:
        payload = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "text",
            "text": {"body": rendered_text},
        }

    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=15.0)
    except httpx.HTTPError as exc:
        return False, str(exc)

    if 200 <= resp.status_code < 300:
        return True, None
    return False, f"HTTP {resp.status_code}: {resp.text}"


# ---------------------------------------------------------------------------
# Auto-Campaign & Thank-You Scheduler Endpoints
# ---------------------------------------------------------------------------

@admin_router.get("/scheduler/settings")
def get_scheduler_settings() -> dict[str, Any]:
    from src.scheduler import get_scheduler_status

    return get_scheduler_status()


@admin_router.put("/scheduler/settings")
def update_scheduler_settings(payload: SchedulerSettingsRequest) -> dict[str, Any]:
    from src.scheduler import get_scheduler_status, sync_scheduler_job

    repo.update_scheduler_settings(
        enabled=payload.enabled,
        interval_minutes=payload.interval_minutes,
        inactive_days=payload.inactive_days,
        cutoff_date_override=payload.cutoff_date_override,
        cooldown_days=payload.cooldown_days,
        max_visits_per_client=payload.max_visits_per_client,
        offer_mode=payload.offer_mode,
        offer_wa_template_name=payload.offer_wa_template_name,
        offer_wa_template_lang=payload.offer_wa_template_lang,
        offer_use_ai=payload.offer_use_ai,
        offer_system_prompt=payload.offer_system_prompt,
        offer_fallback_message=payload.offer_fallback_message,
    )
    sync_scheduler_job()
    return get_scheduler_status()


@admin_router.put("/scheduler/thank-you-settings")
def update_thank_you_settings(payload: ThankYouSettingsRequest) -> dict[str, Any]:
    from src.scheduler import get_scheduler_status, sync_scheduler_job

    repo.update_thank_you_settings(
        thank_you_enabled=payload.thank_you_enabled,
        thank_you_delay_minutes=payload.thank_you_delay_minutes,
        thank_you_check_interval_minutes=payload.thank_you_check_interval_minutes,
        thank_you_new_clients_only=payload.thank_you_new_clients_only,
        thank_you_message_template=payload.thank_you_message_template,
        thank_you_wa_template_name=payload.thank_you_wa_template_name,
        thank_you_wa_template_lang=payload.thank_you_wa_template_lang,
        thank_you_google_review_url=payload.thank_you_google_review_url,
        thank_you_instagram_url=payload.thank_you_instagram_url,
    )
    sync_scheduler_job()
    return get_scheduler_status()


@admin_router.post("/scheduler/run-now")
def run_scheduler_now() -> dict[str, Any]:
    from src.scheduler import run_automated_campaign_job

    return run_automated_campaign_job()


@admin_router.post("/scheduler/run-thank-you-now")
def run_thank_you_now() -> dict[str, Any]:
    from src.scheduler import run_automated_thank_you_job

    return run_automated_thank_you_job()


@admin_router.post("/scheduler/{job_type}/start")
def start_scheduler_job(job_type: Literal["offer", "thank_you"]) -> dict[str, Any]:
    from src.scheduler import get_scheduler_status, sync_scheduler_job

    repo.set_scheduler_enabled(job_type, True)
    sync_scheduler_job()
    return get_scheduler_status()


@admin_router.post("/scheduler/{job_type}/stop")
def stop_scheduler_job(job_type: Literal["offer", "thank_you"]) -> dict[str, Any]:
    from src.scheduler import get_scheduler_status, sync_scheduler_job

    repo.set_scheduler_enabled(job_type, False)
    sync_scheduler_job()
    return get_scheduler_status()


@admin_router.delete("/scheduler/{job_type}")
def delete_scheduler_job(job_type: Literal["offer", "thank_you"]) -> dict[str, Any]:
    from src.scheduler import get_scheduler_status, sync_scheduler_job

    repo.reset_scheduler_job(job_type)
    sync_scheduler_job()
    return get_scheduler_status()


# ---------------------------------------------------------------------------
# Campaign Template Header Image Endpoints (no public domain required)
# ---------------------------------------------------------------------------

@admin_router.get("/campaigns/header-image")
def get_campaign_header_image() -> dict[str, Any]:
    return _build_header_status()


@admin_router.post("/campaigns/header-image/upload")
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


@admin_router.put("/campaigns/header-image/url")
def save_campaign_header_image_url(payload: HeaderImageUrlRequest) -> dict[str, Any]:
    url = (payload.header_image_url or "").strip() or None
    if url and not (url.startswith("https://") or url.startswith("http://")):
        raise HTTPException(status_code=400, detail="Header image URL must start with https:// or http://.")
    repo.save_header_image_url(url)
    return _build_header_status()


@admin_router.delete("/campaigns/header-image")
def delete_campaign_header_image() -> dict[str, Any]:
    settings = repo.get_scheduler_settings()
    image_path_str = settings.get("header_image_path") or ""
    if image_path_str:
        p = Path(image_path_str)
        if p.is_file() and p.parent.resolve() == STATIC_DIR.resolve():
            p.unlink()
    repo.clear_header_media()
    return _build_header_status()


# ---------------------------------------------------------------------------
# Salon Promo Offers (with banner, auto-expiry, interval & support chat visibility)
# ---------------------------------------------------------------------------

BANNERS_DIR = STATIC_DIR / "offer_banners"


def _save_offer_banner_from_data_url(
    offer_id: int,
    data_url: str,
) -> tuple[Optional[Path], Optional[str], Optional[str]]:
    """Decode, save locally under static/offer_banners, and upload banner to Meta."""
    text = data_url.strip()
    if "," not in text or not text.startswith("data:"):
        raise HTTPException(status_code=400, detail="Invalid banner image data URL.")
    header, b64_data = text.split(",", 1)
    mime_type = header.split(";")[0][5:].lower().strip()
    ext = ALLOWED_IMAGE_TYPES.get(mime_type)
    if not ext:
        raise HTTPException(status_code=400, detail="Banner must be JPG or PNG.")
    normalized_mime = "image/jpeg" if ext == ".jpg" else "image/png"

    try:
        raw_bytes = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not decode banner image.") from exc
    if not raw_bytes or len(raw_bytes) > MAX_HEADER_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="Banner must be 5 MB or smaller.")

    BANNERS_DIR.mkdir(parents=True, exist_ok=True)
    for old_ext in (".jpg", ".png"):
        old_path = BANNERS_DIR / f"offer_{offer_id}{old_ext}"
        if old_path.exists() and old_ext != ext:
            old_path.unlink()

    target_path = BANNERS_DIR / f"offer_{offer_id}{ext}"
    target_path.write_bytes(raw_bytes)
    media_id, upload_err = _upload_whatsapp_media(target_path, normalized_mime)
    return target_path, media_id, upload_err


def _enrich_promo_offer(offer: dict[str, Any]) -> dict[str, Any]:
    from src.scheduler import PROMO_JOB_PREFIX, scheduler

    banner_path_str = offer.get("banner_image_path") or ""
    banner_path = Path(banner_path_str) if banner_path_str else None
    if banner_path and banner_path.is_file():
        offer["preview_url"] = f"/static/offer_banners/{banner_path.name}?v={int(banner_path.stat().st_mtime)}"
    else:
        offer["preview_url"] = offer.get("banner_image_url") or None

    job = scheduler.get_job(f"{PROMO_JOB_PREFIX}{offer['id']}") if scheduler.running else None
    offer["job_active"] = bool(job)
    offer["next_run_at"] = (
        job.next_run_time.isoformat() if job and job.next_run_time else None
    )
    return offer


@admin_router.get("/promo-offers")
def list_promo_offers() -> list[dict[str, Any]]:
    return [_enrich_promo_offer(o) for o in repo.get_all_promo_offers()]


@admin_router.post("/promo-offers")
def create_promo_offer(payload: CreatePromoOfferRequest) -> dict[str, Any]:
    from src.scheduler import sync_promo_offer_jobs

    offer = repo.create_promo_offer(
        title=payload.title,
        description=payload.description,
        discount_label=payload.discount_label,
        banner_image_url=payload.banner_image_url,
        expires_at=payload.expires_at,
        interval_minutes=payload.interval_minutes,
        cooldown_days=payload.cooldown_days,
        inactive_days=payload.inactive_days,
        use_ai=payload.use_ai,
        enabled=payload.enabled,
    )
    offer_id = offer["id"]
    upload_warning: Optional[str] = None
    if payload.banner_data_url:
        target_path, media_id, upload_err = _save_offer_banner_from_data_url(
            offer_id, payload.banner_data_url
        )
        phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
        repo.update_promo_offer_banner(
            offer_id,
            str(target_path),
            media_id,
            phone_id if media_id else None,
        )
        if upload_err:
            upload_warning = upload_err

    sync_promo_offer_jobs()
    refreshed = repo.get_promo_offer(offer_id) or offer
    enriched = _enrich_promo_offer(refreshed)
    if upload_warning:
        enriched["banner_upload_warning"] = upload_warning
    return enriched


@admin_router.post("/promo-offers/{offer_id}/banner")
def upload_promo_offer_banner(
    offer_id: int,
    payload: HeaderImageUploadRequest,
) -> dict[str, Any]:
    offer = repo.get_promo_offer(offer_id)
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")
    target_path, media_id, upload_err = _save_offer_banner_from_data_url(
        offer_id, payload.data_url
    )
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    repo.update_promo_offer_banner(
        offer_id,
        str(target_path),
        media_id,
        phone_id if media_id else None,
    )
    if upload_err:
        raise HTTPException(
            status_code=502,
            detail=f"Banner saved locally, but Meta upload failed: {upload_err}",
        )
    return _enrich_promo_offer(repo.get_promo_offer(offer_id) or offer)


@admin_router.post("/promo-offers/{offer_id}/send-now")
def send_promo_offer_now(offer_id: int) -> dict[str, Any]:
    from src.scheduler import run_promo_offer_job

    offer = repo.get_promo_offer(offer_id)
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")
    return run_promo_offer_job(offer_id)


@admin_router.post("/promo-offers/{offer_id}/start")
def start_promo_offer_job(offer_id: int) -> dict[str, Any]:
    from src.scheduler import sync_promo_offer_jobs

    offer = repo.get_promo_offer(offer_id)
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")
    if offer.get("is_expired"):
        raise HTTPException(status_code=400, detail="Cannot resume an expired offer.")
    repo.set_promo_offer_enabled(offer_id, True)
    sync_promo_offer_jobs()
    return _enrich_promo_offer(repo.get_promo_offer(offer_id) or offer)


@admin_router.post("/promo-offers/{offer_id}/stop")
def stop_promo_offer_job(offer_id: int) -> dict[str, Any]:
    from src.scheduler import sync_promo_offer_jobs

    offer = repo.get_promo_offer(offer_id)
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")
    repo.set_promo_offer_enabled(offer_id, False)
    sync_promo_offer_jobs()
    return _enrich_promo_offer(repo.get_promo_offer(offer_id) or offer)


@admin_router.delete("/promo-offers/{offer_id}")
def delete_promo_offer(offer_id: int) -> dict[str, Any]:
    from src.scheduler import sync_promo_offer_jobs

    deleted = repo.delete_promo_offer(offer_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Offer not found")
    banner_path_str = deleted.get("banner_image_path") or ""
    if banner_path_str:
        p = Path(banner_path_str)
        if p.is_file() and BANNERS_DIR.resolve() in p.resolve().parents:
            p.unlink()
    sync_promo_offer_jobs()
    return {"offer_id": offer_id, "deleted": True}


# ---------------------------------------------------------------------------
# Shareable Live Demo QR Code Endpoints (Admin-only)
# ---------------------------------------------------------------------------

def _build_wa_demo_url(phone: str, keyword: str = "DEMO") -> str:
    from urllib.parse import quote

    digits = _format_wa_recipient(phone)
    if not digits:
        raise HTTPException(status_code=400, detail="Enter a valid WhatsApp business number.")
    text = quote((keyword or "DEMO").strip() or "DEMO")
    return f"https://wa.me/{digits}?text={text}"


@admin_router.get("/demo/config")
def get_demo_config() -> dict[str, Any]:
    from src.demo_whatsapp import active_demo_session_count

    return {
        "business_number": os.getenv("WHATSAPP_BUSINESS_NUMBER", "").strip(),
        "active_sessions": active_demo_session_count(),
    }


@admin_router.get("/demo/qr")
def get_demo_qr_svg(
    phone: str = Query(..., description="WhatsApp business phone number"),
    keyword: str = Query(default="DEMO"),
):
    import io
    import segno
    from fastapi.responses import Response

    wa_url = _build_wa_demo_url(phone, keyword)
    buf = io.BytesIO()
    qr = segno.make(wa_url, error="m")
    qr.save(buf, kind="svg", scale=8, border=2, dark="#063921", light="#ffffff")
    return Response(content=buf.getvalue(), media_type="image/svg+xml")


@admin_router.get("/demo/qr/png")
def get_demo_qr_png(
    phone: str = Query(..., description="WhatsApp business phone number"),
    keyword: str = Query(default="DEMO"),
):
    import io
    import segno
    from fastapi.responses import Response

    wa_url = _build_wa_demo_url(phone, keyword)
    buf = io.BytesIO()
    qr = segno.make(wa_url, error="m")
    qr.save(buf, kind="png", scale=10, border=2, dark="#063921", light="#ffffff")
    return Response(
        content=buf.getvalue(),
        media_type="image/png",
        headers={"Content-Disposition": 'attachment; filename="udang-salon-demo-qr.png"'},
    )


# ---------------------------------------------------------------------------
# RAG Knowledge Base Endpoints (ChromaDB + Gemini Embeddings)
# ---------------------------------------------------------------------------

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "data" / "knowledge_docs"
MAX_KNOWLEDGE_BYTES = 10 * 1024 * 1024  # 10 MB


class KnowledgeUploadRequest(BaseModel):
    filename: str = Field(..., min_length=1)
    data_url: str = Field(..., min_length=1)


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    top_k: int = Field(default=4, ge=1, le=10)


@admin_router.get("/knowledge/documents")
def list_knowledge_documents() -> dict[str, Any]:
    from src.rag import get_collection_count, get_embedding_model_name

    docs = repo.get_all_knowledge_documents()
    try:
        total_chunks = get_collection_count()
    except Exception:
        total_chunks = sum(int(d.get("chunk_count") or 0) for d in docs)

    return {
        "documents": docs,
        "total_chunks": total_chunks,
        "embedding_model": get_embedding_model_name(),
        "vector_store": "ChromaDB (data/chroma_db)",
    }


@admin_router.post("/knowledge/upload")
def upload_knowledge_document(payload: KnowledgeUploadRequest) -> dict[str, Any]:
    from src.rag import ingest_document

    orig_name = Path(payload.filename).name
    suffix = Path(orig_name).suffix.lower()
    if suffix not in (".pdf", ".md", ".markdown"):
        raise HTTPException(
            status_code=400,
            detail="Only .pdf and .md (Markdown) files are supported.",
        )
    file_type = "pdf" if suffix == ".pdf" else "md"

    data_url = payload.data_url.strip()
    if "," not in data_url or not data_url.startswith("data:"):
        raise HTTPException(status_code=400, detail="Invalid file data URL.")
    _, b64_data = data_url.split(",", 1)

    try:
        raw_bytes = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not decode uploaded file.") from exc

    if not raw_bytes or len(raw_bytes) > MAX_KNOWLEDGE_BYTES:
        raise HTTPException(
            status_code=400,
            detail="File must be non-empty and 10 MB or smaller.",
        )

    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in orig_name)
    stored_path = KNOWLEDGE_DIR / f"{uuid4().hex[:8]}_{safe_name}"
    stored_path.write_bytes(raw_bytes)

    doc = repo.add_knowledge_document(
        filename=orig_name,
        file_type=file_type,
        file_path=str(stored_path),
        file_size=len(raw_bytes),
        chunk_count=0,
    )
    doc_id = doc["id"]

    try:
        chunk_count = ingest_document(stored_path, doc_id=doc_id, filename=orig_name)
        repo.update_knowledge_document_chunks(doc_id, chunk_count)
    except Exception as exc:
        # Roll back file & DB record if extraction/embedding/Chroma fails.
        if stored_path.exists():
            stored_path.unlink()
        repo.delete_knowledge_document(doc_id)
        raise HTTPException(
            status_code=502,
            detail=f"Failed to index document with Gemini + ChromaDB: {exc}",
        ) from exc

    return repo.get_knowledge_document(doc_id) or doc


@admin_router.delete("/knowledge/documents/{doc_id}")
def delete_knowledge_document(doc_id: int) -> dict[str, Any]:
    from src.rag import delete_document_chunks

    doc = repo.delete_knowledge_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    try:
        delete_document_chunks(doc_id)
    except Exception:
        pass

    file_path_str = doc.get("file_path") or ""
    if file_path_str:
        p = Path(file_path_str)
        if p.is_file() and KNOWLEDGE_DIR.resolve() in p.resolve().parents:
            p.unlink()

    return {"doc_id": doc_id, "deleted": True}


@admin_router.post("/knowledge/search")
def search_knowledge_playground(payload: KnowledgeSearchRequest) -> dict[str, Any]:
    from src.rag import search_knowledge

    try:
        matches = search_knowledge(payload.query, top_k=payload.top_k)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Knowledge search failed: {exc}",
        ) from exc
    return {"query": payload.query, "matches": matches}
