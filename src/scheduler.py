import os
import re
from datetime import datetime, timedelta
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from langchain_core.messages import HumanMessage, SystemMessage

from db.repository import DatabaseRepository
from src.agent import get_llm

JOB_ID = "auto_campaign_job"
THANK_YOU_JOB_ID = "auto_thank_you_job"
PROMO_JOB_PREFIX = "promo_offer_"

DEFAULT_OFFER_SYSTEM_PROMPT = (
    "You are the retention assistant for Udang Unisex Salon. "
    "Write a warm, concise 2-sentence WhatsApp offer tailored to their earlier services. "
    "Do not include a greeting or client name (the WhatsApp template adds it). "
    "Write as a single paragraph with no line breaks, quotes, or extra commentary."
)

DEFAULT_OFFER_FALLBACK_MESSAGE = (
    "It's been a while since your last visit! Enjoy 15% off your next appointment "
    "at Udang Unisex Salon this week."
)

DEFAULT_THANK_YOU_MESSAGE = (
    "Hi {name}, thank you for visiting Udang Unisex Salon today for {services}! "
    "We'd love your feedback: {google_review_url} "
    "Follow us on Instagram: {instagram_url}"
)

scheduler = BackgroundScheduler()


def _collapse_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _draft_personalized_message(
    client: dict[str, Any],
    offer_history: list[dict[str, Any]],
    system_prompt: str,
) -> str:
    """Use the configured LLM to draft a non-repetitive offer based on earlier visits."""
    from src.routes import _extract_text

    llm = get_llm(temperature=0.3)
    past_offers = [o["message_text"] for o in offer_history[:5]]
    prompt = (
        f"Client Name: {client['name']}\n"
        f"Total Visits: {client['visit_count']}\n"
        f"Last Visit: {client['last_visit_at']}\n"
        f"Recent Visits (services & amount): {client['recent_visits']}\n"
        f"Previous Offers Sent (do NOT repeat these): {past_offers}\n\n"
        "Draft the offer message now."
    )
    response = llm.invoke(
        [
            SystemMessage(content=system_prompt or DEFAULT_OFFER_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ]
    )
    return _collapse_whitespace(_extract_text(response.content))


def run_automated_campaign_job() -> dict[str, Any]:
    """Generate and send personalized offers for inactive clients without human intervention."""
    from src.routes import _send_whatsapp_offer

    repo = DatabaseRepository()
    settings = repo.get_scheduler_settings()
    cutoff_date = (
        settings.get("cutoff_date_override")
        or (datetime.now() - timedelta(days=int(settings.get("inactive_days", 30)))).isoformat(
            timespec="seconds"
        )
    )
    cooldown_days = int(settings.get("cooldown_days", 14))
    max_visits = int(settings.get("max_visits_per_client", 3))
    use_ai = bool(settings.get("offer_use_ai", 1))
    system_prompt = settings.get("offer_system_prompt") or DEFAULT_OFFER_SYSTEM_PROMPT
    fallback_msg = _collapse_whitespace(
        settings.get("offer_fallback_message") or DEFAULT_OFFER_FALLBACK_MESSAGE
    )

    candidates = repo.get_campaign_canditates_with_visits(
        cutoff_date=cutoff_date,
        max_visits_per_client=max_visits,
    )

    sent_count = 0
    skipped_cooldown = 0
    failed_count = 0
    details: list[dict[str, Any]] = []

    for client in candidates:
        cid = client["client_id"]
        if repo.was_client_messaged_recently(cid, cooldown_days):
            skipped_cooldown += 1
            details.append({"client_id": cid, "phone": client["phone"], "status": "skipped_cooldown"})
            continue

        if use_ai:
            try:
                history = repo.get_client_offer_history(cid)
                message_text = _draft_personalized_message(client, history, system_prompt)
            except Exception as exc:
                failed_count += 1
                details.append(
                    {"client_id": cid, "phone": client["phone"], "status": "draft_failed", "error": str(exc)}
                )
                continue
        else:
            message_text = fallback_msg

        message_id = repo.add_approved_offer_message(cid, message_text)
        ok, err = _send_whatsapp_offer(
            to_phone=client["phone"],
            client_name=client["name"],
            message_text=message_text,
        )
        if ok:
            repo.mark_offer_message_sent(message_id)
            sent_count += 1
            details.append(
                {"client_id": cid, "message_id": message_id, "phone": client["phone"], "status": "sent"}
            )
        else:
            failed_count += 1
            details.append(
                {
                    "client_id": cid,
                    "message_id": message_id,
                    "phone": client["phone"],
                    "status": "send_failed",
                    "error": err,
                }
            )

    summary = (
        f"Cutoff {cutoff_date}: {len(candidates)} candidate(s), "
        f"{sent_count} sent, {skipped_cooldown} skipped (cooldown {cooldown_days}d), "
        f"{failed_count} failed."
    )
    repo.record_scheduler_run(summary)
    return {
        "cutoff_date": cutoff_date,
        "candidates": len(candidates),
        "sent_count": sent_count,
        "skipped_cooldown": skipped_cooldown,
        "failed_count": failed_count,
        "summary": summary,
        "details": details,
    }


def _format_thank_you_text(
    template_str: str,
    name: str,
    services: list[str],
    google_review_url: str,
    instagram_url: str,
) -> str:
    services_text = ", ".join(services) if services else "your salon visit"
    return (
        template_str.replace("{name}", name or "valued client")
        .replace("{services}", services_text)
        .replace("{google_review_url}", google_review_url)
        .replace("{instagram_url}", instagram_url)
        .strip()
    )


def run_automated_thank_you_job() -> dict[str, Any]:
    """Send post-visit / new-client thank-you messages for due pending visits."""
    from src.routes import _parse_services, _send_whatsapp_thank_you

    repo = DatabaseRepository()
    settings = repo.get_scheduler_settings()
    delay_minutes = int(settings.get("thank_you_delay_minutes", 45))
    new_clients_only = bool(settings.get("thank_you_new_clients_only", 0))
    message_template = settings.get("thank_you_message_template") or DEFAULT_THANK_YOU_MESSAGE
    google_review_url = (
        settings.get("thank_you_google_review_url")
        or os.getenv("GOOGLE_REVIEW_URL", "")
    ).strip()
    instagram_url = (
        settings.get("thank_you_instagram_url")
        or os.getenv("INSTAGRAM_URL", "")
    ).strip()
    wa_template_name = (settings.get("thank_you_wa_template_name") or "").strip() or None
    wa_template_lang = (settings.get("thank_you_wa_template_lang") or "en").strip()

    due_visits = repo.get_due_thank_you_visits(
        delay_minutes=delay_minutes,
        new_clients_only=new_clients_only,
    )

    sent_count = 0
    failed_count = 0
    details: list[dict[str, Any]] = []

    for visit in due_visits:
        visit_id = visit["visit_id"]
        services = _parse_services(visit.get("services"))
        rendered_text = _format_thank_you_text(
            template_str=message_template,
            name=visit.get("name", ""),
            services=services,
            google_review_url=google_review_url,
            instagram_url=instagram_url,
        )
        ok, err = _send_whatsapp_thank_you(
            to_phone=visit["phone"],
            client_name=visit.get("name", ""),
            rendered_text=rendered_text,
            google_review_url=google_review_url,
            instagram_url=instagram_url,
            wa_template_name=wa_template_name,
            wa_template_lang=wa_template_lang,
        )
        if ok:
            repo.update_client_visit_thank_you_status(visit_id, "sent")
            sent_count += 1
            details.append({"visit_id": visit_id, "phone": visit["phone"], "sent": True})
        else:
            failed_count += 1
            details.append(
                {"visit_id": visit_id, "phone": visit["phone"], "sent": False, "error": err}
            )

    audience = "new clients only" if new_clients_only else "all visits"
    summary = (
        f"Delay {delay_minutes}m ({audience}): {len(due_visits)} due visit(s), "
        f"{sent_count} sent, {failed_count} failed."
    )
    repo.record_thank_you_run(summary)
    return {
        "due_visits": len(due_visits),
        "sent_count": sent_count,
        "failed_count": failed_count,
        "summary": summary,
        "details": details,
    }


def get_scheduler_status() -> dict[str, Any]:
    """Return persisted settings enriched with live APScheduler state and defaults."""
    repo = DatabaseRepository()
    settings = repo.get_scheduler_settings()
    campaign_job = scheduler.get_job(JOB_ID) if scheduler.running else None
    thank_you_job = scheduler.get_job(THANK_YOU_JOB_ID) if scheduler.running else None

    settings["scheduler_running"] = bool(scheduler.running)
    settings["campaign_job_active"] = bool(campaign_job)
    settings["campaign_next_run_at"] = (
        campaign_job.next_run_time.isoformat() if campaign_job and campaign_job.next_run_time else None
    )
    settings["thank_you_job_active"] = bool(thank_you_job)
    settings["thank_you_next_run_at"] = (
        thank_you_job.next_run_time.isoformat() if thank_you_job and thank_you_job.next_run_time else None
    )
    settings["effective_offer_system_prompt"] = (
        settings.get("offer_system_prompt") or DEFAULT_OFFER_SYSTEM_PROMPT
    )
    settings["effective_offer_fallback_message"] = (
        settings.get("offer_fallback_message") or DEFAULT_OFFER_FALLBACK_MESSAGE
    )
    settings["effective_thank_you_message"] = (
        settings.get("thank_you_message_template") or DEFAULT_THANK_YOU_MESSAGE
    )
    settings["effective_google_review_url"] = (
        settings.get("thank_you_google_review_url") or os.getenv("GOOGLE_REVIEW_URL", "")
    )
    settings["effective_instagram_url"] = (
        settings.get("thank_you_instagram_url") or os.getenv("INSTAGRAM_URL", "")
    )
    settings["effective_offer_template_name"] = (
        settings.get("offer_wa_template_name") or os.getenv("WHATSAPP_OFFER_TEMPLATE", "salon_custom_offer")
    )
    active_promos = repo.get_active_promo_offers()
    settings["active_promo_offers_count"] = len(active_promos)
    return settings


def _draft_promo_offer_message(
    offer: dict[str, Any],
    client: dict[str, Any],
    system_prompt: str,
) -> str:
    """Draft a personalized WhatsApp message promoting a specific active offer."""
    from src.routes import _extract_text

    llm = get_llm(temperature=0.3)
    discount = f" ({offer['discount_label']})" if offer.get("discount_label") else ""
    expiry = f"Offer expires on: {offer['expires_at']}" if offer.get("expires_at") else "Limited time offer."
    prompt = (
        f"Active Offer: {offer['title']}{discount}\n"
        f"Offer Details: {offer['description']}\n"
        f"{expiry}\n\n"
        f"Client Name: {client['name']}\n"
        f"Total Visits: {client['visit_count']}\n"
        f"Recent Visits (services availed): {client['recent_visits']}\n\n"
        "Write a warm, personalized 2-sentence WhatsApp message promoting this specific offer "
        "connected to the services this client availed before. "
        "Do NOT include a greeting or client name (the WhatsApp template adds it). "
        "Write as a single paragraph with no line breaks or quotes."
    )
    response = llm.invoke(
        [
            SystemMessage(content=system_prompt or DEFAULT_OFFER_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ]
    )
    return _collapse_whitespace(_extract_text(response.content))


def run_promo_offer_job(offer_id: int) -> dict[str, Any]:
    """Send personalized messages with the offer's banner to opted-in clients until expiry."""
    from src.routes import _send_whatsapp_offer

    repo = DatabaseRepository()
    offer = repo.get_promo_offer(offer_id)
    if not offer:
        job_id = f"{PROMO_JOB_PREFIX}{offer_id}"
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
        return {"offer_id": offer_id, "status": "deleted", "sent_count": 0, "failed_count": 0}

    if offer.get("is_expired"):
        repo.set_promo_offer_enabled(offer_id, False)
        job_id = f"{PROMO_JOB_PREFIX}{offer_id}"
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
        summary = f"Offer expired at {offer.get('expires_at')}. Auto-stopped."
        repo.record_promo_offer_run(offer_id, summary)
        return {"offer_id": offer_id, "status": "expired", "sent_count": 0, "failed_count": 0, "summary": summary}

    settings = repo.get_scheduler_settings()
    system_prompt = settings.get("offer_system_prompt") or DEFAULT_OFFER_SYSTEM_PROMPT
    cooldown_days = int(offer.get("cooldown_days", 14))
    inactive_days = int(offer.get("inactive_days", 0))
    use_ai = bool(offer.get("use_ai", 1))

    static_text = _collapse_whitespace(
        f"{offer['title']}"
        f"{' — ' + offer['discount_label'] if offer.get('discount_label') else ''}! "
        f"{offer['description']}"
        f"{' Valid till ' + str(offer['expires_at'])[:10] + '.' if offer.get('expires_at') else ''}"
    )

    clients = repo.get_opted_in_clients_with_visits(inactive_days=inactive_days)
    sent_count = 0
    skipped = 0
    failed_count = 0
    details: list[dict[str, Any]] = []

    for client in clients:
        cid = client["client_id"]
        if repo.was_client_sent_promo_offer(offer_id, cid, cooldown_days):
            skipped += 1
            details.append({"client_id": cid, "phone": client["phone"], "status": "skipped_cooldown"})
            continue

        if use_ai:
            try:
                message_text = _draft_promo_offer_message(offer, client, system_prompt)
            except Exception as exc:
                failed_count += 1
                details.append({"client_id": cid, "phone": client["phone"], "status": "draft_failed", "error": str(exc)})
                continue
        else:
            message_text = static_text

        message_id = repo.add_approved_offer_message(cid, message_text)
        ok, err = _send_whatsapp_offer(
            to_phone=client["phone"],
            client_name=client["name"],
            message_text=message_text,
            header_image_url=offer.get("banner_image_url"),
            promo_offer_id=offer_id,
        )
        if ok:
            repo.mark_offer_message_sent(message_id)
            repo.record_promo_offer_send(offer_id, cid)
            sent_count += 1
            details.append({"client_id": cid, "message_id": message_id, "phone": client["phone"], "sent": True})
        else:
            failed_count += 1
            details.append(
                {
                    "client_id": cid,
                    "message_id": message_id,
                    "phone": client["phone"],
                    "sent": False,
                    "error": err,
                }
            )

    summary = (
        f"{len(clients)} target client(s), {sent_count} sent, "
        f"{skipped} skipped (cooldown {cooldown_days}d), {failed_count} failed."
    )
    repo.record_promo_offer_run(offer_id, summary)
    return {
        "offer_id": offer_id,
        "targets": len(clients),
        "sent_count": sent_count,
        "skipped": skipped,
        "failed_count": failed_count,
        "summary": summary,
        "details": details,
    }


def sync_promo_offer_jobs() -> None:
    """Keep APScheduler promo_offer_<id> jobs synced with active, non-expired offers."""
    repo = DatabaseRepository()
    existing_promo_jobs = {
        job.id for job in scheduler.get_jobs() if job.id.startswith(PROMO_JOB_PREFIX)
    }
    wanted_job_ids: set[str] = set()

    for offer in repo.get_all_promo_offers():
        offer_id = offer["id"]
        job_id = f"{PROMO_JOB_PREFIX}{offer_id}"
        if offer.get("enabled") and not offer.get("is_expired"):
            wanted_job_ids.add(job_id)
            interval = max(1, int(offer.get("interval_minutes", 1440)))
            scheduler.add_job(
                run_promo_offer_job,
                "interval",
                minutes=interval,
                args=[offer_id],
                id=job_id,
                replace_existing=True,
            )
        elif offer.get("enabled") and offer.get("is_expired"):
            repo.set_promo_offer_enabled(offer_id, False)

    for stale_id in existing_promo_jobs - wanted_job_ids:
        if scheduler.get_job(stale_id):
            scheduler.remove_job(stale_id)


def sync_scheduler_job() -> None:
    """Start, update, or pause all APScheduler jobs based on persisted settings."""
    repo = DatabaseRepository()
    settings = repo.get_scheduler_settings()

    if scheduler.get_job(JOB_ID):
        scheduler.remove_job(JOB_ID)
    if settings.get("enabled"):
        interval = max(1, int(settings.get("interval_minutes", 1440)))
        scheduler.add_job(
            run_automated_campaign_job,
            "interval",
            minutes=interval,
            id=JOB_ID,
            replace_existing=True,
        )

    if scheduler.get_job(THANK_YOU_JOB_ID):
        scheduler.remove_job(THANK_YOU_JOB_ID)
    if settings.get("thank_you_enabled"):
        ty_interval = max(1, int(settings.get("thank_you_check_interval_minutes", 5)))
        scheduler.add_job(
            run_automated_thank_you_job,
            "interval",
            minutes=ty_interval,
            id=THANK_YOU_JOB_ID,
            replace_existing=True,
        )

    sync_promo_offer_jobs()


def start_scheduler() -> None:
    if not scheduler.running:
        scheduler.start()
    sync_scheduler_job()


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
