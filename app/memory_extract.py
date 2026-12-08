"""记忆抽取与整理：把业务数据 / 对话转成记忆，并定期做「反思式压缩」。

写入流水线
----------
对话 ──► capture_chat ──► 主诉事件 + 自述指标 + 用药/跌倒/睡眠等片段
指标 ──► observe_metric ──► 只记录超出参考范围且 12 小时内不重复的观察记忆
告警 ──► capture_alert ──► 危急/提醒事件
医嘱 ──► capture_order ──► 长期用药事实
报告 ──► capture_report ──► 报告摘要（按周期去重）
筛查 ──► capture_assessment ──► 情绪评估

整理（consolidate）
-------------------
把逐条情景记忆/指标压缩成「月度小结 → 年度小结 → 长期趋势」，并生成长期画像快照。
全部为确定性规则（不依赖大模型），离线可用；有 LLM 时只影响对话表达，不影响压缩结果。
"""
from __future__ import annotations

import re
import threading
from collections import Counter
from datetime import datetime, timedelta

from . import config
from . import database as db
from . import memory

LEVEL_LABEL = {"red": "红色（危急）", "yellow": "黄色（需关注）", "green": "绿色（可居家观察）"}

_SYMPTOM_WORDS = (
    "疼", "痛", "头晕", "眩晕", "胸闷", "胸痛", "心慌", "气短", "喘", "咳嗽", "咳",
    "发烧", "发热", "恶心", "呕吐", "腹泻", "拉肚子", "便秘", "麻木", "无力", "乏力",
    "没力气", "水肿", "肿", "睡不着", "失眠", "不舒服", "难受", "食欲", "没胃口",
)
_FALL_WORDS = ("跌倒", "摔倒", "摔了", "滑倒", "站不稳")
_MOOD_WORDS = ("心情", "情绪", "抑郁", "难过", "孤独", "焦虑", "不想活", "没意思")
_SLEEP_WORDS = ("睡不着", "失眠", "睡眠", "早醒", "多梦")
_APPETITE_WORDS = ("没胃口", "吃不下", "食欲", "不想吃", "吃得少")
_MED_WORDS = ("停药", "漏服", "忘吃药", "加药", "减药", "换药", "吃了药", "服药", "吃药")

_PRIORITY_TYPES = (
    "blood_pressure_sys", "blood_pressure_dia", "blood_glucose", "heart_rate",
    "blood_oxygen", "temperature", "sleep_hours", "steps", "weight",
)


def _now() -> datetime:
    return datetime.now().astimezone()


def _clip(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: max(0, n - 1)].rstrip() + "…"


def _level_importance(level: str) -> float:
    return {"red": 0.95, "yellow": 0.8}.get(level, 0.45)


# ---------------------------------------------------------------------------
# 对话抽取
# ---------------------------------------------------------------------------
def _extract_readings(text: str) -> list[tuple[str, float, str]]:
    out: list[tuple[str, float, str]] = []
    bp = re.search(r"(?:血压|收缩压|高压)[^\d]{0,6}(\d{2,3})\s*[/／比]\s*(\d{2,3})", text)
    if bp:
        sys_v, dia_v = float(bp.group(1)), float(bp.group(2))
        if 60 <= sys_v <= 260 and 30 <= dia_v <= 160:
            out.append(("blood_pressure_sys", sys_v, "mmHg"))
            out.append(("blood_pressure_dia", dia_v, "mmHg"))
    rules = [
        (r"(?:血糖|空腹血糖)[^\d]{0,6}(\d+(?:\.\d+)?)", "blood_glucose", "mmol/L"),
        (r"(?:血氧|氧饱和度)[^\d]{0,6}(\d{2,3})", "blood_oxygen", "%"),
        (r"(?:心率|心跳)[^\d]{0,6}(\d{2,3})", "heart_rate", "次/分"),
        (r"(?:体温)[^\d]{0,6}(3[5-9](?:\.\d)?)", "temperature", "℃"),
        (r"(?:体重)[^\d]{0,6}(\d{2,3}(?:\.\d)?)", "weight", "kg"),
    ]
    for pattern, mtype, unit in rules:
        m = re.search(pattern, text)
        if not m:
            continue
        try:
            value = float(m.group(1))
        except ValueError:
            continue
        out.append((mtype, value, unit))
    # 去重（同类型只保留第一次）
    seen: set[str] = set()
    unique = []
    for item in out:
        if item[0] not in seen:
            seen.add(item[0])
            unique.append(item)
    return unique


