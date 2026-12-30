"""
CampusPulse（校园脉冲）SQLite 持久化层
核心表结构（6 张表）：
  - user_profile: 个人校园画像（年级、学历、专业大类、GPA、挂科数、素拓分、固定课表/日程）
  - parsed_events: 解析后的校园通知结构化事件（相关性、资格差距、冲突预警、关联校规）
  - action_tasks: 主行动任务与倒推隐含前置子任务（支持勾选完成与 .ics 导出）
  - custom_rules: 用户上传的自定义本校规章切片（动态 RAG）
  - rule_qa_logs: 校规问答与防幻觉拒答审计日志
  - action_drafts: 生成的辅导员沟通/请假/申请草稿记录
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

from config import DB_PATH

DEFAULT_PROFILE: Dict[str, Any] = {
    "student_name": "林同学（默认示例画像）",
    "grade": "2024级",
    "year_label": "大三",
    "education": "本科生",
    "major_category": "工科",
    "gpa": 3.45,
    "failed_courses": 0,
    "second_class_credits": 2.5,
    "second_class_required": 4.0,
    "schedule": [
        {
            "id": "sch_01",
            "title": "大学物理专业必修实验课",
            "date": "2026-12-23",
            "start_time": "14:00",
            "end_time": "15:40",
            "location": "实验楼B302",
        },
        {
            "id": "sch_02",
            "title": "数据结构课程设计答辩辅导",
            "date": "2026-12-24",
            "start_time": "18:30",
            "end_time": "20:00",
            "location": "教学楼A204",
        },
        {
            "id": "sch_03",
            "title": "高等数学考前串讲课",
            "date": "2026-12-25",
            "start_time": "09:50",
            "end_time": "11:30",
            "location": "主楼105",
        },
    ],
}


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db_session():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_session() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                student_name TEXT NOT NULL,
                grade TEXT NOT NULL,
                year_label TEXT NOT NULL,
                education TEXT NOT NULL,
                major_category TEXT NOT NULL,
                gpa REAL NOT NULL,
                failed_courses INTEGER NOT NULL DEFAULT 0,
                second_class_credits REAL NOT NULL DEFAULT 0.0,
                second_class_required REAL NOT NULL DEFAULT 4.0,
                schedule_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS parsed_events (
                event_id TEXT PRIMARY KEY,
                seed_notice_id TEXT DEFAULT '',
                source_channel TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                target_audience TEXT NOT NULL DEFAULT '',
                deadline TEXT NOT NULL DEFAULT '',
                event_start TEXT NOT NULL DEFAULT '',
                event_end TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                materials_json TEXT NOT NULL DEFAULT '[]',
                prerequisites_json TEXT NOT NULL DEFAULT '[]',
                relevance TEXT NOT NULL DEFAULT 'RELEVANT',
                relevance_reason TEXT NOT NULL DEFAULT '',
                is_noise INTEGER NOT NULL DEFAULT 0,
                missing_items_json TEXT NOT NULL DEFAULT '[]',
                conflicts_json TEXT NOT NULL DEFAULT '[]',
                matched_rules_json TEXT NOT NULL DEFAULT '[]',
                parser_mode TEXT NOT NULL DEFAULT 'demo_extractor',
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS action_tasks (
                task_id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                title TEXT NOT NULL,
                task_type TEXT NOT NULL DEFAULT 'MAIN',
                due_at TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                relevance TEXT NOT NULL DEFAULT 'RELEVANT',
                is_archived INTEGER NOT NULL DEFAULT 0,
                is_done INTEGER NOT NULL DEFAULT 0,
                has_conflict INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (event_id) REFERENCES parsed_events(event_id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS custom_rules (
                id TEXT PRIMARY KEY,
                category TEXT NOT NULL DEFAULT '自定义校规',
                topic TEXT NOT NULL,
                source_ref TEXT NOT NULL,
                content TEXT NOT NULL,
                key_requirements_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS rule_qa_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                refused INTEGER NOT NULL DEFAULT 0,
                top_score REAL NOT NULL DEFAULT 0.0,
                citations_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS action_drafts (
                id TEXT PRIMARY KEY,
                event_id TEXT DEFAULT '',
                draft_type TEXT NOT NULL,
                recipient TEXT NOT NULL DEFAULT '',
                subject_line TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )

    ensure_default_profile()


def ensure_default_profile() -> None:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM user_profile WHERE id = 1").fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO user_profile (
                    id, student_name, grade, year_label, education, major_category,
                    gpa, failed_courses, second_class_credits, second_class_required,
                    schedule_json, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    DEFAULT_PROFILE["student_name"],
                    DEFAULT_PROFILE["grade"],
                    DEFAULT_PROFILE["year_label"],
                    DEFAULT_PROFILE["education"],
                    DEFAULT_PROFILE["major_category"],
                    DEFAULT_PROFILE["gpa"],
                    DEFAULT_PROFILE["failed_courses"],
                    DEFAULT_PROFILE["second_class_credits"],
                    DEFAULT_PROFILE["second_class_required"],
                    json.dumps(DEFAULT_PROFILE["schedule"], ensure_ascii=False),
                    now_iso(),
                ),
            )


def get_profile() -> Dict[str, Any]:
    ensure_default_profile()
    with db_session() as conn:
        row = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
    d = dict(row)
    d["schedule"] = json.loads(d.pop("schedule_json") or "[]")
    return d


def save_profile(data: Dict[str, Any]) -> Dict[str, Any]:
    ensure_default_profile()
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            UPDATE user_profile
            SET student_name = ?, grade = ?, year_label = ?, education = ?,
                major_category = ?, gpa = ?, failed_courses = ?,
                second_class_credits = ?, second_class_required = ?,
                schedule_json = ?, updated_at = ?
            WHERE id = 1
            """,
            (
                data["student_name"],
                data["grade"],
                data["year_label"],
                data["education"],
                data["major_category"],
                float(data["gpa"]),
                int(data["failed_courses"]),
                float(data["second_class_credits"]),
                float(data.get("second_class_required", 4.0)),
                json.dumps(data.get("schedule") or [], ensure_ascii=False),
                ts,
            ),
        )
    return get_profile()


