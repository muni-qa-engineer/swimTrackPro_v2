"""API v1 Contract, Health Probe, Slots Availability, and Postman Collection Verification Tests."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from tests.config import ROUTES, SAMPLE_COACH_USERNAME


def test_healthz_and_v1_health(client):
    for path in (ROUTES["healthz"], ROUTES["api_health"]):
        resp = client.get(path)
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["status"] == "ok"
        assert body["schema"] == "stp_v2"


def test_slots_available_returns_ist_schedule(client):
    tomorrow = (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=1)).strftime("%Y-%m-%d")
    resp = client.get(f"{ROUTES['slots_available']}?trainer_username={SAMPLE_COACH_USERNAME}&date={tomorrow}")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is True
    slots = body["data"]["slots"]
    assert len(slots) >= 1
    assert all("time" in s and "available" in s for s in slots)


def test_postman_collection_is_valid_and_uses_base_url():
    with open("SwimTrackPro.postman_collection.json", "r", encoding="utf-8") as fh:
        col = json.load(fh)
    assert col["info"]["name"]
    var_keys = {v["key"] for v in col.get("variable", [])}
    assert "base_url" in var_keys

    serialized = json.dumps(col)
    assert "{{base_url}}/healthz" in serialized
    assert "{{base_url}}/api/v1/slots/check-conflict" in serialized
    assert "{{base_url}}/api/v1/locations" in serialized