def _extract_details(text: str) -> list[str]:
    details: list[str] = []
    duration = re.search(r"(?:持续|已经|有|大约|差不多)?\s*(\d+|半|几)\s*(?:个)?\s*(小时|天|周|月|年)", text)
    if duration:
        details.append(f"持续时间约{duration.group(1)}{duration.group(2)}")
    hits = [w for w in _SYMPTOM_WORDS if w in text]
    if hits:
        details.append("提及：" + "、".join(dict.fromkeys(hits)))
    if "医院" in text or "就诊" in text or "看了医生" in text:
        details.append("提到就诊")
    return details


def _looks_symptom(text: str) -> bool:
    return any(w in text for w in _SYMPTOM_WORDS)


def capture_chat(
    user_id: str,
    message: str,
    result: dict,
    *,
    session_id: str = "",
    occurred_at: str | None = None,
) -> list[dict]:
    """把一轮对话中的「可长期复用信息」写入记忆（不是把聊天记录全量入库）。"""
    text = (message or "").strip()
    if len(text) < 4:
        return []
    occurred_at = occurred_at or db.now()
    created: list[dict] = []
    level = str(result.get("level") or "green")
    cond_id = str(result.get("matched_condition_id") or "")
    name = str(result.get("name") or "")

    tags = [t for t in [cond_id, level] if t]
    category = "symptom"
    if any(w in text for w in _FALL_WORDS):
        category = "fall"
    elif any(w in text for w in _MOOD_WORDS):
        category = "mood"
    elif any(w in text for w in _SLEEP_WORDS):
        category = "sleep"
    elif any(w in text for w in _APPETITE_WORDS):
        category = "appetite"

    if category != "symptom" or level in ("red", "yellow") or cond_id not in ("", "general") or _looks_symptom(text):
        details = _extract_details(text)
        content = f"主诉「{_clip(text, 80)}」；分诊：{LEVEL_LABEL.get(level, level)}"
        if name and name != "通用建议":
            content += f"（{name}）"
        if details:
            content += "；" + "，".join(details)
        if result.get("suggest_120"):
            content += "；已建议拨打 120"
        if result.get("notify") in ("guardian", "immediate"):
            content += "；已通知监护人"
        importance = _level_importance(level)
        if category == "fall":
            importance = max(importance, 0.85)
        elif category == "mood":
            importance = max(importance, 0.6)
        created.append(memory.remember(
            user_id, content, kind="episode", category=category, importance=importance,
            source="chat", source_ref=session_id, occurred_at=occurred_at, tags=tags,
            data={"level": level, "condition": cond_id, "message": _clip(text, 120)},
        ))

    # 用户自述的指标读数（例如「今天血压 150/95」）
    for mtype, value, unit in _extract_readings(text)[:2]:
        ref = config.METRIC_REFERENCE.get(mtype, {})
        abnormal = ref and (value < ref["low"] or value > ref["high"])
        label = ref.get("label", mtype)
        content = f"自述{label} {value}{unit}"
        if abnormal:
            content += f"（参考 {ref['low']}–{ref['high']}）"
        created.append(memory.remember(
            user_id, content, kind="observation", category="metric",
            importance=0.8 if abnormal else 0.55, source="chat", source_ref=session_id,
            occurred_at=occurred_at, tags=[mtype],
            data={"type": mtype, "value": value, "unit": unit, "abnormal": bool(abnormal)},
        ))

    # 用药相关变化：停药、漏服、换药对慢病管理非常关键
    med_hits = [w for w in _MED_WORDS if w in text]
    if "药" in text and any(w in text for w in ("停", "漏", "换", "加", "减", "忘")):
        med_hits.append("用药变化")
    if med_hits:
        importance = 0.85 if ("停" in text or "换" in text) else 0.7
        created.append(memory.remember(
            user_id, f"用药相关：{_clip(text, 100)}", kind="episode", category="medication",
            importance=importance, source="chat", source_ref=session_id,
            occurred_at=occurred_at, tags=med_hits,
        ))
    return created[:4]


