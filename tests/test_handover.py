"""平洲站交班统计测试。

覆盖题目中的每一条硬性要求：

* 10001/10000 次指引、各 1 张已入账回执时，精确报出新版相对旧版的
  微小高低差（浮点/舍入不得把变化抹成零），相对误差 <= 1%；
* 只有精确相等才报持平；
* 拒领笔数与已入账回执逐张相符；
* 四个柜台并发读取两万多条指引，最慢一次 <= 400ms；
* 旧版待补登回执确认后计入旧指引，去向由新版翻为旧版；
* 断线重试（同键/异键/并发）不重复计入拒领；
* 同一次交班的笔数与占比变化来自同一快照；
* CLI 与 HTTP 入口、角色权限、端到端流程。
"""

import http.client
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from threading import Barrier, Event, Lock, Thread

from app import handover
from app.access import Actor
from app.http_api import create_server
from app.handover import PENDING_OLD_RECEIPT_ID
from tests.support import CatalogCase, EDITOR, PUBLISHER, VIEWER

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_RECEIPT = REPO_ROOT / "examples" / "handover-old-receipt.json"

VIEW_TOKEN = "fixture-handover-viewer-0000000001"
EDIT_TOKEN = "fixture-handover-editor-000000002"
PUBLISH_TOKEN = "fixture-handover-publisher-0000003"


def relative_error(actual, expected):
    if expected == 0:
        return abs(actual)
    return abs(actual - expected) / abs(expected)


class HandoverReportTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.catalog.handover_seed(PUBLISHER)

    def test_narrative_counts_match_booked_receipts(self):
        report = self.catalog.handover_report(VIEWER)
        old, new = report["versions"]["old"], report["versions"]["new"]
        self.assertEqual((old["issued"], old["refusals"]), (10001, 1))
        self.assertEqual((new["issued"], new["refusals"]), (10000, 1))
        self.assertEqual(report["counts"]["old"],
                         {"issued": 10001, "refusals": 1,
                          "issued_count": 10001, "refusal_count": 1})
        # 笔数必须与已入账回执逐张相符
        old_receipts = self.catalog.handover_receipts(PUBLISHER, "old")["receipts"]
        new_receipts = self.catalog.handover_receipts(PUBLISHER, "new")["receipts"]
        self.assertEqual(len(old_receipts), old["refusals"])
        self.assertEqual(len(new_receipts), new["refusals"])
        self.assertTrue(all(r["status"] == "confirmed" for r in old_receipts + new_receipts))

    def test_micro_difference_is_reported_not_zero_within_one_percent(self):
        report = self.catalog.handover_report(VIEWER)
        cmp = report["comparison"]
        # 旧 1/10001 < 新 1/10000：柜台用 round(rate, 6) 会把两者都舍入成
        # 0.0001，从而“变化为零”；精确比较必须判为新版更高。
        self.assertEqual(cmp["direction"], "new_higher")
        self.assertFalse(cmp["equal"])
        self.assertEqual(cmp["verdict"], "new")
        self.assertEqual(report["decision"]["mobile_post_to"], "new")

        self.assertEqual(cmp["rate_difference_exact"],
                         {"numerator": 1, "denominator": 100010000})
        expected_delta = Fraction(1, 10000) - Fraction(1, 10001)
        self.assertEqual(expected_delta, Fraction(1, 100010000))
        self.assertLess(relative_error(cmp["rate_difference"], float(expected_delta)), 1e-12)

        # 相对变化 = (新-旧)/旧 = 1/10000 = 0.01%
        self.assertEqual(cmp["relative_change_exact"], {"numerator": 1, "denominator": 10000})
        self.assertLess(relative_error(cmp["relative_change"], 1 / 10000), 1e-12)
        self.assertLess(relative_error(cmp["relative_change_percent"], 0.01), 1e-12)
        # 题目允许的相对误差上限是 1%
        self.assertLessEqual(relative_error(cmp["magnitude"], 1 / 10000), 0.01)

        # 展示字符串也必须保留非零量级，不能出现“0.000000%”式归零
        self.assertIn("0.010000000000%", cmp["headline"])
        self.assertNotIn("持平", cmp["headline"])

    def test_report_counts_and_change_come_from_one_snapshot(self):
        report = self.catalog.handover_report(VIEWER)
        snapshot = report["snapshot"]
        self.assertTrue(snapshot["same_instant"])
        self.assertEqual(snapshot["mode"], "single_sqlite_read_transaction")
        # 报告内的比较值必须能由报告内同一组笔数精确复算
        old_n, old_d = report["old"]["refusals"], report["old"]["issued"]
        new_n, new_d = report["new"]["refusals"], report["new"]["issued"]
        exact = handover.compare_versions(old_n, old_d, new_n, new_d)["comparison"]
        self.assertEqual(exact["direction"], report["comparison"]["direction"])
        self.assertEqual(exact["relative_change_exact"],
                         report["comparison"]["relative_change_exact"])
        self.assertEqual(exact["rate_difference_exact"],
                         report["comparison"]["rate_difference_exact"])

    def test_exact_equality_is_reported_tie_and_unequal_micro_rates_are_not(self):
        tie = handover.compare_versions(1, 2, 2, 4)
        self.assertEqual(tie["comparison"]["direction"], "equal")
        self.assertTrue(tie["comparison"]["equal"])
        self.assertIsNone(handover.decision_for(tie)["mobile_post_to"])

        micro = handover.compare_versions(1, 10001, 1, 10000)
        self.assertEqual(micro["comparison"]["direction"], "new_higher")

        flipped = handover.compare_versions(2, 10001, 1, 10000)
        self.assertEqual(flipped["comparison"]["direction"], "new_lower")
        self.assertEqual(handover.decision_for(flipped)["mobile_post_to"], "old")

        # 端到端：另一库中两版率恰好相等（1/100 与 2/200）
        other = handover.HandoverService(str(Path(self.database).parent / "tie.sqlite3"))
        with other.store.transaction(write=True) as db:
            handover.install_scenario(db, old_issued=100, new_issued=200,
                                      old_refusals=1, new_refusals=2, id_prefix="TIE")
        report = other.report(VIEWER)
        self.assertEqual(report["comparison"]["direction"], "equal")
        self.assertEqual(report["decision"]["mobile_post_to"], None)

    def test_empty_ledger_is_unknown_without_crash(self):
        empty = handover.HandoverService(str(Path(self.database).parent / "empty.sqlite3"))
        report = empty.report(VIEWER)
        self.assertEqual(report["comparison"]["direction"], "unknown")
        self.assertIsNone(report["comparison"]["verdict"])
        self.assertIsNone(report["decision"]["mobile_post_to"])
        self.assertIsNone(report["old"]["rate"])
        self.assertIsNone(report["new"]["rate"])


class SupplementAndIdempotencyTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.catalog.handover_seed(PUBLISHER)
        self.payload = json.loads(EXAMPLE_RECEIPT.read_text(encoding="utf-8"))

    def test_confirmed_supplement_old_receipt_flips_dispatch(self):
        first = self.catalog.handover_register(EDITOR, self.payload, "old-receipt-0002")
        self.assertTrue(first["recorded"])
        self.assertEqual(first["action"], "registered")

        report = self.catalog.handover_report(VIEWER)
        self.assertEqual(report["counts"]["old"]["refusals"], 2)
        self.assertEqual(report["counts"]["new"]["refusals"], 1)
        cmp = report["comparison"]
        # 补登后旧 2/10001 ≈ 0.00019998 > 新 1/10000 = 0.0001
        self.assertEqual(cmp["direction"], "new_lower")
        self.assertEqual(cmp["verdict"], "old")
        self.assertEqual(report["decision"]["mobile_post_to"], "old")
        # (新-旧)/旧 = (1/10000 - 2/10001) / (2/10001) = -9999/20000
        self.assertEqual(cmp["relative_change_exact"],
                         {"numerator": -9999, "denominator": 20000})
        self.assertLess(relative_error(cmp["relative_change_percent"], -49.995), 1e-12)
        self.assertEqual(cmp["rate_difference_exact"],
                         {"numerator": -9999, "denominator": 100010000})

        old_receipts = self.catalog.handover_receipts(PUBLISHER, "old", limit=10)["receipts"]
        self.assertEqual(len(old_receipts), 2)
        self.assertIn(PENDING_OLD_RECEIPT_ID, {r["receipt_id"] for r in old_receipts})
        with self.catalog.store.transaction() as db:
            total = db.execute("SELECT COUNT(*) FROM handover_receipts").fetchone()[0]
        self.assertEqual(total, 3)

    def test_retry_same_key_replays_and_business_retry_never_double_counts(self):
        first = self.catalog.handover_register(PUBLISHER, self.payload, "retry-key")
        # 断线后用同一幂等键重试：读回原结果，不产生第二张回执/审计
        replay = self.catalog.handover_register(PUBLISHER, self.payload, "retry-key")
        self.assertEqual(replay, first)
        # 换一个传输键但同一回执编号（例如重连后客户端生成了新键）：业务幂等拦截
        again = self.catalog.handover_register(PUBLISHER, self.payload, "new-key-after-reconnect")
        self.assertFalse(again["recorded"])
        self.assertTrue(again["duplicate"])
        # 不带键的重试：按回执编号派生稳定键，同样不重复
        no_key = self.catalog.handover_register(PUBLISHER, self.payload)
        self.assertFalse(no_key["recorded"])

        report = self.catalog.handover_report(VIEWER)
        self.assertEqual(report["counts"]["old"]["refusals"], 2)
        events = self.catalog.events(PUBLISHER)
        registered = [e for e in events if e["action"] == "handover_receipt_registered"]
        self.assertEqual(len(registered), 1)
        with self.catalog.store.transaction() as db:
            rows = db.execute(
                "SELECT COUNT(*) FROM handover_receipts WHERE receipt_id=?",
                (PENDING_OLD_RECEIPT_ID,)).fetchone()[0]
        self.assertEqual(rows, 1)

    def test_same_receipt_id_different_content_conflicts(self):
        self.catalog.handover_register(PUBLISHER, self.payload, "k1")
        changed = dict(self.payload, version="new")
        with self.assertRaises(Exception) as ctx:
            self.catalog.handover_register(PUBLISHER, changed, "k2")
        from app.errors import Conflict
        self.assertIsInstance(ctx.exception, Conflict)
        report = self.catalog.handover_report(VIEWER)
        self.assertEqual(report["counts"]["old"]["refusals"], 2)
        self.assertEqual(report["counts"]["new"]["refusals"], 1)

    def test_pending_receipt_not_counted_until_confirmed(self):
        seeded = self.catalog.handover_seed(PUBLISHER, with_pending=True)
        # 类 setUp 已播过基础情景；这次调用把在途回执补成 pending
        self.assertFalse(seeded["created"])
        self.assertTrue(seeded["pending_added"])
        report = self.catalog.handover_report(VIEWER)
        self.assertEqual(report["counts"]["old"]["refusals"], 1)
        self.assertEqual(report["snapshot"]["pending_not_counted"]["old"], 1)
        # 此刻仍应派新版
        self.assertEqual(report["decision"]["mobile_post_to"], "new")

        confirmed = self.catalog.handover_register(EDITOR, self.payload, "confirm-pending")
        self.assertEqual(confirmed["action"], "confirm_pending")
        self.assertTrue(confirmed["recorded"])

        report = self.catalog.handover_report(VIEWER)
        self.assertEqual(report["counts"]["old"]["refusals"], 2)
        self.assertEqual(report["snapshot"]["pending_not_counted"]["old"], 0)
        self.assertEqual(report["decision"]["mobile_post_to"], "old")

        # 确认后的重试保持同一刻账
        self.catalog.handover_register(EDITOR, self.payload, "confirm-pending")
        self.assertEqual(self.catalog.handover_report(VIEWER)["counts"]["old"]["refusals"], 2)

    def test_concurrent_identical_retries_share_one_count(self):
        workers = 4
        gate = Barrier(workers)
        payload = dict(self.payload)

        def register(_):
            gate.wait(timeout=5)
            return self.catalog.handover_register(
                PUBLISHER, payload, "concurrent-shared-key")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(register, range(workers)))
        self.assertEqual(results, [results[0]] * workers)
        self.assertTrue(results[0]["recorded"])
        report = self.catalog.handover_report(VIEWER)
        self.assertEqual(report["counts"]["old"]["refusals"], 2)
        events = [e for e in self.catalog.events(PUBLISHER)
                  if e["action"] == "handover_receipt_registered"]
        self.assertEqual(len(events), 1)

    def test_concurrent_retries_with_distinct_keys_still_count_once(self):
        workers = 4
        gate = Barrier(workers)

        def register(index):
            gate.wait(timeout=5)
            return self.catalog.handover_register(
                PUBLISHER, dict(self.payload), f"distinct-key-{index}")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(register, range(workers)))
        recorded = [r for r in results if r["recorded"]]
        duplicates = [r for r in results if r["duplicate"]]
        self.assertEqual(len(recorded), 1)
        self.assertEqual(len(duplicates), workers - 1)
        report = self.catalog.handover_report(VIEWER)
        self.assertEqual(report["counts"]["old"]["refusals"], 2)
        with self.catalog.store.transaction() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM handover_receipts WHERE receipt_id=?",
                (PENDING_OLD_RECEIPT_ID,)).fetchone()[0]
        self.assertEqual(count, 1)


