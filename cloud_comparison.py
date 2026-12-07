"""Store a scheduled market comparison in the authenticated account snapshot."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, time, timezone
from typing import NamedTuple

from scheduled_comparison import (DEFAULT_MARKET, KST, account_at, activation_times, comparison_day,
                                  render_comparison, strategy_files)
from llm_strategy import AUTO_STRATEGIES


class CloudComparison(NamedTuple):
    cutoff: str
    last_check: str | None
    report: str | None
    market: str
    started_at: str | None
    strategies: tuple[str, ...] | None


class ComparisonReport(NamedTuple):
    market: str
    cutoff: str
    report: str
    started_at: str | None = None
    ended_early: bool | None = None

    @property
    def ended_at(self):
        return datetime.fromisoformat(self.cutoff).astimezone(KST)

    @property
    def status(self):
        if self.ended_early is None:
            return "저장된 보고서"
        return "중간 종료" if self.ended_early else "정상 완료"


def read_cloud_reports(path, job):
    reports = []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_comparison_reports'").fetchone():
            reports.extend(ComparisonReport(*row) for row in db.execute(
                "SELECT market, cutoff, report FROM cloud_comparison_reports"))
        if job and job.report:
            reports.append(ComparisonReport(job.market, job.cutoff, job.report, job.started_at))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_comparison_history'").fetchone():
            reports.extend(ComparisonReport(*row) for row in db.execute(
                "SELECT market, cutoff, report, started_at, ended_early FROM cloud_comparison_history"))
    unique = {(item.market, item.ended_at): item for item in reports}
    return sorted(unique.values(), key=lambda item: (item.ended_at, item.market), reverse=True)


def archive_current_report(db, *, ended_early=None):
    db.execute("""CREATE TABLE IF NOT EXISTS cloud_comparison_history (
        market TEXT NOT NULL, cutoff TEXT NOT NULL, report TEXT NOT NULL,
        started_at TEXT, ended_early INTEGER CHECK (ended_early IN (0, 1)),
        PRIMARY KEY (market, cutoff)
    )""")
    db.execute("""INSERT OR IGNORE INTO cloud_comparison_history (market, cutoff, report, started_at, ended_early)
                  SELECT market, cutoff, report, started_at, ?
                  FROM cloud_btc_comparison WHERE id=1 AND report IS NOT NULL""", (ended_early,))


def comparison_columns(db):
    return {column[1] for column in db.execute("PRAGMA table_info(cloud_btc_comparison)")}


def ensure_comparison_columns(db):
    columns = comparison_columns(db)
    if "market" not in columns:
        db.execute("ALTER TABLE cloud_btc_comparison ADD COLUMN market TEXT NOT NULL DEFAULT 'KRW-BTC'")
    if "started_at" not in columns:
        db.execute("ALTER TABLE cloud_btc_comparison ADD COLUMN started_at TEXT")
    if "strategies" not in columns:
        db.execute("ALTER TABLE cloud_btc_comparison ADD COLUMN strategies TEXT")


def read_cloud_comparison(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_btc_comparison'").fetchone():
            return None
        columns = comparison_columns(db)
        market_column = "market" if "market" in columns else "'KRW-BTC'"
        started_column = "started_at" if "started_at" in columns else "NULL"
        strategies_column = "strategies" if "strategies" in columns else "NULL"
        row = db.execute(f"SELECT cutoff, last_check, report, {market_column}, {started_column}, {strategies_column} "
                         "FROM cloud_btc_comparison WHERE id=1").fetchone()
        return CloudComparison(*row[:-1], tuple(json.loads(row[-1])) if row[-1] else None) if row else None


def schedule_cloud_comparison(path, cutoff, market=DEFAULT_MARKET, *, started_at=None, strategies=None):
    if not re.fullmatch(r"KRW-[A-Z0-9]+", market):
        raise ValueError("Unsupported comparison market")
    if strategies is not None and (not strategies or set(strategies) - AUTO_STRATEGIES.keys()):
        raise ValueError("Unsupported comparison strategies")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS cloud_btc_comparison (
            id INTEGER PRIMARY KEY CHECK(id=1), cutoff TEXT NOT NULL, last_check TEXT, report TEXT
        )""")
        ensure_comparison_columns(db)
        archive_current_report(db)
        db.execute("INSERT OR REPLACE INTO cloud_btc_comparison (id, cutoff, market, started_at, strategies) "
                   "VALUES (1, ?, ?, ?, ?)", (cutoff.isoformat(), market, started_at.isoformat() if started_at else None,
                                              json.dumps(strategies) if strategies is not None else None))


def update_cloud_comparison(path, now, report=None, *, cutoff=None, ended_early=False):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("UPDATE cloud_btc_comparison SET last_check=?, report=?, cutoff=COALESCE(?, cutoff) "
                   "WHERE id=1 AND report IS NULL",
                   (now.isoformat(), report, cutoff.isoformat() if cutoff else None))
        if report is not None:
            ensure_comparison_columns(db)
            archive_current_report(db, ended_early=ended_early)


def build_cloud_comparison(directory, cutoff, market=DEFAULT_MARKET, *, started_at=None, strategies=None):
    cutoff = cutoff.astimezone(KST)
    start = (started_at.astimezone(KST) if started_at else
             datetime.combine(comparison_day(cutoff), time.min, tzinfo=KST))
    rows = {}
    files = strategy_files(market)
    for name, anchor in activation_times(directory, market).items():
        if strategies is not None and name not in strategies:
            continue
        row = account_at(directory / files[name], anchor, start.astimezone(timezone.utc).isoformat(),
                         cutoff.astimezone(timezone.utc).isoformat())
        if row:
            rows[name] = row
    return render_comparison(rows, start, cutoff, market, strategies=strategies)
