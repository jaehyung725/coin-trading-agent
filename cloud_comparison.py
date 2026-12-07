"""Store a scheduled market comparison in the authenticated account snapshot."""

import re
import sqlite3
from contextlib import closing
from datetime import timedelta, timezone
from typing import NamedTuple

from scheduled_comparison import DEFAULT_MARKET, KST, account_at, activation_times, render_comparison, strategy_files


class CloudComparison(NamedTuple):
    cutoff: str
    last_check: str | None
    report: str | None
    market: str


def has_market_column(db):
    return any(column[1] == "market" for column in db.execute("PRAGMA table_info(cloud_btc_comparison)"))


def read_cloud_comparison(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_btc_comparison'").fetchone():
            return None
        market_column = "market" if has_market_column(db) else "'KRW-BTC'"
        row = db.execute(f"SELECT cutoff, last_check, report, {market_column} "
                         "FROM cloud_btc_comparison WHERE id=1").fetchone()
        return CloudComparison(*row) if row else None


def schedule_cloud_comparison(path, cutoff, market=DEFAULT_MARKET):
    if not re.fullmatch(r"KRW-[A-Z0-9]+", market):
        raise ValueError("Unsupported comparison market")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS cloud_btc_comparison (
            id INTEGER PRIMARY KEY CHECK(id=1), cutoff TEXT NOT NULL, last_check TEXT, report TEXT
        )""")
        if not has_market_column(db):
            db.execute("ALTER TABLE cloud_btc_comparison ADD COLUMN market TEXT NOT NULL DEFAULT 'KRW-BTC'")
        db.execute("INSERT OR REPLACE INTO cloud_btc_comparison (id, cutoff, market) VALUES (1, ?, ?)",
                   (cutoff.isoformat(), market))


def update_cloud_comparison(path, now, report=None):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("UPDATE cloud_btc_comparison SET last_check=?, report=? WHERE id=1", (now.isoformat(), report))


def build_cloud_comparison(directory, cutoff, market=DEFAULT_MARKET):
    cutoff = cutoff.astimezone(KST)
    start = cutoff - timedelta(days=1)
    rows = {}
    files = strategy_files(market)
    for name, anchor in activation_times(directory, market).items():
        row = account_at(directory / files[name], anchor, start.astimezone(timezone.utc).isoformat(),
                         cutoff.astimezone(timezone.utc).isoformat())
        if row:
            rows[name] = row
    return render_comparison(rows, start, cutoff, market)