class CounterConcurrencyPerformanceTests(CatalogCase):
    def test_four_counters_concurrent_reads_slowest_under_400ms(self):
        self.catalog.handover_seed(PUBLISHER)
        # 先冷一次连接/缓存，确保测量的是柜台并发读数本身
        self.catalog.handover_report(VIEWER)
        workers = 4
        gate = Barrier(workers)
        timings = []
        reports = [None] * workers
        lock = Lock()

        def read(index):
            gate.wait(timeout=5)
            start = time.perf_counter()
            report = self.catalog.handover_report(VIEWER)
            elapsed = time.perf_counter() - start
            with lock:
                timings.append(elapsed)
                reports[index] = report

        threads = [Thread(target=read, args=(i,), daemon=True) for i in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())

        self.assertEqual(len(timings), workers)
        slowest = max(timings)
        print(f"\n[handover perf] four concurrent reports elapsed={['%.1fms' % (t * 1000) for t in timings]}, "
              f"slowest={slowest * 1000:.1f}ms budget=400ms")
        self.assertLessEqual(slowest, handover.QUERY_BUDGET_SECONDS,
                             f"slowest query {slowest * 1000:.1f}ms exceeds 400ms")
        for report in reports:
            self.assertEqual(report["counts"]["old"], {"issued": 10001, "refusals": 1,
                                                       "issued_count": 10001,
                                                       "refusal_count": 1})
            self.assertEqual(report["comparison"]["direction"], "new_higher")


