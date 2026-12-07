import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import URLError
from uuid import UUID

from agent import Candle, initialize_account
from auto_runner import auto_enabled, finish_cloud_comparison, process_snapshot, set_auto_enabled, worker_online, write_heartbeat
from cloud_comparison import read_active_comparisons, read_cloud_reports, schedule_cloud_comparison, update_cloud_comparison
from scheduled_comparison import strategy_filename
from supabase_accounts import SupabaseError, pack, unpack


NAME = "paper-auto-KRW-BTC-sma20-v1.sqlite3"
USER = str(UUID(int=1))
NOW = datetime(2026, 1, 2, 10, tzinfo=timezone.utc)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / NAME
        manual_path = self.root / "fixture.sqlite3"
        with closing(sqlite3.connect(manual_path)) as db, db:
            initialize_account(db, {"cash": 1000}, 1000)
        schedule_cloud_comparison(manual_path, NOW + timedelta(days=1), strategies=("sma20",))
        update_cloud_comparison(manual_path, read_active_comparisons(manual_path)["KRW-BTC"], NOW)
        self.manual = manual_path.read_bytes()
        with closing(sqlite3.connect(self.db_path)) as db, db:
            initialize_account(db, {
                "market": "KRW-BTC", "strategy": "sma20", "strategy_version": 1,
                "account_mode": "auto", "minutes": 60, "period": 20, "deviations": 2,
                "cash": 100_000, "allocation": 0.05, "fee": 0.001, "slippage": 0.001,
            }, 100_000)
            set_auto_enabled(db, True)
        self.candles = [Candle(NOW - timedelta(hours=22 - index), price, price)
                        for index, price in enumerate([100] * 20 + [90, 110, 123])]
        self.loader = Mock(return_value=self.candles)
        self.config = {}

    def row(self, *, revision=1, files=None):
        files = files or {"paper.sqlite3": self.manual, NAME: self.db_path.read_bytes()}
        return {"user_id": USER, "revision": revision, "snapshot": pack(files)}

    def sweep(self, row):
        with patch("agent.time.time", return_value=NOW.timestamp()):
            process_snapshot(self.config, row, now=NOW, candle_loader=self.loader)

    def test_runs_without_ui_preserves_manual_data_and_survives_restart(self):
        with patch("auto_runner.publish_account_snapshot") as publish:
            self.sweep(self.row())
            publish.assert_called_once()
            config, user, revision, files = publish.call_args.args
            self.assertEqual((config, user, revision), (self.config, USER, 1))
            self.assertEqual(files["paper.sqlite3"], self.manual)
            self.db_path.write_bytes(files[NAME])
            with closing(sqlite3.connect(self.db_path)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM returns_by_hour").fetchone()[0], 1)
            publish.reset_mock()
            self.sweep(self.row(revision=2, files=files))
            publish.assert_not_called()
        self.assertEqual(self.loader.call_count, 1)

    def test_stopped_revision_wins_over_inflight_worker(self):
        old = self.row()
        with closing(sqlite3.connect(self.db_path)) as db, db:
            set_auto_enabled(db, False)
        new = self.row(revision=2)
        with patch("auto_runner.publish_account_snapshot", side_effect=SupabaseError(409)) as publish:
            self.sweep(old)
            self.assertEqual(publish.call_args.args[2], 1)
            publish.reset_mock()
            self.sweep(new)
            publish.assert_not_called()
        self.assertEqual(self.loader.call_count, 1)
        self.assertEqual(unpack(new["snapshot"])[NAME], self.db_path.read_bytes())

    def test_worker_ignores_enabled_strategy_without_a_reservation(self):
        base = self.root / "no-reservation.sqlite3"
        base.touch()
        row = self.row(files={"paper.sqlite3": base.read_bytes(), NAME: self.db_path.read_bytes()})
        with patch("auto_runner.publish_account_snapshot") as publish:
            self.sweep(row)
        self.loader.assert_not_called()
        publish.assert_not_called()

    def test_background_entries_use_saved_leverage_and_include_fee_in_budget(self):
        with closing(sqlite3.connect(self.db_path)) as db, db:
            settings = json.loads(db.execute("SELECT settings FROM account WHERE id=1").fetchone()[0])
            settings.update(rapid_profile=1, rapid_leverage=20, rapid_entry_percent=100)
            db.execute("UPDATE account SET settings=? WHERE id=1", (json.dumps(settings),))
        with (patch("rapid_paper.rapid_market", return_value=(NOW, 100, "long", "long")),
              patch("auto_runner.publish_account_snapshot") as publish):
            self.sweep(self.row())
            self.db_path.write_bytes(publish.call_args.args[3][NAME])
        with closing(sqlite3.connect(self.db_path)) as db:
            leverage, margin, entry, fee = db.execute(
                "SELECT leverage, margin, entry, fee FROM leverage_positions"
            ).fetchone()
            cash = db.execute("SELECT cash FROM account").fetchone()[0]
        self.assertEqual(leverage, 20)
        self.assertGreater(entry, 0)
        self.assertAlmostEqual(margin * (1 + leverage * fee), 100_000)
        self.assertAlmostEqual(cash, 0)

    def test_failed_market_data_publishes_explanation_without_fill(self):
        self.loader.side_effect = URLError("fixture")
        with patch("auto_runner.publish_account_snapshot") as publish:
            self.sweep(self.row())
            self.db_path.write_bytes(publish.call_args.args[3][NAME])
        with closing(sqlite3.connect(self.db_path)) as db:
            side, reason = db.execute("SELECT side, reason FROM auto_run_log").fetchone()
            self.assertEqual(side, "SKIP")
            self.assertIn("시세", reason)
            self.assertEqual(db.execute("SELECT count(*) FROM fills").fetchone()[0], 0)

    def test_heartbeat_expires(self):
        with patch.dict("os.environ", {"COIN_AUTO_HEARTBEAT": str(self.root / "heartbeat")}):
            self.assertFalse(worker_online())
            write_heartbeat()
            self.assertTrue(worker_online())
            self.assertFalse(worker_online(datetime.now(timezone.utc) + timedelta(minutes=4)))

    def test_cloud_comparison_is_published_to_the_same_account_at_cutoff(self):
        base = self.root / "paper.sqlite3"
        with closing(sqlite3.connect(base)) as db, db:
            initialize_account(db, {"cash": 1000}, 1000)
        schedule_cloud_comparison(base, NOW)
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("CREATE TABLE auto_run_log (id INTEGER PRIMARY KEY, time TEXT, side TEXT)")
            db.execute("INSERT INTO auto_run_log(time, side) VALUES (?, '활성화')", ((NOW - timedelta(hours=1)).isoformat(),))
        row = self.row(files={base.name: base.read_bytes(), NAME: self.db_path.read_bytes()})
        with patch("auto_runner.publish_account_snapshot") as publish:
            process_snapshot(self.config, row, now=NOW, candle_loader=self.loader)
            publish.assert_called_once()
            _, user_id, revision, files = publish.call_args.args
        self.loader.assert_not_called()
        self.assertEqual((user_id, revision), (USER, 1))
        self.db_path.write_bytes(files[NAME])
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertFalse(auto_enabled(db))
        base.write_bytes(files[base.name])
        self.assertFalse(read_active_comparisons(base))
        job = read_cloud_reports(base)[0]
        self.assertIn("SMA 20", job.report)
        self.assertIn("+0.0000%", job.report)
        self.assertIn("2026-01-02 00:00 ~ 2026-01-02 19:00 KST", job.report)

    def test_cloud_worker_runs_only_the_reserved_market(self):
        base = self.root / "paper.sqlite3"
        base.touch()
        schedule_cloud_comparison(base, NOW, "KRW-ETH", strategies=("sma20",))
        eth_name = strategy_filename("KRW-ETH", "sma20")
        database = self.db_path.read_bytes()
        other_strategy = strategy_filename("KRW-ETH", "bollinger")
        row = self.row(files={base.name: base.read_bytes(), NAME: database, eth_name: database,
                              other_strategy: database})
        with patch("auto_runner.process_database") as process, patch("auto_runner.publish_account_snapshot") as publish:
            process_snapshot(self.config, row, now=NOW - timedelta(minutes=1),
                             candle_loader=self.loader, cloud_cutoff=NOW)
            process.assert_called_once()
            self.assertEqual(process.call_args.args[0].name, eth_name)
            files = publish.call_args.args[3]
            publish.reset_mock()
            process_snapshot(self.config, self.row(files=files), now=NOW, candle_loader=self.loader, cloud_cutoff=NOW)
        base.write_bytes(publish.call_args.args[3][base.name])
        report = read_cloud_reports(base)[0].report
        self.assertIn("# KRW-ETH 자동매매 전략 수익률 비교", report)
        self.assertNotIn("볼린저", report)

    def test_legacy_cloud_comparison_keeps_its_market_and_can_be_replaced(self):
        base = self.root / "legacy.sqlite3"
        with closing(sqlite3.connect(base)) as db, db:
            db.execute("CREATE TABLE cloud_btc_comparison (id INTEGER PRIMARY KEY, cutoff TEXT, last_check TEXT, report TEXT)")
            db.execute("INSERT INTO cloud_btc_comparison VALUES (1, ?, NULL, 'legacy report')", (NOW.isoformat(),))
        self.assertEqual(read_cloud_reports(base)[0].market, "KRW-BTC")
        self.assertEqual(read_cloud_reports(base)[0].report, "legacy report")
        schedule_cloud_comparison(base, NOW + timedelta(days=1), "KRW-ETH")
        job = read_active_comparisons(base)["KRW-ETH"]
        self.assertEqual(job.market, "KRW-ETH")
        self.assertIsNone(job.report)
        self.assertEqual([report.report for report in read_cloud_reports(base)], ["legacy report"])
        update_cloud_comparison(base, job, NOW + timedelta(days=1), "ETH report")
        reports = read_cloud_reports(base)
        self.assertEqual({entry.market: entry.report for entry in reports},
                         {"KRW-BTC": "legacy report", "KRW-ETH": "ETH report"})

    def test_archive_keeps_every_completion_for_the_same_market(self):
        base = self.root / "paper.sqlite3"
        base.touch()
        for day in range(5):
            cutoff = NOW + timedelta(days=day)
            schedule_cloud_comparison(base, cutoff, started_at=cutoff - timedelta(hours=12))
            update_cloud_comparison(base, read_active_comparisons(base)["KRW-BTC"], cutoff, f"Report {day}")

        cutoff = NOW + timedelta(days=4, hours=2)
        early = cutoff - timedelta(minutes=5)
        schedule_cloud_comparison(base, cutoff, started_at=cutoff - timedelta(hours=1))
        job = read_active_comparisons(base)["KRW-BTC"]
        update_cloud_comparison(base, job, early, "Early report", cutoff=early, ended_early=True)
        update_cloud_comparison(base, job, cutoff, "Retry report", cutoff=cutoff)

        reports = read_cloud_reports(base)
        self.assertEqual([entry.report for entry in reports],
                         ["Early report", "Report 4", "Report 3", "Report 2", "Report 1", "Report 0"])
        self.assertEqual(reports[0].status, "중간 종료")
        self.assertEqual(reports[1].status, "정상 완료")
        self.assertEqual(datetime.fromisoformat(reports[0].cutoff), early)

    def test_early_finish_only_stops_reserved_market_and_uses_reservation_window(self):
        base = self.root / "paper.sqlite3"
        base.touch()
        start = NOW - timedelta(minutes=30)
        schedule_cloud_comparison(base, NOW + timedelta(hours=2), started_at=start)
        schedule_cloud_comparison(base, NOW + timedelta(hours=3), "KRW-ETH", started_at=start)
        eth = self.root / strategy_filename("KRW-ETH", "sma20")
        eth.write_bytes(self.db_path.read_bytes())
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("CREATE TABLE auto_run_log (id INTEGER PRIMARY KEY, time TEXT, side TEXT)")
            db.executemany("INSERT INTO auto_run_log(time, side) VALUES (?, ?)", [
                ((start - timedelta(hours=1)).isoformat(), "활성화"),
                ((start - timedelta(minutes=1)).isoformat(), "HOLD"),
                ((NOW - timedelta(minutes=1)).isoformat(), "HOLD"),
                ((NOW + timedelta(minutes=1)).isoformat(), "HOLD"),
            ])
        finish_cloud_comparison(base, read_active_comparisons(base)["KRW-BTC"], NOW)
        self.assertEqual(set(read_active_comparisons(base)), {"KRW-ETH"})
        job = read_cloud_reports(base)[0]
        self.assertEqual(job.cutoff, NOW.isoformat())
        self.assertIn("2026-01-02 18:30 ~ 2026-01-02 19:00 KST", job.report)
        self.assertIn("| 0 / 0 | 1 |", job.report)
        with closing(sqlite3.connect(self.db_path)) as db, closing(sqlite3.connect(eth)) as other:
            self.assertFalse(auto_enabled(db))
            self.assertTrue(auto_enabled(other))

    def test_worker_finishes_two_markets_independently_with_a_legacy_active_reservation(self):
        base = self.root / "paper.sqlite3"
        with closing(sqlite3.connect(base)) as db, db:
            db.execute("CREATE TABLE cloud_btc_comparison (id INTEGER PRIMARY KEY, cutoff TEXT, last_check TEXT, report TEXT)")
            db.execute("INSERT INTO cloud_btc_comparison VALUES (1, ?, NULL, NULL)", (NOW.isoformat(),))
        eth_cutoff = NOW + timedelta(hours=1)
        schedule_cloud_comparison(base, eth_cutoff, "KRW-ETH", strategies=("sma20",))
        with self.assertRaises(ValueError):
            schedule_cloud_comparison(base, eth_cutoff)
        eth_name = strategy_filename("KRW-ETH", "sma20")
        database = self.db_path.read_bytes()
        files = {base.name: base.read_bytes(), NAME: database, eth_name: database}
        with (patch("auto_runner.process_database") as process,
              patch("auto_runner.publish_account_snapshot") as publish):
            process_snapshot(self.config, self.row(files=files), now=NOW - timedelta(minutes=1),
                             candle_loader=self.loader)
            self.assertEqual([call.args[0].name for call in process.call_args_list], [NAME, eth_name])
            files = publish.call_args.args[3]
            process.reset_mock()
            process_snapshot(self.config, self.row(files=files), now=NOW, candle_loader=self.loader)
            self.assertEqual([call.args[0].name for call in process.call_args_list], [eth_name])
            files = publish.call_args.args[3]
            base.write_bytes(files[base.name])
            self.assertEqual(set(read_active_comparisons(base)), {"KRW-ETH"})
            self.assertEqual([entry.market for entry in read_cloud_reports(base)], ["KRW-BTC"])
            process_snapshot(self.config, self.row(files=files), now=eth_cutoff, candle_loader=self.loader)
        base.write_bytes(publish.call_args.args[3][base.name])
        self.assertFalse(read_active_comparisons(base))
        self.assertEqual([entry.market for entry in read_cloud_reports(base)], ["KRW-ETH", "KRW-BTC"])
