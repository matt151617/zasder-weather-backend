"""Regression tests for the primary Atlas seasonal UV cap."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest


def test_seasonal_uv_cap_applies_only_to_primary_outdoor_atlas(monkeypatch):
    from app import ingest
    from app.config import settings

    monkeypatch.setattr(settings, "timezone", "America/New_York")
    monkeypatch.setattr(settings, "forecast_lat", 40.6239)
    local = datetime(2026, 12, 24, 12, 0, tzinfo=ZoneInfo("America/New_York"))
    ts_ms = int(local.timestamp() * 1000)
    ceiling = ingest._seasonal_uv_ceiling(date(2026, 12, 24), 40.6239)

    primary = {"dateutc": ts_ms, "uv": 12.0}
    ingest._cap_seasonal_uv("5D:5D:01:00:02:AD", primary)
    assert primary["uv"] == pytest.approx(ceiling)
    assert primary["uv"] < 12.0

    other = {"dateutc": ts_ms, "uv": 12.0}
    ingest._cap_seasonal_uv("AA:BB:CC:DD:EE:FF", other)
    assert other["uv"] == 12.0

    below = {"dateutc": ts_ms, "uv": ceiling / 2}
    ingest._cap_seasonal_uv("5D:5D:01:00:02:AD", below)
    assert below["uv"] == pytest.approx(ceiling / 2)
