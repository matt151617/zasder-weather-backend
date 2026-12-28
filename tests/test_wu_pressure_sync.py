"""Tests for the pressure-only WU enrichment path."""
import asyncio
import datetime as dt
import json

import pytest

wu_pressure_sync = None


@pytest.fixture(autouse=True)
def _load_after_client(client):
    global wu_pressure_sync
    from app import wu_pressure_sync as module
    wu_pressure_sync = module
    yield


def _wu(epoch, high, low):
    return {
        "epoch": epoch,
        "imperial": {"pressureMax": high, "pressureMin": low},
    }


def test_pressure_parser_averages_and_rejects_bad_values():
    samples = wu_pressure_sync._pressure_samples([
        _wu(1_700_000_000, 30.2, 30.0),
        _wu(1_700_000_300, 80.0, 0.0),
        {"epoch": 1_700_000_600, "imperial": {"pressureMin": 29.8}},
        {"epoch": "bad", "imperial": {"pressureMax": 30.0}},
    ])
    assert samples == [
        (1_700_000_000_000, pytest.approx(30.1)),
        (1_700_000_600_000, pytest.approx(29.8)),
    ]


def test_merge_fills_only_missing_outdoor_pressure_and_preserves_json(client):
    from app import db

    day = dt.date(2026, 11, 27)
    base = int(dt.datetime(2026, 11, 27, 12, 0,
                           tzinfo=dt.timezone.utc).timestamp() * 1000)
    outdoor = wu_pressure_sync.OUTDOOR_MAC
    indoor = "5D:5D:0A:45:2E:2E"

    async def seed():
        async with db.connect() as conn:
            rows = [
                (outdoor, base + 60_000,
                 json.dumps({"tempf": 51.2, "humidity": 60}), 51.2, None),
                (outdoor, base + 240_000,
                 json.dumps({"tempf": 51.4, "humidity": 61}), 51.4, None),
                # A pre-existing pressure value must never be overwritten.
                (outdoor, base + 120_000,
                 json.dumps({"tempf": 51.3, "baromrelin": 30.4}),
                 51.3, 30.4),
                # The indoor sensor must never be touched.
                (indoor, base + 60_000,
                 json.dumps({"tempf": 68.0}), 68.0, None),
            ]
            await conn.executemany(
                "INSERT INTO observations "
                "(mac, dateutc_ms, data_json, tempf, baromrelin) "
                "VALUES (?, ?, ?, ?, ?)", rows)
            await conn.commit()

    asyncio.run(seed())
    observations = [
        _wu(int(base / 1000), 30.12, 30.08),
        _wu(int((base + 300_000) / 1000), 30.22, 30.18),
    ]
    changed = asyncio.run(wu_pressure_sync._merge_day(day, observations))
    assert changed == 2

    async def readback():
        async with db.connect() as conn:
            rows = await (await conn.execute(
                "SELECT mac, dateutc_ms, data_json, baromrelin "
                "FROM observations ORDER BY mac, dateutc_ms")).fetchall()
            return [dict(row) for row in rows]

    got = asyncio.run(readback())
    assert len(got) == 4  # pressure sync must never insert observations
    by_key = {(row["mac"], row["dateutc_ms"]): row for row in got}
    first = by_key[(outdoor, base + 60_000)]
    second = by_key[(outdoor, base + 240_000)]
    existing = by_key[(outdoor, base + 120_000)]
    indoor_row = by_key[(indoor, base + 60_000)]

    assert first["baromrelin"] == pytest.approx(30.10)
    assert second["baromrelin"] == pytest.approx(30.20)
    assert json.loads(first["data_json"]) == {
        "tempf": 51.2, "humidity": 60, "baromrelin": pytest.approx(30.10)}
    assert json.loads(second["data_json"])["tempf"] == 51.4
    assert existing["baromrelin"] == pytest.approx(30.4)
    assert json.loads(existing["data_json"])["baromrelin"] == pytest.approx(30.4)
    assert indoor_row["baromrelin"] is None
    assert "baromrelin" not in json.loads(indoor_row["data_json"])


def test_pressure_sync_day_bounds_use_station_local_timezone():
    from app import wu_pressure_sync
    day = dt.date(2026, 11, 29)
    start_ms, end_ms = wu_pressure_sync._day_bounds_ms(day)
    start = dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc)
    end = dt.datetime.fromtimestamp(end_ms / 1000, dt.timezone.utc)
    assert start.isoformat() == "2026-11-29T05:00:00+00:00"
    assert end.isoformat() == "2026-11-30T05:00:00+00:00"