# ---------------------------------------------------------------------------
# 指标 / 告警 / 医嘱 / 报告 / 筛查
# ---------------------------------------------------------------------------
def observe_metric(user_id: str, mtype: str, value: float, unit: str = "",
                   *, measured_at: str | None = None) -> dict | None:
    """指标异常观察：超出参考范围才记，12 小时内同类型只记一次。"""
    ref = config.METRIC_REFERENCE.get(mtype)
    if not ref:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if ref["low"] <= value <= ref["high"]:
        return None
    if measured_at:
        dt = memory._parse_dt(measured_at)
        if dt is not None and (_now() - dt).days > 2:
            return None
    since = (_now() - timedelta(hours=12)).isoformat(timespec="seconds")
    recent = db.query_one(
        "SELECT id FROM memories WHERE user_id=? AND category='metric_anomaly' "
        "AND tags LIKE ? AND occurred_at>=?",
        (user_id, f'%"{mtype}"%', since),
    )
    if recent:
        return None
    direction = "高于" if value > ref["high"] else "低于"
    content = (f"测得{ref['label']} {value}{unit or ref['unit']}"
               f"（{direction}参考 {ref['low']}–{ref['high']}）")
    return memory.remember(
        user_id, content, kind="observation", category="metric_anomaly",
        importance=0.7, source="metric", occurred_at=measured_at or db.now(),
        tags=[mtype], data={"type": mtype, "value": value, "unit": unit or ref["unit"]},
    )


def capture_alert(alert: dict) -> dict | None:
    severity = str(alert.get("severity") or "info")
    importance = {"red": 0.9, "yellow": 0.75, "info": 0.3}.get(severity, 0.4)
    content = f"触发{severity}告警：{alert.get('title')}。{_clip(alert.get('message') or '', 100)}"
    return memory.remember(
        alert["user_id"], content, kind="episode", category="alert", importance=importance,
        source="alert", source_ref=str(alert.get("id") or ""), occurred_at=alert.get("created_at") or db.now(),
        tags=[severity, alert.get("type") or "health"],
        dedupe_key=f"alert:{alert.get('id')}",
    )


def capture_order(order: dict) -> dict | None:
    parts = [p for p in [order.get("medication"), order.get("dosage"), order.get("frequency")] if p]
    content = f"医生开具医嘱：{order.get('title') or '医嘱'}"
    if parts:
        content += "（" + " ".join(parts) + "）"
    if order.get("instructions"):
        content += f"；注意事项：{_clip(order['instructions'], 60)}"
    if order.get("duration_days"):
        content += f"；疗程 {order['duration_days']} 天"
    return memory.remember(
        order["user_id"], content, kind="fact", category="medication", importance=0.9,
        source="order", source_ref=str(order.get("id") or ""),
        occurred_at=order.get("created_at") or db.now(),
        dedupe_key=f"order:{order.get('id')}",
    )


def capture_report(report: dict) -> dict | None:
    summary = report.get("summary") or {}
    anomalies = report.get("anomalies") or []
    advice = report.get("advice") or []
    content = (f"{summary.get('label', '健康报告')}（{str(summary.get('period_start', ''))[:10]}"
               f" 至 {str(summary.get('period_end', ''))[:10]}）："
               f"指标 {summary.get('metric_count', 0)} 项，异常 {summary.get('anomaly_count', 0)} 项")
    if anomalies:
        content += "；异常：" + "、".join(a.get("label", "") for a in anomalies[:4])
    if advice:
        content += "；建议：" + _clip(advice[0], 60)
    return memory.remember(
        report["user_id"], content, kind="summary", category="report", importance=0.55,
        source="report", source_ref=str(report.get("id") or ""),
        occurred_at=report.get("generated_at") or db.now(),
        dedupe_key=f"report:{summary.get('report_type')}:{str(summary.get('period_end'))[:10]}",
    )


