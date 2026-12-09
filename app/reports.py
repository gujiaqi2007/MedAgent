"""周报/月报/季报/年报生成引擎：聚合指标 → 趋势/异常/生活建议 → 长期记忆 → 持久化与导出。

长期记忆接⼊：报告不仅看本周期，还会对比 90 天 / 365 天基线，并调取 Agent 记忆库中的
关键既往事件（跌倒、调药、胸闷等），让监护人/医生看到「这个人的连续故事」而不是孤立数字。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import advice
from . import config
from . import database as db
from . import memory
from . import memory_extract

DAYS = {"weekly": 7, "monthly": 30, "quarterly": 90, "yearly": 365}
LABEL = {"weekly": "周报", "monthly": "月报", "quarterly": "季报", "yearly": "年报"}


def _period_bounds(days: int) -> tuple[str, str, str, str]:
    end = datetime.now()
    start = end - timedelta(days=days)
    prev_start = start - timedelta(days=days)
    return (
        start.isoformat(timespec="seconds"),
        end.isoformat(timespec="seconds"),
        prev_start.isoformat(timespec="seconds"),
        start.isoformat(timespec="seconds"),
    )


def _agg(user_id: str, start: str, end: str) -> dict[str, dict]:
    """聚合区间内各指标的统计量。"""
    rows = db.query(
        "SELECT type, value, measured_at FROM metrics "
        "WHERE user_id=? AND measured_at>=? AND measured_at<=? ORDER BY measured_at",
        (user_id, start, end),
    )
    out: dict[str, dict] = {}
    for r in rows:
        t = r["type"]
        v = r["value"]
        if t not in out:
            out[t] = {"values": [], "count": 0}
        out[t]["values"].append(v)
        out[t]["count"] += 1
    for t, d in out.items():
        vals = d["values"]
        d["latest"] = vals[-1]
        d["avg"] = round(sum(vals) / len(vals), 2)
        d["min"] = min(vals)
        d["max"] = max(vals)
    return out


def _detect_anomalies(agg: dict[str, dict]) -> list[dict]:
    """按参考区间标记异常。"""
    anomalies: list[dict] = []
    for t, ref in config.METRIC_REFERENCE.items():
        if t not in agg:
            continue
        latest = agg[t]["latest"]
        low, high = ref["low"], ref["high"]
        if latest < low or latest > high:
            anomalies.append({
                "type": t,
                "label": ref["label"],
                "unit": ref["unit"],
                "latest": latest,
                "reference": f"{low}–{high}",
                "direction": "high" if latest > high else "low",
            })
    return anomalies


def _trend(cur: dict, prev: dict) -> dict[str, str]:
    trends: dict[str, str] = {}
    for t in cur:
        if t not in prev:
            trends[t] = "新记录"
            continue
        delta = cur[t]["avg"] - prev[t]["avg"]
        if abs(delta) < 0.5:
            trends[t] = "平稳"
        elif delta > 0:
            trends[t] = "上升"
        else:
            trends[t] = "下降"
    return trends


def _avg_by_type(user_id: str, days: int) -> dict[str, dict]:
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT type, AVG(value) AS avg, COUNT(*) AS n FROM metrics "
        "WHERE user_id=? AND measured_at>=? GROUP BY type",
        (user_id, since),
    )
    return {r["type"]: {"avg": round(float(r["avg"]), 2), "count": int(r["n"])} for r in rows}


def _avg_by_type_between(user_id: str, start_days_ago: int, end_days_ago: int) -> dict[str, dict]:
    """取 [start_days_ago, end_days_ago) 区间的均值，用于「上一周期」对比。"""
    start = (datetime.now() - timedelta(days=start_days_ago)).isoformat(timespec="seconds")
    end = (datetime.now() - timedelta(days=end_days_ago)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT type, AVG(value) AS avg, COUNT(*) AS n FROM metrics "
        "WHERE user_id=? AND measured_at>=? AND measured_at<? GROUP BY type",
        (user_id, start, end),
    )
    return {r["type"]: {"avg": round(float(r["avg"]), 2), "count": int(r["n"])} for r in rows}


def _symptom_history(user_id: str, days: int) -> dict:
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT triage_level, extracted, tag, started_at, advice FROM symptom_sessions "
        "WHERE user_id=? AND started_at>=? ORDER BY started_at DESC",
        (user_id, since),
    )
    levels = {"red": 0, "yellow": 0, "green": 0}
    recent = []
    for r in rows:
        level = r.get("triage_level") or "green"
        levels[level] = levels.get(level, 0) + 1
        extracted = db.loads(r.get("extracted"), {}) or {}
        recent.append({
            "at": r.get("started_at"),
            "level": level,
            "condition": extracted.get("name") or r.get("tag") or extracted.get("condition") or "",
            "advice": (r.get("advice") or "")[:80],
        })
    return {"total": len(rows), "levels": levels, "recent": recent[:5]}


def _adherence(user_id: str, days: int) -> dict:
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    row = db.query_one(
        "SELECT COUNT(*) AS total, COALESCE(SUM(taken),0) AS taken FROM adherence_logs "
        "WHERE user_id=? AND taken_at>=?", (user_id, since),
    ) or {"total": 0, "taken": 0}
    total = int(row.get("total") or 0)
    taken = int(row.get("taken") or 0)
    return {"taken": taken, "total": total,
            "rate": round(taken / total, 3) if total else None}


def _alert_history(user_id: str, days: int) -> dict:
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT severity, COUNT(*) AS c FROM alerts WHERE user_id=? AND created_at>=? GROUP BY severity",
        (user_id, since),
    )
    out = {r["severity"]: int(r["c"]) for r in rows}
    out["total"] = sum(out.values())
    return out


def _memory_digest(user_id: str, days: int) -> list[dict]:
    """报告用的记忆摘要：稳定事实 + 与本周期相关的既往事件/小结。"""
    digest: list[dict] = []
    seen_content: set[str] = set()
    seen_ids: set[str] = set()
    for f in memory.profile(user_id)["facts"][:6]:
        key = str(f.get("content"))[:40]
        if key in seen_content:
            continue
        seen_content.add(key)
        digest.append({"at": f.get("at"), "kind": "fact",
                       "kind_label": memory.KIND_LABEL["fact"],
                       "content": f.get("content")})
    query = "长期健康 慢性病 用药 主诉 异常 跌倒 就诊 血压 血糖"
    for h in memory.search(user_id, query, limit=6, budget_chars=1200):
        if h["id"] in seen_ids:
            continue
        seen_ids.add(h["id"])
        digest.append({"at": h.get("occurred_at"), "kind": h["kind"],
                       "kind_label": h["kind_label"], "content": h.get("content"),
                       "why": h.get("why")})
    return digest[:8]


def _long_term(user_id: str, days: int, current: dict | None = None) -> dict:
    """长期上下文：记录跨度、90/365 天基线、症状史、依从性、告警、记忆摘要与一句话叙述。"""
    now = datetime.now()
    first = db.query_one(
        "SELECT MIN(measured_at) AS m, COUNT(*) AS c FROM metrics WHERE user_id=?", (user_id,)
    ) or {}
    last = db.query_one("SELECT MAX(measured_at) AS m FROM metrics WHERE user_id=?", (user_id,)) or {}
    span_days = 0
    if first.get("m"):
        try:
            span_days = max(0, (now - datetime.fromisoformat(str(first["m"]).replace("Z", "+00:00"))
                                .replace(tzinfo=None)).days)
        except ValueError:
            span_days = 0

    baseline_90 = _avg_by_type(user_id, 90)
    baseline_365 = _avg_by_type(user_id, 365)
    if days >= 365:
        baseline_period = _avg_by_type_between(user_id, 730, 365)
        baseline_label = "上一周期（上一年）"
    else:
        baseline_period = baseline_365
        baseline_label = "近 12 个月"
    current = current if current is not None else _agg(user_id, *(_period_bounds(days)[:2]))
    comparison = []
    for t, cur in current.items():
        ref = config.METRIC_REFERENCE.get(t)
        base = baseline_period.get(t, {}).get("avg")
        if not ref or base in (None, 0):
            continue
        change = round((cur["avg"] - base) / base * 100, 1)
        comparison.append({
            "type": t,
            "label": ref["label"],
            "unit": ref["unit"],
            "current": cur["avg"],
            "baseline_90": baseline_90.get(t, {}).get("avg"),
            "baseline_365": baseline_365.get(t, {}).get("avg"),
            "baseline_used": base,
            "change_pct": change,
            "direction": "上升" if change > 3 else "下降" if change < -3 else "平稳",
        })

    symptoms = _symptom_history(user_id, max(90, days))
    adherence = _adherence(user_id, 30)
    alerts = _alert_history(user_id, max(90, days))
    digest = _memory_digest(user_id, days)

    bits = [f"健康记录跨度约 {max(1, round(span_days / 30))} 个月，共 {first.get('c') or 0} 条指标"]
    if symptoms["total"]:
        lv = symptoms["levels"]
        bits.append(f"近 {max(90, days)} 天主诉 {symptoms['total']} 次"
                    f"（危急 {lv.get('red', 0)}、需关注 {lv.get('yellow', 0)}）")
    if adherence["rate"] is not None:
        bits.append(f"近 30 天用药依从率 {round(adherence['rate'] * 100)}%")
    bp = next((c for c in comparison if c["type"] == "blood_pressure_sys"), None)
    if bp:
        bits.append(f"本周期收缩压均值 {bp['current']}，较{baseline_label}"
                    f"{'高' if bp['change_pct'] > 0 else '低'} {abs(bp['change_pct'])}%")
    narrative = "；".join(bits) + "。"

    return {
        "span_days": span_days,
        "first_record": first.get("m"),
        "last_record": last.get("m"),
        "baseline_90": baseline_90,
        "baseline_365": baseline_365,
        "baseline_period": baseline_period,
        "baseline_label": baseline_label,
        "comparison": comparison,
        "symptoms": symptoms,
        "adherence_30": adherence,
        "alerts": alerts,
        "memory_digest": digest,
        "narrative": narrative,
    }


def generate_report(user_id: str, report_type: str, *, persist: bool = False) -> dict:
    if report_type not in DAYS:
        report_type = "weekly"
    days = DAYS[report_type]
    start, end, prev_start, prev_end = _period_bounds(days)
    agg = _agg(user_id, start, end)
    prev_agg = _agg(user_id, prev_start, prev_end)
    anomalies = _detect_anomalies(agg)
    trends = _trend(agg, prev_agg)

    user = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    latest = {t: d["latest"] for t, d in agg.items()}
    tips = advice.generate_advice(user or {}, latest, anomalies)
    long_term = _long_term(user_id, days, agg)

    summary = {
        "report_type": report_type,
        "label": LABEL[report_type],
        "period_start": start,
        "period_end": end,
        "metric_count": len(agg),
        "anomaly_count": len(anomalies),
        "metrics": {
            t: {
                "label": config.METRIC_REFERENCE.get(t, {}).get("label", t),
                "unit": config.METRIC_REFERENCE.get(t, {}).get("unit", ""),
                "latest": d["latest"],
                "avg": d["avg"],
                "min": d["min"],
                "max": d["max"],
                "count": d["count"],
                "trend": trends.get(t, "平稳"),
            }
            for t, d in agg.items()
        },
        "long_term": long_term,
    }

    if persist:
        report_id = db.new_id("r_")
        db.execute(
            "INSERT INTO reports(id,user_id,type,period_start,period_end,summary,anomalies,advice,generated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (report_id, user_id, report_type, start, end,
             db.dumps(summary), db.dumps(anomalies), db.dumps(tips), db.now()),
        )
    else:
        report_id = None
    out = {
        "id": report_id,
        "user_id": user_id,
        "summary": summary,
        "anomalies": anomalies,
        "advice": tips,
        "long_term": long_term,
        "generated_at": db.now(),
    }
    try:
        memory_extract.capture_report(out)
    except Exception as e:  # noqa: BLE001 - 报告生成不因记忆写入失败而中断
        print(f"[memory] capture_report failed: {e}")
    return out


def export_report(user_id: str, report_type: str) -> dict:
    """导出结构化数据（接近 FHIR Observation 形态），可作为医生诊断凭据。"""
    if report_type not in DAYS:
        report_type = "weekly"
    report = generate_report(user_id, report_type, persist=True)
    user = db.query_one("SELECT id,name,gender,birth_date,medical_history,allergies,current_medications FROM users WHERE id=?", (user_id,))
    observations = []
    for t, m in report["summary"]["metrics"].items():
        observations.append({
            "resourceType": "Observation",
            "code": t,
            "label": m["label"],
            "unit": m["unit"],
            "value": m["latest"],
            "period": {"start": report["summary"]["period_start"], "end": report["summary"]["period_end"]},
            "trend": m["trend"],
            "referenceRange": {
                "low": config.METRIC_REFERENCE.get(t, {}).get("low"),
                "high": config.METRIC_REFERENCE.get(t, {}).get("high"),
            },
        })
    return {
        "patient": user or {"id": user_id},
        "reportType": report_type,
        "period": {"start": report["summary"]["period_start"], "end": report["summary"]["period_end"]},
        "anomalies": report["anomalies"],
        "advice": report["advice"],
        "observations": observations,
        "longTerm": report.get("long_term"),
        "memoryDigest": (report.get("long_term") or {}).get("memory_digest", []),
        "disclaimer": "本数据为居家健康监测记录，供医生参考，不构成诊断。",
    }
