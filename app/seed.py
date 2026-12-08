"""演示数据种子：一键生成可体验的示例使用者/监护人/医生/长期指标/事件/记忆。

为了体现「长期记忆」，默认生成 18 个月（540 天）的连续健康数据，并在其中埋入
几条真实感的时间线事件（跌倒、就诊调药、胸闷、失眠），供记忆检索与报告演示使用。
数据量级：540 天 × 约 7 条 ≈ 3800 条指标，SQLite 下毫秒级写入。
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from . import config
from . import database as db

DEMO_USER_ID = "u_demo_zhang"
DEMO_GUARDIAN_ID = "g_demo_zhang"
DEMO_DOCTOR_ID = "d_demo_li"

_TODAY = datetime.now().replace(second=0, microsecond=0)


def _d(days_ago: int) -> datetime:
    return _TODAY - timedelta(days=days_ago)


def _at(days_ago: int, hour: int = 9) -> str:
    return _d(days_ago).replace(hour=hour, minute=0).isoformat(timespec="seconds")


# 演示时间线（相对今天，保证任何时候打开都像“长期使用中的系统”）
FALL_DAYS = 355          # 约 12 个月前：夜间跌倒
ADJUST_DAYS = 275        # 约 9 个月前：就诊调整降压药
DIZZY_DAYS = 120         # 约 4 个月前：头晕复诊
CHEST_DAYS = 78          # 约 2.5 个月前：胸闷（红色）
KNEE_DAYS = 410          # 约 13 个月前：膝关节疼痛
INSOMNIA_DAYS = 20       # 近期：失眠、没胃口


def _insert_long_metrics(user_id: str, days: int, *, min_offset: int = 0) -> int:
    """生成连续指标序列；min_offset 用于只补「30 天以前」的历史，避免与现有数据重叠。"""
    rng = random.Random(20261108)
    rows: list[tuple] = []
    for offset in range(days - 1, -1, -1):
        if offset < min_offset:
            continue
        day = _d(offset)
        after_adjust = offset < ADJUST_DAYS
        if after_adjust:
            progress = (ADJUST_DAYS - offset) / max(1, ADJUST_DAYS)
            sys_v = 150 - 12 * progress + rng.gauss(0, 5)
            dia_v = 94 - 8 * progress + rng.gauss(0, 4)
        else:
            progress = (days - offset) / max(1, days)
            sys_v = 153 - 3 * progress + rng.gauss(0, 7)
            dia_v = 95 + rng.gauss(0, 4)

        # 偶发血压波动 + 近期几次偏高，保证周报仍有“异常”可展示
        if rng.random() < 0.05:
            sys_v += rng.uniform(10, 20)
        if offset in (3, 11, 23):
            sys_v, dia_v = 149, 93
        if offset == 2:
            sys_v, dia_v = 152, 95
        if offset == 0:
            sys_v, dia_v = 151, 94

        sys_v = max(104, min(192, round(sys_v)))
        dia_v = max(62, min(118, round(dia_v)))

        rows.append((user_id, None, "blood_pressure_sys", sys_v, "mmHg",
                     day.replace(hour=7).isoformat(timespec="seconds"), "device", "valid"))
        rows.append((user_id, None, "blood_pressure_dia", dia_v, "mmHg",
                     day.replace(hour=7).isoformat(timespec="seconds"), "device", "valid"))
        rows.append((user_id, None, "heart_rate", rng.randint(66, 94), "次/分",
                     day.replace(hour=8).isoformat(timespec="seconds"), "device", "valid"))
        rows.append((user_id, None, "blood_oxygen", round(rng.uniform(95, 99), 1), "%",
                     day.replace(hour=8).isoformat(timespec="seconds"), "device", "valid"))

        sleep_base = 6.8 if after_adjust else 6.3
        rows.append((user_id, None, "sleep_hours", round(max(4.5, min(9.2, rng.gauss(sleep_base, 0.9))), 1),
                     "小时", day.replace(hour=7).isoformat(timespec="seconds"), "device", "valid"))

        if offset > FALL_DAYS:
            steps = rng.randint(3800, 7600)
        elif offset > FALL_DAYS - 60:
            steps = rng.randint(1600, 4200)   # 跌倒后活动量明显下降
        else:
            steps = rng.randint(3000, 6800)
        rows.append((user_id, None, "steps", steps, "步",
                     day.replace(hour=21).isoformat(timespec="seconds"), "device", "valid"))

        if offset % 2 == 0:
            glu = rng.uniform(5.2, 6.6) if after_adjust else rng.uniform(5.6, 7.4)
            rows.append((user_id, None, "blood_glucose", round(glu, 1), "mmol/L",
                         day.replace(hour=7).isoformat(timespec="seconds"), "manual", "valid"))
        if offset % 5 == 0:
            rows.append((user_id, None, "weight", round(rng.uniform(61.8, 64.8), 1), "kg",
                         day.replace(hour=7).isoformat(timespec="seconds"), "manual", "valid"))

    with db.get_conn():
        cur = db.get_conn().cursor()
        cur.executemany(
            "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
            "VALUES(?,?,?,?,?,?,?,?)", rows)
        db.get_conn().commit()
    return len(rows)


def _story_sessions() -> list[dict]:
    return [
        {
            "id": "s_seed_knee", "days": KNEE_DAYS, "hour": 10,
            "message": "右膝盖又疼了，走路使不上劲",
            "level": "green", "condition": "knee_pain", "name": "膝关节疼痛",
            "advice": "先减少上下楼和久站，局部热敷，每次 15 分钟；若肿胀明显或无法负重，请到骨科就诊。",
        },
        {
            "id": "s_seed_fall", "days": FALL_DAYS, "hour": 22,
            "message": "夜里起来上厕所摔了一跤，右边胯骨疼，能站起来",
            "level": "yellow", "condition": "fall_injury", "name": "跌倒后疼痛",
            "advice": "先不要勉强走动，家属陪同观察；若髋部疼痛加重、无法站立或出现畸形，请立即就医拍片。",
        },
        {
            "id": "s_seed_dizzy", "days": DIZZY_DAYS, "hour": 9,
            "message": "早上起来头晕，天旋地转，血压 158/96",
            "level": "yellow", "condition": "dizziness", "name": "头晕伴血压偏高",
            "advice": "静坐休息后复测血压，起身放慢；若头晕持续、伴言语不清或一侧无力，请立即拨打 120。",
        },
        {
            "id": "s_seed_adjust", "days": ADJUST_DAYS, "hour": 15,
            "message": "最近总是头晕，血压一直在一百五左右",
            "level": "yellow", "condition": "hypertension_uncontrolled", "name": "血压控制不佳",
            "advice": "建议尽快到社区医院复诊，携带近期血压记录；不要自行加药。",
        },
        {
            "id": "s_seed_chest", "days": CHEST_DAYS, "hour": 20,
            "message": "胸口发闷，喘不上气，出了一身汗",
            "level": "red", "condition": "chest_pain", "name": "胸闷气短",
            "advice": "请立即拨打 120，保持安静休息，不要自行走动；已通知监护人。",
        },
        {
            "id": "s_seed_insomnia", "days": INSOMNIA_DAYS, "hour": 21,
            "message": "最近老睡不着，也没什么胃口",
            "level": "green", "condition": "insomnia", "name": "入睡困难",
            "advice": "固定作息、睡前少看手机，白天适当活动；若持续两周以上或情绪低落，建议到老年科就诊。",
        },
    ]


def _insert_story_sessions(user_id: str) -> int:
    inserted = 0
    for s in _story_sessions():
        started = _at(s["days"], s["hour"])
        transcript = [
            {"role": "user", "text": s["message"]},
            {"role": "agent", "text": s["advice"]},
        ]
        before = db.query_one("SELECT id FROM symptom_sessions WHERE id=?", (s["id"],))
        db.execute(
            "INSERT OR REPLACE INTO symptom_sessions(id,user_id,started_at,ended_at,transcript,"
            "triage_level,extracted,advice,notified) VALUES(?,?,?,?,?,?,?,?,?)",
            (s["id"], user_id, started, started, db.dumps(transcript),
             s["level"], db.dumps({"condition": s["condition"], "name": s["name"]}),
             s["advice"], 1 if s["level"] in ("yellow", "red") else 0),
        )
        if not before:
            inserted += 1
    return inserted


def _insert_story_alerts(user_id: str) -> int:
    alerts = [
        ("a_seed_fall", "yellow", "symptom", "跌倒后疼痛（历史）",
         "夜间如厕跌倒，右侧髋部疼痛，已通知监护人。", FALL_DAYS, 22),
        ("a_seed_dizzy", "yellow", "symptom", "头晕伴血压偏高（历史）",
         "晨起头晕，自测血压 158/96，建议复测并关注。", DIZZY_DAYS, 9),
        ("a_seed_chest", "red", "symptom", "胸闷气短（历史）",
         "胸闷、气短、出汗，已建议立即拨打 120 并通知监护人。", CHEST_DAYS, 20),
    ]
    inserted = 0
    for aid, severity, type_, title, message, days_ago, hour in alerts:
        before = db.query_one("SELECT id FROM alerts WHERE id=?", (aid,))
        db.execute(
            "INSERT OR REPLACE INTO alerts(id,user_id,type,severity,title,message,status,created_at,acknowledged_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (aid, user_id, type_, severity, title, message,
             "acknowledged", _at(days_ago, hour), _at(days_ago, hour + 1)),
        )
        if not before:
            inserted += 1
    return inserted


def _insert_demo_memories(user_id: str) -> int:
    """写入演示用稳定事实与关键事件记忆（幂等）。"""
    from . import memory

    today = _TODAY
    fall_date = _d(FALL_DAYS).strftime("%Y-%m-%d")
    adjust_date = _d(ADJUST_DAYS).strftime("%Y-%m-%d")
    chest_date = _d(CHEST_DAYS).strftime("%Y-%m-%d")
    dizzy_date = _d(DIZZY_DAYS).strftime("%Y-%m-%d")

    facts = [
        ("fact:allergy:penicillin", "对青霉素过敏（既往用药后出现皮疹），就诊和开药时需主动告知医生。",
         "fact", "allergy", 1.0, "2020-03-01T09:00:00+08:00"),
        ("fact:chronic:hypertension", "患有高血压十余年，日常需要监测血压并长期规律服药。",
         "fact", "chronic", 0.98, "2023-01-01T09:00:00+08:00"),
        ("fact:chronic:arthritis", "患有风湿性关节炎，阴雨天膝关节容易疼痛，活动量会下降。",
         "fact", "chronic", 0.9, "2023-01-01T09:00:00+08:00"),
        ("fact:med:amlodipine", f"{adjust_date} 起长期服用氨氯地平 5mg，每日一次，早餐后服用；不要自行停药。",
         "fact", "medication", 0.95, f"{adjust_date}T15:30:00+08:00"),
        ("fact:preference:food", "饮食偏好清淡、少盐，喜欢吃蔬菜和鱼；不喜欢太油腻的饭菜。",
         "fact", "preference", 0.7, "2024-06-01T09:00:00+08:00"),
        ("fact:preference:remind", "不喜欢被反复催促吃药，提醒时希望语气温和、一次说清。",
         "fact", "preference", 0.72, "2024-06-01T09:00:00+08:00"),
        ("fact:social:son", "与儿子张先生住在同一个小区，遇到紧急情况可先联系张先生（13900000002）。",
         "fact", "social", 0.75, "2024-06-01T09:00:00+08:00"),
    ]
    episodes = [
        ("event:fall", f"{fall_date} 夜间如厕时跌倒，右侧髋部疼痛但能站起；此后约两个月步数明显下降，"
                       "监护人增加了防跌倒护理任务。", "episode", "fall", 0.88,
         f"{fall_date}T22:10:00+08:00"),
        ("event:adjust", f"{adjust_date} 因持续头晕、血压约 150/95 到社区医院就诊，李医生将降压药调整为"
                         f"氨氯地平 5mg 每日一次，并嘱咐每天晨起测血压。", "episode", "visit", 0.9,
         f"{adjust_date}T15:30:00+08:00"),
        ("event:dizzy", f"{dizzy_date} 晨起头晕、天旋地转，自测血压 158/96，分诊为黄色并通知监护人。",
         "episode", "symptom", 0.82, f"{dizzy_date}T09:20:00+08:00"),
        ("event:chest", f"{chest_date} 晚间出现胸闷、气短、出汗，分诊为红色，已建议立即拨打 120 并通知监护人。",
         "episode", "symptom", 0.92, f"{chest_date}T20:15:00+08:00"),
        ("event:insomnia", f"{_d(INSOMNIA_DAYS).strftime('%Y-%m-%d')} 主诉最近入睡困难、没胃口，"
                          "建议先调整作息并观察两周。", "episode", "sleep", 0.6,
         f"{_d(INSOMNIA_DAYS).strftime('%Y-%m-%d')}T21:00:00+08:00"),
    ]

    created = 0
    for key, content, kind, category, importance, occurred in facts + episodes:
        row = memory.remember(
            user_id, content, kind=kind, category=category, importance=importance,
            source="seed", occurred_at=occurred, dedupe_key=key,
            tags=["demo", category],
        )
        if not row.get("merged"):
            created += 1
    return created


def _ensure_demo_accounts() -> dict:
    """确保演示账号存在并已绑定（幂等）。"""
    from . import auth
    demo_accounts = [
        ("zhang", "123456", "user", "张奶奶"),
        ("zhangson", "123456", "guardian", "张先生"),
        ("lidoctor", "123456", "doctor", "李医生"),
    ]
    acct = {}
    for username, pwd, role, disp in demo_accounts:
        row = db.query_one("SELECT * FROM accounts WHERE username=?", (username,))
        if not row:
            row = auth.create_account(username, pwd, role, disp)
        acct[role] = row
    auth.bind(acct["user"]["id"], DEMO_USER_ID, "self")
    auth.bind(acct["guardian"]["id"], DEMO_USER_ID, "guardian")
    auth.bind(acct["doctor"]["id"], DEMO_USER_ID, "doctor")
    db.execute("UPDATE users SET account_id=? WHERE id=?", (acct["user"]["id"], DEMO_USER_ID))
    db.execute("UPDATE guardians SET account_id=? WHERE user_id=?", (acct["guardian"]["id"], DEMO_USER_ID))
    db.execute("UPDATE doctors SET account_id=? WHERE id=?", (acct["doctor"]["id"], DEMO_DOCTOR_ID))
    return {"user": "zhang", "guardian": "zhangson", "doctor": "lidoctor"}


def ensure_memory_demo(user_id: str = DEMO_USER_ID) -> int:
    """已有数据库升级时：只补「稳定事实 + 关键事件」记忆并整理一次，不重写指标。"""
    from . import memory
    from . import memory_extract

    count = db.query_one("SELECT COUNT(*) AS c FROM memories WHERE user_id=?", (user_id,))["c"]
    if count:
        return 0
    _insert_demo_memories(user_id)
    memory_extract.consolidate(user_id, months=36)
    return 1


def seed_history(user_id: str = DEMO_USER_ID, days: int | None = None) -> dict:
    """为已有演示用户补齐长期历史（指标 + 事件 + 记忆 + 小结），幂等可重复调用。"""
    from . import memory
    from . import memory_extract

    days = int(days or config.SEED_HISTORY_DAYS)
    before = db.query_one(
        "SELECT COUNT(*) AS c FROM metrics WHERE user_id=? AND measured_at IS NOT NULL", (user_id,)
    )["c"]
    first = db.query_one("SELECT MIN(measured_at) AS m FROM metrics WHERE user_id=?", (user_id,))
    inserted = 0
    if not first or not first.get("m"):
        inserted = _insert_long_metrics(user_id, days)
    else:
        first_dt = memory._parse_dt(first["m"])
        span = (datetime.now().astimezone() - first_dt).days if first_dt else 0
        if span < min(120, days - 30):
            inserted = _insert_long_metrics(user_id, days, min_offset=30)

    sessions = _insert_story_sessions(user_id)
    alerts = _insert_story_alerts(user_id)
    memories = _insert_demo_memories(user_id)
    consolidated = memory_extract.consolidate(user_id, months=36)
    return {
        "user_id": user_id,
        "metrics_before": before,
        "metrics_inserted": inserted,
        "sessions_inserted": sessions,
        "alerts_inserted": alerts,
        "memories_created": memories,
        "consolidated": consolidated,
        "memory_stats": memory.stats(user_id),
    }


def _reset_demo_user() -> None:
    """force 重建演示数据前清理该使用者的历史，避免指标/记忆重复。"""
    for table in ("metrics", "symptom_sessions", "alerts", "memories", "session_summaries",
                  "reports", "assessments", "adherence_logs", "reminders", "orders",
                  "care_tasks", "followups", "signings", "plan_applications"):
        try:
            db.execute(f"DELETE FROM {table} WHERE user_id=?", (DEMO_USER_ID,))
        except Exception:  # noqa: BLE001 - 旧库可能缺表，忽略
            pass
    db.execute("DELETE FROM bindings WHERE user_id=?", (DEMO_USER_ID,))


def seed_demo(force: bool = False, *, history_days: int | None = None) -> dict:
    """创建演示数据，返回演示对象 id。"""
    existing = db.query_one("SELECT id FROM users WHERE id=?", (DEMO_USER_ID,))
    if existing and not force:
        accts = _ensure_demo_accounts()
        rich = _seed_rich_patients(force=force)
        ensure_memory_demo()
        return {"user_id": DEMO_USER_ID, "guardian_id": DEMO_GUARDIAN_ID,
                "doctor_id": DEMO_DOCTOR_ID, "accounts": accts, "rich_patients": rich}

    if force:
        _reset_demo_user()

    days = int(history_days or config.SEED_HISTORY_DAYS)
    db.execute(
        "INSERT OR REPLACE INTO users(id,name,gender,birth_date,height_cm,weight_kg,blood_type,"
        "medical_history,allergies,current_medications,phone,address,emergency_contacts,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (DEMO_USER_ID, "张奶奶", "女", "1954-03-12", 158, 63, "A",
         db.dumps(["高血压", "风湿性关节炎"]), db.dumps(["青霉素"]),
         db.dumps(["氨氯地平 5mg 每日一次", "塞来昔布 按需"]),
         "13800000001", "北京市朝阳区幸福小区 3-201",
         db.dumps([{"name": "张先生", "relation": "儿子", "phone": "13900000002"}]),
         db.now()),
    )
    db.execute(
        "INSERT OR REPLACE INTO guardians(id,user_id,name,phone,relation,is_primary,notify_channels,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (DEMO_GUARDIAN_ID, DEMO_USER_ID, "张先生", "13900000002", "儿子", 1,
         db.dumps(["in_app", "sms"]), db.now()),
    )
    db.execute(
        "INSERT OR REPLACE INTO doctors(id,name,hospital,specialty,created_at) VALUES(?,?,?,?,?)",
        (DEMO_DOCTOR_ID, "李医生", "社区医院", "全科/老年科", db.now()),
    )
    db.execute(
        "INSERT OR REPLACE INTO devices(id,user_id,vendor,model,device_external_id,bound_at,last_sync_at,status) "
        "VALUES(?,?,?,?,?,?,?,?)",
        ("dev_huawei_1", DEMO_USER_ID, "Huawei", "手环 8", "HW-BAND-0001", db.now(), db.now(), "active"),
    )
    _insert_long_metrics(DEMO_USER_ID, days)
    _insert_story_sessions(DEMO_USER_ID)
    _insert_story_alerts(DEMO_USER_ID)
    _insert_demo_memories(DEMO_USER_ID)

    from . import reminders as rem
    rem.create_reminder(DEMO_USER_ID, kind="medication", title="服用氨氯地平 5mg",
                        detail="降压药，早餐后服用一片", cron="08:00")
    rem.create_reminder(DEMO_USER_ID, kind="measurement", title="测量血压",
                        detail="测量并记录收缩压/舒张压", cron="09:00")

    accts = _ensure_demo_accounts()
    rich = _seed_rich_patients(force=force)

    from . import memory_extract
    memory_extract.consolidate(DEMO_USER_ID, months=36)
    return {
        "user_id": DEMO_USER_ID, "guardian_id": DEMO_GUARDIAN_ID, "doctor_id": DEMO_DOCTOR_ID,
        "accounts": accts, "rich_patients": rich, "history_days": days,
    }


# ====================================================================
# 丰富测试数据：7 位病人，每人若干次多轮对话（千字级）+ 按病情定制指标
# ====================================================================
RICH_PATIENTS = [
    {
        "id": "u_pt_wang", "name": "王大爷", "gender": "男", "birth_date": "1950-07-19",
        "history": ["2 型糖尿病", "高血压"], "allergies": [], "medications": ["二甲双胍 0.5g 每日两次", "氨氯地平 5mg 每日一次"],
        "description": "糖尿病 12 年，血糖控制欠佳，近期口渴、多饮、脚麻木，需评估糖尿病周围神经病变。",
        "category": "内分泌 / 心血管",
        "metrics": [
            ("blood_glucose", 6.8, 9.8, 1, "mmol/L", 7),
            ("blood_pressure_sys", 136, 158, 0, "mmHg", 8),
            ("blood_pressure_dia", 82, 96, 0, "mmHg", 8),
            ("heart_rate", 70, 92, 0, "次/分", 8),
            ("blood_oxygen", 95, 98, 1, "%", 8),
            ("sleep_hours", 5.5, 7.5, 1, "小时", 7),
            ("steps", 2500, 6500, 0, "步", 21),
            ("weight", 68, 71, 1, "kg", 7),
        ],
        "symptoms": [
            ["我最近老是口渴，喝好多水还是渴", "小便也特别多，一晚上起来三四次"],
            ["我今天测空腹血糖 7.8，是不是高了", "还心慌、出冷汗，手有点抖"],
            ["我两只脚发麻，像有蚂蚁在爬", "走路有点发木，尤其脚趾"],
        ],
    },
    {
        "id": "u_pt_li", "name": "李阿姨", "gender": "女", "birth_date": "1955-11-02",
        "history": ["冠心病", "高血压"], "allergies": ["磺胺类"], "medications": ["阿司匹林 100mg 每日一次", "美托洛尔 25mg 每日两次"],
        "description": "冠心病 5 年，偶有胸闷，活动后气短，需警惕心绞痛与心功能。",
        "category": "心血管",
        "metrics": [
            ("blood_pressure_sys", 138, 160, 0, "mmHg", 8),
            ("blood_pressure_dia", 84, 98, 0, "mmHg", 8),
            ("heart_rate", 62, 88, 0, "次/分", 8),
            ("blood_oxygen", 94, 98, 1, "%", 8),
            ("sleep_hours", 5.8, 7.8, 1, "小时", 7),
            ("steps", 2000, 5000, 0, "步", 21),
            ("weight", 55, 58, 1, "kg", 7),
        ],
        "symptoms": [
            ["我胸口有点闷，走两步就喘", "休息一会儿能好点"],
            ["我这两天心慌，心跳得厉害", "有时候晚上躺下会憋醒"],
            ["我血压一直偏高，头胀", "今早量是 152/96"],
        ],
    },
    {
        "id": "u_pt_zhao", "name": "赵大爷", "gender": "男", "birth_date": "1948-02-28",
        "history": ["慢性阻塞性肺疾病"], "allergies": [], "medications": ["噻托溴铵吸入剂 每日一次"],
        "description": "慢阻肺多年，咳嗽咳痰、活动后气促，需评估肺功能与家庭氧疗。",
        "category": "呼吸",
        "metrics": [
            ("blood_oxygen", 89, 95, 0, "%", 8),
            ("heart_rate", 74, 98, 0, "次/分", 8),
            ("blood_pressure_sys", 120, 140, 0, "mmHg", 8),
            ("blood_pressure_dia", 74, 88, 0, "mmHg", 8),
            ("sleep_hours", 5.5, 7.0, 1, "小时", 7),
            ("steps", 1200, 3500, 0, "步", 21),
            ("weight", 60, 63, 1, "kg", 7),
        ],
        "symptoms": [
            ["我喘不上气，咳嗽还有痰", "一爬楼就更厉害"],
            ["我咳嗽好几个月了，痰挺多", "是白色的黏痰"],
            ["我血氧有点低，人发闷", "吸了会儿氧能好点"],
        ],
    },
    {
        "id": "u_pt_sun", "name": "孙奶奶", "gender": "女", "birth_date": "1952-09-15",
        "history": ["慢性胃炎", "功能性便秘"], "allergies": [], "medications": ["奥美拉唑 20mg 每日一次"],
        "description": "反复胃胀反酸、便秘，需排查消化道器质性疾病并调整饮食。",
        "category": "消化",
        "metrics": [
            ("heart_rate", 64, 82, 0, "次/分", 8),
            ("blood_pressure_sys", 112, 132, 0, "mmHg", 8),
            ("blood_pressure_dia", 70, 82, 0, "mmHg", 8),
            ("blood_oxygen", 96, 99, 1, "%", 8),
            ("sleep_hours", 6.0, 8.0, 1, "小时", 7),
            ("steps", 2600, 6000, 0, "步", 21),
            ("weight", 52, 55, 1, "kg", 7),
        ],
        "symptoms": [
            ["我胃胀得厉害，吃一点就饱", "还老反酸烧心"],
            ["我便秘好几天了，大便干", "肚子也胀得难受"],
            ["我最近胃口不好，不想吃饭", "还有点恶心"],
        ],
    },
    {
        "id": "u_pt_zhou", "name": "周大爷", "gender": "男", "birth_date": "1946-05-08",
        "history": ["心力衰竭", "冠心病"], "allergies": [], "medications": ["呋塞米 20mg 每日一次", "螺内酯 20mg 每日一次"],
        "description": "心衰病史，反复下肢水肿、夜间憋醒，需监测体重与出入量。",
        "category": "心血管 / 肾脏",
        "metrics": [
            ("heart_rate", 78, 100, 0, "次/分", 8),
            ("blood_oxygen", 92, 97, 0, "%", 8),
            ("blood_pressure_sys", 118, 138, 0, "mmHg", 8),
            ("blood_pressure_dia", 72, 84, 0, "mmHg", 8),
            ("sleep_hours", 5.0, 6.8, 1, "小时", 7),
            ("steps", 1000, 2800, 0, "步", 21),
            ("weight", 72, 77, 1, "kg", 7),
        ],
        "symptoms": [
            ["我两只脚肿了，一按一个坑", "两条腿都肿到小腿"],
            ["我晚上一躺下就憋得慌", "得坐起来才舒服"],
            ["我这几天体重涨了两斤", "腿肿得更厉害了"],
        ],
    },
    {
        "id": "u_pt_wu", "name": "吴奶奶", "gender": "女", "birth_date": "1951-12-03",
        "history": ["失眠", "骨关节炎"], "allergies": [], "medications": ["艾司唑仑 1mg 睡前（按需）"],
        "description": "长期失眠伴情绪低落，双膝与腰痛，需评估抑郁与骨关节退行性病变。",
        "category": "神经 / 骨骼肌肉 / 心理",
        "metrics": [
            ("sleep_hours", 3.5, 5.5, 1, "小时", 7),
            ("heart_rate", 66, 84, 0, "次/分", 8),
            ("blood_pressure_sys", 116, 134, 0, "mmHg", 8),
            ("blood_pressure_dia", 70, 82, 0, "mmHg", 8),
            ("blood_oxygen", 96, 99, 1, "%", 8),
            ("steps", 1800, 4200, 0, "步", 21),
            ("weight", 54, 57, 1, "kg", 7),
        ],
        "symptoms": [
            ["我整宿睡不着，多梦还早醒", "白天一点精神都没有"],
            ["我膝盖和腰都疼得厉害", "阴天下雨更重"],
            ["我最近心情很低落，干啥都没劲", "也不想出门见人"],
        ],
    },
    {
        "id": "u_pt_zheng", "name": "郑爷爷", "gender": "男", "birth_date": "1949-08-22",
        "history": ["2 型糖尿病", "糖尿病周围血管病变"], "allergies": [], "medications": ["格列美脲 2mg 每日一次"],
        "description": "糖尿病 15 年，足部小伤口愈合慢，需警惕糖尿病足并加强血糖管理。",
        "category": "内分泌 / 外科",
        "metrics": [
            ("blood_glucose", 7.2, 10.5, 1, "mmol/L", 7),
            ("heart_rate", 72, 90, 0, "次/分", 8),
            ("blood_pressure_sys", 128, 146, 0, "mmHg", 8),
            ("blood_pressure_dia", 78, 90, 0, "mmHg", 8),
            ("blood_oxygen", 95, 98, 1, "%", 8),
            ("sleep_hours", 5.8, 7.2, 1, "小时", 7),
            ("steps", 1500, 3800, 0, "步", 21),
            ("weight", 66, 70, 1, "kg", 7),
        ],
        "symptoms": [
            ["我脚背上有个小伤口，好几天了不愈合", "周围还有点红"],
            ["我血糖测得很高，今天 9.8", "脚也发凉发木"],
            ["我担心脚会不会烂掉", "该怎么护理"],
        ],
    },
]


def _insert_metrics_profile(user_id: str, spec, seed_val: int) -> None:
    rng = random.Random(seed_val)
    now = datetime.now().replace(second=0, microsecond=0)
    rows = []
    for i in range(30):
        day = now - timedelta(days=29 - i)
        for mtype, lo, hi, nd, unit, hour in spec:
            v = round(rng.uniform(lo, hi), nd) if nd else rng.randint(int(lo), int(hi))
            rows.append((user_id, None, mtype, v, unit, day.replace(hour=hour).isoformat(), "device", "valid"))
    with db.get_conn():
        cur = db.get_conn().cursor()
        cur.executemany(
            "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
            "VALUES(?,?,?,?,?,?,?,?)", rows)
        db.get_conn().commit()


def _education_note(tag: str) -> str:
    return (
        f"针对您「{tag}」的情况，再补充几点："
        "1）保持规律作息，避免劳累、熬夜和情绪激动；"
        "2）饮食清淡均衡，多吃蔬菜、适量优质蛋白，戒烟限酒，控制盐和糖；"
        "3）按时按量服药，不要自行停药、换药或加量；"
        "4）每天固定时间记录症状与指标（血压、血糖、体重等），复诊时带给医生；"
        "5）若症状明显加重、出现新的不适，或指标持续异常，请及时就医，不要硬扛。"
        "以上内容仅供健康参考，不能替代医生诊断。"
    )


def _insert_sessions(user_id: str, sessions) -> None:
    from . import triage
    for utts in sessions:
        transcript = []
        full = ""
        tag, level, advice, cond = "未分类", "green", "", ""
        for u in utts:
            transcript.append({"role": "user", "text": u})
            full = (full + " " + u).strip()
            r = triage.triage(full)
            transcript.append({"role": "agent", "text": r["advice"]})
            tag = r.get("name", "未分类")
            level = r.get("level", "green")
            advice = r["advice"]
            cond = r.get("matched_condition_id", "")
        # 追加一轮「日常注意事项」问答，使对话内容更完整、达到千字级
        transcript.append({"role": "user", "text": "好的，我大概明白了，还有什么要注意的吗？"})
        edu = _education_note(tag)
        transcript.append({"role": "agent", "text": edu})
        advice = advice + "\n\n" + edu
        sid = db.new_id("s_")
        db.execute(
            "INSERT INTO symptom_sessions(id,user_id,started_at,ended_at,transcript,"
            "triage_level,extracted,advice,notified,tag) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (sid, user_id, db.now(), db.now(), db.dumps(transcript), level,
             db.dumps({"condition": cond}), advice, 1 if level in ("yellow", "red") else 0, tag),
        )


def _seed_rich_patients(force: bool = False) -> list[str]:
    """创建 7 位测试病人（幂等）：档案 + 定制指标 + 千字级对话，并绑定给演示医生。"""
    created = []
    for p in RICH_PATIENTS:
        exists = db.query_one("SELECT id FROM users WHERE id=?", (p["id"],))
        if exists and not force:
            continue
        if exists and force:
            # 重新生成对话（保留档案与指标）
            db.execute("DELETE FROM symptom_sessions WHERE user_id=?", (p["id"],))
        else:
            db.execute(
                "INSERT INTO users(id,name,gender,birth_date,height_cm,weight_kg,blood_type,"
                "medical_history,allergies,current_medications,description,disease_category,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["id"], p["name"], p["gender"], p["birth_date"], None, None, None,
                 db.dumps(p["history"]), db.dumps(p["allergies"]), db.dumps(p["medications"]),
                 p["description"], p["category"], db.now()),
            )
            _insert_metrics_profile(p["id"], p["metrics"], hash(p["id"]) % 10000)
        _insert_sessions(p["id"], p["symptoms"])
        created.append(p["name"])
    # 绑定演示医生，使其能看到全部病人
    if created:
        from . import auth
        doctor = db.query_one("SELECT * FROM accounts WHERE username='lidoctor'")
        if doctor:
            for p in RICH_PATIENTS:
                auth.bind(doctor["id"], p["id"], "doctor")
    return created
