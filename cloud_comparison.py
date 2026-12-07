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
    legacy: bool = False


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


def read_cloud_reports(path):
    reports = []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_comparison_reports'").fetchone():
            reports.extend(ComparisonReport(*row) for row in db.execute(
                "SELECT market, cutoff, report FROM cloud_comparison_reports"))
        legacy = read_legacy_comparison(db)
        if legacy and legacy.report:
            reports.append(ComparisonReport(legacy.market, legacy.cutoff, legacy.report, legacy.started_at))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_comparison_history'").fetchone():
            reports.extend(ComparisonReport(*row) for row in db.execute(
                "SELECT market, cutoff, report, started_at, ended_early FROM cloud_comparison_history"))
    unique = {(item.market, item.ended_at): item for item in reports}
    return sorted(unique.values(), key=lambda item: (item.ended_at, item.market), reverse=True)


def archive_report(db, job, cutoff, report, ended_early):
    db.execute("""CREATE TABLE IF NOT EXISTS cloud_comparison_history (
        market TEXT NOT NULL, cutoff TEXT NOT NULL, report TEXT NOT NULL,
        started_at TEXT, ended_early INTEGER CHECK (ended_early IN (0, 1)),
        PRIMARY KEY (market, cutoff)
    )""")
    db.execute("""INSERT OR IGNORE INTO cloud_comparison_history (market, cutoff, report, started_at, ended_early)
                  VALUES (?, ?, ?, ?, ?)""", (job.market, cutoff, report, job.started_at, ended_early))


def read_legacy_comparison(db):
    columns = {column[1] for column in db.execute("PRAGMA table_info(cloud_btc_comparison)")}
    if not columns:
        return None
    market = "market" if "market" in columns else "'KRW-BTC'"
    started = "started_at" if "started_at" in columns else "NULL"
    strategies = "strategies" if "strategies" in columns else "NULL"
    row = db.execute(f"SELECT cutoff, last_check, report, {market}, {started}, {strategies} "
                     "FROM cloud_btc_comparison WHERE id=1").fetchone()
    if row:
        return CloudComparison(*row[:-1], tuple(json.loads(row[-1])) if row[-1] else None, legacy=True)
    return None


def active_comparisons(db):
    jobs = {}
    legacy = read_legacy_comparison(db)
    if legacy and legacy.report is None:
        jobs[legacy.market] = legacy
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_comparison_jobs'").fetchone():
        for market, cutoff, checked, started, strategies in db.execute(
            "SELECT market, cutoff, last_check, started_at, strategies FROM cloud_comparison_jobs"
        ):
            jobs[market] = CloudComparison(cutoff, checked, None, market, started,
                                           tuple(json.loads(strategies)) if strategies else None)
    return jobs


def read_active_comparisons(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return active_comparisons(db)


def schedule_cloud_comparison(path, cutoff, market=DEFAULT_MARKET, *, started_at=None, strategies=None):
    if not re.fullmatch(r"KRW-[A-Z0-9]+", market):
        raise ValueError("Unsupported comparison market")
    if strategies is not None and (not strategies or set(strategies) - AUTO_STRATEGIES.keys()):
        raise ValueError("Unsupported comparison strategies")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if market in active_comparisons(db):
            raise ValueError("A comparison for this market is already active")
        db.execute("""CREATE TABLE IF NOT EXISTS cloud_comparison_jobs (
            market TEXT PRIMARY KEY, cutoff TEXT NOT NULL, last_check TEXT, started_at TEXT, strategies TEXT
        )""")
        db.execute("INSERT INTO cloud_comparison_jobs (market, cutoff, started_at, strategies) VALUES (?, ?, ?, ?)",
                   (market, cutoff.isoformat(), started_at.isoformat() if started_at else None,
                    json.dumps(strategies) if strategies is not None else None))


def update_cloud_comparison(path, job, now, report=None, *, cutoff=None, ended_early=False):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = active_comparisons(db).get(job.market)
        if current is None or (current.cutoff, current.started_at) != (job.cutoff, job.started_at):
            return
        stamp = now.isoformat()
        ended = cutoff.isoformat() if cutoff else job.cutoff
        if job.legacy:
            db.execute("UPDATE cloud_btc_comparison SET last_check=?, report=?, cutoff=? WHERE id=1",
                       (stamp, report, ended))
        elif report is None:
            db.execute("UPDATE cloud_comparison_jobs SET last_check=? WHERE market=?", (stamp, job.market))
        else:
            db.execute("DELETE FROM cloud_comparison_jobs WHERE market=?", (job.market,))
        if report is not None:
            archive_report(db, job, ended, report, ended_early)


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
