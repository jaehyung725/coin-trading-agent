import hashlib
import io
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError
from uuid import UUID

import streamlit as st
from streamlit.testing.v1 import AppTest

import agent
import supabase_accounts as auth
from auto_runner import process_snapshot
from cloud_comparison import archive_report, read_active_comparisons, read_cloud_reports
from dashboard import account_performance, trade_source
from price_colors import NEGATIVE, POSITIVE, direction_color
from scheduled_comparison import KST

ROOT = Path(__file__).resolve().parents[1]
USER_ID = str(UUID(int=1))
ADMIN_ID = str(UUID(int=2))
USER_EMAIL = "user@example.org"
SETUP_CODE = "local-test-setup-code"


def candles(args, before, *, count=None, seconds=False):
    interval = timedelta(seconds=1) if seconds else timedelta(minutes=args.minutes)
    return [
        agent.Candle(before - interval * (21 - offset), 100 + offset, 101 + offset)
        for offset in range(21)
    ]


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.rows = {}
        self.users = {
            USER_EMAIL: {"id": USER_ID, "email": USER_EMAIL, "app_metadata": {}},
            auth.ADMIN_EMAIL: {"id": ADMIN_ID, "email": auth.ADMIN_EMAIL, "app_metadata": {
                "coin_role": "admin", "must_change_password": True,
                "setup_code_hash": hashlib.sha256(SETUP_CODE.encode()).hexdigest(),
            }},
        }
        self.passwords = {USER_EMAIL: "initial-password", auth.ADMIN_EMAIL: "admin123"}
        self.start_patch = patch.object(auth, "request", self.api)
        self.candles_patch = patch.object(agent, "recent_candles", candles)
        self.start_patch.start()
        self.candles_patch.start()
        self.addCleanup(self.start_patch.stop)
        self.addCleanup(self.candles_patch.stop)
        market_patch = patch("urllib.request.urlopen", side_effect=self.upbit)
        market_patch.start()
        self.addCleanup(market_patch.stop)

    def upbit(self, url, **_):
        markets = (("KRW-BTC", "비트코인", 100_000_000), ("KRW-ETH", "이더리움", 4_000_000))
        if url.endswith("/market/all"):
            rows = [{"market": code, "korean_name": name} for code, name, _ in markets]
        elif "/ticker/all?" in url:
            rows = [{"market": code, "trade_price": price, "acc_trade_price_24h": 1e8, "signed_change_rate": 0.01}
                    for code, _, price in markets]
        else:
            self.fail(f"Unexpected Upbit request {url}")
        return io.BytesIO(json.dumps(rows).encode())

    def api(self, config, path, *, method="GET", data=None, token=None, private=False, **kwargs):
        self.calls.append((method, path))
        if path in ("/auth/v1/signup", "/auth/v1/recover", "/auth/v1/logout?scope=local"):
            return {}
        if path == "/auth/v1/token?grant_type=password":
            email = data["email"]
            if self.passwords.get(email) != data["password"]:
                raise auth.SupabaseError(400)
            return self.session(email)
        if path == "/auth/v1/token?grant_type=refresh_token":
            return self.session(data["refresh_token"])
        if path == "/auth/v1/verify":
            if data.get("type") == "email":
                if data != {"email": USER_EMAIL, "type": "email", "token": "012345"}:
                    raise auth.SupabaseError(403, "otp_expired")
                return self.session(USER_EMAIL)
            if data != {"email": USER_EMAIL, "type": "recovery", "token": "123456"}:
                raise auth.SupabaseError(403)
            return self.session(USER_EMAIL)
        if path == "/auth/v1/resend":
            self.assertEqual(data, {"email": USER_EMAIL, "type": "signup"})
            return {}
        if path == "/auth/v1/user":
            if method == "GET":
                return self.users[token].copy()
            self.passwords[token] = data["password"]
            return self.users[token].copy()
        if path.startswith("/auth/v1/admin/users?"):
            self.assertTrue(private)
            return {"users": list(self.users.values())}
        if path.startswith("/auth/v1/admin/users/"):
            self.assertTrue(private)
            if method == "GET":
                target_id = path.rsplit("/", 1)[1]
                return next(user for user in self.users.values() if user["id"] == target_id)
            if method == "DELETE":
                self.users.pop(USER_EMAIL)
                self.passwords.pop(USER_EMAIL)
                self.rows.pop(USER_ID, None)
                return {}
            self.users[auth.ADMIN_EMAIL]["app_metadata"] = data["app_metadata"]
            self.passwords[auth.ADMIN_EMAIL] = data["password"]
            return self.users[auth.ADMIN_EMAIL].copy()
        if path.startswith("/rest/v1/paper_account_snapshots?"):
            if method == "POST":
                self.rows[data["user_id"]] = {"revision": 1, "snapshot": data["snapshot"]}
                return [{"revision": 1}]
            user_id = path.split("user_id=eq.", 1)[1].split("&", 1)[0]
            row = self.rows.get(user_id)
            if method == "PATCH":
                if row is None or f"revision=eq.{row['revision']}" not in path:
                    return []
                self.rows[user_id] = data
                return [{"revision": data["revision"]}]
            if row and f"revision=neq.{row['revision']}" not in path:
                return [row]
            return []
        self.fail(f"Unexpected request {method} {path}")

    def session(self, email):
        return dict(user=self.users[email].copy(), access_token=email, refresh_token=email, expires_in=3600)

    def app(self):
        app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=25)
        app.secrets["supabase"] = {
            "url": "https://unit-test.example.org", "publishable_key": "sb_publishable_test",
            "secret_key": "sb_secret_test",
        }
        app.run()
        self.addCleanup(lambda: app.session_state["account-directory"].cleanup()
                        if "account-directory" in app.session_state else None)
        self.assertFalse(app.exception)
        return app

    def click(self, app, label):
        next(button for button in app.button if button.label == label).click().run()
        self.assertFalse(app.exception)

    def enter(self, app, **values):
        for label, value in values.items():
            next(field for field in app.text_input if field.label == label).set_value(value)

    def login(self, app, identifier, password):
        app.button(key="header-login").click().run()
        self.enter(app, **{"이메일 또는 관리자 아이디": identifier, "비밀번호": password})
        self.click(app, "로그인")

    def select_mode(self, app, mode):
        next(item for item in app.radio if item.label == "매매 방식").set_value(mode).run()
        self.assertFalse(app.exception)

    def reserve(self, app, *strategies):
        app.multiselect(key="cloud-comparison-strategies").set_value(list(strategies or ("bollinger",))).run()
        self.click(app, "자동매매 예약")

    def auto_progress(self, app):
        directory = Path(app.session_state["account-directory"].name)
        with closing(sqlite3.connect(directory / "paper-auto-KRW-BTC.sqlite3")) as db:
            value, = db.execute("SELECT minute FROM rapid_progress WHERE id=1").fetchone()
        return datetime.fromisoformat(value)

    def auto_sweep(self, app, minute, price, side, *, expect_update=True):
        row = {"user_id": USER_ID, **self.rows[USER_ID]}
        with (patch("rapid_paper.rapid_market", return_value=(minute, price, side, side)) as market,
              patch("auto_runner.publish_account_snapshot") as publish):
            process_snapshot({}, row, now=minute, candle_loader=candles)
        if not expect_update:
            market.assert_not_called()
            if not publish.called:
                return
            old = auth.unpack(row["snapshot"])
            self.assertTrue(all(old[name] == content for name, content in publish.call_args.args[3].items()
                                if name != "paper.sqlite3"))
        _, _, revision, files = publish.call_args.args
        self.rows[USER_ID] = {"revision": revision + 1, "snapshot": auth.pack(files)}
        app.run()
        self.assertFalse(app.exception)

    def test_reload_restores_login_and_refreshes_token_until_logout(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        handle = app.session_state["browser-login"]
        app.session_state["login"]["expires"] = 0

        with patch.object(auth, "_browser_session", return_value=SimpleNamespace(handle=handle)):
            reloaded = self.app()
            self.assertEqual(reloaded.session_state["login"]["user_id"], USER_ID)
            self.assertIn(("POST", "/auth/v1/token?grant_type=refresh_token"), self.calls)
            self.click(reloaded, "로그아웃")
            after_logout = self.app()
            self.assertNotIn("login", after_logout.session_state)

    def test_auth_refresh_outage_keeps_public_market_and_recovers_session(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "수동매매")
        directory = Path(app.session_state["account-directory"].name)
        base = directory / "paper.sqlite3"
        account_before = base.read_bytes()
        app.session_state["login"]["expires"] = 0

        def unavailable_refresh(config, path, **kwargs):
            if path == "/auth/v1/token?grant_type=refresh_token":
                raise auth.SupabaseError()
            self.fail(f"Unexpected account request during authentication outage: {path}")

        with patch.object(auth, "request", side_effect=unavailable_refresh) as request:
            app.run()
            request.assert_called_once()
            self.assertFalse(app.exception)
            self.assertTrue(any("공개 시세만 표시" in item.value for item in app.warning))
            self.assertTrue(any(item.value == "업비트 원화 마켓" for item in app.sidebar.subheader))
            self.assertTrue(app.get("vega_lite_chart"))
            self.assertFalse(any(item.label == "매매 방식" for item in app.radio))
            self.assertFalse(any("모의 매수" in item.label for item in app.button))
            public_dir = Path(app.session_state["public-market-directory"].name)
            self.assertNotEqual(public_dir, directory)
            self.assertEqual(base.read_bytes(), account_before)

        app.button(key="retry-auth").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["login"]["user_id"], USER_ID)
        self.assertEqual(app.radio(key="market-mode").value, "수동매매")
        self.assertFalse(public_dir.exists())

    def test_chart_stays_visible_and_only_selected_mode_controls_are_shown(self):
        app = self.app()
        self.assertFalse(any(item.label == "매매 방식" for item in app.radio))
        self.login(app, USER_EMAIL, "initial-password")
        selector = next(item for item in app.radio if item.label == "매매 방식")
        self.assertEqual(selector.options, ["시세 보기", "수동매매", "자동매매"])
        self.assertEqual(selector.value, "시세 보기")
        guide = next(item.value for item in app.caption if "종목과 주문 조건" in item.value)
        self.assertIn("선택한 전략이 시세를 확인", guide)
        self.assertTrue(app.get("vega_lite_chart"))
        self.assertFalse(any(box.label == "매매 전략 선택" for box in app.selectbox))
        self.assertFalse(any(item.label == "모의매매 유형" for item in app.radio))

        self.select_mode(app, "자동매매")
        chart, controls = [
            column for column in app.get("column")
            if column.get("vega_lite_chart")
            or any(box.label == "매매 전략 선택" for box in column.selectbox)
        ]
        self.assertTrue(chart.get("vega_lite_chart"))
        performance = next(container for container in app.get("container")
                           if container.key == "auto-live-performance")
        self.assertEqual(performance.subheader[0].value, "자동매매 실시간 성과")
        workspace = next(container for container in app.get("container") if container.key == "market-workspace")
        self.assertIs(next(iter(workspace.children.values())), performance)
        self.assertTrue(performance.info)
        self.assertTrue(any(item.value == "과거 수익률 분석" for item in controls.subheader))
        self.assertGreater(chart.weight, controls.weight)
        app.selectbox(key="backtest-strategy").select("rsi14").run()
        self.assertFalse(any(item.label == "모의매매 유형" for item in app.radio))

        self.select_mode(app, "수동매매")
        self.assertTrue(app.get("vega_lite_chart"))
        self.assertTrue(any(item.label == "모의매매 유형" for item in app.radio))
        self.assertFalse(any(box.label == "매매 전략 선택" for box in app.selectbox))

        self.select_mode(app, "자동매매")
        self.assertEqual(app.selectbox(key="backtest-strategy").value, "rsi14")

    def test_guest_can_sign_up_and_restore_first_market_order(self):
        app = self.app()
        self.assertTrue(app.get("vega_lite_chart"))
        self.assertNotIn("현물 매수", [button.label for button in app.button])
        app.button(key="header-signup").click().run()
        visible = list(app)
        notice = next(item for item in app.markdown if "개인정보 처리 안내" in item.value)
        for term in ("이메일과 비밀번호", "Supabase 인증", "계정을 만들고 로그인", "계정을 유지하는 동안 보관",
                     "회원탈퇴", "삭제됩니다"):
            self.assertIn(term, notice.value)
        submit = next(button for button in app.button if button.label == "회원가입")
        self.assertLess(visible.index(notice), visible.index(submit))
        self.assertEqual(self.calls, [])
        self.enter(app, **{"이메일": USER_EMAIL, "비밀번호": "initial-password"})
        self.click(app, "회원가입")
        self.assertTrue(any(USER_EMAIL in item.value for item in app.info))
        self.assertEqual(self.calls, [("POST", "/auth/v1/signup")])
        self.assertNotIn("login", app.session_state)
        self.enter(app, **{"메일로 받은 인증 코드": "012345"})
        self.click(app, "인증하고 가입 완료")
        self.assertIn("회원가입이 완료되었습니다.", [item.value for item in app.success])
        self.assertEqual(app.session_state["login"]["email"], USER_EMAIL)
        self.assertTrue(app.get("vega_lite_chart"))
        self.select_mode(app, "수동매매")
        next(field for field in app.selectbox if field.label == "입력 단위").select("percent").run()
        next(field for field in app.number_input if field.label == "가용 현금 비율 (%)").set_value(10).run()
        self.click(app, "모의 매수 체결")

        handle = app.session_state["browser-login"]
        with patch.object(auth, "_browser_session", return_value=SimpleNamespace(handle=handle)):
            reloaded = self.app()
        self.select_mode(reloaded, "수동매매")
        base = Path(reloaded.session_state["account-directory"].name) / "paper.sqlite3"
        with closing(sqlite3.connect(base)) as db:
            cash, units, trades = db.execute("SELECT cash, units, trades FROM account").fetchone()
            self.assertAlmostEqual(cash, 900_000)
            self.assertGreater(units, 0)
            self.assertEqual(trades, 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)

    def test_signup_handles_invalid_code_and_resend_errors(self):
        app = self.app()
        self.click(app, "회원가입")
        self.enter(app, **{"이메일": USER_EMAIL, "비밀번호": "initial-password"})
        self.click(app, "회원가입")

        for code in ("", "abc123"):
            self.enter(app, **{"메일로 받은 인증 코드": code})
            self.click(app, "인증하고 가입 완료")
            self.assertTrue(any("숫자 코드" in item.value for item in app.warning))
        self.assertEqual(self.calls, [("POST", "/auth/v1/signup")])

        self.enter(app, **{"메일로 받은 인증 코드": "111111"})
        self.click(app, "인증하고 가입 완료")
        self.assertTrue(any("만료" in item.value for item in app.error))
        self.assertNotIn("login", app.session_state)

        self.enter(app, **{"메일로 받은 인증 코드": "012345"})
        with patch.object(auth, "request", side_effect=auth.SupabaseError(503)):
            self.click(app, "인증하고 가입 완료")
        self.assertTrue(any("같은 코드" in item.value for item in app.error))
        self.assertNotIn("login", app.session_state)

        with patch.object(auth, "request", side_effect=auth.SupabaseError(429, "over_email_send_rate_limit")):
            self.click(app, "코드 다시 받기")
        self.assertTrue(any("발송 한도" in item.value for item in app.warning))
        self.click(app, "코드 다시 받기")
        self.assertTrue(any("다시 요청" in item.value for item in app.success))
        self.assertEqual(self.calls[-1], ("POST", "/auth/v1/resend"))
        self.enter(app, **{"메일로 받은 인증 코드": "012345"})
        self.click(app, "인증하고 가입 완료")
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["login"]["email"], USER_EMAIL)

    def test_rule_based_report_discloses_openai_request_before_click(self):
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "fake-test-key", "OPENAI_MODEL": "test-model"}),
              patch("auto_report.response_text", return_value="모의 AI 평가") as api):
            app = self.app()
            self.login(app, USER_EMAIL, "initial-password")
            self.select_mode(app, "자동매매")
            self.reserve(app, "bollinger", "sma20")
            visible = list(app)
            notice = next(item for item in app.caption if "AI 평가를 요청합니다" in item.value)
            for term in ("OpenAI에", "모의매매 성과 집계", "비교 수익률", "최근 판단", "체결 최대 5건"):
                self.assertIn(term, notice.value)
            button = next(button for button in app.button if button.label == "자동매매 보고서 작성")
            self.assertLess(visible.index(notice), visible.index(button))
            api.assert_not_called()
            self.click(app, button.label)
            self.assertEqual(api.call_count, 2)
            for call in api.call_args_list:
                self.assertEqual(call.args[0], "fake-test-key")
                data = json.loads(call.args[1]["input"])
                self.assertTrue({"return_pct", "benchmark_return", "recent_decisions", "notable_trades"} <= data.keys())
                self.assertFalse({"history", "decisions", "trades"} & data.keys())

    def test_guest_login_and_return_to_market(self):
        app = self.app()
        app.button(key="header-login").click().run()
        self.assertIn("이메일 또는 관리자 아이디", [field.label for field in app.text_input])
        self.click(app, "모의매매 화면으로")
        self.assertTrue(app.get("vega_lite_chart"))
        self.assertEqual(self.calls, [])

    def test_market_search_selects_symbol_without_login(self):
        def grid(*, data, **_):
            visible = [row["code"] for row in data["rows"]]
            selected = "KRW-ETH" if visible == ["KRW-ETH"] else data["selected"]
            return SimpleNamespace(selected=selected)

        with patch("market_grid.render_market_grid", side_effect=grid):
            app = self.app()
            next(field for field in app.sidebar.text_input if field.label == "코인 검색").set_value("없는 종목").run()
            self.assertIn("검색 결과가 없습니다.", [item.value for item in app.info])
            next(field for field in app.text_input if field.label == "코인 검색").set_value("이더리움").run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["active-market"], "KRW-ETH")
            self.assertTrue(app.get("vega_lite_chart"))
        self.assertNotIn("login", app.session_state)

    def test_market_list_retries_after_upbit_failure(self):
        st.cache_data.clear()
        self.addCleanup(st.cache_data.clear)
        failures = iter((True, False))

        def upbit(url, **kwargs):
            if "/ticker/all?" in url and next(failures, False):
                raise URLError("mock Upbit connection failure")
            return self.upbit(url, **kwargs)

        with patch("urllib.request.urlopen", side_effect=upbit):
            app = self.app()
            self.assertTrue(any("원화 마켓 시세를 불러오지 못했습니다" in item.value for item in app.sidebar.warning))
            self.assertTrue(app.get("vega_lite_chart"))
            app.button(key="retry-krw-market").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.sidebar.warning)
            self.assertTrue(any("2종목" in item.value for item in app.sidebar.caption))
            self.assertFalse(any(item.key == "retry-krw-market" for item in app.button))

    def test_reservation_can_select_market_before_any_strategy_is_enabled(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        market = app.selectbox(key="cloud-comparison-market")
        self.assertEqual(market.label, "예약할 코인")
        self.assertIn("이더리움 (KRW-ETH)", market.options)
        self.assertTrue(app.button(key="cloud-comparison-reserve").proto.disabled)
        market.select("KRW-ETH").run()
        self.reserve(app, "bollinger", "sma20")
        self.assertEqual(app.session_state["active-market"], "KRW-ETH")
        self.assertTrue(any("예약 종목 KRW-ETH" in caption.value for caption in app.caption))
        self.assertTrue(any("볼린저 밴드, SMA 20" in caption.value for caption in app.caption))

    def test_reserve_two_coins_and_end_only_one_in_the_dashboard(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        self.reserve(app, "bollinger", "sma20")
        self.assertTrue(app.button(key="cloud-comparison-reserve").proto.disabled)
        app.selectbox(key="cloud-comparison-market").select("KRW-ETH").run()
        self.reserve(app, "sma20")
        self.assertTrue(app.button(key="cloud-comparison-stop:KRW-BTC"))
        self.assertTrue(app.button(key="cloud-comparison-stop:KRW-ETH"))
        self.assertTrue(app.button(key="cloud-comparison-reserve").proto.disabled)
        app.button(key="cloud-comparison-stop:KRW-BTC").click().run()
        self.assertFalse(app.exception)
        base = Path(app.session_state["account-directory"].name) / "paper.sqlite3"
        self.assertEqual(set(read_active_comparisons(base)), {"KRW-ETH"})
        self.assertEqual([(report.market, report.status) for report in read_cloud_reports(base)],
                         [("KRW-BTC", "중간 종료")])
        self.assertTrue(app.button(key="cloud-comparison-stop:KRW-ETH"))

    def test_failed_archive_leaves_other_report_available_until_worker_recovers(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        self.reserve(app)
        app.selectbox(key="cloud-comparison-market").select("KRW-ETH").run()
        self.reserve(app, "sma20")

        directory = Path(app.session_state["account-directory"].name)
        base = directory / "paper.sqlite3"
        cutoff = datetime.now(KST).replace(second=0, microsecond=0) - timedelta(minutes=10)
        last_check = cutoff - timedelta(minutes=5)
        with closing(sqlite3.connect(base)) as db, db:
            db.execute("UPDATE cloud_comparison_jobs SET cutoff=?, started_at=?, last_check=?",
                       (cutoff.isoformat(), (cutoff - timedelta(hours=1)).isoformat(), last_check.isoformat()))
        row = self.rows[USER_ID]
        files = auth.unpack(row["snapshot"])
        row["snapshot"] = auth.pack({**files, base.name: base.read_bytes()})

        def fail_btc_archive(db, job, *args):
            if job.market == "KRW-BTC":
                raise sqlite3.OperationalError("injected archive failure")
            return archive_report(db, job, *args)

        def unexpected_candle_request(*args, **kwargs):
            self.fail("Expired reservations must not request candles for new trades")

        def sweep():
            process_snapshot({}, {"user_id": USER_ID, **self.rows[USER_ID]},
                             now=datetime.now(KST), candle_loader=unexpected_candle_request)

        with patch("cloud_comparison.archive_report", side_effect=fail_btc_archive):
            sweep()
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(any("보고서 저장이 지연" in warning.value for warning in app.warning))
        self.assertIn(f"KRW-BTC 작업 프로세스 마지막 확인 · {last_check:%m-%d %H:%M:%S} KST",
                      [item.value for item in app.caption])
        self.assertEqual(set(read_active_comparisons(base)), {"KRW-BTC"})
        self.assertEqual([(report.market, report.ended_at) for report in read_cloud_reports(base)], [("KRW-ETH", cutoff)])
        self.assertTrue(any(button.label == "보고서 다운로드" for button in app.get("download_button")))

        revision = self.rows[USER_ID]["revision"]
        sweep()
        self.assertEqual(self.rows[USER_ID]["revision"], revision + 1)
        sweep()
        self.assertEqual(self.rows[USER_ID]["revision"], revision + 1)
        app.run()
        self.assertFalse(app.exception)
        self.assertFalse(read_active_comparisons(base))
        self.assertCountEqual([(report.market, report.ended_at) for report in read_cloud_reports(base)],
                              [("KRW-BTC", cutoff), ("KRW-ETH", cutoff)])

    def test_manual_tabs_keep_order_cancellation_and_cash_controls_working(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "수동매매")
        self.click(app, "내 계정")
        self.assertIn("내 계정", [heading.value for heading in app.subheader])
        self.click(app, "시세·매매로 돌아가기")
        self.assertEqual(next(item.value for item in app.radio if item.label == "매매 방식"), "수동매매")
        self.assertTrue({"계좌 관리", "체결 내역", "수익률"}.issubset(tab.label for tab in app.tabs))

        next(item for item in app.radio if item.label == "주문 방식").set_value("지정가").run()
        next(field for field in app.number_input if field.label == "지정가 (KRW)").set_value(50).run()
        next(field for field in app.number_input if field.label == "BTC 수량").set_value(1.0).run()
        self.click(app, "모의 매수 지정가 등록")
        self.click(app, "취소")
        directory = Path(app.session_state["account-directory"].name)
        with closing(sqlite3.connect(directory / "paper.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT status FROM limit_orders").fetchone()[0], "CANCELED")

        with patch("amount_input.amount_input", return_value=800_000):
            app.run()
            self.click(app, "전체 가용 현금 변경")
        with closing(sqlite3.connect(directory / "paper.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT cash FROM account").fetchone()[0], 800_000)

    def test_recovery_login_and_delete(self):
        app = self.app()
        app.button(key="header-login").click().run()
        self.click(app, "비밀번호 찾기")
        self.enter(app, **{"가입한 이메일": USER_EMAIL})
        self.click(app, "재설정 코드 받기")
        self.enter(app, **{"메일로 받은 재설정 코드": "123456", "새 비밀번호": "replacement-password",
                           "새 비밀번호 확인": "replacement-password"})
        self.click(app, "비밀번호 재설정")
        self.assertTrue(any("비밀번호가 변경" in item.value for item in app.success))
        self.enter(app, **{"이메일 또는 관리자 아이디": USER_EMAIL, "비밀번호": "replacement-password"})
        self.click(app, "로그인")
        self.assertIn(USER_ID, self.rows)
        self.click(app, "내 계정")
        self.enter(app, **{"본인 확인용 비밀번호": "replacement-password"})
        app.checkbox[0].check()
        self.click(app, "회원탈퇴")
        self.assertNotIn(USER_ID, self.rows)
        self.assertTrue(any("회원탈퇴가 완료" in item.value for item in app.success))

    def test_admin_must_change_initial_password(self):
        app = self.app()
        self.login(app, "admin", "admin123")
        self.assertTrue(any("초기 비밀번호" in item.value for item in app.warning))
        self.assertNotIn(ADMIN_ID, self.rows)
        self.enter(app, **{"관리자 초기 설정 코드": "incorrect", "현재 비밀번호": "admin123",
                           "새 비밀번호": "replacement-admin", "새 비밀번호 확인": "replacement-admin"})
        self.click(app, "비밀번호 변경")
        self.assertTrue(any("초기 설정 코드" in item.value for item in app.error))
        self.enter(app, **{"관리자 초기 설정 코드": SETUP_CODE, "현재 비밀번호": "admin123",
                           "새 비밀번호": "replacement-admin", "새 비밀번호 확인": "replacement-admin"})
        self.click(app, "비밀번호 변경")
        self.enter(app, **{"이메일 또는 관리자 아이디": "admin", "비밀번호": "replacement-admin"})
        self.click(app, "로그인")
        self.assertIn(ADMIN_ID, self.rows)
        self.assertFalse(self.users[auth.ADMIN_EMAIL]["app_metadata"]["must_change_password"])

    def test_market_order_survives_logout(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "수동매매")
        unit = next(field for field in app.selectbox if field.label == "입력 단위")
        unit.select("percent").run()
        size = next(field for field in app.number_input if field.label == "가용 현금 비율 (%)")
        size.set_value(10).run()
        self.click(app, "모의 매수 체결")
        self.click(app, "로그아웃")
        self.login(app, USER_EMAIL, "initial-password")
        directory = Path(app.session_state["account-directory"].name)
        connection = sqlite3.connect(directory / "paper.sqlite3")
        self.addCleanup(connection.close)
        cash, units = connection.execute("select cash, units from account").fetchone()
        self.assertLess(cash, 1_000_000)
        self.assertGreater(units, 0)
        self.assertEqual(connection.execute("select count(*) from fills").fetchone()[0], 1)

    def test_manual_and_auto_accounts_are_isolated(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        self.reserve(app)
        chart_snapshot = app.session_state["market-chart-snapshot"]
        self.auto_sweep(app, self.auto_progress(app) + timedelta(minutes=1), 123.45, "long")
        self.assertEqual(app.session_state["market-chart-snapshot"]["sampled_at"], chart_snapshot["sampled_at"])
        self.assertEqual(app.session_state["market-chart-snapshot"]["executions"], [])
        performance = next(container for container in app.get("container")
                           if container.key == "auto-live-performance")
        self.assertTrue(any(metric.label == "평가자산" for metric in performance.metric))
        self.assertTrue(any(button.label == "자동매매 보고서 작성" for button in performance.button))
        self.assertTrue(any("마지막 자동매매 판단" in item.value for item in performance.markdown))
        directory = Path(app.session_state["account-directory"].name)
        manual_path = directory / "paper.sqlite3"
        auto_path = directory / "paper-auto-KRW-BTC.sqlite3"
        with closing(sqlite3.connect(auto_path)) as db:
            auto_balance = db.execute("SELECT cash, units FROM account").fetchone()
            entry, source = db.execute("SELECT entry, source FROM leverage_positions").fetchone()
            self.assertEqual(source, "auto")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM returns_by_hour").fetchone()[0], 1)
        self.assertLess(auto_balance[0], 1_000_000)
        self.assertEqual(auto_balance[1], 0)
        app.session_state["market-chart-snapshot"] = {**chart_snapshot, "sampled_at": chart_snapshot["sampled_at"] - 15}
        app.run()
        self.assertFalse(app.exception)
        chart = next(container for container in app.get("container") if container.key == "market-chart-host")
        spec = json.loads(chart.get("vega_lite_chart")[0].proto.spec)
        price_layers = spec["vconcat"][0]["layer"]
        self.assertTrue(any(layer.get("encoding", {}).get("shape", {}).get("scale", {}).get("domain") == ["롱 진입"]
                            for layer in price_layers))
        self.assertTrue(any(layer.get("encoding", {}).get("text", {}).get("field") == "체결가"
                            for layer in price_layers))
        chart_column = next(column for column in app.get("column") if chart in column.get("container"))
        self.assertEqual([tab.label for tab in chart_column.tabs],
                         ["선택 전략 판단·체결 내역", "선택 전략 누적 수익률"])
        self.select_mode(app, "수동매매")
        self.assertEqual(sum(metric.value == "1,000,000.00 KRW" for metric in app.metric
                             if metric.label == "가용 현금"), 1)

        unit = next(field for field in app.selectbox if field.label == "입력 단위")
        unit.select("percent").run()
        next(field for field in app.number_input if field.label == "가용 현금 비율 (%)").set_value(10).run()
        self.click(app, "모의 매수 체결")
        with closing(sqlite3.connect(manual_path)) as db:
            self.assertEqual(db.execute("SELECT source FROM fills").fetchall(), [("manual",)])

        agent.adjust_portfolio_cash(directory, manual_path, 700_000)
        with closing(sqlite3.connect(auto_path)) as db:
            self.assertEqual(db.execute("SELECT cash, units FROM account").fetchone(), auto_balance)
        # The snapshot loaded after logout keeps the two fill histories separate.
        self.click(app, "로그아웃")
        self.login(app, USER_EMAIL, "initial-password")
        restored = Path(app.session_state["account-directory"].name)
        with closing(sqlite3.connect(restored / manual_path.name)) as db:
            self.assertEqual(db.execute("SELECT source FROM fills").fetchall(), [("manual",)])
        with closing(sqlite3.connect(restored / auto_path.name)) as db:
            self.assertEqual(db.execute("SELECT entry, source FROM leverage_positions").fetchall(), [(entry, "auto")])

    def test_funding_is_excluded_and_legacy_fills_stay_unclassified(self):
        self.assertEqual(account_performance(1_250_000, 1_000_000, 200_000), (50_000, 5.0))
        self.assertEqual(account_performance(750_000, 1_000_000, -200_000), (-50_000, -5.0))
        self.assertEqual(trade_source({"side": "BUY"}), "미분류")
        self.assertEqual(trade_source({"source": None}), "미분류")

    def test_auto_strategy_and_backtest_are_separate_from_chart_overlays(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")

        def history(args, before, *, count=None, seconds=False):
            if count == 200 and args.minutes == 60:
                return [
                    agent.Candle(before - timedelta(hours=220 - index), price, price)
                    for index, price in enumerate([100] * 195 + [90, 100, 110, 120, 80])
                ]
            return candles(args, before, count=count, seconds=seconds)

        app.selectbox(key="backtest-strategy").select("sma20").run()
        self.assertEqual(next(box for box in app.multiselect if box.label == "차트 지표").value, [])
        with patch.object(agent, "recent_candles", side_effect=history):
            self.click(app, "과거 시세로 검증하기")
            self.assertTrue(any(metric.label == "최종 평가액" for metric in app.metric))
            backtest = next(item for item in app.expander if item.label == "과거 차트로 수익률 계산해 보기")
            self.assertTrue(any("과거에 거래했다면 수익률" in item.value for item in backtest.caption))
            self.assertTrue(any("현물 · 진입당 가용 현금 20%" in item.value for item in backtest.caption))
            self.assertTrue(any("비용 반영 후 최종 평가액" in item.value and "줄었습니다" in item.value
                                for item in backtest.markdown))
            self.assertTrue(any("마지막 봉의 종가" in item.value for item in backtest.markdown))
            next(item for item in app.select_slider if item.label == "레버리지").set_value(7).run()
            next(item for item in app.select_slider if item.label == "가용 현금 사용 비율").set_value(30).run()
            self.assertFalse(any(metric.label == "최종 평가액" for metric in app.metric))
            self.click(app, "과거 시세로 검증하기")
            backtest = next(item for item in app.expander if item.label == "과거 차트로 수익률 계산해 보기")
            self.assertTrue(any("레버리지 7배 롱 · 진입당 가용 현금 30%" in item.value for item in backtest.caption))
            self.assertTrue(any(metric.label == "최종 평가액" for metric in backtest.metric))
        directory = Path(app.session_state["account-directory"].name)
        self.assertFalse((directory / "paper-auto-KRW-BTC-sma20-v1.sqlite3").is_file())
        self.assertTrue(app.button(key="cloud-comparison-reserve").proto.disabled)

    def test_short_order_screen_places_and_closes_position(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "수동매매")

        def market_data(args, before, *, count=None, seconds=False):
            if seconds:
                return [agent.Candle(before - timedelta(seconds=1), 100, 100)]
            return candles(args, before, count=count, seconds=seconds)

        with patch("amount_input.amount_input", return_value=20_000), patch.object(
                agent, "recent_candles", side_effect=market_data):
            next(item for item in app.radio if item.label == "모의매매 유형").set_value("레버리지 숏").run()
            self.click(app, "모의 숏 진입")
            self.assertTrue(any(metric.label == "모의 청산가" for metric in app.metric))
            self.click(app, "모의 숏 종료")
        directory = Path(app.session_state["account-directory"].name)
        with closing(sqlite3.connect(directory / "paper.sqlite3")) as db:
            side, status, pnl = db.execute("SELECT side, status, pnl FROM leverage_positions").fetchone()
        self.assertEqual((side, status), ("short", "숏 종료"))
        self.assertLess(pnl, 0)

    def test_schedule_start_and_stop_persist_across_login(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        slider = next(item for item in app.select_slider if item.label == "레버리지")
        self.assertEqual(slider.value, 0)
        self.assertEqual(slider.options, ["현물", *(f"{n}배" for n in range(1, 21))])
        app.multiselect(key="cloud-comparison-strategies").set_value(["bollinger"]).run()
        leverage = app.select_slider(key="cloud-comparison-leverage")
        self.assertEqual(leverage.value, 2)
        self.assertEqual(leverage.options, [f"{n}배" for n in range(1, 21)])
        leverage.set_value(7).run()
        allocation = app.select_slider(key="cloud-comparison-cash-percent")
        self.assertEqual(allocation.value, 20)
        self.assertEqual(allocation.options, [f"{n}%" for n in range(10, 101, 10)])
        allocation.set_value(30).run()
        end_date = app.date_input(key="cloud-comparison-end-date").value
        end_time = app.time_input(key="cloud-comparison-end-time").value
        self.assertIn(f"예약 조건 · KRW-BTC · {end_date:%Y-%m-%d} {end_time:%H:%M} KST · 볼린저 밴드",
                      [item.value for item in app.caption])
        self.assertIn("규칙 기반 전략 · 7배 · 가용 현금 30%", [item.value for item in app.caption])
        self.click(app, "자동매매 예약")
        self.auto_sweep(app, self.auto_progress(app) + timedelta(minutes=1), 100, "short")
        directory = Path(app.session_state["account-directory"].name)
        with closing(sqlite3.connect(directory / "paper-auto-KRW-BTC.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT side, source, leverage FROM leverage_positions").fetchall(), [("short", "auto", 7)])
            self.assertAlmostEqual(db.execute("SELECT cash FROM account").fetchone()[0], 700_000)
        self.click(app, "로그아웃")
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        self.assertTrue(app.button(key="cloud-comparison-reserve").proto.disabled)
        self.click(app, "지금 예약 종료하고 보고서 받기")
        self.assertFalse(next(item for item in app.select_slider if item.label == "레버리지").proto.disabled)
        self.click(app, "로그아웃")
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        self.assertTrue(any(item.value == "비교 보고서가 준비됐습니다." for item in app.success))
        self.assertFalse(any(button.label == "지금 예약 종료하고 보고서 받기" for button in app.button))

    def test_strategy_account_reset_clears_only_selected_account_and_keeps_reports(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        self.reserve(app, "bollinger", "sma20")
        reset_key = "reset-auto-account:paper-auto-KRW-BTC.sqlite3"
        self.assertFalse(any(button.key == reset_key for button in app.button))
        self.auto_sweep(app, self.auto_progress(app) + timedelta(minutes=1), 100, "long")
        self.click(app, "지금 예약 종료하고 보고서 받기")

        root = Path(app.session_state["account-directory"].name)
        base = root / "paper.sqlite3"
        selected = root / "paper-auto-KRW-BTC.sqlite3"
        other = root / "paper-auto-KRW-BTC-sma20-v1.sqlite3"
        archive = read_cloud_reports(base)
        self.assertEqual(len(archive), 1)
        sibling_data = other.read_bytes()
        with closing(sqlite3.connect(selected)) as db:
            self.assertLess(db.execute("SELECT cash FROM account").fetchone()[0], 1_000_000)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM leverage_positions").fetchone()[0], 1)

        self.assertTrue(app.button(key=reset_key).proto.disabled)
        confirm_key = "reset-auto-account-confirm:paper-auto-KRW-BTC.sqlite3"
        app.checkbox(key=confirm_key).check().run()
        self.click(app, "100만 원으로 초기화")
        self.assertTrue(app.button(key=reset_key).proto.disabled)
        with closing(sqlite3.connect(selected)) as db:
            self.assertEqual(db.execute("SELECT cash, units, trades FROM account").fetchone(), (1_000_000, 0, 0))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)
            tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertFalse({"leverage_positions", "auto_run_log", "auto_schedule"} & tables)
            self.assertEqual(db.execute("SELECT return_pct FROM returns_by_hour").fetchall(), [(0.0,)])
        self.assertEqual(other.read_bytes(), sibling_data)
        self.assertEqual(read_cloud_reports(base), archive)

    def test_bulk_reset_clears_all_strategies_for_selected_coin(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        app.selectbox(key="cloud-comparison-market").select("KRW-ETH").run()
        self.reserve(app, "bollinger")
        self.click(app, "지금 예약 종료하고 보고서 받기")
        app.selectbox(key="cloud-comparison-market").select("KRW-BTC").run()
        self.reserve(app, "bollinger", "sma20")
        self.auto_sweep(app, self.auto_progress(app) + timedelta(minutes=1), 100, "long")
        app.radio(key="reset-auto-scope:KRW-BTC").set_value("이 코인의 모든 전략").run()
        reset_key = "reset-auto-account:all:KRW-BTC"
        self.assertFalse(any(button.key == reset_key for button in app.button))
        self.click(app, "지금 예약 종료하고 보고서 받기")

        root = Path(app.session_state["account-directory"].name)
        base = root / "paper.sqlite3"
        eth_path = root / "paper-auto-KRW-ETH.sqlite3"
        eth_before = eth_path.read_bytes()
        reports_before = read_cloud_reports(base)
        self.assertEqual(len(reports_before), 2)
        self.assertTrue(app.button(key=reset_key).proto.disabled)
        app.checkbox(key="reset-auto-account-confirm:all:KRW-BTC").check().run()
        self.click(app, "모든 전략을 100만 원으로 초기화")
        self.assertTrue(app.button(key=reset_key).proto.disabled)
        for filename in ("paper-auto-KRW-BTC.sqlite3", "paper-auto-KRW-BTC-sma20-v1.sqlite3"):
            with closing(sqlite3.connect(root / filename)) as db:
                self.assertEqual(db.execute("SELECT cash, units, trades FROM account").fetchone(), (1_000_000, 0, 0))
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='leverage_positions'").fetchone())
        self.assertEqual(eth_path.read_bytes(), eth_before)
        self.assertEqual(read_cloud_reports(base), reports_before)

    def test_restart_records_status_and_worker_fill_appears_in_combined_history(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        with patch("rapid_paper.rapid_market") as market:
            self.reserve(app)
            market.assert_not_called()

        history = next(tab for tab in app.tabs if tab.label == "선택 전략 판단·체결 내역")
        self.assertEqual(history.dataframe[0].value["판단"].tolist(), ["활성화"])
        self.assertFalse(history.expander)
        activated = self.auto_progress(app)
        self.auto_sweep(app, activated, 100, "long", expect_update=False)
        self.auto_sweep(app, activated + timedelta(minutes=1), 100, "long")

        self.click(app, "지금 예약 종료하고 보고서 받기")
        self.reserve(app)
        history = next(tab for tab in app.tabs if tab.label == "선택 전략 판단·체결 내역")
        self.assertEqual(history.dataframe[0].value["판단"].tolist(), ["활성화", "롱 진입", "활성화"])
        resumed = self.auto_progress(app)
        self.auto_sweep(app, resumed, 103, "long", expect_update=False)
        self.auto_sweep(app, resumed + timedelta(minutes=1), 103, "long")

        history = next(tab for tab in app.tabs if tab.label == "선택 전략 판단·체결 내역")
        self.assertEqual(history.dataframe[0].value["판단"].tolist(), ["롱 종료", "활성화", "롱 진입", "활성화"])
        details = next(expander for expander in history.expander if expander.label == "체결 상세")
        self.assertEqual(details.dataframe[0].value["구분"].tolist(), ["롱 종료", "롱 진입"])

    def test_llm_strategy_uses_server_configuration_and_activates_without_request(self):
        with patch("llm_strategy.openai_settings", return_value=("", "gpt-4.1-mini")) as config:
            app = self.app()
            self.login(app, USER_EMAIL, "initial-password")
            self.select_mode(app, "자동매매")
            strategy = app.multiselect(key="cloud-comparison-strategies")
            self.assertIn("완전 자동 매매 (AI 에이전트)", strategy.options)
            strategy.set_value(["llm"]).run()
            self.assertFalse(any(slider.label.startswith("예약") for slider in app.select_slider))
            self.assertTrue(app.button(key="cloud-comparison-reserve").proto.disabled)
            config.return_value = ("fake-test-key", "gpt-4.1-mini")
            with patch("llm_strategy.urlopen") as api:
                app.run()
                self.click(app, "자동매매 예약")
                api.assert_not_called()
            self.assertNotIn("완전 자동 매매 (AI 에이전트)", app.selectbox(key="backtest-strategy").options)
            history = next(tab for tab in app.tabs if tab.label == "선택 전략 판단·체결 내역")
            self.assertEqual(history.dataframe[0].value["판단"].tolist(), ["활성화"])

            with (patch("auto_report.openai_settings", return_value=("fake-test-key", "test-model")),
                  patch("auto_report.response_text", return_value="아직 종료된 거래가 없습니다.") as api):
                self.click(app, "AI 자동매매 보고서 작성")
                app.run()
                api.assert_called_once()
                payload = api.call_args.args[1]
                report_input = json.loads(payload["input"])
                self.assertEqual(report_input["decision_counts"], {"활성화": 1})
                self.assertFalse(payload["store"])
            report = next(item for item in app.expander if item.label == "AI 자동매매 보고서")
            self.assertTrue(any("평가자산" in table.value["지표"].tolist()
                                for table in report.dataframe if "지표" in table.value))
            self.assertTrue(any(item.value == "아직 종료된 거래가 없습니다." for item in report.text))
            self.assertEqual(report.get("download_button")[0].proto.label, "전체 전략 보고서 다운로드 (.html)")
            with patch("auto_report.openai_settings", return_value=("", "test-model")):
                self.click(app, "AI 자동매매 보고서 작성")
            report = next(item for item in app.expander if item.label == "AI 자동매매 보고서")
            self.assertTrue(report.dataframe)
            self.assertTrue(any("OpenAI API 키" in item.value for item in report.info))

    def test_live_report_download_includes_all_market_strategies(self):
        app = self.app()
        self.login(app, USER_EMAIL, "initial-password")
        self.select_mode(app, "자동매매")
        self.reserve(app, "bollinger", "sma20")
        with patch("auto_report.openai_settings", return_value=("", "test-model")):
            self.click(app, "자동매매 보고서 작성")
        market, reports, html, filename = app.session_state["latest-auto-report"]
        self.assertEqual(market, "KRW-BTC")
        self.assertEqual(set(reports), {"bollinger", "sma20"})
        self.assertIn("KRW-BTC_전체전략_자동매매_", filename)
        self.assertTrue(filename.endswith(".html"))
        self.assertIn("<h2>볼린저 밴드</h2>", html)
        self.assertIn("<h2>SMA 20</h2>", html)
        self.assertEqual(html.count("전체 판단 1건"), 2)
        app.selectbox(key="performance-strategy:KRW-BTC").select("sma20").run()
        self.assertEqual(app.session_state["latest-auto-report"][3], filename)

    def test_admin_can_delete_general_member_with_exact_confirmation(self):
        ordinary_app = self.app()
        self.login(ordinary_app, USER_EMAIL, "initial-password")
        self.assertNotIn("회원 관리", [button.label for button in ordinary_app.button])
        self.assertIn(USER_ID, self.rows)
        self.users[auth.ADMIN_EMAIL]["app_metadata"]["must_change_password"] = False
        app = self.app()
        self.login(app, "admin", "admin123")
        self.click(app, "회원 관리")
        selector = next(box for box in app.selectbox if box.label == "삭제할 일반 회원")
        self.assertEqual(selector.options, [USER_EMAIL])
        selector.select(USER_ID).run()
        self.enter(app, **{"삭제할 회원 이메일 확인": "other@example.org"})
        self.click(app, "일반 회원 삭제")
        self.assertIn(USER_EMAIL, self.users)
        self.enter(app, **{"삭제할 회원 이메일 확인": USER_EMAIL})
        self.click(app, "일반 회원 삭제")
        self.assertNotIn(USER_EMAIL, self.users)
        self.assertNotIn(USER_ID, self.rows)
        self.assertIn(auth.ADMIN_EMAIL, self.users)
        self.assertTrue(any("회원을 삭제했습니다" in item.value for item in app.success))

    def test_delete_member_checks_current_admin_role_and_protects_admin_target(self):
        login = {
            "role": "admin", "must_change_password": False, "user_id": ADMIN_ID,
            "access_token": auth.ADMIN_EMAIL,
        }
        with self.assertRaises(auth.SupabaseError):
            auth.delete_member({}, login, USER_ID, USER_EMAIL)
        self.users[auth.ADMIN_EMAIL]["app_metadata"]["must_change_password"] = False
        with self.assertRaises(auth.SupabaseError):
            auth.delete_member({}, login, ADMIN_ID, auth.ADMIN_EMAIL)
        self.users[auth.ADMIN_EMAIL]["app_metadata"].pop("coin_role")
        with self.assertRaises(auth.SupabaseError):
            auth.delete_member({}, login, USER_ID, USER_EMAIL)
        self.assertFalse(any(method == "DELETE" for method, _ in self.calls))

    def test_signed_colors(self):
        self.assertEqual(direction_color(0.01), POSITIVE)
        self.assertEqual(direction_color(-0.01), NEGATIVE)
        self.assertIsNone(direction_color(0))
