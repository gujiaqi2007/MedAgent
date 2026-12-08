"""演示数据种子：一键生成可体验的示例使用者/监护人/医生/指标/提醒。"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from . import database as db

DEMO_USER_ID = "u_demo_zhang"
DEMO_GUARDIAN_ID = "g_demo_zhang"
DEMO_DOCTOR_ID = "d_demo_li"


def _insert_metrics(user_id: str) -> None:
    rng = random.Random(42)
    now = datetime.now().replace(second=0, microsecond=0)
    rows = []
    for i in range(30):
        day = now - timedelta(days=29 - i)
        # 心率
        rows.append((user_id, None, "heart_rate", rng.randint(68, 92), "次/分",
                     day.replace(hour=8).isoformat(), "device", "valid"))
        # 血压
        rows.append((user_id, None, "blood_pressure_sys", rng.randint(125, 152), "mmHg",
                     day.replace(hour=8).isoformat(), "device", "valid"))
        rows.append((user_id, None, "blood_pressure_dia", rng.randint(78, 95), "mmHg",
                     day.replace(hour=8).isoformat(), "device", "valid"))
        # 血氧
        rows.append((user_id, None, "blood_oxygen", round(rng.uniform(95, 99), 1), "%",
                     day.replace(hour=8).isoformat(), "device", "valid"))
        # 睡眠
        rows.append((user_id, None, "sleep_hours", round(rng.uniform(5.2, 8.5), 1), "小时",
                     day.replace(hour=7).isoformat(), "device", "valid"))
        # 步数
        rows.append((user_id, None, "steps", rng.randint(1800, 7600), "步",
                     day.replace(hour=21).isoformat(), "device", "valid"))
        # 血糖（隔天测）
        if i % 2 == 0:
            rows.append((user_id, None, "blood_glucose", round(rng.uniform(5.2, 7.4), 1), "mmol/L",
                         day.replace(hour=7).isoformat(), "manual", "valid"))
        # 体重（每 5 天）
        if i % 5 == 0:
            rows.append((user_id, None, "weight", round(rng.uniform(62, 65), 1), "kg",
                         day.replace(hour=7).isoformat(), "manual", "valid"))

    with db.get_conn():
        cur = db.get_conn().cursor()
        cur.executemany(
            "INSERT INTO metrics(user_id,device_id,type,value,unit,measured_at,source,quality) "
            "VALUES(?,?,?,?,?,?,?,?)", rows)
        db.get_conn().commit()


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


def seed_demo(force: bool = False) -> dict:
    """创建演示数据，返回演示对象 id。"""
    existing = db.query_one("SELECT id FROM users WHERE id=?", (DEMO_USER_ID,))
    if existing and not force:
        accts = _ensure_demo_accounts()
        rich = _seed_rich_patients(force=force)
        return {"user_id": DEMO_USER_ID, "guardian_id": DEMO_GUARDIAN_ID,
                "doctor_id": DEMO_DOCTOR_ID, "accounts": accts, "rich_patients": rich}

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
    _insert_metrics(DEMO_USER_ID)
    from . import reminders as rem
    rem.create_reminder(DEMO_USER_ID, kind="medication", title="服用氨氯地平 5mg",
                        detail="降压药，早餐后服用一片", cron="08:00")
    rem.create_reminder(DEMO_USER_ID, kind="measurement", title="测量血压",
                        detail="测量并记录收缩压/舒张压", cron="09:00")

    accts = _ensure_demo_accounts()
    rich = _seed_rich_patients(force=force)
    return {
        "user_id": DEMO_USER_ID, "guardian_id": DEMO_GUARDIAN_ID, "doctor_id": DEMO_DOCTOR_ID,
        "accounts": accts, "rich_patients": rich,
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
