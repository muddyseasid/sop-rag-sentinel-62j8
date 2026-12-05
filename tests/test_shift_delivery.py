"""End-to-end acceptance tests for the shift-delivery requirement.

Covers the four mandated invariants:
1. Superseded revisions are pruned BEFORE role arbitration; an old revision
   written about an unauthorized work section neither causes a denial nor leaks
   unit / Ex-zone / rule identifiers.
2. A genuine current-version ACL denial delivers only a sanitized "cannot provide"
   reply plus the shift-leader (值班长) authorization path; structured reason
   codes remain available to the audit trail.
3. Reference completion of associated valves/pumps is grounded only in the
   operator's authorized + currently-effective applicable-equipment scopes.
4. The completion changes recall ordering while the explicitly asked equipment
   stays the first hit.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from sop_rag_sentinel.cli import main as cli_main
from sop_rag_sentinel.cli import open_service, run_shift_delivery_scenario
from sop_rag_sentinel.safety_transcript import ShiftQueryRequest
from sop_rag_sentinel.server import dispatch_request

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "sample_data"
CONFIG_PATH = PROJECT_ROOT / "configs" / "sop_policy.json"

FORBIDDEN_REPLY_TOKENS = (
    "nitration_ex_zone_1",
    "chlorination_unit_a",
    "tailgas_unit_c",
    "acid_prep_unit_b",
    "zone_1",
    "zone_2",
    "safe_zone",
    "RULE-",
    "DENY_",
    "优先级",
)


class TestShiftDeliveryPack(unittest.TestCase):
    def test_declarative_pack_all_cases_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_shift_delivery_scenario(Path(tmp) / "delivery.sqlite3", SAMPLE_DIR, CONFIG_PATH)
            self.assertEqual(report["cases_total"], 5)
            self.assertTrue(report["all_passed"], msg=json.dumps(report["results"], ensure_ascii=False, indent=2))
            for case in report["results"]:
                failed = [c for c in case["checks"] if not c["passed"]]
                self.assertEqual(failed, [], msg=f"{case['case_id']}: {failed}")

            # The hash-chained safety transcript remains intact after the run.
            service = open_service(Path(tmp) / "delivery.sqlite3", CONFIG_PATH)
            self.assertTrue(service.verify_audit_chain().intact)

    def test_prune_before_acl_keeps_old_unauthorized_revision_out_of_acl_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "delivery.sqlite3"
            report = run_shift_delivery_scenario(db_path, SAMPLE_DIR, CONFIG_PATH)
            by_id = {c["case_id"]: c for c in report["results"]}
            old_case = by_id["DELIV-01-OLD-UNAUTH-PRUNED"]
            self.assertEqual(old_case["verdict"], "GROUNDED_ANSWER")

            service = open_service(db_path, CONFIG_PATH)
            entries = service.list_transcripts(session_id="DELIV-DELIV-01-OLD-UNAUTH-PRUNED")
            self.assertEqual(len(entries), 1)
            payload = entries[0].payload

            # The abolished legacy revision was removed at the revision stage...
            pruned_rev_ids = {s.get("rev_id") for s in payload["revision_audit"]["pruned_samples"]}
            self.assertIn("SOP-LEGACY-CL2@v1", pruned_rev_ids)
            self.assertIn("SOP-CL2-R201@v1", pruned_rev_ids)
            # ...and never reached ACL arbitration: denied samples are all current
            # nitration chunks, never the tombstoned legacy cross-unit revision.
            denied_rev_ids = {s.get("rev_id") for s in payload["acl_audit"]["denied_samples"]}
            self.assertNotIn("SOP-LEGACY-CL2@v1", denied_rev_ids)
            for sample in payload["acl_audit"]["denied_samples"]:
                self.assertNotEqual(sample.get("rev_id"), "SOP-LEGACY-CL2@v1")

            # The delivered reply is the single actionable current-v2 answer.
            answer = old_case["delivered_answer"]
            self.assertIn("65.0℃", answer)
            self.assertIn("XV-201", answer)
            for token in FORBIDDEN_REPLY_TOKENS + ("SOP-LEGACY-CL2", "XV-900", "99.0℃"):
                self.assertNotIn(token, answer, msg=f"leaked token {token}")

    def test_genuine_acl_denial_reply_is_sanitized_with_authorization_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = open_service(Path(tmp) / "deny.sqlite3", CONFIG_PATH)
            baseline = json.loads((SAMPLE_DIR / "workshop_sop_baseline.json").read_text(encoding="utf-8"))
            service.ledger.seed_from_baseline(baseline)

            req = ShiftQueryRequest(
                session_id="DELIV-ACL-DIRECT",
                operator_id="OP-309",
                query="硝化釜 R-305 的 H₂SO₄/HNO₃ 混酸滴加联锁温度是多少？",
                query_time="2026-11-26T14:05:00Z",
            )
            resp = service.ask_shift_question(req)
            self.assertEqual(resp.verdict, "DENIED_BY_ACL")
            # Structured governance code is preserved for the audit chain...
            self.assertEqual(resp.reason_code, "DENY_EX_ZONE_NO_CERT")
            self.assertTrue(resp.refused)
            # ...but the operator-facing deliverable is the sanitized path only.
            answer = resp.answer_text
            self.assertIn("无法提供", answer)
            self.assertIn("值班长", answer)
            self.assertIn("授权", answer)
            self.assertIn("联系值班长申请授权", answer)
            for token in FORBIDDEN_REPLY_TOKENS + ("RULE-DENY-EX1-CERT", "OP-309"):
                self.assertNotIn(token, answer, msg=f"denial reply leaked {token}")

            # The HTTP entry returns the same sanitized answer envelope.
            code, body = dispatch_request(
                service,
                "POST",
                "/api/ask",
                {
                    "session_id": "DELIV-ACL-HTTP",
                    "operator_id": "OP-309",
                    "query": "硝化釜 R-305 混酸联锁温度是多少？",
                    "query_time": "2026-11-26T14:06:00Z",
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(body["verdict"], "DENIED_BY_ACL")
            self.assertIn("值班长", body["answer_text"])
            for token in ("nitration_ex_zone_1", "zone_1", "RULE-DENY"):
                self.assertNotIn(token, json.dumps(body, ensure_ascii=False))

    def test_association_expansion_reranks_but_keeps_asked_anchor_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_shift_delivery_scenario(Path(tmp) / "assoc.sqlite3", SAMPLE_DIR, CONFIG_PATH)
            by_id = {c["case_id"]: c for c in report["results"]}
            case = by_id["DELIV-01-OLD-UNAUTH-PRUNED"]
            ae = case["association_expansion"]

            self.assertTrue(ae["triggered"])
            self.assertEqual(ae["anchor_tags"], ["R-201"])
            self.assertEqual(
                set(ae["associated_valve_pump_tags"]),
                {"FV-201", "XV-201", "NV-201", "P-204A"},
            )
            # Grounding provenance points only at the authorized current v2 scope.
            self.assertEqual({s["rev_id"] for s in ae["sources"]}, {"SOP-CL2-R201@v2"})
            self.assertTrue(ae["ranking_changed"])
            self.assertNotEqual(ae["baseline_order"], ae["expanded_order"])
            # The asked equipment's best evidence remains the first hit.
            self.assertTrue(ae["anchor_kept_first"])
            self.assertEqual(case["retrieval_order"][0], ae["anchor_chunk_id"])
            self.assertEqual(ae["final_order"][0], ae["anchor_chunk_id"])
            self.assertTrue(case["retrieval_order"][0].startswith("SOP-CL2-R201@v2#"))

            # A second identical question is served from cache and keeps the
            # association provenance and anchor-first order.
            service = open_service(Path(tmp) / "assoc.sqlite3", CONFIG_PATH)
            cached = service.ask_shift_question(
                ShiftQueryRequest(
                    session_id="DELIV-01-OLD-UNAUTH-PRUNED",
                    operator_id="OP-204",
                    query_time="2026-11-26T14:30:00Z",
                    history=({"role": "operator", "text": "班组正在巡检氯化反应釜 R-201。"},),
                    query="这台釜的关联阀泵现在怎么联锁动作？",
                )
            )
            self.assertTrue(cached.cache_hit)
            self.assertTrue(cached.association_expansion["anchor_kept_first"])
            self.assertEqual(cached.retrieval_order[0], cached.association_expansion["anchor_chunk_id"])
            self.assertIn("65.0℃", cached.answer_text)

    def test_cli_ask_reply_only_delivers_one_answer_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cli_db = str(Path(tmp) / "cli-delivery.sqlite3")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--db",
                        cli_db,
                        "--config",
                        str(CONFIG_PATH),
                        "--sample-dir",
                        str(SAMPLE_DIR),
                        "ask",
                        "--operator",
                        "OP-309",
                        "--query",
                        "硝化釜 R-305 混酸联锁温度是多少？",
                        "--query-time",
                        "2026-11-26T14:05:00Z",
                        "--reply-only",
                    ]
                )
            self.assertEqual(rc, 0)
            delivered = buf.getvalue().strip()
            self.assertFalse(delivered.startswith("{"))
            self.assertIn("无法提供", delivered)
            self.assertIn("值班长", delivered)
            self.assertIn("联系值班长申请授权", delivered)
            for token in FORBIDDEN_REPLY_TOKENS:
                self.assertNotIn(token, delivered)


if __name__ == "__main__":
    unittest.main()
