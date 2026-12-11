from unittest import TestCase

from app.domain.contracts import POLICY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply

CONTEXT = {"actor": "demo-viewer", "role": "viewer", "generation": 1, "revision": 1}


class WorkflowTests(TestCase):
    def result(self, query, records=RECORDS, policy=POLICY):
        return evaluate(query, records, policy, CONTEXT)

    def test_live_change_recomputes_result(self):
        query = {'bag': 'BAG-87', 'now': 190}
        change = apply('backfill_reader_scan', {'bag': 'BAG-87',
 'scan': 'SCAN-4',
 'position': 'BELT-8',
 'reader': 'READER-6',
 'time': 171,
 'arrived': 187}, RECORDS, POLICY, CONTEXT)
        by_id = {row["id"]: row for row in RECORDS}
        for record in change.get("changes", []):
            if record.get("withdrawn"):
                by_id.pop(record["id"], None)
            else:
                by_id[record["id"]] = record
        before = self.result(query)["items"]
        after = self.result(query, list(by_id.values()), change.get("policy", POLICY))["items"]
        key = lambda matches: matches[0]["id"] if matches else None
        self.assertEqual(key(after), 'BELT-8')
        self.assertNotEqual(key(before), key(after))

    def test_unarrived_scan_cannot_win(self):
        query = {'bag': 'BAG-87', 'now': 190}
        result = self.result(query)
        self.assertEqual(result["items"][0]["id"], 'BELT-4')

    def test_expired_scan_routes_to_manual_queue(self):
        query = {'bag': 'BAG-87', 'now': 198}
        result = self.result(query)
        self.assertEqual(result["status"], 'no_fresh_scan')

    def test_malformed_scan_is_counted_without_visibility(self):
        query = {'bag': 'BAG-87', 'now': 190}
        result = self.result(query)
        self.assertEqual(result["unreadable_scans"], 1)

    def test_late_scan_visible_at_arrival_minute(self):
        query = {'bag': 'BAG-87', 'now': 201}
        result = self.result(query)
        self.assertEqual(result["items"][0]["ingest_delay"], 16)

    def test_not_yet_open(self):
        query = {'bag': 'BAG-87', 'now': 138}
        result = self.result(query)
        self.assertEqual(result["items"], [])

    def test_reject_bool_now(self):
        query = {'bag': 'BAG-87', 'now': True}
        with self.assertRaises(ValueError):
            self.result(query)

    def test_reject_predated_reader_event(self):
        payload = {'bag': 'BAG-87',
 'scan': 'SCAN-4',
 'position': 'BELT-8',
 'reader': 'READER-6',
 'time': 139,
 'arrived': 187}
        with self.assertRaisesRegex(ValueError, '早于'):
            apply('backfill_reader_scan', payload, RECORDS, POLICY, CONTEXT)

    def test_reject_reused_event_id(self):
        payload = {'bag': 'BAG-87',
 'scan': 'SCAN-1',
 'position': 'BELT-8',
 'reader': 'READER-6',
 'time': 171,
 'arrived': 187}
        with self.assertRaisesRegex(ValueError, '已登记'):
            apply('backfill_reader_scan', payload, RECORDS, POLICY, CONTEXT)
