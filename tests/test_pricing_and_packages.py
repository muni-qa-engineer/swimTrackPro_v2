"""Tests for Pricing Engine, Package Tiers, Dynamic Discounts, and Service Worker headers."""

from services.package_tier_service import get_package_tier_info
from services.pricing_service import calculate_discounted_fee, get_base_prices, get_package_quote


def test_pricing_config_and_multi_person_discounts(client):
    prices = get_base_prices()
    for key in ("demo", "single", "monthly_2d", "monthly_3d", "3_months", "custom"):
        assert key in prices
        assert isinstance(prices[key], int)

    # Custom pricing scales per session with group discount at 2+ swimmers
    single_custom = calculate_discounted_fee("Custom", 1, session_count=10)
    assert single_custom == prices["custom"] * 10

    pair_custom = calculate_discounted_fee("Custom", 2, session_count=10)
    assert pair_custom > 0
    assert pair_custom < (prices["custom"] * 10 * 2)

    quote_resp = client.post("/api/v1/pricing/quote", json={"package": "Monthly", "persons": 2, "weekly_days": 3})
    assert quote_resp.status_code == 200
    body = quote_resp.get_json()
    assert body["success"] is True
    assert body["quote"]["total_batch_price"] > 0

    cfg_resp = client.get("/api/v1/pricing")
    assert cfg_resp.status_code == 200
    assert cfg_resp.get_json()["success"] is True


def test_package_tier_pause_and_skip_rules():
    monthly = get_package_tier_info("Monthly")
    assert monthly["is_monthly"] is True
    assert monthly["is_long_term"] is False
    assert monthly["pause_days"] == 0
    assert monthly["total_skips"] == 3

    three_m = get_package_tier_info("3 Months")
    assert three_m["is_long_term"] is True
    assert three_m["pause_days"] == 15
    assert three_m["total_skips"] == 9


def test_service_worker_no_cache_headers(client):
    resp = client.get("/service-worker.js")
    assert resp.status_code == 200
    cc = resp.headers.get("Cache-Control", "")
    assert "no-cache" in cc
    assert "must-revalidate" in cc
