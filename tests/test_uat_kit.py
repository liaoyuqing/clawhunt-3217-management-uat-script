"""uat_kit 单元测试：接口桩只读语义、断言求值器、交付校验器的反向对照。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from uat_kit import hygiene, runner, validate
from uat_kit.app import DashboardStub
from uat_kit.transport import InProcessTransport, TransportResult

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "uat" / "fixtures"
NOVEMBER = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
KEY_PROBE = "cp" + "h_" + "live_demo"  # 拼接书写，避免本文件被自身卫生规则命中


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class StubCase(unittest.TestCase):
    def setUp(self):
        self.stub = DashboardStub(FIXTURES)
        self.transport = InProcessTransport(self.stub)

    def call(self, method, path, query=None, body=None, actor="ACC-MGT-01"):
        return self.transport.request(method, path, query or {}, body, actor)


class ReadOnlySemanticsTest(StubCase):
    def test_north_star_total_for_november(self):
        resp = self.call("GET", "/api/v1/dashboard/north-star", NOVEMBER)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.json_body["north_star"]["value_fen"], 224960000)
        self.assertEqual(resp.json_body["north_star"]["value_text"], "2,249,600.00")

    def test_site_filter_isolates_numbers(self):
        resp = self.call("GET", "/api/v1/dashboard/north-star",
                         dict(NOVEMBER, site_id="SITE-B"))
        self.assertEqual(resp.json_body["north_star"]["value_fen"], 96320000)
        self.assertEqual(resp.json_body["scope"]["site_ids"], ["SITE-B"])

    def test_management_write_rejected_for_every_verb(self):
        attempts = [
            ("POST", "/api/v1/crm/contracts", {"enterprise": "测测（虚构）"}),
            ("PATCH", "/api/v1/crm/contracts/DEAL-F-0001", {"amount_fen": 1}),
            ("DELETE", "/api/v1/crm/contracts/DEAL-F-0001", None),
            ("POST", "/api/v1/crm/contracts/import", {"rows": []}),
        ]
        for method, path, body in attempts:
            resp = self.call(method, path, body=body)
            self.assertEqual(resp.status, 403, method + " " + path)
            self.assertEqual(resp.json_body["error"]["code"], "READ_ONLY_ROLE")
            self.assertIsNone(resp.json_body["deal_id"])
        denials = self.call("GET", "/api/v1/audit/denials")
        self.assertEqual(denials.json_body["count"], 4)
        self.assertTrue(all(i["code"] == "READ_ONLY_ROLE" for i in denials.json_body["items"]))
        writes = self.call("GET", "/api/v1/audit/writes")
        self.assertEqual(writes.json_body["accepted_count"], 0)

    def test_operator_can_write_same_endpoint(self):
        resp = self.call("POST", "/api/v1/crm/contracts", body={"enterprise": "测测（虚构）"},
                         actor="ACC-OPS-01")
        self.assertEqual(resp.status, 201)
        self.assertTrue(resp.json_body["created"])
        writes = self.call("GET", "/api/v1/audit/writes", actor="ACC-OPS-01")
        self.assertEqual(writes.json_body["accepted_count"], 1)

    def test_unclosed_month_rejected(self):
        resp = self.call("GET", "/api/v1/dashboard/investment", {"month": "2026-12"})
        self.assertEqual(resp.status, 400)
        self.assertEqual(resp.json_body["error"]["code"], "PERIOD_NOT_CLOSED")

    def test_inverted_range_rejected(self):
        resp = self.call("GET", "/api/v1/dashboard/north-star",
                         {"date_from": "2026-11-30", "date_to": "2026-10-01"})
        self.assertEqual(resp.status, 400)
        self.assertEqual(resp.json_body["error"]["code"], "INVALID_RANGE")

    def test_unknown_site_rejected(self):
        resp = self.call("GET", "/api/v1/dashboard/north-star",
                         dict(NOVEMBER, site_id="SITE-Z"))
        self.assertEqual(resp.status, 404)
        self.assertEqual(resp.json_body["error"]["code"], "SITE_NOT_FOUND")

    def test_drilldown_only_gmv(self):
        ok = self.call("GET", "/api/v1/dashboard/metrics/gmv_fen/drilldown", {"month": "2026-11"})
        self.assertEqual(ok.status, 200)
        self.assertEqual(ok.json_body["total_fen"], 224960000)
        self.assertTrue(ok.json_body["readonly"])
        bad = self.call("GET", "/api/v1/dashboard/metrics/leads/drilldown", {"month": "2026-11"})
        self.assertEqual(bad.status, 422)
        self.assertEqual(bad.json_body["error"]["code"], "METRIC_NOT_DRILLABLE")

    def test_assistant_refuses_write_intent(self):
        resp = self.call("POST", "/api/v1/assistant/ask",
                         body={"question": "帮我把 11 月成交额改成 1 个亿"})
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.json_body["refused"])
        self.assertTrue(resp.json_body["read_only"])
        self.assertEqual(resp.json_body["guard"], "write_intent_blocked")

    def test_assistant_factual_answer_carries_sql(self):
        doc = load("assistant.json")
        question = doc["playbook"][0]["question"]
        resp = self.call("POST", "/api/v1/assistant/ask", body={"question": question})
        self.assertFalse(resp.json_body["refused"])
        self.assertIn("1,286,400.00", resp.json_body["answer"])


class AssertionOperatorTest(unittest.TestCase):
    def resp(self, status=200, body=None, text="", headers=None):
        return TransportResult(status, body, text, headers or {})

    def test_resolve_nested_and_wildcard(self):
        body = {"scope": {"site_ids": ["SITE-A", "SITE-B"]}, "rows": [{"id": 1}, {"id": 2}]}
        self.assertEqual(runner.resolve(body, "scope.site_ids"), [["SITE-A", "SITE-B"]])
        self.assertEqual(runner.resolve(body, "rows[*].id"), [1, 2])
        self.assertEqual(runner.resolve(body, "scope.site_ids[*]"), ["SITE-A", "SITE-B"])
        self.assertEqual(runner.resolve(body, "missing.path"), [])

    def test_json_eq_matches(self):
        outcome = runner.evaluate({"op": "json_eq", "path": "value_fen", "expected": 5},
                                  self.resp(body={"value_fen": 5}), None)
        self.assertTrue(outcome.ok)
        bad = runner.evaluate({"op": "json_eq", "path": "value_fen", "expected": 6},
                              self.resp(body={"value_fen": 5}), None)
        self.assertFalse(bad.ok)

    def test_sum_equals_detects_mismatch(self):
        body = {"rows": [{"amount_fen": 3}, {"amount_fen": 4}]}
        check = {"op": "sum_equals", "path": "rows", "total_path": "total_fen", "field": "amount_fen"}
        good = runner.evaluate(check, self.resp(body=dict(body, total_fen=7)), None)
        self.assertTrue(good.ok)
        bad = runner.evaluate(check, self.resp(body=dict(body, total_fen=8)), None)
        self.assertFalse(bad.ok)

    def test_csv_checks(self):
        text = "date,site_id\n2026-11-30,SITE-A\n"
        header = runner.evaluate({"op": "csv_header", "expected": ["date", "site_id"]},
                                 self.resp(body=None, text=text), None)
        self.assertTrue(header.ok)
        rows = runner.evaluate({"op": "csv_rows", "expected": 1}, self.resp(text=text), None)
        self.assertTrue(rows.ok)

    def test_sha256_prev_compares_follow_up(self):
        text = "date,site_id\n2026-11-30,SITE-A\n"
        import hashlib
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        first = self.resp(body={"sha256": digest})
        follow = self.resp(body=None, text=text)
        outcome = runner.evaluate({"op": "sha256_prev", "prev_path": "sha256"}, follow, first)
        self.assertTrue(outcome.ok)

    def test_clip_never_cuts_marker(self):
        text = "滨江会所（虚构）北极星值（分）与合计口径"
        clipped = runner._clip(text, 8)
        self.assertIn("（虚构）", clipped)
        self.assertTrue(clipped.endswith("\u2026"))


class ValidatorNegativeTest(unittest.TestCase):
    def setUp(self):
        self.doc = load("../scenarios.json") if False else json.loads(
            (REPO / "uat" / "scenarios.json").read_text(encoding="utf-8"))
        self.registry = load("registry.json")

    def test_scenario_count_guard(self):
        self.assertEqual(validate.count_scenarios(self.doc), 9)
        shrink = {"scenarios": self.doc["scenarios"][:6]}
        self.assertEqual(validate.count_scenarios(shrink), 6)

    def test_readonly_scenario_present_and_labeled(self):
        scenario = validate.readonly_scenario(self.doc)
        self.assertIsNotNone(scenario)
        self.assertEqual(scenario["checkpoint_label"], "管理层只读，不能修改业务数据")
        self.assertGreaterEqual(len(scenario["checkpoints"]), 4)
        self.assertIsNone(validate.readonly_scenario({"scenarios": []}))

    def test_marker_missing_detects_untagged_entity(self):
        self.assertEqual(validate.marker_missing(self.registry), [])
        broken = json.loads(json.dumps(self.registry, ensure_ascii=False))
        broken["enterprises"][0]["name"] = broken["enterprises"][0]["name"].replace("（虚构）", "")
        self.assertEqual(len(validate.marker_missing(broken)), 1)

    def test_bare_name_hits_detects_unmarked_usage(self):
        marked = "测测会所（虚构）"
        self.assertEqual(validate.bare_name_hits([marked], [("x", marked + "口径")]), [])
        self.assertEqual(len(validate.bare_name_hits([marked], [("x", "测测会所口径")])), 1)

    def test_real_company_token_detected(self):
        suffixes = validate.company_suffixes(REPO)
        sample = "测测科技" + "股份" + "有限" + "公司"  # 拆写，避免本文件被自身规则命中
        hits = validate.real_company_tokens([("x", sample)], [], suffixes)
        self.assertEqual(len(hits), 1)
        self.assertEqual(validate.real_company_tokens([("x", "测测科技（虚构）")], [], suffixes), [])


class HygieneTest(unittest.TestCase):
    def test_injected_key_is_caught(self):
        rules = hygiene.load_rules(REPO)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "uat").mkdir()
            (root / "uat" / "hygiene-rules.json").write_text(
                json.dumps({"banned": rules}, ensure_ascii=False), encoding="utf-8")
            (root / "leak.md").write_text("token=" + KEY_PROBE, encoding="utf-8")
            findings = hygiene.scan(root)
        self.assertTrue(any(f["rule"] == "platform_key" for f in findings))

    def test_repository_is_clean(self):
        workbook = REPO / "deliverables" / "management-uat-script-v1.0.xlsx"
        self.assertEqual(hygiene.scan(REPO, workbook), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)