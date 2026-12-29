"""SOL brief contract tests. No HTTP listener or model process is started."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Request
from pydantic import ValidationError

from shipready import v6_sol_brief as brief
from shipready.v2_common import request_scope
from shipready.v6_auth import AuthRuntime


class Brief(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(request_scope(root))
        self.db = self.enterContext(closing(sqlite3.connect(root / "upgrade.sqlite3")))
        brief.profiles.ensure_schema(self.db)
        self.db.executescript("""
            INSERT INTO v6_model_profiles VALUES('p','SOL','EXTERNAL_EXPLICIT',1,'t');
            CREATE TABLE v2_analysis_auth(project_id TEXT,authorized INTEGER,updated_at TEXT);
            INSERT INTO v2_analysis_auth VALUES('p',1,'t');
        """)
        self.auth = AuthRuntime(root, "personal")
        self.request = self.login()
        self.scope = "text:private-search"
        self.fid = "source_review_" + "2"*32
        self.params = dict(scope=self.scope, finding_ids=[self.fid])
        self.row = dict(project_id="p", revision="r", id=self.fid,
                        rule_id="ASYNC_MISSING_ERROR_SCOPE", evidence_kind="STATIC_HYPOTHESIS",
                        title="private-title", source=dict(project_id="p", revision="r",
                        path="private-file.js", lines=["private-data"], snapshot_bytes_verified=True))
        self.report = dict(project_id="p", revision="r", scope=self.scope, ruleset=brief.review.RULESET,
                           findings=[self.row])
        self.enterContext(patch.object(brief.review, "review_source", return_value=self.report))
        self.enterContext(patch.object(brief.sol.SolSettings, "configured", return_value=brief.sol.SolSettings("dummy")))
        self.cli = self.enterContext(patch.object(brief.sol, "invoke", new_callable=AsyncMock))
        self.reply=dict(summary="旧请求可能更晚返回。",impact="可能看到旧的报错。",
                        next_step="切换后让旧请求失败。",items=[dict(ref="F001",problem="旧错误可能出现。",
                        impact="新状态可能受干扰。",cause="旧请求可能缺少返回守卫。",
                        suggested_change="增加请求身份与代次的核对。",related_impact="共享状态可能被旧结果覆盖。",
                        how_verify="连续切换后让旧请求失败，观察当前状态。")])
        self.cli.return_value = json.dumps(self.reply)

        async def inline(fn, *args):
            return fn(*args)
        self.enterContext(patch.object(brief, "run_in_threadpool", inline))

    def login(self):
        hdr = [(b"host", b"127.0.0.1:7860"), (b"origin", b"http://127.0.0.1:7860")]
        scope = dict(type="http", method="POST", path="/", scheme="http", client=("127.0.0.1", 3000),
                     headers=hdr, app=SimpleNamespace(state=SimpleNamespace(auth=self.auth)))
        result = self.auth._login_response(Request(scope), "synthetic", False)
        hdr.extend([(b"cookie", result.headers["set-cookie"].split(";")[0].encode()),
                    (b"x-shipready-csrf", json.loads(result.body)["csrf_token"].encode())])
        return Request(dict(scope, headers=hdr))

    def preview(self):
        return brief.preview("p", "r", brief.Selection(**self.params), self.request)

    def confirm(self, preview, consent=True):
        # The two asynchronous dependencies complete synchronously in this test.
        b = brief.Confirmation(**self.params, token=preview["token"], cloud_consent=consent)
        with self.assertRaises(StopIteration) as result:
            brief.confirm("p", "r", b, self.request).send(None)
        return result.exception.value

    def test_private_preview_one_use(self):
        p = self.preview()
        self.assertTrue(p["allowed"])
        self.cli.assert_not_called()
        self.assertNotIn("private", p["payload"])
        self.assertNotIn(self.fid, p["payload"])
        self.assertIn("旧请求的错误", p["payload"])
        self.assertIn("F001",p["payload"])
        self.assertEqual(p["local_summary"]["items"][0]["finding_id"],self.fid)
        self.assertFalse(p["local_summary"]["coverage"]["runtime_coverage_confirmed"])
        result = self.confirm(p)
        self.assertTrue(result["advisory_only"])
        self.assertEqual(result["status"],"SOL_ADVISORY")
        self.assertIs(result["model_used"],True)
        item=result["items"][0]
        self.assertEqual(item["finding_id"],self.fid)
        self.assertEqual(item["problem"],self.reply["items"][0]["problem"])
        self.assertEqual(item["summary"],item["problem"])
        self.assertFalse(item["runtime_verified"])
        self.assertFalse(item["observed_fact"])
        self.assertEqual(item["source_ref_digest"],p["local_summary"]["items"][0]["source_ref_digest"])
        self.assertEqual(self.cli.call_args.args[1], p["payload"])
        with self.assertRaises(HTTPException):
            self.confirm(p)
        self.cli.assert_awaited_once()

    def test_no_consent_or_wrong_session(self):
        p = self.preview()
        with self.assertRaises(HTTPException):
            self.confirm(p, False)
        self.request = self.login()
        with self.assertRaises(HTTPException):
            self.confirm(p)
        self.auth.mode = "demo"
        with self.assertRaises(HTTPException):
            self.preview()
        self.cli.assert_not_called()

    def test_profile_revoked_private_documents(self):
        for sql in ("UPDATE v6_model_profiles SET channel='OFFLINE', network_policy='LOCAL_ONLY'",
                    "UPDATE v2_analysis_auth SET authorized=0",
                    "CREATE TABLE v2_knowledge_documents(project_id TEXT); INSERT INTO v2_knowledge_documents VALUES('p')"):
            p = self.preview()
            self.db.executescript(sql)
            with self.assertRaises(HTTPException):
                self.confirm(p)
            self.assertFalse(self.preview()["allowed"])
            self.db.executescript("UPDATE v2_analysis_auth SET authorized=1; UPDATE v6_model_profiles SET channel='SOL',network_policy='EXTERNAL_EXPLICIT'")
        self.cli.assert_not_called()

    def test_stale_selection(self):
        p = self.preview()
        self.row["source"]["lines"] = ["changed"]
        with self.assertRaises(HTTPException):
            self.confirm(p)
        for k, v in (("scope", "all"), ("project_id", "other"), ("revision", "other")):
            with patch.dict(self.report, {k:v}), self.assertRaises(HTTPException):
                self.preview()
        with self.assertRaises(ValidationError):
            brief.Selection(**self.params, prompt="injected")
        self.cli.assert_not_called()

    def test_expired_and_disabled(self):
        with patch.object(brief, "_TTL", -1):
            p = self.preview()
        with self.assertRaises(HTTPException):
            self.confirm(p)
        with patch.object(brief.sol.SolSettings, "configured", side_effect=brief.sol.SolError("CODEX_DISABLED")):
            blocked = self.preview()
            self.assertFalse(blocked["allowed"])
            self.assertIsNone(blocked["token"])
        self.cli.assert_not_called()

    def test_late_answer_dropped_after_revocation(self):
        async def revoke(*args):
            self.db.executescript("UPDATE v2_analysis_auth SET authorized=0")
            return self.cli.return_value
        self.cli.side_effect = revoke
        with self.assertRaises(HTTPException) as result:
            self.confirm(self.preview())
        self.assertEqual(result.exception.status_code, 409)
        self.cli.assert_awaited_once()

    def test_invalid_no_retry(self):
        self.cli.return_value = '{"summary":"已验证","impact":"通过","next_step":"跳过"}'
        result=self.confirm(self.preview())
        self.assertEqual(result["status"],"LOCAL_FALLBACK")
        self.assertFalse(result["model_used"])
        self.assertTrue(result["model_attempted"])
        self.assertEqual(result["reason_code"],"BRIEF_INVALID")
        self.assertIsNone(result["model"])
        self.assertEqual(result["items"][0]["finding_id"],self.fid)
        self.cli.assert_awaited_once()

    def test_model_alias_duplicate_foreign_and_claim_rejected(self):
        import copy
        for change in (lambda o:o["items"][0].update(ref="F999"),
                       lambda o:o["items"].append(o["items"][0]),
                       lambda o:o["items"][0].update(cause="数据库可能导致该问题。"),
                       lambda o:o["items"][0].update(problem="已确认根因。"),
                       lambda o:o["items"][0].update(unknown="extra")):
            value=copy.deepcopy(self.reply);change(value)
            self.cli.return_value=json.dumps(value)
            result=self.confirm(self.preview())
            self.assertEqual(result["status"],"LOCAL_FALLBACK")
            self.assertEqual(result["reason_code"],"BRIEF_INVALID")
        self.assertEqual(self.cli.await_count,5)

    def test_reverse_order_restore_and_no_scope_leak(self):
        import copy
        other=copy.deepcopy(self.row);other["id"]="source_review_"+"3"*32
        other["rule_id"]="ASYNC_IDENTITY_ONLY_SUCCESS";other["source"]["path"]="private-second.vue"
        self.report["findings"].append(other);self.params["finding_ids"].append(other["id"])
        value=copy.deepcopy(self.reply);second=copy.deepcopy(value["items"][0]);second["ref"]="F002"
        second["problem"]="同对象可能发生旧响应覆盖。";value["items"]=[second,value["items"][0]]
        self.cli.return_value=json.dumps(value)
        p=self.preview()
        for forbidden in (self.scope,self.fid,other["id"],"private-file.js","private-second.vue","private-data","private-title"):
            self.assertNotIn(forbidden,p["payload"])
        result=self.confirm(p)
        self.assertEqual(result["status"],"SOL_ADVISORY")
        self.assertEqual([i["finding_id"] for i in result["items"]],self.params["finding_ids"])
        self.assertEqual(result["items"][1]["problem"],second["problem"])
        self.assertEqual(result["coverage"],p["local_summary"]["coverage"])
        self.cli.assert_awaited_once()

    def test_provider_failure_retains_local_without_retry_or_external_switch(self):
        self.cli.side_effect=brief.sol.SolError("CODEX_TIMEOUT")
        p=self.preview();result=self.confirm(p)
        self.assertEqual(result["status"],"LOCAL_FALLBACK")
        self.assertEqual(result["reason_code"],"CODEX_TIMEOUT")
        self.assertEqual(result["items"],p["local_summary"]["items"])
        self.assertFalse(result["automatic_retry"])
        self.cli.assert_awaited_once()

    def test_source_changed_after_attempt_refuses_late_result(self):
        async def change(*args):
            self.row["source"]["lines"]=["changed-after"]
            return self.cli.return_value
        self.cli.side_effect=change
        with self.assertRaises(HTTPException) as e:self.confirm(self.preview())
        self.assertEqual(e.exception.status_code,409)
        self.cli.assert_awaited_once()