def test_pressure_sync_uses_current_wu_station():
    assert wu_pressure_sync.WU_STATION_ID == "KNJSOMER119"


def test_current_pressure_parser_uses_instantaneous_pressure_only():
    observed = dt.datetime(2026, 12, 28, 12, 41, 52,
                           tzinfo=dt.timezone.utc)
    samples = wu_pressure_sync._current_pressure_samples([
        {
            "obsTimeUtc": observed.isoformat().replace("+00:00", "Z"),
            "imperial": {"pressure": 29.71,
                         "pressureMax": 30.1, "pressureMin": 29.2},
        },
        {
            "obsTimeUtc": observed.isoformat().replace("+00:00", "Z"),
            "imperial": {"pressure": None},
        },
        {
            "obsTimeUtc": "not-a-timestamp",
            "imperial": {"pressure": 29.8},
        },
    ])
    assert samples == [(int(observed.timestamp() * 1000), 29.71)]


def test_merge_current_refreshes_only_nearby_outdoor_pressure(client):
    from app import db

    observed = dt.datetime(2026, 11, 27, 12, 0,
                           tzinfo=dt.timezone.utc)
    base = int(observed.timestamp() * 1000)
    outdoor = wu_pressure_sync.OUTDOOR_MAC
    indoor = "5D:5D:0A:45:2E:2E"

    async def seed():
        async with db.connect() as conn:
            rows = []
            for offset, pressure in (
                (-30_000, 29.62),
                (-10_000, None),
                (0, 29.62),
                (10_000, None),
                (30_000, 29.62),
                (31_000, 29.62),
            ):
                rows.append((
                    outdoor, base + offset,
                    json.dumps({"tempf": 51.0, **(
                        {"baromrelin": pressure} if pressure is not None else {}
                    )}),
                    51.0, pressure,
                ))
            rows.append((
                indoor, base, json.dumps({"tempf": 68.0}), 68.0, None
            ))
            await conn.executemany(
                "INSERT INTO observations "
                "(mac, dateutc_ms, data_json, tempf, baromrelin) "
                "VALUES (?, ?, ?, ?, ?)", rows)
            await conn.commit()

    asyncio.run(seed())
    current = [{
        "obsTimeUtc": observed.isoformat().replace("+00:00", "Z"),
        "imperial": {"pressure": 29.74},
    }]
    changed = asyncio.run(wu_pressure_sync._merge_current(
        current, now_ms=base + 5_000
    ))
    assert changed == 1

    async def readback():
        async with db.connect() as conn:
            rows = await (await conn.execute(
                "SELECT mac, dateutc_ms, data_json, baromrelin "
                "FROM observations ORDER BY mac, dateutc_ms"
            )).fetchall()
            return [dict(row) for row in rows]

    got = asyncio.run(readback())
    by_key = {(row["mac"], row["dateutc_ms"]): row for row in got}
    # Only the closest timestamp (exact match) is refreshed.
    matched = by_key[(outdoor, base)]
    assert matched["baromrelin"] == pytest.approx(29.74)
    assert json.loads(matched["data_json"])["baromrelin"] == pytest.approx(29.74)

    # Neighboring outdoor records retain their original values, including NULL.
    for offset, expected in (
        (-30_000, 29.62), (-10_000, None),
        (10_000, None), (30_000, 29.62), (31_000, 29.62),
    ):
        row = by_key[(outdoor, base + offset)]
        if expected is None:
            assert row["baromrelin"] is None
            assert "baromrelin" not in json.loads(row["data_json"])
        else:
            assert row["baromrelin"] == pytest.approx(expected)
            assert json.loads(row["data_json"])["baromrelin"] == pytest.approx(expected)

    indoor_row = by_key[(indoor, base)]
    assert indoor_row["baromrelin"] is None
    assert "baromrelin" not in json.loads(indoor_row["data_json"])


def test_merge_current_rejects_stale_wu_observation(client):
    from app import db

    observed = dt.datetime(2026, 11, 27, 12, 0,
                           tzinfo=dt.timezone.utc)
    base = int(observed.timestamp() * 1000)
    current = [{
        "obsTimeUtc": observed.isoformat().replace("+00:00", "Z"),
        "imperial": {"pressure": 29.74},
    }]
    changed = asyncio.run(wu_pressure_sync._merge_current(
        current, now_ms=base + (wu_pressure_sync.CURRENT_MAX_AGE_S + 1) * 1000
    ))
    assert changed == 0

    async def count_rows():
        async with db.connect() as conn:
            row = await (await conn.execute(
                "SELECT COUNT(*) FROM observations"
            )).fetchone()
            return row[0]

    assert asyncio.run(count_rows()) == 0