class SnapshotConsistencyUnderWriteTests(CatalogCase):
    def test_concurrent_reads_during_registration_burst_never_tear(self):
        self.catalog.handover_seed(PUBLISHER)
        stop = Event()
        errors = []

        def counter_read():
            try:
                while not stop.is_set():
                    report = self.catalog.handover_report(VIEWER)
                    old_view, new_view = report["old"], report["new"]
                    recomputed = handover.compare_versions(
                        old_view["refusals"], old_view["issued"],
                        new_view["refusals"], new_view["issued"])["comparison"]
                    # 同一份报告里的占比变化必须能由它自己的笔数精确复算
                    self.assertEqual(recomputed["direction"], report["comparison"]["direction"])
                    self.assertEqual(recomputed["relative_change_exact"],
                                     report["comparison"]["relative_change_exact"])
                    self.assertEqual(recomputed["rate_difference_exact"],
                                     report["comparison"]["rate_difference_exact"])
                    self.assertTrue(report["snapshot"]["same_instant"])
            except Exception as exc:  # 线程内断言/异常汇总到主线程
                errors.append(exc)

        readers = [Thread(target=counter_read, daemon=True) for _ in range(4)]
        for thread in readers:
            thread.start()
        for index in range(20):
            payload = {"receipt_id": f"BURST-OLD-{index:04d}", "version": "old"}
            self.catalog.handover_register(PUBLISHER, payload, f"burst-key-{index}")
        stop.set()
        for thread in readers:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

        final = self.catalog.handover_report(VIEWER)
        # 基础 1 张旧回执 + 20 张突发补登
        self.assertEqual(final["counts"]["old"]["refusals"], 21)
        self.assertEqual(final["counts"]["new"]["refusals"], 1)


class HandoverHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {VIEW_TOKEN: VIEWER, EDIT_TOKEN: Actor("http-editor", "editor"),
                  PUBLISH_TOKEN: PUBLISHER}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.catalog.handover_seed(PUBLISHER)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None, extra=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        headers.update(extra or {})
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request(verb, path, json.dumps(body) if body is not None else None, headers)
            response = client.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())
        finally:
            client.close()

    def test_http_report_auth_precision_and_cache_header(self):
        status, _, body = self.request("GET", "/v1/handover")
        self.assertEqual(status, 401)
        status, headers, report = self.request("GET", "/v1/handover", VIEW_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(report["comparison"]["direction"], "new_higher")
        self.assertLess(
            relative_error(report["comparison"]["relative_change_percent"], 0.01), 0.01)
        # 别名路径同样可用
        status, _, alias = self.request("GET", "/v1/shift-handover/report", VIEW_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(alias["comparison"]["relative_change_exact"],
                         report["comparison"]["relative_change_exact"])

    def test_http_role_gate_register_retry_and_flip(self):
        payload = json.loads(EXAMPLE_RECEIPT.read_text(encoding="utf-8"))
        status, _, denied = self.request("POST", "/v1/handover/receipts", VIEW_TOKEN, payload,
                                         {"Idempotency-Key": "viewer-should-be-denied"})
        self.assertEqual(status, 403)
        self.assertIn("error", denied)

        status, _, first = self.request(
            "POST", "/v1/handover/register", EDIT_TOKEN, payload,
            {"Idempotency-Key": "http-old-0002"})
        self.assertEqual(status, 200)
        self.assertTrue(first["recorded"])
        # 同键重试读回原结果
        status, _, replay = self.request(
            "POST", "/v1/handover/receipts", EDIT_TOKEN, payload,
            {"Idempotency-Key": "http-old-0002"})
        self.assertEqual(status, 200)
        self.assertEqual(replay, first)
        # 异键重放被业务幂等拦截
        status, _, duplicate = self.request(
            "POST", "/v1/shift-handover/register", EDIT_TOKEN, payload,
            {"Idempotency-Key": "http-old-0002-reconnect"})
        self.assertEqual(status, 200)
        self.assertFalse(duplicate["recorded"])
        self.assertTrue(duplicate["duplicate"])

        _, _, report = self.request("GET", "/v1/handover", VIEW_TOKEN)
        self.assertEqual(report["counts"]["old"]["refusals"], 2)
        self.assertEqual(report["decision"]["mobile_post_to"], "old")

    def test_http_four_concurrent_counters_sla(self):
        payload_path = "/v1/handover"
        gate = Barrier(4)
        timings = []

        def counter(_):
            gate.wait(timeout=5)
            start = time.perf_counter()
            status, _, body = self.request("GET", payload_path, VIEW_TOKEN)
            elapsed = time.perf_counter() - start
            self.assertEqual(status, 200)
            self.assertEqual(body["counts"]["old"]["refusals"], 1)
            timings.append(elapsed)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(counter, range(4)))
        slowest = max(timings)
        print(f"\n[handover http perf] slowest={slowest * 1000:.1f}ms budget=400ms")
        self.assertLessEqual(slowest, 0.4)


class HandoverCliTests(CatalogCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "app", "--db", str(self.database), *args],
            capture_output=True, text=True, timeout=30, cwd=str(REPO_ROOT))

    def test_cli_seed_report_register_retry_end_to_end(self):
        seeded = self.run_cli("handover-seed")
        self.assertEqual(seeded.returncode, 0, seeded.stderr)
        seed_body = json.loads(seeded.stdout)
        self.assertTrue(seed_body["created"])

        read = self.run_cli("handover")
        self.assertEqual(read.returncode, 0, read.stderr)
        report = json.loads(read.stdout)
        self.assertEqual(report["comparison"]["direction"], "new_higher")
        self.assertEqual(report["decision"]["mobile_post_to"], "new")

        register = self.run_cli("handover-register", str(EXAMPLE_RECEIPT), "--key", "cli-old-0002")
        self.assertEqual(register.returncode, 0, register.stderr)
        self.assertTrue(json.loads(register.stdout)["recorded"])

        flipped = json.loads(self.run_cli("handover").stdout)
        self.assertEqual(flipped["counts"]["old"]["refusals"], 2)
        self.assertEqual(flipped["decision"]["mobile_post_to"], "old")

        # 断线重试：同样的命令再跑一次，笔数不增
        retry = self.run_cli("handover-register", str(EXAMPLE_RECEIPT), "--key", "cli-old-0002")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        final = json.loads(self.run_cli("handover-report").stdout)
        self.assertEqual(final["counts"]["old"]["refusals"], 2)

        receipts = self.run_cli("handover-receipts", "--version", "old")
        self.assertEqual(receipts.returncode, 0, receipts.stderr)
        self.assertEqual(len(json.loads(receipts.stdout)["receipts"]), 2)

    def test_cli_viewer_cannot_register(self):
        self.run_cli("handover-seed")
        denied = subprocess.run(
            [sys.executable, "-m", "app", "--db", str(self.database),
             "--role", "viewer", "--actor", VIEWER.name,
             "handover-register", str(EXAMPLE_RECEIPT), "--key", "should-fail"],
            capture_output=True, text=True, timeout=30, cwd=str(REPO_ROOT))
        self.assertEqual(denied.returncode, 2)
        error_body = json.loads(denied.stderr)
        self.assertEqual(error_body["error"], "forbidden")
        report = json.loads(self.run_cli("handover").stdout)
        self.assertEqual(report["counts"]["old"]["refusals"], 1)
