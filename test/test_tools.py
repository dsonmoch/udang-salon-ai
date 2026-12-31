import json
import pytest

import src.tools as tools
from db.repository import DatabaseRepository


@pytest.fixture()
def temp_repo(tmp_path, monkeypatch):
    """Provide an isolated SQLite DatabaseRepository and patch src.tools.repo."""
    db_file = tmp_path / "test_salon.db"
    repo = DatabaseRepository(str(db_file))
    monkeypatch.setattr(tools, "repo", repo)
    return repo


def test_tool_groups_membership():
    campaign_names = {t.name for t in tools.CAMPAIGN_TOOLS}
    admin_names = {t.name for t in tools.ADMIN_TOOLS}
    all_names = {t.name for t in tools.ALL_TOOLS}

    assert campaign_names == {
        "get_campaign_candidates_with_visits",
        "get_individual_client_visits",
        "get_client_offer_history",
        "add_offer_message",
    }
    assert len(tools.ADMIN_TOOLS) == 9
    assert all_names == campaign_names | admin_names


def test_record_visit_and_client_lookup(temp_repo):
    created = tools.record_visit_by_phone.invoke(
        {
            "phone": "9854011223",
            "name": "Rohan Daimary",
            "services": ["Haircut", "Beard Trim"],
            "total_amount": 350.0,
            "payment_method": "UPI",
            "visit_date": "2026-09-01T10:00:00",
            "email": "rohan@example.com",
            "gender": "male",
            "consent": True,
        }
    )
    assert created["client_id"] > 0
    assert created["visit_id"] > 0

    hit = tools.get_client_by_phone.invoke({"phone": "9854011223"})
    assert hit["found"] is True
    assert hit["client"]["name"] == "Rohan Daimary"
    assert hit["client"]["visit_count"] == 1

    miss = tools.get_client_by_phone.invoke({"phone": "0000000000"})
    assert miss == {"found": False, "phone": "0000000000"}

    all_clients = tools.get_all_clients.invoke({})
    assert len(all_clients) == 1

    visits = tools.get_individual_client_visits.invoke({"client_id": created["client_id"]})
    assert len(visits) == 1
    assert json.loads(visits[0]["services"]) == ["Haircut", "Beard Trim"]


def test_thank_you_queue_and_status_update(temp_repo):
    created = tools.record_visit_by_phone.invoke(
        {
            "phone": "9101055667",
            "name": "Debajit Kalita",
            "services": ["Haircut"],
            "total_amount": 200.0,
            "payment_method": "Cash",
            "visit_date": "2026-12-02T17:00:00",
            "consent": True,
        }
    )
    visit_id = created["visit_id"]

    pending = tools.get_pending_thank_you_visits.invoke({})
    assert len(pending) == 1
    assert pending[0]["visit_id"] == visit_id

    updated = tools.update_client_visit_thank_you_status.invoke(
        {"visit_id": visit_id, "status": "sent"}
    )
    assert updated == {"visit_id": visit_id, "thank_you_status": "sent", "updated": True}
    assert tools.get_pending_thank_you_visits.invoke({}) == []


def test_offer_lifecycle_and_campaign_candidates(temp_repo):
    opted_in = tools.record_visit_by_phone.invoke(
        {
            "phone": "9864022334",
            "name": "Ananya Bora",
            "services": ["Hair Spa", "Threading"],
            "total_amount": 1150.0,
            "payment_method": "UPI",
            "visit_date": "2026-10-18T16:45:00",
            "consent": True,
        }
    )
    tools.record_visit_by_phone.invoke(
        {
            "phone": "9954044556",
            "name": "Meghali Goswami",
            "services": ["Manicure"],
            "total_amount": 700.0,
            "payment_method": "UPI",
            "visit_date": "2026-08-05T14:00:00",
            "consent": False,
        }
    )

    candidates = tools.get_campaign_candidates_with_visits.invoke(
        {"cutoff_date": "2026-12-01T00:00:00", "max_visits_per_client": 3}
    )
    assert len(candidates) == 1
    assert candidates[0]["client_id"] == opted_in["client_id"]

    draft = tools.add_offer_message.invoke(
        {
            "client_id": opted_in["client_id"],
            "message_text": "Hi Ananya, enjoy 20% off your next Hair Spa!",
        }
    )
    message_id = draft["message_id"]
    assert draft["approval_status"] == "pending"

    assert len(tools.get_pending_offer_messages.invoke({})) == 1
    assert len(tools.get_client_offer_history.invoke({"client_id": opted_in["client_id"]})) == 1
    assert tools.mark_offer_message_sent.invoke({"message_id": message_id})["sent"] is False

    approved = tools.update_offer_message_status.invoke(
        {"message_id": message_id, "status": "approved"}
    )
    assert approved["approval_status"] == "approved"
    assert len(tools.get_approved_unsent_offers.invoke({})) == 1

    assert tools.mark_offer_message_sent.invoke({"message_id": message_id})["sent"] is True
    assert tools.mark_offer_message_sent.invoke({"message_id": message_id})["sent"] is False
    assert tools.get_approved_unsent_offers.invoke({}) == []


def test_customer_support_tools_scoped_to_verified_phone(temp_repo):
    tools.record_visit_by_phone.invoke(
        {
            "phone": "9854011223",
            "name": "Rohan Daimary",
            "services": ["Haircut"],
            "total_amount": 250.0,
            "payment_method": "UPI",
            "visit_date": "2026-09-22T15:10:00",
            "consent": True,
        }
    )

    support_tools = {t.name: t for t in tools.create_customer_support_tools("9854011223")}
    assert set(support_tools.keys()) == {
        "get_my_profile",
        "get_my_visit_history",
        "update_my_promotional_consent",
        "get_active_offers",
        "search_salon_knowledge",
    }

    profile = support_tools["get_my_profile"].invoke({})
    assert profile["found"] is True
    assert profile["name"] == "Rohan Daimary"
    assert profile["visit_count"] == 1
    assert profile["promotional_consent"] is True

    history = support_tools["get_my_visit_history"].invoke({})
    assert history["found"] is True
    assert len(history["visits"]) == 1

    opt_out = support_tools["update_my_promotional_consent"].invoke({"consent": False})
    assert opt_out == {"updated": True, "promotional_consent": False}
    assert support_tools["get_my_profile"].invoke({})["promotional_consent"] is False

    unknown_tools = {t.name: t for t in tools.create_customer_support_tools("0000000000")}
    assert unknown_tools["get_my_profile"].invoke({})["found"] is False
    assert unknown_tools["get_my_visit_history"].invoke({}) == {"found": False, "visits": []}
    assert unknown_tools["update_my_promotional_consent"].invoke({"consent": False})["updated"] is False