def capture_assessment(user_id: str, result: dict, assessment_id: str = "") -> dict | None:
    content = f"情绪筛查：{result.get('score')} 分，{result.get('level')}。{_clip(result.get('advice') or '', 80)}"
    return memory.remember(
        user_id, content, kind="episode", category="mood",
        importance=0.75 if result.get("level") == "high" else 0.55,
        source="assessment", source_ref=assessment_id, occurred_at=db.now(),
    )


# ---------------------------------------------------------------------------
# 反思式整理：月度 / 年度 / 长期趋势 / 画像
# ---------------------------------------------------------------------------
def _metric_summary(rows: list[dict]) -> tuple[str, int]:
    """把一段时间的指标读数压缩成一句人话，返回 (文本, 异常读数次数)。"""
    by_type: dict[str, list[float]] = {}
    for r in rows:
        by_type.setdefault(r["type"], []).append(float(r["value"]))
    parts: list[str] = []
    abnormal = 0
    handled: set[str] = set()

    if "blood_pressure_sys" in by_type:
        sys_vals = by_type["blood_pressure_sys"]
        dia_vals = by_type.get("blood_pressure_dia") or []
        sys_avg = sum(sys_vals) / len(sys_vals)
        dia_avg = sum(dia_vals) / len(dia_vals) if dia_vals else None
        ref_sys = config.METRIC_REFERENCE["blood_pressure_sys"]
        abn = sum(1 for v in sys_vals if v > ref_sys["high"] or v < ref_sys["low"])
        abnormal += abn
        text = f"血压均值 {sys_avg:.0f}/{dia_avg:.0f} mmHg" if dia_avg else f"收缩压均值 {sys_avg:.0f} mmHg"
        if abn:
            text += f"（超参考 {abn} 次）"
        parts.append(text)
        handled.update({"blood_pressure_sys", "blood_pressure_dia"})

    for t in _PRIORITY_TYPES:
        if t in handled or t not in by_type:
            continue
        ref = config.METRIC_REFERENCE.get(t)
        if not ref:
            continue
        vals = by_type[t]
        avg = sum(vals) / len(vals)
        abn = sum(1 for v in vals if v > ref["high"] or v < ref["low"])
        abnormal += abn
        text = f"{ref['label']}均值 {avg:.1f}{ref['unit']}"
        if abn:
            text += f"（超参考 {abn} 次）"
        parts.append(text)

    return "；".join(parts), abnormal


def _month_metrics(user_id: str, ym: str) -> list[dict]:
    return db.query(
        "SELECT type, value FROM metrics WHERE user_id=? AND substr(measured_at,1,7)=?",
        (user_id, ym),
    )


def _month_sessions(user_id: str, ym: str) -> dict:
    rows = db.query(
        "SELECT triage_level, extracted FROM symptom_sessions "
        "WHERE user_id=? AND substr(started_at,1,7)=?",
        (user_id, ym),
    )
    levels = Counter(r.get("triage_level") or "green" for r in rows)
    return {"count": len(rows), "levels": dict(levels)}


def _month_adherence(user_id: str, ym: str) -> tuple[int, int]:
    row = db.query_one(
        "SELECT COUNT(*) AS total, COALESCE(SUM(taken),0) AS taken FROM adherence_logs "
        "WHERE user_id=? AND substr(taken_at,1,7)=?",
        (user_id, ym),
    ) or {}
    return int(row.get("taken") or 0), int(row.get("total") or 0)


def _month_alerts(user_id: str, ym: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS c FROM alerts WHERE user_id=? AND substr(created_at,1,7)=?",
        (user_id, ym),
    ) or {}
    return int(row.get("c") or 0)


