from datetime import UTC, datetime, timedelta

import pytest
from flask import Flask
from orc_extras import memleak
from orc_extras.memleak import Sample, rank

T0 = datetime(2026, 10, 13, 0, 5)
KB = 1024


def test_rank_puts_steady_growth_first():
    sizes = [
        {"leak": 10 * KB, "once": 10 * KB, "tiny": 10 * KB},
        {"leak": 20 * KB, "once": 200 * KB, "tiny": 11 * KB},
        {"leak": 30 * KB, "once": 200 * KB, "tiny": 12 * KB},
        {"leak": 40 * KB, "once": 200 * KB, "tiny": 13 * KB},
    ]
    rows = rank([Sample(T0 + timedelta(hours=h), s, 0, 0, 0) for h, s in enumerate(sizes)], 8.0)
    assert [(r.location, r.grown, r.intervals) for r in rows] == [("leak", 3, 3), ("once", 1, 3)]
    assert rows[0].kb_per_hour == 10
    assert rows[1].since_boot_kb == 190


@pytest.fixture
def flask_client(ctx, frozen_clock):
    ctx.plugin_config[memleak] = memleak.Settings(threshold_kb=8, snapshot_minute=5)
    ctx.plugin_state[memleak] = {"samples": {}}
    app = Flask(__name__)
    app.orc = ctx  # type: ignore[attr-defined]
    app.register_blueprint(memleak.bp)
    return app.test_client()


def test_page_shows_growth_between_snapshots(ctx, flask_client, monkeypatch):
    _take(ctx, monkeypatch, 10 * KB, 30 * KB)
    page = flask_client.get("/").get_json()
    assert (page["samples"], page["totals"]["rss"]["since_boot_mb"]) == (2, 20 / 1024)
    assert [(row["location"], row["since_boot_kb"]) for row in page["rows"]] == [("leak", 20)]


def test_oldest_snapshot_dropped(ctx, flask_client, monkeypatch):
    monkeypatch.setattr(memleak, "HISTORY", 2)
    _take(ctx, monkeypatch, 1, 2, 3)
    samples = ctx.plugin_state[memleak]["samples"]
    assert [rss for _, rss, _, _ in samples.values()] == [2, 3]


def _take(ctx, monkeypatch, *grown):
    samples = (Sample(T0.replace(tzinfo=UTC) + timedelta(hours=h), {"leak": n}, n, 0, 0) for h, n in enumerate(grown))
    monkeypatch.setattr(memleak, "sample", lambda now: next(samples))
    for _ in grown:
        memleak._snapshot(None, ctx=ctx)
