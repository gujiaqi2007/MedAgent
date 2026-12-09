"""产品功能扩展接口：护理任务、图文问诊、随访、签约、慢病方案、康复、筛查、多设备、异常解读。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from starlette.requests import Request
from starlette.responses import JSONResponse

from . import auth
from . import config
from . import database as db
from . import features
from . import llm
from . import reminders


def _json(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, media_type="application/json; charset=utf-8")


async def _body(request: Request) -> dict:
    try:
        raw = await request.body()
        return json.loads(raw) if raw else {}
    except (ValueError, json.JSONDecodeError):
        return {}


def _auth(request: Request) -> dict | None:
    return auth.account_from_request(request)


def _deny(msg: str = "未登录或登录已过期", status: int = 401):
    return _json({"error": msg}, status)


def _require_access(request: Request, user_id: str):
    """返回 (account, error_response)。account 为空或无权时 error_response 非空。"""
    acct = _auth(request)
    if not acct:
        return None, _deny()
    if not auth.can_access(acct, user_id):
        return None, _json({"error": "无权访问该使用者"}, 403)
    return acct, None


# ---------- 护理任务清单 ----------
async def list_care_tasks(request: Request) -> JSONResponse:
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    return _json({"tasks": db.query(
        "SELECT * FROM care_tasks WHERE user_id=? ORDER BY status, created_at DESC", (user_id,))})


async def create_care_task(request: Request) -> JSONResponse:
    body = await _body(request)
    user_id = body.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require_access(request, user_id)
    if err:
        return err
    tid = db.new_id("ct_")
    db.execute(
        "INSERT INTO care_tasks(id,user_id,title,detail,assignee,status,due_date,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (tid, user_id, body.get("title", "护理任务"), body.get("detail", ""),
         body.get("assignee", ""), "todo", body.get("due_date"), db.now()),
    )
    return _json({"ok": True, "task": db.query_one("SELECT * FROM care_tasks WHERE id=?", (tid,))}, 201)


async def done_care_task(request: Request) -> JSONResponse:
    tid = request.path_params["id"]
    task = db.query_one("SELECT * FROM care_tasks WHERE id=?", (tid,))
    if not task:
        return _json({"error": "任务不存在"}, 404)
    _, err = _require_access(request, task["user_id"])
    if err:
        return err
    db.execute("UPDATE care_tasks SET status='done' WHERE id=?", (tid,))
    return _json({"ok": True})


async def delete_care_task(request: Request) -> JSONResponse:
    tid = request.path_params["id"]
    task = db.query_one("SELECT * FROM care_tasks WHERE id=?", (tid,))
    if not task:
        return _json({"error": "任务不存在"}, 404)
    _, err = _require_access(request, task["user_id"])
    if err:
        return err
    db.execute("DELETE FROM care_tasks WHERE id=?", (tid,))
    return _json({"ok": True})


def _capture_consult_memory(user_id: str, text: str, role: str, cid: str) -> None:
    """把图文问诊消息写入长期记忆：患者主诉与医生建议都可被后续分析/摘要检索。"""
    text = (text or "").strip()
    if len(text) < 4:
        return
    try:
        from . import memory

        if role == "doctor":
            memory.remember(
                user_id, f"医生问诊建议：{text[:120]}", kind="episode",
                category="consultation", importance=0.75, source="consultation",
                source_ref=cid, tags=["医生建议"],
            )
        else:
            memory.remember(
                user_id, f"图文问诊主诉：{text[:120]}", kind="episode",
                category="consultation", importance=0.6, source="consultation",
                source_ref=cid, tags=["患者主诉"],
            )
    except Exception as e:  # noqa: BLE001
        print(f"[memory] capture consultation failed: {e}")


# ---------- 图文问诊 ----------
async def list_consultations(request: Request) -> JSONResponse:
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require_access(request, user_id)
    if err:
        return err
    return _json({"consultations": db.query(
        "SELECT * FROM consultations WHERE user_id=? ORDER BY created_at DESC", (user_id,))})


async def create_consultation(request: Request) -> JSONResponse:
    body = await _body(request)
    user_id = body.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    acct, err = _require_access(request, user_id)
    if err:
        return err
    cid = db.new_id("c_")
    db.execute(
        "INSERT INTO consultations(id,user_id,account_id,subject,status,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (cid, user_id, acct["id"], body.get("subject", "健康咨询"), "pending", db.now(), db.now()),
    )
    if body.get("message") or body.get("image"):
        db.execute(
            "INSERT INTO consultation_messages(consultation_id,role,text,image,created_at) VALUES(?,?,?,?,?)",
            (cid, "user", body.get("message", ""), body.get("image"), db.now()),
        )
        _capture_consult_memory(user_id, body.get("message", ""), "user", cid)
    return _json({"ok": True, "consultation_id": cid}, 201)


async def get_consultation(request: Request) -> JSONResponse:
    cid = request.path_params["id"]
    c = db.query_one("SELECT * FROM consultations WHERE id=?", (cid,))
    if not c:
        return _json({"error": "问诊不存在"}, 404)
    _, err = _require_access(request, c["user_id"])
    if err:
        return err
    msgs = db.query("SELECT * FROM consultation_messages WHERE consultation_id=? ORDER BY id", (cid,))
    return _json({"consultation": c, "messages": msgs})


async def reply_consultation(request: Request) -> JSONResponse:
    cid = request.path_params["id"]
    c = db.query_one("SELECT * FROM consultations WHERE id=?", (cid,))
    if not c:
        return _json({"error": "问诊不存在"}, 404)
    acct, err = _require_access(request, c["user_id"])
    if err:
        return err
    body = await _body(request)
    role = "doctor" if acct["role"] == "doctor" else "user"
    db.execute(
        "INSERT INTO consultation_messages(consultation_id,role,text,image,created_at) VALUES(?,?,?,?,?)",
        (cid, role, body.get("text", ""), body.get("image"), db.now()),
    )
    _capture_consult_memory(c["user_id"], body.get("text", ""), role, cid)
    status = "replied" if role == "doctor" else "pending"
    db.execute("UPDATE consultations SET status=?, updated_at=? WHERE id=?", (status, db.now(), cid))
    return _json({"ok": True})


async def close_consultation(request: Request) -> JSONResponse:
    cid = request.path_params["id"]
    c = db.query_one("SELECT * FROM consultations WHERE id=?", (cid,))
    if not c:
        return _json({"error": "问诊不存在"}, 404)
    _, err = _require_access(request, c["user_id"])
    if err:
        return err
    db.execute("UPDATE consultations SET status='closed', updated_at=? WHERE id=?", (db.now(), cid))
    return _json({"ok": True})


# ---------- 随访 / 签约 ----------
async def list_followups(request: Request) -> JSONResponse:
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    return _json({"followups": db.query(
        "SELECT * FROM followups WHERE user_id=? ORDER BY next_date", (user_id,))})


async def create_followup(request: Request) -> JSONResponse:
    acct = _auth(request)
    if not acct:
        return _deny()
    if acct["role"] != "doctor":
        return _json({"error": "仅医生可创建随访"}, 403)
    body = await _body(request)
    user_id = body.get("user_id")
    if not user_id or not auth.can_access(acct, user_id):
        return _json({"error": "无权为该使用者创建随访"}, 403)
    fid = db.new_id("fu_")
    db.execute(
        "INSERT INTO followups(id,user_id,doctor_account_id,title,plan,next_date,status,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (fid, user_id, acct["id"], body.get("title", "定期随访"), body.get("plan", ""),
         body.get("next_date"), "active", db.now()),
    )
    return _json({"ok": True, "followup": db.query_one("SELECT * FROM followups WHERE id=?", (fid,))}, 201)


async def update_followup(request: Request) -> JSONResponse:
    fid = request.path_params["id"]
    fu = db.query_one("SELECT * FROM followups WHERE id=?", (fid,))
    if not fu:
        return _json({"error": "随访不存在"}, 404)
    _, err = _require_access(request, fu["user_id"])
    if err:
        return err
    body = await _body(request)
    sets, params = [], []
    for f in ("title", "plan", "next_date", "status"):
        if f in body:
            sets.append(f"{f}=?")
            params.append(body[f])
    if not sets:
        return _json({"ok": False, "error": "无可更新字段"}, 400)
    params.append(fid)
    db.execute(f"UPDATE followups SET {', '.join(sets)} WHERE id=?", tuple(params))
    return _json({"ok": True})


async def create_signing(request: Request) -> JSONResponse:
    acct = _auth(request)
    if not acct:
        return _deny()
    if acct["role"] != "doctor":
        return _json({"error": "仅医生可签约"}, 403)
    body = await _body(request)
    user_id = body.get("user_id")
    if not user_id or not auth.can_access(acct, user_id):
        return _json({"error": "无权签约该使用者"}, 403)
    existing = db.query_one("SELECT id FROM signings WHERE user_id=? AND doctor_account_id=?", (user_id, acct["id"]))
    if existing:
        return _json({"ok": True, "already": True})
    sid = db.new_id("sg_")
    db.execute("INSERT INTO signings(id,user_id,doctor_account_id,status,signed_at) VALUES(?,?,?,?,?)",
               (sid, user_id, acct["id"], "active", db.now()))
    return _json({"ok": True, "signing_id": sid}, 201)


async def list_signings(request: Request) -> JSONResponse:
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    return _json({"signings": db.query("SELECT * FROM signings WHERE user_id=?", (user_id,))})


# ---------- 慢病方案包 ----------
async def list_care_plans(_: Request) -> JSONResponse:
    return _json({"plans": features.CARE_PLANS})


async def apply_care_plan(request: Request) -> JSONResponse:
    plan_id = request.path_params["id"]
    plan = next((p for p in features.CARE_PLANS if p["id"] == plan_id), None)
    if not plan:
        return _json({"error": "方案不存在"}, 404)
    body = await _body(request)
    user_id = body.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require_access(request, user_id)
    if err:
        return err
    created = []
    for r in plan["reminders"]:
        row = reminders.create_reminder(
            user_id, kind=r["kind"], title=r["title"], detail=r["detail"], cron=r["cron"])
        created.append(row["id"])
    db.execute("INSERT INTO plan_applications(id,user_id,plan_id,applied_at) VALUES(?,?,?,?)",
               (db.new_id("pa_"), user_id, plan_id, db.now()))
    return _json({"ok": True, "created_reminders": created, "tips": plan["tips"]}, 201)


# ---------- 康复指导 ----------
async def rehab_guide(request: Request) -> JSONResponse:
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    user = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    history = db.loads(user.get("medical_history"), []) if user else []
    return _json({"items": features.rehab_for(history)})


# ---------- 心理 / 抑郁筛查 ----------
async def mental_scales(_: Request) -> JSONResponse:
    return _json({"scales": features.MENTAL_SCALES})


async def submit_mental_scale(request: Request) -> JSONResponse:
    body = await _body(request)
    if not isinstance(body, dict):
        return _json({"error": "请求格式无效"}, 400)
    user_id = body.get("user_id")
    if not isinstance(user_id, str) or not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require_access(request, user_id)
    if err:
        return err
    scale_id = body.get("scale")
    try:
        result = features.score_mental_scale(scale_id, body.get("answers"))
    except ValueError as exc:
        return _json({"error": str(exc)}, 400)
    aid = db.new_id("as_")
    db.execute(
        "INSERT INTO assessments(id,user_id,type,score,level,advice,created_at) VALUES(?,?,?,?,?,?,?)",
        (aid, user_id, scale_id, result["score"], result["level"], result["advice"], db.now()),
    )
    try:
        from . import memory_extract
        memory_extract.capture_assessment(user_id, result, aid)
    except Exception as e:  # noqa: BLE001
        print(f"[memory] capture_assessment failed: {e}")
    return _json({"ok": True, "result": result, "assessment_id": aid}, 201)


async def list_assessments(request: Request) -> JSONResponse:
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require_access(request, user_id)
    if err:
        return err
    return _json({"assessments": db.query(
        "SELECT * FROM assessments WHERE user_id=? ORDER BY created_at DESC", (user_id,))})


# ---------- 多设备接入 ----------
async def register_device(request: Request) -> JSONResponse:
    body = await _body(request)
    user_id = body.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    _, err = _require_access(request, user_id)
    if err:
        return err
    dtype = body.get("device_type", "band")
    preset = features.DEVICE_PRESETS.get(dtype)
    if not preset:
        return _json({"error": "不支持的设备类型"}, 400)
    did = db.new_id("dev_")
    db.execute(
        "INSERT INTO devices(id,user_id,vendor,model,device_external_id,bound_at,last_sync_at,status,device_type) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (did, user_id, body.get("vendor", "通用"), body.get("model") or preset["label"],
         body.get("device_external_id"), db.now(), None, "active", dtype),
    )
    return _json({"ok": True, "device": db.query_one("SELECT * FROM devices WHERE id=?", (did,))}, 201)


async def sync_device_by_id(request: Request) -> JSONResponse:
    did = request.path_params["id"]
    dev = db.query_one("SELECT * FROM devices WHERE id=?", (did,))
    if not dev:
        return _json({"error": "设备不存在"}, 404)
    _, err = _require_access(request, dev["user_id"])
    if err:
        return err
    dtype = dev.get("device_type") or "band"
    readings = features.simulate_readings(dtype)
    now = db.now()
    for mtype, value, unit in readings:
        db.execute(
            "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (dev["user_id"], did, mtype, value, unit, now, "device", "valid"),
        )
    db.execute("UPDATE devices SET last_sync_at=? WHERE id=?", (now, did))
    return _json({"ok": True, "inserted": len(readings), "synced_at": now,
                  "device_type": dtype, "device": dev})


# ---------- 异常解读 ----------
async def anomaly_insights(request: Request) -> JSONResponse:
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    rows = db.query(
        "SELECT type, value FROM metrics WHERE user_id=? AND id IN "
        "(SELECT MAX(id) FROM metrics WHERE user_id=? GROUP BY type)",
        (user_id, user_id),
    )
    out = []
    for r in rows:
        ref = config.METRIC_REFERENCE.get(r["type"])
        if not ref:
            continue
        v = r["value"]
        if v > ref["high"] or v < ref["low"]:
            direction = "high" if v > ref["high"] else "low"
            hint = features.interpret_anomaly({"type": r["type"], "direction": direction})
            out.append({"type": r["type"], "label": ref["label"], "unit": ref["unit"],
                        "value": v, "reference": f"{ref['low']}–{ref['high']}",
                        "direction": direction, **hint})
    return _json({"insights": out})


# ---------- 医生：批量患者（异常优先 + 手动排序 + 病情分类） ----------
async def patient_list(request: Request) -> JSONResponse:
    acct = _auth(request)
    if not acct:
        return _deny()
    users = db.query(
        "SELECT id,name,medical_history,description,disease_category,sort_order FROM users")
    bound = set(auth.user_ids_for(acct))
    result = []
    for u in users:
        if bound and u["id"] not in bound:
            continue
        latest = db.query(
            "SELECT type, value FROM metrics WHERE user_id=? AND id IN "
            "(SELECT MAX(id) FROM metrics WHERE user_id=? GROUP BY type)",
            (u["id"], u["id"]),
        )
        anomalies = 0
        for r in latest:
            ref = config.METRIC_REFERENCE.get(r["type"])
            if ref and (r["value"] > ref["high"] or r["value"] < ref["low"]):
                anomalies += 1
        # 会话标签（用于展示该患者近期关注的问题）
        tags = db.query(
            "SELECT tag, COUNT(*) AS c FROM symptom_sessions "
            "WHERE user_id=? AND tag IS NOT NULL AND tag!='' GROUP BY tag ORDER BY c DESC LIMIT 5",
            (u["id"],),
        )
        result.append({
            "user_id": u["id"], "name": u["name"],
            "medical_history": db.loads(u.get("medical_history"), []),
            "description": u.get("description") or "",
            "disease_category": u.get("disease_category") or "",
            "sort_order": u.get("sort_order") or 0,
            "anomalies": anomalies, "bound": u["id"] in bound,
            "recent_tags": [t["tag"] for t in tags],
        })
    # 医生手动优先级 sort_order（越大越靠前）优先，其次异常数，最后姓名
    result.sort(key=lambda x: (-(x["sort_order"] or 0), -x["anomalies"], x["name"]))
    return _json({"patients": result})


async def update_patient(request: Request) -> JSONResponse:
    """医生编辑病人的描述、病情分类与手动排序优先级。"""
    acct = _auth(request)
    if not acct:
        return _deny()
    if acct["role"] != "doctor":
        return _json({"error": "仅医生可编辑病人信息"}, 403)
    user_id = request.path_params["id"]
    if not auth.can_access(acct, user_id):
        return _json({"error": "无权编辑该病人"}, 403)
    body = await _body(request)
    sets, params = [], []
    for f in ("description", "disease_category"):
        if f in body:
            sets.append(f"{f}=?")
            params.append(body[f])
    if "sort_order" in body:
        try:
            sets.append("sort_order=?")
            params.append(int(body["sort_order"]))
        except (TypeError, ValueError):
            return _json({"error": "sort_order 需为整数"}, 400)
    if not sets:
        return _json({"error": "无可更新字段"}, 400)
    params.append(user_id)
    db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", tuple(params))
    return _json({"ok": True, "user": db.query_one("SELECT * FROM users WHERE id=?", (user_id,))})


# ---------- 医生：病人完整历史 / 医学综合分析 / 对话标签 ----------
def _latest_metrics(user_id: str) -> list[dict]:
    return db.query(
        "SELECT type, value, measured_at FROM metrics WHERE user_id=? AND id IN "
        "(SELECT MAX(id) FROM metrics WHERE user_id=? GROUP BY type)",
        (user_id, user_id),
    )


def _metric_stats(user_id: str, days: int = 30) -> list[dict]:
    """近 N 天按类型聚合：次数、最小/最大/均值、最后测量时间。"""
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    return db.query(
        "SELECT type, COUNT(*) AS c, MIN(value) AS min_v, MAX(value) AS max_v, "
        "AVG(value) AS avg_v, MAX(measured_at) AS last_at FROM metrics "
        "WHERE user_id=? AND measured_at>=? GROUP BY type", (user_id, since))


def _recent_series(user_id: str, days: int = 7) -> dict:
    """近 N 天每类指标的逐次读数（与前端折线图格式一致：value + at）。"""
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT type, value, measured_at FROM metrics WHERE user_id=? AND measured_at>=? "
        "ORDER BY measured_at", (user_id, since))
    out: dict = {}
    for r in rows:
        out.setdefault(r["type"], []).append({"value": r["value"], "at": r["measured_at"]})
    return out


def _history_context(user, sessions, cons, tasks, adherence, metrics_summary) -> str:
    parts = [f"患者：{user.get('name') or ''}（{user.get('gender') or '未知'}，{user.get('birth_date') or '未知'}）"]
    h = db.loads(user.get("medical_history"), [])
    if h:
        parts.append("病史：" + "、".join(h))
    a = db.loads(user.get("allergies"), [])
    if a:
        parts.append("过敏：" + "、".join(a))
    m = db.loads(user.get("current_medications"), [])
    if m:
        parts.append("用药：" + "、".join(m))
    if user.get("description"):
        parts.append("病情描述：" + user["description"])
    if user.get("disease_category"):
        parts.append("疾病分类：" + user["disease_category"])
    for r in metrics_summary:
        parts.append(f"{r['type']} 记录 {r['c']} 次，范围 {r['min_v']}–{r['max_v']}，最近 {r['last_at'][:10]}")
    conv_lines = []
    for s in sessions[:10]:
        tr = db.loads(s.get("transcript"), [])
        txt = " ".join(t.get("text", "") for t in tr)
        conv_lines.append(f"[{s.get('tag') or '未分类'}/{s.get('triage_level') or '-'}] {txt[:160]}")
    if conv_lines:
        parts.append("与健康助手对话（节选）：\n" + "\n".join(conv_lines))
    for c in cons[:10]:
        msgs = " ".join(mm.get("text", "") for mm in c.get("messages", []))
        parts.append(f"问诊[{c.get('subject')}/{c.get('status')}]：{msgs[:160]}")
    done_tasks = [t["title"] for t in tasks if t.get("status") == "done"]
    if done_tasks:
        parts.append("已完成护理事项：" + "、".join(done_tasks))
    return "\n".join(parts)


def _analysis_context(user, latest, stats, series, sessions, cons) -> str:
    parts = [f"患者：{user.get('name') or ''}（{user.get('gender') or '未知'}，{user.get('birth_date') or '未知'}）"]
    h = db.loads(user.get("medical_history"), [])
    if h:
        parts.append("病史：" + "、".join(h))
    a = db.loads(user.get("allergies"), [])
    if a:
        parts.append("过敏：" + "、".join(a))
    m = db.loads(user.get("current_medications"), [])
    if m:
        parts.append("当前用药：" + "、".join(m))
    if user.get("description"):
        parts.append("病情描述：" + user["description"])
    if user.get("disease_category"):
        parts.append("疾病分类：" + user["disease_category"])
    latest_map = {r["type"]: r["value"] for r in latest}
    parts.append("近 30 天指标（含波动与趋势）：")
    for r in stats:
        t = r["type"]
        ref = config.METRIC_REFERENCE.get(t)
        label = ref["label"] if ref else t
        unit = ref["unit"] if ref else ""
        v_last = latest_map.get(t)
        line = (f"- {label}：最新 {v_last} {unit}，近30天 {r['min_v']:.1f}–{r['max_v']:.1f}，"
                f"均值 {r['avg_v']:.1f}，共 {r['c']} 次")
        if ref:
            if v_last is not None and v_last > ref["high"]:
                line += "（偏高）"
            elif v_last is not None and v_last < ref["low"]:
                line += "（偏低）"
            line += f"，参考 {ref['low']}–{ref['high']}"
        vals = series.get(t) or []
        if vals:
            line += "；近7天 " + "→".join(f"{v['value']:g}" for v in vals[-7:])
        parts.append(line)
    if sessions:
        parts.append("近期症状会话（标签 | 级别 | 日期）：")
        for s in sessions[:15]:
            parts.append(f"- {s.get('tag') or '未分类'} | {s.get('triage_level') or '-'} | {s.get('started_at', '')[:10]}")
    if cons:
        parts.append("近期图文问诊（医生-患者）：")
        for c in cons[:8]:
            lines = []
            for mm in (c.get("messages") or [])[-6:]:
                who = "医生" if mm.get("role") == "doctor" else "患者"
                txt = (mm.get("text") or "").strip()
                if txt:
                    lines.append(f"{who}：{txt[:100]}")
            if lines:
                parts.append(f"[{c.get('subject') or '咨询'} / {c.get('status')}] " + " ｜ ".join(lines))
    parts.append("\n请按生理系统综合分析（结合指标波动趋势与问诊对话），给出辅助判断与诊疗建议。")
    return "\n".join(parts)


async def patient_history(request: Request) -> JSONResponse:
    acct = _auth(request)
    if not acct:
        return _deny()
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    if not auth.can_access(acct, user_id):
        return _json({"error": "无权访问"}, 403)
    want_summary = request.query_params.get("summary") in ("1", "true", "yes")
    user = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    sessions = db.query("SELECT * FROM symptom_sessions WHERE user_id=? ORDER BY started_at DESC", (user_id,))
    for s in sessions:
        s["transcript"] = db.loads(s.get("transcript"), [])
    cons = db.query("SELECT * FROM consultations WHERE user_id=? ORDER BY created_at DESC", (user_id,))
    for c in cons:
        c["messages"] = db.query("SELECT * FROM consultation_messages WHERE consultation_id=? ORDER BY id", (c["id"],))
    tasks = db.query("SELECT * FROM care_tasks WHERE user_id=? ORDER BY created_at DESC", (user_id,))
    adherence = db.query(
        "SELECT a.*, r.title AS reminder_title FROM adherence_logs a "
        "LEFT JOIN reminders r ON r.id=a.reminder_id WHERE a.user_id=? ORDER BY a.taken_at DESC", (user_id,))
    metrics_summary = db.query(
        "SELECT type, COUNT(*) AS c, MAX(measured_at) AS last_at, MAX(value) AS max_v, MIN(value) AS min_v "
        "FROM metrics WHERE user_id=? GROUP BY type", (user_id,))
    orders = db.query("SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC", (user_id,))
    followups = db.query("SELECT * FROM followups WHERE user_id=? ORDER BY next_date", (user_id,))
    result = {
        "user": user, "conversations": sessions, "consultations": cons,
        "care_tasks": tasks, "adherence": adherence, "metrics_summary": metrics_summary,
        "orders": orders, "followups": followups,
    }
    if want_summary:
        ctx = _history_context(user, sessions, cons, tasks, adherence, metrics_summary)
        result["summary"] = llm.summarize_history(ctx)
    return _json(result)


_analysis_cache: dict = {}


def _data_fingerprint(user_id: str) -> str:
    """数据指纹：指标/会话/问诊的最新时间戳，变了就需重新分析。"""
    lm = db.query_one("SELECT MAX(measured_at) AS m FROM metrics WHERE user_id=?", (user_id,)) or {}
    ls = db.query_one("SELECT MAX(started_at) AS m FROM symptom_sessions WHERE user_id=?", (user_id,)) or {}
    lc = db.query_one("SELECT MAX(updated_at) AS m FROM consultations WHERE user_id=?", (user_id,)) or {}
    return f"{lm.get('m')}|{ls.get('m')}|{lc.get('m')}"


async def medical_analysis(request: Request) -> JSONResponse:
    acct = _auth(request)
    if not acct:
        return _deny()
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    if not auth.can_access(acct, user_id):
        return _json({"error": "无权访问"}, 403)
    refresh = request.query_params.get("refresh") in ("1", "true", "yes")
    fp = _data_fingerprint(user_id)
    hit = _analysis_cache.get(user_id)
    if hit and hit["fingerprint"] == fp and not refresh:
        return _json({**hit["payload"], "cached": True, "fingerprint": fp})

    user = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    latest = _latest_metrics(user_id)
    stats = _metric_stats(user_id)
    series = _recent_series(user_id)
    sessions = db.query(
        "SELECT tag, triage_level, started_at, advice FROM symptom_sessions "
        "WHERE user_id=? ORDER BY started_at DESC LIMIT 20", (user_id,))
    cons = db.query("SELECT * FROM consultations WHERE user_id=? ORDER BY created_at DESC LIMIT 10", (user_id,))
    for c in cons:
        c["messages"] = db.query(
            "SELECT role, text, created_at FROM consultation_messages WHERE consultation_id=? ORDER BY id", (c["id"],))
    ctx = _analysis_context(user, latest, stats, series, sessions, cons)
    analysis = llm.medical_analysis(ctx)
    if analysis is None:
        analysis = "（未启用 AI 服务，无法自动生成综合分析。请在项目根目录 .env 配置 DEEPSEEK_API_KEY 后重启。）"
    payload = {"analysis": analysis, "context": ctx, "stats": stats, "series": series}
    _analysis_cache[user_id] = {"fingerprint": fp, "payload": payload}
    return _json({**payload, "cached": False, "fingerprint": fp})


async def list_conversations(request: Request) -> JSONResponse:
    acct = _auth(request)
    if not acct:
        return _deny()
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    if not auth.can_access(acct, user_id):
        return _json({"error": "无权访问"}, 403)
    tag = request.query_params.get("tag")
    if tag:
        sessions = db.query(
            "SELECT * FROM symptom_sessions WHERE user_id=? AND tag=? ORDER BY started_at DESC", (user_id, tag))
    else:
        sessions = db.query(
            "SELECT * FROM symptom_sessions WHERE user_id=? ORDER BY started_at DESC", (user_id,))
    for s in sessions:
        s["transcript"] = db.loads(s.get("transcript"), [])
    return _json({"conversations": sessions})


async def conversation_tags(request: Request) -> JSONResponse:
    acct = _auth(request)
    if not acct:
        return _deny()
    user_id = request.query_params.get("user_id")
    if not user_id:
        return _json({"error": "缺少 user_id"}, 400)
    if not auth.can_access(acct, user_id):
        return _json({"error": "无权访问"}, 403)
    tags = db.query(
        "SELECT tag, COUNT(*) AS c FROM symptom_sessions "
        "WHERE user_id=? AND tag IS NOT NULL AND tag!='' GROUP BY tag ORDER BY c DESC", (user_id,))
    return _json({"tags": tags})


# ---------- 医生：今日待办聚合 ----------
async def doctor_todo(request: Request) -> JSONResponse:
    """聚合医生名下所有患者的待办：待回复问诊、即将到期随访、危急患者。"""
    acct = _auth(request)
    if not acct:
        return _deny()
    if acct["role"] != "doctor":
        return _json({"error": "仅医生可查看"}, 403)
    uids = auth.user_ids_for(acct)
    if not uids:
        return _json({"pending_consultations": 0, "due_followups": 0,
                      "critical_patients": 0, "total_patients": 0, "patients": []})
    ph = ",".join("?" * len(uids))

    pending = db.query_one(
        f"SELECT COUNT(*) AS c FROM consultations WHERE user_id IN ({ph}) AND status='pending'",
        tuple(uids))["c"]

    today = datetime.now().date()
    due_before = (today + timedelta(days=3)).isoformat()
    due = db.query_one(
        f"SELECT COUNT(*) AS c FROM followups WHERE user_id IN ({ph}) AND status='active' "
        f"AND next_date IS NOT NULL AND next_date <= ?", tuple(uids) + (due_before,))["c"]

    since = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    critical = set()
    for r in db.query(
            f"SELECT DISTINCT user_id FROM alerts WHERE user_id IN ({ph}) "
            f"AND severity='red' AND status='pending'", tuple(uids)):
        critical.add(r["user_id"])
    for r in db.query(
            f"SELECT DISTINCT user_id FROM symptom_sessions WHERE user_id IN ({ph}) "
            f"AND triage_level='red' AND started_at>=?", tuple(uids) + (since,)):
        critical.add(r["user_id"])

    patients = db.query(f"SELECT id, name FROM users WHERE id IN ({ph})", tuple(uids))
    for p in patients:
        p["critical"] = p["id"] in critical
    return _json({
        "pending_consultations": int(pending),
        "due_followups": int(due),
        "critical_patients": len(critical),
        "total_patients": len(patients),
        "patients": patients,
    })


feature_routes = [
    # 护理任务
    ("/api/care-tasks", list_care_tasks, ["GET"]),
    ("/api/care-tasks", create_care_task, ["POST"]),
    ("/api/care-tasks/{id}/done", done_care_task, ["POST"]),
    ("/api/care-tasks/{id}", delete_care_task, ["DELETE"]),
    # 图文问诊
    ("/api/consultations", list_consultations, ["GET"]),
    ("/api/consultations", create_consultation, ["POST"]),
    ("/api/consultations/{id}", get_consultation, ["GET"]),
    ("/api/consultations/{id}/messages", reply_consultation, ["POST"]),
    ("/api/consultations/{id}/close", close_consultation, ["POST"]),
    # 随访 / 签约
    ("/api/followups", list_followups, ["GET"]),
    ("/api/followups", create_followup, ["POST"]),
    ("/api/followups/{id}", update_followup, ["PUT"]),
    ("/api/signings", create_signing, ["POST"]),
    ("/api/signings", list_signings, ["GET"]),
    # 慢病方案
    ("/api/care-plans", list_care_plans, ["GET"]),
    ("/api/care-plans/{id}/apply", apply_care_plan, ["POST"]),
    # 康复 / 筛查
    ("/api/rehab", rehab_guide, ["GET"]),
    ("/api/assessments/mental/scales", mental_scales, ["GET"]),
    ("/api/assessments/mental", submit_mental_scale, ["POST"]),
    ("/api/assessments", list_assessments, ["GET"]),
    # 多设备
    ("/api/devices/register", register_device, ["POST"]),
    ("/api/devices/{id}/sync", sync_device_by_id, ["POST"]),
    # 异常解读 / 患者列表
    ("/api/anomaly-insights", anomaly_insights, ["GET"]),
    ("/api/patients", patient_list, ["GET"]),
    ("/api/patients/{id}", update_patient, ["PUT"]),
    # 医生：今日待办 / 完整历史 / 医学综合分析 / 对话标签
    ("/api/doctor/todo", doctor_todo, ["GET"]),
    ("/api/doctor/history", patient_history, ["GET"]),
    ("/api/doctor/analysis", medical_analysis, ["GET"]),
    ("/api/conversations", list_conversations, ["GET"]),
    ("/api/conversations/tags", conversation_tags, ["GET"]),
]