def get_event_by_id(event_id: str) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM parsed_events WHERE event_id = ?", (event_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["materials"] = json.loads(d.pop("materials_json") or "[]")
    d["prerequisites"] = json.loads(d.pop("prerequisites_json") or "[]")
    d["missing_items"] = json.loads(d.pop("missing_items_json") or "[]")
    d["conflicts"] = json.loads(d.pop("conflicts_json") or "[]")
    d["matched_rules"] = json.loads(d.pop("matched_rules_json") or "[]")
    d["is_noise"] = bool(d["is_noise"])
    return d


def list_custom_rules() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM custom_rules ORDER BY created_at DESC, id ASC").fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["key_requirements"] = json.loads(item.pop("key_requirements_json") or "[]")
        out.append(item)
    return out


def insert_custom_rules(chunks: List[Dict[str, Any]]) -> int:
    if not chunks:
        return 0
    ts = now_iso()
    with db_session() as conn:
        for ch in chunks:
            conn.execute(
                """
                INSERT INTO custom_rules (
                    id, category, topic, source_ref, content, key_requirements_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ch["id"],
                    ch.get("category") or "自定义校规",
                    ch["topic"],
                    ch["source_ref"],
                    ch["content"],
                    json.dumps(ch.get("key_requirements") or [], ensure_ascii=False),
                    ts,
                ),
            )
    return len(chunks)


def log_rule_qa(
    question: str,
    answer: str,
    refused: bool,
    top_score: float,
    citations: List[str],
) -> None:
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO rule_qa_logs (question, answer, refused, top_score, citations_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                question,
                answer,
                1 if refused else 0,
                round(float(top_score), 3),
                json.dumps(citations, ensure_ascii=False),
                now_iso(),
            ),
        )
