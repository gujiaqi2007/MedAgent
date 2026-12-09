"""长期记忆 API 测试：使用 Starlette Request 直接调用 handler，无需 httpx。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from starlette.requests import Request  # noqa: E402

from app import api_memory, auth, database as db, memory  # noqa: E402


def make_request(method="GET", path="/", query="", token=None, body=None, path_params=None) -> Request:
    headers = []
    raw = b""
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    if body is not None:
        headers.append((b"content-type", b"application/json"))
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query.encode("utf-8"),
        "headers": headers,
        "path_params": path_params or {},
    }

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(scope, receive)


def payload(response) -> dict:
    return json.loads(response.body.decode("utf-8"))


class MemoryApiTest(unittest.TestCase):
    def setUp(self) -> None:
        fd, path = tempfile.mkstemp(prefix="medagent_api_", suffix=".db")
        os.close(fd)
        os.unlink(path)
        db.use_database(path)
        db.execute(
            "INSERT INTO users(id,name,medical_history,allergies,current_medications,created_at) "
            "VALUES(?,?,?,?,?,?)",
            ("u_api", "王奶奶", db.dumps(["糖尿病"]), db.dumps(["磺胺"]),
             db.dumps(["二甲双胍"]), db.now()),
        )
        acct = auth.create_account("wangson", "123456", "guardian", "王先生")
        auth.bind(acct["id"], "u_api", "guardian")
        self.token = auth.create_session(acct)
        self.other = auth.create_account("other", "123456", "guardian", "别人")
        self.other_token = auth.create_session(self.other)
        memory.remember("u_api", "2026-10-20 主诉头晕，血压 150/95。", kind="episode",
                        category="symptom", importance=0.8)

    def tearDown(self) -> None:
        try:
            db.get_conn().close()
        except Exception:
            pass
        db._conn = None

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_requires_login(self):
        resp = self.run_async(api_memory.list_memories(
            make_request("GET", "/api/memory", "user_id=u_api")))
        self.assertEqual(resp.status_code, 401)

    def test_unbound_forbidden(self):
        resp = self.run_async(api_memory.list_memories(
            make_request("GET", "/api/memory", "user_id=u_api", token=self.other_token)))
        self.assertEqual(resp.status_code, 403)

    def test_list_and_profile(self):
        resp = self.run_async(api_memory.list_memories(
            make_request("GET", "/api/memory", "user_id=u_api&limit=10", token=self.token)))
        self.assertEqual(resp.status_code, 200)
        data = payload(resp)
        self.assertGreaterEqual(len(data["memories"]), 1)
        self.assertEqual(data["stats"]["total"], 1)

        resp = self.run_async(api_memory.get_profile(
            make_request("GET", "/api/memory/profile", "user_id=u_api", token=self.token)))
        data = payload(resp)
        self.assertEqual(data["profile"]["allergies"], ["磺胺"])
        self.assertIn("糖尿病", data["profile"]["chronic"])

    def test_search_and_context(self):
        resp = self.run_async(api_memory.search_memory(
            make_request("POST", "/api/memory/search", token=self.token,
                         body={"user_id": "u_api", "query": "头晕 血压"})))
        data = payload(resp)
        self.assertEqual(resp.status_code, 200)
        self.assertGreaterEqual(data["count"], 1)
        self.assertIn("score", data["items"][0])

        resp = self.run_async(api_memory.get_context(
            make_request("GET", "/api/memory/context", "user_id=u_api&q=头晕", token=self.token)))
        data = payload(resp)
        self.assertIn("长期档案", data["text"])
        self.assertLessEqual(data["chars"], 4000)

    def test_create_pin_delete(self):
        resp = self.run_async(api_memory.create_memory(
            make_request("POST", "/api/memory", token=self.token,
                         body={"user_id": "u_api", "content": "每周三去社区医院测血糖",
                               "category": "care", "importance": 0.6})))
        data = payload(resp)
        self.assertEqual(resp.status_code, 201)
        mid = data["memory"]["id"]

        resp = self.run_async(api_memory.pin_memory(
            make_request("POST", f"/api/memory/{mid}/pin", token=self.token, body={},
                         path_params={"id": mid})))
        self.assertEqual(payload(resp)["memory"]["importance"], 1.0)

        resp = self.run_async(api_memory.delete_memory(
            make_request("DELETE", f"/api/memory/{mid}", token=self.token,
                         path_params={"id": mid})))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(memory.get(mid)["status"], "deleted")

    def test_consolidate_endpoint(self):
        db.execute(
            "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("u_api", None, "blood_glucose", 7.2, "mmol/L", db.now(), "manual", "valid"),
        )
        resp = self.run_async(api_memory.consolidate_memory(
            make_request("POST", "/api/memory/consolidate", token=self.token,
                         body={"user_id": "u_api"})))
        data = payload(resp)
        self.assertEqual(resp.status_code, 200)
        self.assertGreaterEqual(data["result"]["months"], 1)

    def test_timeline_and_log(self):
        resp = self.run_async(api_memory.timeline_memory(
            make_request("GET", "/api/memory/timeline", "user_id=u_api&days=3650", token=self.token)))
        data = payload(resp)
        self.assertGreaterEqual(data["total"], 1)
        self.assertTrue(data["months"])

        resp = self.run_async(api_memory.memory_log(
            make_request("GET", "/api/memory/log", "user_id=u_api", token=self.token)))
        self.assertGreaterEqual(len(payload(resp)["events"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
