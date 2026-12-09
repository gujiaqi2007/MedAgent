"""长期记忆核心逻辑测试（标准库 unittest，无需额外依赖）。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import database as db  # noqa: E402
from app import memory, memory_extract, reports, triage  # noqa: E402


class MemoryTestBase(unittest.TestCase):
    def setUp(self) -> None:
        fd, self.db_path = tempfile.mkstemp(prefix="medagent_test_", suffix=".db")
        os.close(fd)
        os.unlink(self.db_path)
        db.use_database(self.db_path)
        db.execute(
            "INSERT INTO users(id,name,gender,birth_date,medical_history,allergies,"
            "current_medications,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("u_test", "张奶奶", "女", "1954-03-12", db.dumps(["高血压"]),
             db.dumps(["青霉素"]), db.dumps(["氨氯地平 5mg"]), db.now()),
        )
        db.execute(
            "INSERT INTO users(id,name,created_at) VALUES(?,?,?)",
            ("u_other", "李奶奶", db.now()),
        )
        self.user_id = "u_test"

    def tearDown(self) -> None:
        try:
            db.get_conn().close()
        except Exception:
            pass
        try:
            db._conn = None
        except Exception:
            pass


class RememberTest(MemoryTestBase):
    def test_dedupe_same_day(self):
        first = memory.remember(self.user_id, "自述血压 150/95", kind="observation",
                                category="metric", importance=0.6, occurred_at="2026-11-01T09:00:00+08:00")
        second = memory.remember(self.user_id, "自述血压 150/95", kind="observation",
                                 category="metric", importance=0.8, occurred_at="2026-11-01T18:00:00+08:00")
        self.assertFalse(first["merged"])
        self.assertTrue(second["merged"])
        self.assertEqual(first["id"], second["id"])
        self.assertAlmostEqual(second["importance"], 0.8)
        rows = db.query("SELECT * FROM memories WHERE user_id=?", (self.user_id,))
        self.assertEqual(len(rows), 1)

    def test_different_day_not_merged(self):
        memory.remember(self.user_id, "主诉头晕", kind="episode", category="symptom",
                        occurred_at="2026-11-01T09:00:00+08:00")
        memory.remember(self.user_id, "主诉头晕", kind="episode", category="symptom",
                        occurred_at="2026-11-02T09:00:00+08:00")
        rows = db.query("SELECT * FROM memories WHERE user_id=?", (self.user_id,))
        self.assertEqual(len(rows), 2)

    def test_empty_content_rejected(self):
        with self.assertRaises(ValueError):
            memory.remember(self.user_id, "   ")


class SearchTest(MemoryTestBase):
    def setUp(self):
        super().setUp()
        now = datetime.now().astimezone()
        memory.remember(self.user_id, "夜间如厕跌倒，右侧髋部疼痛", kind="episode",
                        category="fall", importance=0.9,
                        occurred_at=(now - timedelta(days=300)).isoformat(timespec="seconds"))
        memory.remember(self.user_id, "晨起头晕，自测血压 158/96", kind="episode",
                        category="symptom", importance=0.8,
                        occurred_at=(now - timedelta(days=2)).isoformat(timespec="seconds"))
        memory.remember(self.user_id, "对青霉素过敏", kind="fact", category="allergy",
                        importance=1.0, occurred_at="2020-01-01T09:00:00+08:00")

    def test_relevant_episode_ranked_first(self):
        hits = memory.search(self.user_id, "跌倒", limit=3)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["category"], "fall")
        self.assertGreater(hits[0]["score"], 0.4)

    def test_recency_helps_without_query(self):
        hits = memory.search(self.user_id, "", limit=3)
        self.assertTrue(hits)
        # 没有查询词时，近期事件应排在很老的过敏事实之前
        self.assertEqual(hits[0]["category"], "symptom")

    def test_other_user_isolated(self):
        hits = memory.search("u_other", "跌倒", limit=3)
        self.assertEqual(hits, [])

    def test_access_count_increases(self):
        hits = memory.search(self.user_id, "血压", limit=1)
        row = db.query_one("SELECT access_count FROM memories WHERE id=?", (hits[0]["id"],))
        self.assertGreaterEqual(row["access_count"], 1)


class ContextTest(MemoryTestBase):
    def test_context_has_four_layers_and_budget(self):
        memory.remember(self.user_id, "对青霉素过敏", kind="fact", category="allergy", importance=1.0)
        memory.remember(self.user_id, "2026-10 月度小结：血压均值 143/91，偏高。",
                        kind="summary", category="monthly", importance=0.7,
                        occurred_at="2026-10-31T20:00:00+08:00")
        memory.remember(self.user_id, "主诉胸闷气短，分诊黄色，已通知监护人。",
                        kind="episode", category="symptom", importance=0.8,
                        occurred_at="2026-09-20T20:00:00+08:00")
        db.execute(
            "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (self.user_id, None, "blood_pressure_sys", 151, "mmHg", db.now(), "manual", "valid"),
        )
        ctx = memory.build_context(self.user_id, "最近头晕，血压高", budget_chars=900)
        self.assertLessEqual(ctx["chars"], 900)
        self.assertIn("长期档案", ctx["text"])
        self.assertIn("青霉素", ctx["text"])
        self.assertIn("当前数据快照", ctx["text"])
        self.assertGreaterEqual(len(ctx["sections"]), 4)
        self.assertTrue(ctx["memory_ids"])

    def test_recall_note_from_relevant_memory(self):
        memory.remember(self.user_id, "2026-03-07 因头晕、血压 150/95 到社区医院就诊，医生调整了降压药。",
                        kind="episode", category="visit", importance=0.9,
                        occurred_at="2026-03-07T15:30:00+08:00")
        ctx = memory.build_context(self.user_id, "上次医生是怎么说的？", budget_chars=1200)
        note = memory.recall_note(ctx)
        self.assertIn("我还记得", note)
        self.assertIn("2026-03-07", note)
        self.assertIn("降压药", note)

    def test_context_without_data(self):
        ctx = memory.build_context("u_other", "", budget_chars=600)
        self.assertIsInstance(ctx["text"], str)
        self.assertLessEqual(ctx["chars"], 700)


class WorkingMemoryTest(MemoryTestBase):
    def test_history_is_bounded(self):
        transcript = [{"role": "user", "text": f"第{i}次：头晕，血压 {140 + i}/90"}
                      for i in range(30)]
        history = memory.working_history(transcript, max_chars=200)
        self.assertLessEqual(len(history), 260)
        self.assertIn("第29次", history)

    def test_session_summary(self):
        transcript = []
        for i in range(10):
            transcript.append({"role": "user", "text": f"第{i}天头晕，血压 150/95，吃了氨氯地平"})
            transcript.append({"role": "agent", "text": "建议复测血压并注意休息。"})
        result = memory.maybe_summarize_session("s_test", self.user_id, transcript)
        self.assertIsNotNone(result)
        self.assertIn("头晕", result["summary"])
        again = memory.maybe_summarize_session("s_test", self.user_id, transcript)
        self.assertEqual(again["summary"], result["summary"])
        history = memory.working_history(transcript, summary=result["summary"], max_chars=300)
        self.assertIn("更早对话摘要", history)


class CaptureTest(MemoryTestBase):
    def test_capture_red_chat(self):
        result = {
            "level": "red", "name": "胸闷气短", "matched_condition_id": "chest_pain",
            "suggest_120": True, "notify": "immediate",
        }
        created = memory_extract.capture_chat(self.user_id, "胸口闷，喘不上气，出了一身汗", result,
                                              session_id="s_1")
        self.assertTrue(created)
        symptom = [m for m in created if m["category"] == "symptom"]
        self.assertTrue(symptom)
        self.assertAlmostEqual(symptom[0]["importance"], 0.95)
        self.assertIn("120", symptom[0]["content"])
        self.assertIn("已通知监护人", symptom[0]["content"])

    def test_capture_self_reported_bp(self):
        result = {"level": "yellow", "name": "血压偏高", "matched_condition_id": "hypertension",
                  "suggest_120": False, "notify": "guardian"}
        created = memory_extract.capture_chat(self.user_id, "今天量血压 155/96", result)
        metric = [m for m in created if m["category"] == "metric"]
        self.assertTrue(metric)
        self.assertIn("155.0", metric[0]["content"])

    def test_medication_stop_memory(self):
        result = {"level": "green", "name": "通用建议", "matched_condition_id": "general"}
        created = memory_extract.capture_chat(self.user_id, "我觉得血压正常了，就把药停了", result)
        med = [m for m in created if m["category"] == "medication"]
        self.assertTrue(med)
        self.assertGreaterEqual(med[0]["importance"], 0.8)

    def test_observe_metric_dedupes_within_window(self):
        first = memory_extract.observe_metric(self.user_id, "blood_pressure_sys", 160, "mmHg")
        second = memory_extract.observe_metric(self.user_id, "blood_pressure_sys", 162, "mmHg")
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        normal = memory_extract.observe_metric(self.user_id, "blood_pressure_sys", 120, "mmHg")
        self.assertIsNone(normal)


class ConsolidateTest(MemoryTestBase):
    def _seed_months(self):
        now = datetime.now()
        for offset in range(0, 90, 2):
            day = now - timedelta(days=offset)
            db.execute(
                "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (self.user_id, None, "blood_pressure_sys", 150, "mmHg",
                 day.isoformat(timespec="seconds"), "device", "valid"),
            )
            db.execute(
                "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (self.user_id, None, "blood_pressure_dia", 94, "mmHg",
                 day.isoformat(timespec="seconds"), "device", "valid"),
            )
        db.execute(
            "INSERT INTO reminders(id,user_id,kind,title,detail,cron,enabled,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("rem_test", self.user_id, "medication", "服药", "", "08:00", 1, db.now()),
        )
        for i in range(3):
            db.execute(
                "INSERT INTO adherence_logs(reminder_id,user_id,taken,taken_at,note) VALUES(?,?,?,?,?)",
                ("rem_test", self.user_id, 1 if i < 2 else 0, db.now(), ""),
            )

    def test_monthly_and_yearly_summary(self):
        self._seed_months()
        result = memory_extract.consolidate(self.user_id, months=36)
        self.assertGreaterEqual(result["months"], 1)
        summaries = db.query(
            "SELECT * FROM memories WHERE user_id=? AND kind='summary' AND category='monthly'",
            (self.user_id,),
        )
        self.assertTrue(summaries)
        self.assertTrue(any("血压均值" in s["content"] for s in summaries))
        profile = memory.profile(self.user_id)
        self.assertIn("高血压", profile["chronic"])
        # 幂等：再次整理不应产生重复
        before = db.query_one("SELECT COUNT(*) c FROM memories WHERE user_id=?", (self.user_id,))["c"]
        memory_extract.consolidate(self.user_id, months=36)
        after = db.query_one("SELECT COUNT(*) c FROM memories WHERE user_id=?", (self.user_id,))["c"]
        self.assertEqual(before, after)

    def test_trend_memory_with_six_months(self):
        now = datetime.now()
        for month in range(8):
            day = now - timedelta(days=30 * (7 - month))
            db.execute(
                "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (self.user_id, None, "blood_pressure_sys", 155 - month * 3, "mmHg",
                 day.isoformat(timespec="seconds"), "device", "valid"),
            )
        memory_extract.consolidate(self.user_id, months=36)
        trend = db.query_one(
            "SELECT * FROM memories WHERE user_id=? AND category='trend'", (self.user_id,)
        )
        self.assertIsNotNone(trend)
        self.assertIn("长期趋势", trend["content"])


class ForgetTest(MemoryTestBase):
    def test_archive_stale_low_importance(self):
        old = "2024-01-01T09:00:00+08:00"
        memory.remember(self.user_id, "某次轻微不适，已缓解", kind="episode",
                        category="symptom", importance=0.2, occurred_at=old)
        memory.remember(self.user_id, "对青霉素过敏", kind="fact", category="allergy",
                        importance=1.0, occurred_at=old)
        archived = memory.archive_stale(self.user_id, days=180, threshold=0.3)
        self.assertEqual(archived, 1)
        rows = db.query("SELECT kind, status FROM memories WHERE user_id=?", (self.user_id,))
        statuses = {r["kind"]: r["status"] for r in rows}
        self.assertEqual(statuses["episode"], "archived")
        self.assertEqual(statuses["fact"], "active")

    def test_delete_soft_and_hard(self):
        m = memory.remember(self.user_id, "测试记忆", kind="fact", category="note")
        self.assertTrue(memory.delete(m["id"]))
        self.assertEqual(memory.get(m["id"])["status"], "deleted")
        self.assertTrue(memory.delete(m["id"], hard=True))
        self.assertIsNone(memory.get(m["id"]))


class ReportTest(MemoryTestBase):
    def test_report_contains_long_term_and_memory(self):
        now = datetime.now()
        for offset in (1, 10, 100, 300):
            db.execute(
                "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (self.user_id, None, "blood_pressure_sys", 148, "mmHg",
                 (now - timedelta(days=offset)).isoformat(timespec="seconds"), "device", "valid"),
            )
        memory.remember(self.user_id, "2025-12-17 夜间跌倒，右侧髋部疼痛。", kind="episode",
                        category="fall", importance=0.9, occurred_at="2025-12-17T22:00:00+08:00")
        report = reports.generate_report(self.user_id, "weekly")
        self.assertIn("long_term", report)
        self.assertIn("narrative", report["long_term"])
        self.assertTrue(report["long_term"]["memory_digest"])
        self.assertEqual(report["summary"]["label"], "周报")
        saved = db.query(
            "SELECT * FROM memories WHERE user_id=? AND category='report'", (self.user_id,)
        )
        self.assertTrue(saved)

    def test_yearly_report_supported(self):
        report = reports.generate_report(self.user_id, "yearly")
        self.assertEqual(report["summary"]["label"], "年报")
        self.assertIn("baseline_label", report["long_term"])

    def test_export_includes_memory_digest(self):
        exported = reports.export_report(self.user_id, "monthly")
        self.assertIn("longTerm", exported)
        self.assertIn("memoryDigest", exported)


class SafetyTest(MemoryTestBase):
    """记忆不能改变本地规则引擎对危急症状的判定。"""

    def test_memory_does_not_downgrade_red(self):
        memory.remember(self.user_id, "历史记录：2026-01-01 胸闷，已缓解", kind="episode",
                        category="symptom", importance=0.6)
        ctx = memory.build_context(self.user_id, "现在胸口很闷")
        result = triage.triage("胸口疼，喘不上气", memory_context=ctx["text"])
        self.assertEqual(result["level"], "red")
        self.assertTrue(result["suggest_120"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
