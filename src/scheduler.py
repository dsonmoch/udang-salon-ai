from datetime import datetime, timedelta
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from langchain_core.messages import HumanMessage, SystemMessage

from db.repository import DatabaseRepository
from src.agent import get_llm

JOB_ID = "auto_campaign_job"

scheduler = BackgroundScheduler()


def _draft_personalized_message(
    client: dict[str, Any],
    offer_history: list[dict[str, Any]],
) -> str:
    """Use the configured LLM to draft a non-repetitive offer based on earlier visits."""
    llm = get_llm(temperature=0.3)
    past_offers = [o["message_text"] for o in offer_history[:5]]
    prompt = (
        f"Client Name: {client['name']}\n"
        f"Total Visits: {client['visit_count']}\n"
        f"Last Visit: {client['last_visit_at']}\n"
        f"Recent Visits (services & amount): {client['recent_visits']}\n"
        f"Previous Offers Sent (do NOT repeat these): {past_offers}\n\n"
        "Write a warm, concise 2-sentence WhatsApp offer tailored to their earlier services."
    )
    response = llm.invoke(
        [
            SystemMessage(
                content=(
                    "You are the retention assistant for Udang Unisex Salon. "
                    "Return only the message text, no quotes or extra commentary."
                )
            ),
            HumanMessage(content=prompt),
        ]
    )
    from src.routes import _extract_text

    return _extract_text(response.content).strip()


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

        try:
            history = repo.get_client_offer_history(cid)
            message_text = _draft_personalized_message(client, history)
        except Exception as exc:
            failed_count += 1
            details.append({"client_id": cid, "phone": client["phone"], "status": "draft_failed", "error": str(exc)})
            continue

        message_id = repo.add_approved_offer_message(cid, message_text)
        ok, err = _send_whatsapp_offer(
            to_phone=client["phone"],
            client_name=client["name"],
            message_text=message_text,
        )
        if ok:
            repo.mark_offer_message_sent(message_id)
            sent_count += 1
            details.append({"client_id": cid, "message_id": message_id, "phone": client["phone"], "status": "sent"})
        else:
            failed_count += 1
            details.append({"client_id": cid, "message_id": message_id, "phone": client["phone"], "status": "send_failed", "error": err})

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


def sync_scheduler_job() -> None:
    """Start, update, or pause the APScheduler job based on persisted settings."""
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


def start_scheduler() -> None:
    if not scheduler.running:
        scheduler.start()
    sync_scheduler_job()


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