def _month_end(ym: str) -> datetime:
    year, month = int(ym[:4]), int(ym[5:7])
    first_next = datetime(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return first_next - timedelta(days=1)


def consolidate(user_id: str, *, months: int = 36, now: datetime | None = None) -> dict:
    """生成/更新月度、年度、趋势与画像记忆（幂等，可反复运行）。"""
    now = now or _now()
    ym_rows = db.query(
        "SELECT DISTINCT substr(measured_at,1,7) AS ym FROM metrics "
        "WHERE user_id=? AND measured_at IS NOT NULL ORDER BY ym",
        (user_id,),
    )
    months_list = [r["ym"] for r in ym_rows if r.get("ym")][-max(1, months):]
    created = merged = 0
    current_ym = now.strftime("%Y-%m")

    for ym in months_list:
        metrics = _month_metrics(user_id, ym)
        sessions = _month_sessions(user_id, ym)
        taken, total = _month_adherence(user_id, ym)
        alert_count = _month_alerts(user_id, ym)
        if not metrics and not sessions["count"] and not alert_count:
            continue
        m_text, abnormal = _metric_summary(metrics)
        bits = [f"记录指标 {len(metrics)} 条"]
        if m_text:
            bits.append(m_text)
        if sessions["count"]:
            lv = sessions["levels"]
            level_txt = "、".join(
                f"{'危急' if k == 'red' else '需关注' if k == 'yellow' else '居家'} {v} 次"
                for k, v in lv.items()
            )
            bits.append(f"主诉 {sessions['count']} 次（{level_txt}）")
        if total:
            bits.append(f"用药依从 {taken}/{total}")
        if alert_count:
            bits.append(f"告警 {alert_count} 条")
        label = f"{ym} 月度小结" if ym != current_ym else f"{ym} 本月至今"
        content = f"{label}：" + "；".join(bits) + "。"
        importance = min(0.85, 0.55 + 0.12 * min(abnormal, 2) + 0.05 * bool(sessions["count"]))
        occurred_dt = now if ym == current_ym else _month_end(ym).replace(hour=20).astimezone()
        row = memory.remember(
            user_id, content, kind="summary", category="monthly", importance=importance,
            source="consolidation",
            occurred_at=occurred_dt.isoformat(timespec="seconds"),
            dedupe_key=f"summary:month:{ym}",
        )
        created += 0 if row.get("merged") else 1
        merged += 1 if row.get("merged") else 0

    # ---- 年度小结 ----
    years = sorted({ym[:4] for ym in months_list})
    for year in years:
        yms = [ym for ym in months_list if ym.startswith(year)]
        rows: list[dict] = []
        sessions_total = 0
        taken_total = total_total = 0
        for ym in yms:
            rows.extend(_month_metrics(user_id, ym))
            sessions_total += _month_sessions(user_id, ym)["count"]
            t, tot = _month_adherence(user_id, ym)
            taken_total += t
            total_total += tot
        if not rows:
            continue
        m_text, abnormal = _metric_summary(rows)
        bits = [f"记录 {len(rows)} 条指标"]
        if m_text:
            bits.append(m_text)
        if sessions_total:
            bits.append(f"主诉 {sessions_total} 次")
        if total_total:
            bits.append(f"用药依从 {taken_total}/{total_total}")
        content = f"{year} 年度小结：" + "；".join(bits) + "。"
        occurred_dt = now if year == now.strftime("%Y") else datetime(int(year), 12, 31, 20)
        row = memory.remember(
            user_id, content, kind="summary", category="yearly", importance=0.8,
            source="consolidation", occurred_at=occurred_dt.astimezone().isoformat(timespec="seconds"),
            dedupe_key=f"summary:year:{year}",
        )
        created += 0 if row.get("merged") else 1
        merged += 1 if row.get("merged") else 0

    # ---- 长期趋势 ----
    trend = _trend_memory(user_id, now)
    if trend:
        created += 0 if trend.get("merged") else 1
        merged += 1 if trend.get("merged") else 0

    # ---- 长期画像快照 ----
    prof = memory.profile(user_id, now=now)
    refs = []
    for t, d in list(prof["baseline_365"].items())[:5]:
        ref = config.METRIC_REFERENCE.get(t)
        if ref:
            refs.append(f"{ref['label']} {d['avg']}{ref['unit']}")
    bits = [f"{prof['name']}"]
    if prof.get("age"):
        bits.append(f"{prof['age']} 岁")
    if prof["chronic"]:
        bits.append("慢性病 " + "、".join(prof["chronic"]))
    if prof["allergies"]:
        bits.append("过敏 " + "、".join(prof["allergies"]))
    if prof["medications"]:
        bits.append("长期用药 " + "、".join(prof["medications"]))
    if refs:
        bits.append("近 12 个月均值 " + "、".join(refs))
    if prof["span_days"]:
        bits.append(f"健康记录跨度约 {max(1, round(prof['span_days'] / 30))} 个月")
    row = memory.remember(
        user_id, "长期画像：" + "；".join(bits) + "。", kind="profile", category="profile",
        importance=1.0, source="consolidation", occurred_at=db.now(),
        dedupe_key="profile:current",
    )
    return {
        "months": len(months_list), "years": len(years),
        "created": created, "updated": merged,
        "total": memory.stats(user_id)["total"],
    }


def _trend_memory(user_id: str, now: datetime) -> dict | None:
    """把「最早 3 个月」与「最近 3 个月」的血压/血糖均值对比成一条长期趋势记忆。"""
    rows = db.query(
        "SELECT substr(measured_at,1,7) AS ym, type, AVG(value) AS avg FROM metrics "
        "WHERE user_id=? GROUP BY ym, type ORDER BY ym",
        (user_id,),
    )
    by_ym: dict[str, dict[str, float]] = {}
    for r in rows:
        if r.get("ym"):
            by_ym.setdefault(r["ym"], {})[r["type"]] = float(r["avg"])
    yms = sorted(by_ym)
    if len(yms) < 6:
        return None

    def avg_of(months: list[str], mtype: str) -> float | None:
        vals = [by_ym[m][mtype] for m in months if mtype in by_ym[m]]
        return sum(vals) / len(vals) if vals else None

    first, last = yms[:3], yms[-3:]
    parts = []
    for mtype, label in (("blood_pressure_sys", "收缩压"), ("blood_glucose", "空腹血糖")):
        a, b = avg_of(first, mtype), avg_of(last, mtype)
        if a is None or b is None:
            continue
        delta = b - a
        direction = "下降" if delta < -2 else "上升" if delta > 2 else "基本持平"
        parts.append(f"{label}由 {a:.1f} {direction}至 {b:.1f}")
    if not parts:
        return None
    content = (f"长期趋势（{yms[0]} 至 {yms[-1]}，约 {len(yms)} 个月）："
               + "；".join(parts) + "。")
    return memory.remember(
        user_id, content, kind="summary", category="trend", importance=0.75,
        source="consolidation", occurred_at=now.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        dedupe_key="summary:trend:overall",
    )


# ---------------------------------------------------------------------------
# 后台整理线程
# ---------------------------------------------------------------------------
_stop = threading.Event()
_thread: threading.Thread | None = None


def run_all_once(*, months: int = 36) -> dict:
    users = [r["user_id"] for r in db.query(
        "SELECT DISTINCT user_id FROM metrics WHERE measured_at IS NOT NULL"
    )]
    result = {"users": 0, "created": 0, "archived": 0}
    for uid in users:
        try:
            res = consolidate(uid, months=months)
            result["users"] += 1
            result["created"] += res.get("created", 0)
            result["archived"] += memory.archive_stale(uid)
        except Exception as e:  # noqa: BLE001
            print(f"[memory] consolidate {uid} failed: {e}")
    return result


def start_consolidator() -> None:
    """每 6 小时整理一次记忆：生成月度/年度/趋势小结，并归档低价值旧记忆。"""
    global _thread
    if not config.MEMORY_AUTO_CONSOLIDATE:
        return
    if _thread and _thread.is_alive():
        return
    _stop.clear()

    def _loop() -> None:
        _stop.wait(20)
        while not _stop.is_set():
            try:
                run_all_once()
            except Exception as e:  # noqa: BLE001
                print(f"[memory] consolidator error: {e}")
            _stop.wait(max(300, config.MEMORY_CONSOLIDATE_SECONDS))

    _thread = threading.Thread(target=_loop, daemon=True, name="memory-consolidator")
    _thread.start()


def stop_consolidator() -> None:
    _stop.set()
