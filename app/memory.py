"""长期记忆机制（Memory Agent）。

为什么需要它
------------
MedAgent 面向老年人 / 慢病人群，使用周期以「月、年」计：体检指标、主诉、医嘱、
跌倒、情绪、用药依从等数据会持续累积到几千条。如果每次对话或生成报告都把全部历史
塞进大模型，既超上下文、又贵、还会淹没当前问题。

本模块把「数据」变成「可管理的记忆」：

    写入（encode） → 存储（store） → 检索（retrieve） → 编排（compose）

记忆分层
--------
- 工作记忆：当前会话最近几轮 + 会话摘要（见 working_history / session_summaries），
  只服务于「这一次对话」的指代理解，不进入长期库。
- 情景记忆 episode：一次主诉、一次异常、一次跌倒、一次就诊……
- 观察记忆 observation：值得留意的指标异常（不是每条读数都记）。
- 摘要记忆 summary：按月 / 按年 / 按趋势压缩后的健康概况（由 consolidate 生成）。
- 稳定事实 fact：过敏史、慢病、长期用药、沟通偏好等，始终随上下文携带。
- 长期画像 profile：由档案 + 统计实时推导，用于报告和记忆面板展示。

检索打分（可直接在 API 里看到每一项的分值）
------------------------------------------
    score = 0.55 * 相关度 + 0.20 * 近因 + 0.15 * 重要度 + 0.10 * 类型先验

- 相关度：中文字符二元组 + 英文/数字 token，按用户记忆库内的 IDF 加权；
- 近因：按记忆类型设置半衰期（情景 30 天、观察 45 天、摘要 120 天、事实 365 天）；
- 重要度：写入时由风险级别 / 事件性质决定（红色 0.95、医嘱 0.9、偏好 0.7……）；
- 类型先验：事实 > 摘要 > 情景 > 观察。

安全边界
--------
记忆只用于「理解指代、补全背景、个性化表达」，**不改变分诊级别**。
分诊的红/黄/绿仍由 triage.py 的本地规则决定；LLM 看到的记忆带有「背景参考」标记，
不得把历史症状当成本轮主诉。用户可查看、置顶、删除自己的记忆。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache

from . import config
from . import database as db

KIND_LABEL = {
    "fact": "长期事实",
    "profile": "长期画像",
    "episode": "健康事件",
    "observation": "指标观察",
    "summary": "阶段小结",
}
CATEGORY_LABEL = {
    "symptom": "症状",
    "metric": "指标",
    "metric_anomaly": "指标异常",
    "medication": "用药",
    "visit": "就诊",
    "fall": "跌倒",
    "mood": "情绪",
    "sleep": "睡眠",
    "appetite": "饮食",
    "preference": "偏好",
    "alert": "告警",
    "report": "报告",
    "care": "照护",
    "chronic": "慢病",
    "allergy": "过敏",
    "social": "家庭",
    "profile": "画像",
    "monthly": "月度",
    "yearly": "年度",
    "trend": "趋势",
}
KIND_HALF_LIFE_DAYS = {
    "fact": 365.0,
    "profile": 365.0,
    "summary": 120.0,
    "episode": 30.0,
    "observation": 45.0,
}
KIND_PRIOR = {
    "fact": 1.0,
    "profile": 1.0,
    "summary": 0.9,
    "episode": 0.8,
    "observation": 0.7,
}
MAX_CONTENT_CHARS = 320
MAX_ITEM_CHARS = 150
MAX_ROWS = 600

# 检索时的同义词扩展：把口语词映射到指标 / 事件类别，提高中文短查询召回。
_SYNONYMS = {
    "血压": "blood_pressure",
    "收缩压": "blood_pressure_sys",
    "高压": "blood_pressure_sys",
    "舒张压": "blood_pressure_dia",
    "低压": "blood_pressure_dia",
    "血糖": "blood_glucose",
    "血氧": "blood_oxygen",
    "心率": "heart_rate",
    "心跳": "heart_rate",
    "体温": "temperature",
    "发烧": "temperature",
    "发热": "temperature",
    "睡眠": "sleep",
    "失眠": "sleep",
    "睡不着": "sleep",
    "体重": "weight",
    "步数": "steps",
    "吃药": "medication",
    "服药": "medication",
    "用药": "medication",
    "停药": "medication",
    "漏服": "medication",
    "跌倒": "fall",
    "摔倒": "fall",
    "就诊": "visit",
    "医院": "visit",
    "复诊": "visit",
    "头晕": "dizzy",
    "眩晕": "dizzy",
    "胸闷": "chest",
    "胸痛": "chest_pain",
    "心慌": "palpitation",
    "胃口": "appetite",
    "没胃口": "appetite",
    "报告": "report",
    "小结": "summary",
    "过敏": "allergy",
}

_ASCII_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]+")
_IMPORTANT_RE = re.compile(
    r"疼|痛|晕|喘|闷|慌|吐|泻|烧|药|医院|跌倒|摔|血压|血糖|血氧|心率|睡|吃|"
    r"过敏|手术|住院|复查|医嘱|不舒服|没力气|乏力|麻木|肿"
)


def _now() -> datetime:
    return datetime.now().astimezone()


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_now().tzinfo)
    return dt


def _clip(text: str, n: int) -> str:
    text = (text or "").strip()
    if len(text) <= n:
        return text
    return text[: max(0, n - 1)].rstrip() + "…"


def _norm(text: str) -> str:
    return re.sub(r"[\s,，。.!！?？、;；:：\"'“”‘’()（）\[\]【】]+", "", str(text or "")).lower()


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


@lru_cache(maxsize=8192)
def _tokens(text: str) -> frozenset[str]:
    """中文二元组 + 英文/数字 token + 同义词扩展。"""
    text = str(text or "").lower()
    out: set[str] = set()
    for w in _ASCII_RE.findall(text):
        out.add(w)
    for run in _HAN_RE.findall(text):
        if len(run) == 1:
            out.add(run)
        else:
            out.update(run[i:i + 2] for i in range(len(run) - 1))
    for key, canonical in _SYNONYMS.items():
        if key in text:
            out.add(canonical)
    return frozenset(out)


def _memory_tokens(m: dict) -> frozenset[str]:
    raw = " ".join([
        str(m.get("content") or ""),
        str(m.get("category") or ""),
        str(m.get("kind") or ""),
        json.dumps(m.get("tags") or [], ensure_ascii=False),
    ])
    return _tokens(raw)


def _decorate(row: dict) -> dict:
    m = dict(row)
    m["tags"] = db.loads(m.get("tags"), [])
    m["data"] = db.loads(m.get("data"), {})
    m["kind_label"] = KIND_LABEL.get(m.get("kind"), m.get("kind") or "")
    m["category_label"] = CATEGORY_LABEL.get(m.get("category"), m.get("category") or "")
    return m


def _event(memory_id: str | None, user_id: str, action: str, detail: str = "") -> None:
    try:
        db.execute(
            "INSERT INTO memory_events(memory_id,user_id,action,detail,created_at) VALUES(?,?,?,?,?)",
            (memory_id, user_id, action, detail, db.now()),
        )
    except Exception:  # noqa: BLE001 - 审计日志失败不应影响主流程
        pass


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------
def remember(
    user_id: str,
    content: str,
    *,
    kind: str = "episode",
    category: str = "",
    importance: float = 0.5,
    source: str = "",
    source_ref: str = "",
    occurred_at: str | None = None,
    tags: list[str] | None = None,
    data: dict | None = None,
    confidence: float = 0.8,
    dedupe_key: str | None = None,
    expires_at: str | None = None,
) -> dict:
    """写入一条记忆；同一天、同内容的同类型记忆自动合并，避免重复膨胀。"""
    content = _clip((content or "").strip(), MAX_CONTENT_CHARS)
    if not user_id:
        raise ValueError("缺少 user_id")
    if not content:
        raise ValueError("记忆内容不能为空")
    importance = max(0.0, min(1.0, float(importance)))
    occurred_at = occurred_at or db.now()
    created_at = db.now()

    if dedupe_key is None:
        base = _sha(_norm(content))
        if kind in ("fact", "profile"):
            dedupe_key = f"{kind}:{category}:{base}"
        else:
            dedupe_key = f"{kind}:{category}:{str(occurred_at)[:10]}:{base}"

    existing = db.query_one(
        "SELECT * FROM memories WHERE user_id=? AND dedupe_key=?", (user_id, dedupe_key)
    )
    if existing:
        new_imp = max(float(existing.get("importance") or 0), importance)
        db.execute(
            "UPDATE memories SET importance=?, last_accessed_at=?, access_count=access_count+1, "
            "source_ref=COALESCE(NULLIF(?, ''), source_ref) WHERE id=?",
            (new_imp, created_at, source_ref, existing["id"]),
        )
        _event(existing["id"], user_id, "merge", f"{kind}/{category}")
        merged = _decorate(db.query_one("SELECT * FROM memories WHERE id=?", (existing["id"],)))
        merged["merged"] = True
        return merged

    mid = db.new_id("mem_")
    try:
        db.execute(
            "INSERT INTO memories(id,user_id,kind,category,content,data,tags,importance,confidence,"
            "source,source_ref,occurred_at,created_at,last_accessed_at,access_count,expires_at,status,dedupe_key) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                mid, user_id, kind, category or "", content,
                db.dumps(data or {}), db.dumps(tags or []), importance, float(confidence),
                source or "", source_ref or "", occurred_at, created_at, None, 0,
                expires_at, "active", dedupe_key,
            ),
        )
    except sqlite3.IntegrityError:
        # 并发写入命中唯一索引：回退为合并，保证幂等
        existing = db.query_one(
            "SELECT * FROM memories WHERE user_id=? AND dedupe_key=?", (user_id, dedupe_key)
        )
        if existing:
            new_imp = max(float(existing.get("importance") or 0), importance)
            db.execute("UPDATE memories SET importance=? WHERE id=?", (new_imp, existing["id"]))
            merged = _decorate(db.query_one("SELECT * FROM memories WHERE id=?", (existing["id"],)))
            merged["merged"] = True
            return merged
        raise
    _event(mid, user_id, "create", f"{kind}/{category}")
    row = _decorate(db.query_one("SELECT * FROM memories WHERE id=?", (mid,)))
    row["merged"] = False
    return row


# ---------------------------------------------------------------------------
# 读取 / 检索
# ---------------------------------------------------------------------------
def get(memory_id: str) -> dict | None:
    row = db.query_one("SELECT * FROM memories WHERE id=?", (memory_id,))
    return _decorate(row) if row else None


def list_memories(
    user_id: str,
    *,
    kind: str | None = None,
    category: str | None = None,
    status: str = "active",
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    where = ["user_id=?", "status=?"]
    params: list = [user_id, status]
    if kind:
        where.append("kind=?")
        params.append(kind)
    if category:
        where.append("category=?")
        params.append(category)
    params.extend([max(1, min(int(limit), 200)), max(0, int(offset))])
    rows = db.query(
        f"SELECT * FROM memories WHERE {' AND '.join(where)} "
        "ORDER BY occurred_at DESC, importance DESC LIMIT ? OFFSET ?",
        tuple(params),
    )
    return [_decorate(r) for r in rows]


def _active_rows(user_id: str, now: datetime) -> list[dict]:
    rows = db.query(
        "SELECT * FROM memories WHERE user_id=? AND status='active' AND kind!='profile' "
        "ORDER BY occurred_at DESC LIMIT ?",
        (user_id, MAX_ROWS),
    )
    out = []
    for r in rows:
        if r.get("expires_at"):
            exp = _parse_dt(r["expires_at"])
            if exp is not None and exp < now:
                continue
        out.append(_decorate(r))
    return out


def search(
    user_id: str,
    query: str = "",
    *,
    limit: int = 8,
    budget_chars: int = 1200,
    kinds: list[str] | None = None,
    now: datetime | None = None,
    touch: bool = True,
    exclude_refs: set[str] | None = None,
) -> list[dict]:
    """混合检索：相关度 + 近因 + 重要度 + 类型先验，并在字符预算内返回。"""
    now = now or _now()
    rows = _active_rows(user_id, now)
    if kinds:
        rows = [r for r in rows if r["kind"] in kinds]
    if exclude_refs:
        rows = [r for r in rows if r.get("source_ref") not in exclude_refs]
    if not rows:
        return []

    q_tokens = _tokens(str(query or ""))
    token_sets = [_memory_tokens(r) for r in rows]
    df = Counter(t for ts in token_sets for t in ts)
    n = len(rows)
    idf = {t: math.log((n + 1) / (c + 0.5)) + 0.1 for t, c in df.items()}

    scored: list[dict] = []
    for r, mem_tokens in zip(rows, token_sets):
        common = q_tokens & mem_tokens
        if q_tokens:
            rel = sum(idf.get(t, 0.1) for t in common) / math.sqrt(len(q_tokens))
            rel = rel / (1.0 + math.log1p(len(mem_tokens)) / 8.0)
            rel_norm = rel / (rel + 1.2)
        else:
            rel_norm = 0.0

        occurred = _parse_dt(r.get("occurred_at")) or now
        age_days = max(0.0, (now - occurred).total_seconds() / 86400.0)
        half_life = KIND_HALF_LIFE_DAYS.get(r["kind"], 60.0)
        recency = 0.5 ** (age_days / half_life)
        imp = float(r.get("importance") or 0.5)
        prior = KIND_PRIOR.get(r["kind"], 0.7)

        score = 0.55 * rel_norm + 0.20 * recency + 0.15 * imp + 0.10 * prior
        if q_tokens and rel_norm < 0.02:
            continue
        r = dict(r)
        r["score"] = round(score, 4)
        r["why"] = f"相关{rel_norm:.2f}·近因{recency:.2f}·重要{imp:.2f}"
        r["relevance"] = round(rel_norm, 4)
        r["recency"] = round(recency, 4)
        scored.append(r)

    scored.sort(key=lambda x: (-x["score"], x.get("occurred_at") or ""))
    picked: list[dict] = []
    used = 0
    for r in scored:
        cost = len(r.get("content") or "") + 24
        if picked and used + cost > budget_chars:
            continue
        picked.append(r)
        used += cost
        if len(picked) >= max(1, int(limit)):
            break

    if touch and picked:
        _touch([r["id"] for r in picked])
    return picked


def _touch(ids: list[str]) -> None:
    if not ids:
        return
    try:
        for mid in ids:
            db.execute(
                "UPDATE memories SET last_accessed_at=?, access_count=COALESCE(access_count,0)+1 WHERE id=?",
                (db.now(), mid),
            )
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# 长期画像与上下文编排
# ---------------------------------------------------------------------------
def _avg_by_type(user_id: str, days: int) -> dict[str, dict]:
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT type, AVG(value) AS avg, COUNT(*) AS n, MIN(value) AS lo, MAX(value) AS hi "
        "FROM metrics WHERE user_id=? AND measured_at>=? GROUP BY type",
        (user_id, since),
    )
    return {
        r["type"]: {
            "avg": round(float(r["avg"]), 2),
            "count": int(r["n"]),
            "min": r["lo"],
            "max": r["hi"],
        }
        for r in rows
    }


def profile(user_id: str, *, now: datetime | None = None) -> dict:
    """把档案 + 统计 + 稳定事实合成为一份长期画像（实时计算，不依赖缓存）。"""
    now = now or _now()
    user = db.query_one("SELECT * FROM users WHERE id=?", (user_id,)) or {}
    facts = db.query(
        "SELECT * FROM memories WHERE user_id=? AND status='active' AND kind='fact' "
        "ORDER BY importance DESC, occurred_at DESC LIMIT 30",
        (user_id,),
    )
    facts = [_decorate(f) for f in facts]

    age = None
    birth = user.get("birth_date")
    if birth:
        try:
            b = datetime.strptime(str(birth)[:10], "%Y-%m-%d").date()
            age = now.date().year - b.year - ((now.date().month, now.date().day) < (b.month, b.day))
        except ValueError:
            age = None

    first = db.query_one("SELECT MIN(measured_at) AS m FROM metrics WHERE user_id=?", (user_id,))
    last = db.query_one("SELECT MAX(measured_at) AS m FROM metrics WHERE user_id=?", (user_id,))
    span_days = 0
    if first and first.get("m"):
        dt = _parse_dt(first["m"])
        if dt:
            span_days = max(0, (now - dt.astimezone(now.tzinfo)).days)

    since30 = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    adhere = db.query_one(
        "SELECT COUNT(*) AS total, COALESCE(SUM(taken),0) AS taken FROM adherence_logs "
        "WHERE user_id=? AND taken_at>=?",
        (user_id, since30),
    ) or {"total": 0, "taken": 0}

    since180 = (datetime.now() - timedelta(days=180)).isoformat(timespec="seconds")
    risk_rows = db.query(
        "SELECT triage_level, COUNT(*) AS c FROM symptom_sessions "
        "WHERE user_id=? AND started_at>=? GROUP BY triage_level",
        (user_id, since180),
    )
    risk = {r["triage_level"]: int(r["c"]) for r in risk_rows if r.get("triage_level")}

    preferences = [f["content"] for f in facts if f.get("category") == "preference"]
    allergies = db.loads(user.get("allergies"), []) or []
    chronic = db.loads(user.get("medical_history"), []) or []
    meds = db.loads(user.get("current_medications"), []) or []

    return {
        "user_id": user_id,
        "name": user.get("name") or "未命名使用者",
        "gender": user.get("gender"),
        "age": age,
        "chronic": chronic,
        "allergies": allergies,
        "medications": meds,
        "preferences": preferences,
        "facts": [
            {"at": f.get("occurred_at"), "content": f.get("content"), "category": f.get("category")}
            for f in facts
        ],
        "baseline_365": _avg_by_type(user_id, 365),
        "adherence_30": {
            "taken": int(adhere.get("taken") or 0),
            "total": int(adhere.get("total") or 0),
            "rate": round((adhere.get("taken") or 0) / adhere["total"], 3) if adhere.get("total") else None,
        },
        "risk_180": risk,
        "first_record": first.get("m") if first else None,
        "last_record": last.get("m") if last else None,
        "span_days": span_days,
        "memory_count": int(db.query_one(
            "SELECT COUNT(*) AS c FROM memories WHERE user_id=? AND status='active'", (user_id,)
        )["c"]),
    }


def _profile_items(prof: dict, cap: int) -> list[dict]:
    items: list[dict] = []

    def add(key: str, text: str) -> None:
        if text:
            items.append({"id": None, "kind": "profile", "kind_label": "档案",
                          "at": None, "text": _clip(text, cap)})

    basic = "，".join([x for x in [prof.get("name"), prof.get("gender"),
                                  f"{prof['age']}岁" if prof.get("age") else ""] if x])
    add("basic", f"基本情况：{basic}")
    add("chronic", f"慢性病：{'、'.join(prof['chronic'])}" if prof["chronic"] else "")
    add("allergy", f"过敏史：{'、'.join(prof['allergies'])}" if prof["allergies"] else "")
    add("medication", f"长期用药：{'、'.join(prof['medications'])}" if prof["medications"] else "")
    if prof["preferences"]:
        prefs = "；".join(p.rstrip("。；;，, ") for p in prof["preferences"] if p)
        add("preference", f"沟通偏好：{prefs}")

    refs = []
    for t, d in list(prof["baseline_365"].items())[:5]:
        ref = config.METRIC_REFERENCE.get(t)
        if ref:
            refs.append(f"{ref['label']} {d['avg']}{ref['unit']}")
    if refs:
        add("baseline", f"近 12 个月均值：{'、'.join(refs)}")
    rate = prof["adherence_30"].get("rate")
    if rate is not None:
        add("adherence", f"近 30 天用药依从：{prof['adherence_30']['taken']}/"
                         f"{prof['adherence_30']['total']}（{round(rate * 100)}%）")
    if prof["risk_180"]:
        risk_txt = "、".join(
            f"{'危急' if k == 'red' else '需关注' if k == 'yellow' else '居家'} {v} 次"
            for k, v in prof["risk_180"].items()
        )
        add("risk", f"近 180 天主诉分诊：{risk_txt}")
    return items


def _snapshot_items(user_id: str, cap: int) -> list[dict]:
    items: list[dict] = []
    rows = db.query(
        "SELECT type, value FROM metrics WHERE user_id=? AND id IN "
        "(SELECT MAX(id) FROM metrics WHERE user_id=? GROUP BY type)",
        (user_id, user_id),
    )
    parts = []
    for r in rows:
        ref = config.METRIC_REFERENCE.get(r["type"])
        if not ref:
            continue
        v = r["value"]
        flag = ""
        if v > ref["high"]:
            flag = "（偏高）"
        elif v < ref["low"]:
            flag = "（偏低）"
        parts.append(f"{ref['label']} {v}{ref['unit']}{flag}")
    if parts:
        items.append({"id": None, "kind": "snapshot", "kind_label": "实时",
                      "at": db.now(), "text": _clip("最新指标：" + "、".join(parts[:6]), cap)})

    active_orders = db.query_one(
        "SELECT COUNT(*) AS c FROM orders WHERE user_id=? AND status='active'", (user_id,)
    )
    if active_orders and active_orders["c"]:
        latest = db.query(
            "SELECT title, medication, dosage FROM orders WHERE user_id=? AND status='active' "
            "ORDER BY created_at DESC LIMIT 3", (user_id,)
        )
        brief = "、".join(
            x["title"] + (f"（{x['medication']} {x['dosage']}）" if x.get("medication") else "")
            for x in latest
        )
        items.append({"id": None, "kind": "snapshot", "kind_label": "医嘱", "at": db.now(),
                      "text": _clip(f"进行中医嘱 {active_orders['c']} 条：{brief}", cap)})

    alerts = db.query(
        "SELECT title, severity, created_at FROM alerts WHERE user_id=? AND created_at>=? "
        "ORDER BY created_at DESC LIMIT 3",
        (user_id, (datetime.now() - timedelta(days=180)).isoformat(timespec="seconds")),
    )
    if alerts:
        brief = "；".join(f"{a['title']}（{a['created_at'][:10]}）" for a in alerts)
        items.append({"id": None, "kind": "snapshot", "kind_label": "告警", "at": db.now(),
                      "text": _clip(f"近期告警：{brief}", cap)})
    return items


def _render(sections: list[dict]) -> str:
    lines: list[str] = []
    for sec in sections:
        if not sec["items"]:
            continue
        lines.append(f"【{sec['title']}】")
        for it in sec["items"]:
            at = it.get("at")
            label = ""
            if at:
                label = f"{str(at)[:10]}·{it.get('kind_label') or ''}".strip("·")
            lines.append(("- " + (label + "：" if label else "") + it["text"]))
    return "\n".join(lines)


def build_context(
    user_id: str,
    query: str = "",
    *,
    budget_chars: int | None = None,
    now: datetime | None = None,
    touch: bool = True,
    exclude_refs: set[str] | None = None,
) -> dict:
    """按预算编排上下文：长期档案 → 近期小结 → 相关既往记忆 → 当前数据快照。"""
    now = now or _now()
    budget = int(budget_chars or config.MEMORY_CONTEXT_CHARS)
    budget = max(400, min(budget, 4000))
    prof = profile(user_id, now=now)

    profile_cap = max(60, int(budget * 0.34))
    recent_cap = max(60, int(budget * 0.24))
    relevant_cap = max(80, int(budget * 0.30))
    snapshot_cap = max(60, int(budget - profile_cap - recent_cap - relevant_cap))

    sections: list[dict] = []
    used_ids: set[str] = set()

    p_items = _profile_items(prof, profile_cap)
    sections.append({"title": "长期档案（稳定事实，始终携带）", "items": p_items[:8]})

    recent_rows = db.query(
        "SELECT * FROM memories WHERE user_id=? AND status='active' AND kind='summary' "
        "AND category IN ('monthly','yearly','trend') ORDER BY occurred_at DESC LIMIT 6",
        (user_id,),
    )
    recent_items = []
    for r in recent_rows[:4]:
        m = _decorate(r)
        recent_items.append({"id": m["id"], "kind": m["kind"], "kind_label": m["category_label"],
                             "at": m["occurred_at"], "text": _clip(m["content"], recent_cap)})
        used_ids.add(m["id"])
    sections.append({"title": "近期健康概况（自动整理）", "items": recent_items})

    hits = search(
        user_id, query, limit=6, budget_chars=relevant_cap * 3,
        now=now, touch=touch, exclude_refs=exclude_refs,
    )
    rel_items = []
    for h in hits:
        if h["id"] in used_ids:
            continue
        rel_items.append({"id": h["id"], "kind": h["kind"], "kind_label": h["category_label"],
                          "at": h["occurred_at"], "text": _clip(h["content"], relevant_cap),
                          "score": h["score"], "why": h["why"]})
        used_ids.add(h["id"])
        if len(rel_items) >= 6:
            break
    title = "与本次问题相关的既往记忆" if query else "值得回顾的既往记忆"
    sections.append({"title": title, "items": rel_items})

    sections.append({"title": "当前数据快照", "items": _snapshot_items(user_id, snapshot_cap)})

    # 总预算兜底：从后往前裁剪，优先保留档案与相关记忆
    def total() -> int:
        return len(_render(sections))

    for idx in (3, 2, 1):
        while total() > budget and sections[idx]["items"]:
            sections[idx]["items"].pop()

    text = _render(sections)
    flat = [it for sec in sections for it in sec["items"]]
    return {
        "text": text,
        "chars": len(text),
        "approx_tokens": max(1, len(text) // 2),
        "budget_chars": budget,
        "sections": sections,
        "items": flat,
        "memory_ids": [it["id"] for it in flat if it.get("id")],
        "counts": dict(Counter(it["kind"] for it in flat)),
    }


def recall_note(ctx: dict, *, limit: int = 2, max_chars: int = 90) -> str:
    """离线/规则模式下，把「相关既往记忆」变成一句可读的补充说明。

    只读取 build_context 的第三层（相关既往记忆），不改风险级别；
    红色情况由调用方决定是否跳过，避免冲淡急救指令。
    """
    sections = ctx.get("sections") or []
    if len(sections) < 3:
        return ""
    items = [
        it for it in sections[2].get("items", [])
        if it.get("id") and it.get("kind") in ("episode", "observation")
    ]
    if not items:
        return ""
    parts = []
    for it in items[:limit]:
        text = re.sub(r"^\d{4}-\d{2}-\d{2}[，,：:\s]*", "", str(it.get("text") or ""))
        text = _clip(text, max_chars).rstrip("。；;，, ")
        date = str(it.get("at") or "")[:10]
        parts.append(f"{date}：{text}" if date else text)
    return "我还记得您之前的情况：" + "；".join(parts) + "。如果这次和之前相似或更重，请按上面的建议处理。"


# ---------------------------------------------------------------------------
# 工作记忆：会话压缩
# ---------------------------------------------------------------------------
def get_session_summary(session_id: str) -> dict | None:
    if not session_id:
        return None
    return db.query_one("SELECT * FROM session_summaries WHERE session_id=?", (session_id,))


def _extractive_summary(texts: list[str], max_chars: int = 320) -> str:
    """无 LLM 时的抽取式摘要：保留含症状/数字/用药信息的短句，从新到旧。"""
    chunks: list[str] = []
    for text in reversed(texts):
        for part in re.split(r"[。！？!?；;\n]", str(text)):
            part = part.strip()
            if len(part) < 4 or part in chunks:
                continue
            if _IMPORTANT_RE.search(part) or re.search(r"\d", part):
                chunks.append(part)
    if not chunks:
        chunks = [str(t).strip() for t in texts[-2:] if str(t).strip()]
    out: list[str] = []
    used = 0
    for c in chunks:  # chunks 已是「从新到旧」
        if used + len(c) + 1 > max_chars:
            break
        out.append(c)
        used += len(c) + 1
    return "；".join(out) if out else ""


def working_history(
    transcript: list[dict],
    *,
    summary: str = "",
    max_chars: int = 900,
    keep_turns: int = 6,
) -> str:
    """构造进入 LLM 的「会话上文」：摘要 + 最近若干轮，长度有硬上限。"""
    users = [str(t.get("text") or "").strip() for t in transcript if t.get("role") == "user"]
    users = [u for u in users if u]
    recent = users[-keep_turns:]
    body = " ".join(recent)
    if len(body) > max_chars:
        body = body[-max_chars:]
    parts = []
    if summary:
        parts.append(f"更早对话摘要：{_clip(summary, max(120, max_chars // 2))}")
    if body:
        parts.append(f"最近几轮：{body}")
    return "\n".join(parts)


def maybe_summarize_session(
    session_id: str,
    user_id: str,
    transcript: list[dict],
    *,
    force: bool = False,
) -> dict | None:
    """会话变长时把早期内容压成摘要，避免历史无限膨胀进上下文。"""
    if not session_id:
        return None
    users = [t for t in transcript if t.get("role") == "user"]
    chars = sum(len(str(t.get("text") or "")) for t in transcript)
    existing = get_session_summary(session_id)
    existing_turns = int(existing["turns"]) if existing else 0
    if not force:
        if len(users) < 8 and chars < 1400:
            return existing
        if existing and len(users) - existing_turns < 4:
            return existing
    summary = _extractive_summary([str(t.get("text") or "") for t in users])
    if not summary:
        return existing
    now = db.now()
    db.execute(
        "INSERT INTO session_summaries(session_id,user_id,summary,turns,char_count,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
        "summary=excluded.summary, turns=excluded.turns, char_count=excluded.char_count, "
        "updated_at=excluded.updated_at",
        (session_id, user_id, summary, len(users), chars, existing["created_at"] if existing else now, now),
    )
    return get_session_summary(session_id)


# ---------------------------------------------------------------------------
# 统计 / 维护 / 隐私
# ---------------------------------------------------------------------------
def stats(user_id: str) -> dict:
    total = db.query_one(
        "SELECT COUNT(*) AS c FROM memories WHERE user_id=? AND status='active'", (user_id,)
    )["c"]
    by_kind = {r["kind"]: int(r["c"]) for r in db.query(
        "SELECT kind, COUNT(*) AS c FROM memories WHERE user_id=? AND status='active' GROUP BY kind",
        (user_id,),
    )}
    by_cat = {r["category"]: int(r["c"]) for r in db.query(
        "SELECT category, COUNT(*) AS c FROM memories WHERE user_id=? AND status='active' GROUP BY category",
        (user_id,),
    )}
    span = db.query_one(
        "SELECT MIN(occurred_at) AS a, MAX(occurred_at) AS b FROM memories "
        "WHERE user_id=? AND status='active'", (user_id,)
    ) or {}
    first_dt = _parse_dt(span.get("a"))
    last_dt = _parse_dt(span.get("b"))
    return {
        "total": int(total or 0),
        "by_kind": by_kind,
        "by_category": by_cat,
        "first_at": span.get("a"),
        "last_at": span.get("b"),
        "span_days": (last_dt - first_dt).days if first_dt and last_dt else 0,
        "archived": int(db.query_one(
            "SELECT COUNT(*) AS c FROM memories WHERE user_id=? AND status='archived'", (user_id,)
        )["c"]),
    }


def timeline(user_id: str, *, days: int = 365, limit: int = 100) -> dict:
    since = (_now() - timedelta(days=max(1, days))).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT * FROM memories WHERE user_id=? AND status='active' AND occurred_at>=? "
        "ORDER BY occurred_at DESC LIMIT ?",
        (user_id, since, max(1, min(limit, 300))),
    )
    buckets: dict[str, list] = {}
    for r in rows:
        m = _decorate(r)
        key = str(m["occurred_at"])[:7]
        buckets.setdefault(key, []).append({
            "id": m["id"], "kind": m["kind"], "kind_label": m["kind_label"],
            "category": m["category"], "category_label": m["category_label"],
            "content": m["content"], "at": m["occurred_at"], "importance": m["importance"],
        })
    return {
        "months": [{"month": k, "memories": v} for k, v in sorted(buckets.items(), reverse=True)],
        "total": len(rows),
    }


def log(user_id: str, limit: int = 50) -> list[dict]:
    return db.query(
        "SELECT * FROM memory_events WHERE user_id=? ORDER BY id DESC LIMIT ?",
        (user_id, max(1, min(limit, 200))),
    )


def pin(memory_id: str, importance: float = 1.0) -> dict | None:
    db.execute("UPDATE memories SET importance=? WHERE id=?", (float(importance), memory_id))
    m = get(memory_id)
    if m:
        _event(memory_id, m["user_id"], "pin", f"importance={importance}")
    return m


def delete(memory_id: str, *, hard: bool = False) -> bool:
    row = db.query_one("SELECT * FROM memories WHERE id=?", (memory_id,))
    if not row:
        return False
    if hard:
        db.execute("DELETE FROM memories WHERE id=?", (memory_id,))
    else:
        db.execute("UPDATE memories SET status='deleted' WHERE id=?", (memory_id,))
    _event(memory_id, row["user_id"], "delete", "hard" if hard else "soft")
    return True


def archive_stale(user_id: str, *, days: int = 365, threshold: float = 0.5) -> int:
    """遗忘机制：只归档「低重要度 + 很久以前」的情景/观察记忆，事实与摘要永久保留。

    绿色居家事件（0.45）一年后会被压缩进月度小结并归档，红色/黄色事件（0.8/0.95）保留；
    药、过敏、慢病等事实与月度/年度小结永不自动归档。
    """
    cutoff = (_now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT id FROM memories WHERE user_id=? AND status='active' "
        "AND kind IN ('episode','observation') AND importance<? AND occurred_at<?",
        (user_id, threshold, cutoff),
    )
    for r in rows:
        db.execute("UPDATE memories SET status='archived' WHERE id=?", (r["id"],))
        _event(r["id"], user_id, "archive", f"stale>{days}d")
    return len(rows)
