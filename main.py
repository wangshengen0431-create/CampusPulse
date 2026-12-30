"""
CampusPulse（校园脉冲）—— 多模态校园碎片通知解析与个人行动 Agent
FastAPI 后端主入口（固定端口 8001，默认 DEMO_MODE=true 零 Key 可直接运行）
"""
import json
import uuid
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from config import DATA_DIR, EVAL_DIR, STATIC_DIR, settings
from database import (
    db_session,
    get_event_by_id,
    get_profile,
    init_db,
    insert_custom_rules,
    now_iso,
    save_profile,
)
from models import (
    DraftRequest,
    IngestRequest,
    ProfileUpdateRequest,
    RuleAskRequest,
    RuleUploadRequest,
    TaskPatchRequest,
)
from services.action_tools import (
    build_action_tasks,
    build_ics_calendar,
    generate_communication_draft,
    render_weekly_report_html,
)
from services.hallucination_guard import answer_rule_question
from services.profile_matcher import match_profile_and_conflicts
from services.rule_rag import chunk_rule_text, rule_rag
from services.vlm_extractor import extract_notice

init_db()
rule_rag.reload()

app = FastAPI(
    title="CampusPulse（校园脉冲）",
    description="多模态校园碎片通知解析与个人行动 Agent",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _load_seed_notices() -> List[Dict[str, Any]]:
    path = DATA_DIR / "seed_notices.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def _list_events(limit: int = 100) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM parsed_events ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["materials"] = json.loads(d.pop("materials_json") or "[]")
        d["prerequisites"] = json.loads(d.pop("prerequisites_json") or "[]")
        d["missing_items"] = json.loads(d.pop("missing_items_json") or "[]")
        d["conflicts"] = json.loads(d.pop("conflicts_json") or "[]")
        d["matched_rules"] = json.loads(d.pop("matched_rules_json") or "[]")
        d["is_noise"] = bool(d["is_noise"])
        out.append(d)
    return out


def _list_tasks(include_archived: bool = False) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM action_tasks"
    if not include_archived:
        sql += " WHERE is_archived = 0"
    sql += " ORDER BY is_done ASC, CASE WHEN due_at = '' THEN '9999-12-31' ELSE due_at END ASC, created_at DESC"
    with db_session() as conn:
        rows = conn.execute(sql).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["is_archived"] = bool(d["is_archived"])
        d["is_done"] = bool(d["is_done"])
        d["has_conflict"] = bool(d["has_conflict"])
        out.append(d)
    return out


@app.get("/", response_class=HTMLResponse)
def serve_index() -> HTMLResponse:
    idx = STATIC_DIR / "index.html"
    if idx.exists():
        return HTMLResponse(idx.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>CampusPulse API is running on port 8001</h1>")


@app.get("/api/health")
def api_health() -> Dict[str, Any]:
    rules = rule_rag.list_all_rules()
    custom_cnt = sum(1 for r in rules if r.get("is_custom"))
    return {
        "status": "ok",
        "service": "CampusPulse",
        "port": settings.port,
        "mode": settings.run_mode,
        "demo_mode": settings.demo_mode,
        "reasoning_model": settings.reasoning_model if not settings.demo_mode else "demo_blind_nlp_extractor",
        "vlm_model": settings.vlm_model if settings.vlm_live_enabled else "demo_image_fallback",
        "total_rules": len(rules),
        "custom_rules": custom_cnt,
    }


@app.get("/api/seed-notices")
def api_seed_notices() -> Dict[str, Any]:
    notices = _load_seed_notices()
    return {"count": len(notices), "notices": notices}


@app.get("/api/profile")
def api_get_profile() -> Dict[str, Any]:
    return get_profile()


@app.put("/api/profile")
def api_update_profile(req: ProfileUpdateRequest) -> Dict[str, Any]:
    payload = req.model_dump()
    for i, item in enumerate(payload["schedule"], start=1):
        if not item.get("id"):
            item["id"] = f"sch_{i:02d}"
    return save_profile(payload)


@app.post("/api/ingest")
def api_ingest(req: IngestRequest) -> Dict[str, Any]:
    raw_text = (req.raw_text or "").strip()
    source_channel = (req.source_channel or "校园通知群").strip()
    seed_notice_id = (req.seed_notice_id or "").strip()

    if seed_notice_id and not raw_text:
        notices = _load_seed_notices()
        found = next((n for n in notices if n.get("id") == seed_notice_id), None)
        if not found:
            raise HTTPException(status_code=404, detail=f"未找到示例通知 {seed_notice_id}")
        raw_text = found["raw_text"]
        source_channel = found.get("source_channel", source_channel)

    if not raw_text and not req.image_base64:
        raise HTTPException(status_code=400, detail="请提供通知文本、示例通知 ID 或上传截图")

    profile = get_profile()

    # 1. Blind structured extraction + implicit prerequisite reverse scheduling
    extracted = extract_notice(
        raw_text=raw_text,
        source_channel=source_channel,
        image_base64=req.image_base64,
    )

    # 2. Personal profile matching & schedule conflict detection
    match_res = match_profile_and_conflicts(extracted, profile)

    # 3. Dynamic campus-rules RAG association (for non-noise notices)
    matched_rules: List[Dict[str, Any]] = []
    if not match_res["is_noise"] and match_res["relevance"] != "IRRELEVANT":
        rag_query = f"{extracted.get('category', '')} {extracted.get('title', '')} {extracted.get('raw_text', '')[:160]}"
        hits = rule_rag.retrieve(rag_query, top_k=2)
        matched_rules = [
            {
                "id": h["id"],
                "category": h["category"],
                "topic": h["topic"],
                "source_ref": h["source_ref"],
                "score": h["score"],
                "key_requirements": h.get("key_requirements") or [],
            }
            for h in hits
            if h["score"] >= 2.2
        ]

    # 4. Persist event & decomposed tasks (irrelevant/noise auto-archived)
    event_id = f"evt_{uuid.uuid4().hex[:10]}"
    ts = now_iso()
    tasks = build_action_tasks(event_id, extracted, match_res)

    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO parsed_events (
                event_id, seed_notice_id, source_channel, raw_text, title, category,
                target_audience, deadline, event_start, event_end, location,
                materials_json, prerequisites_json, relevance, relevance_reason,
                is_noise, missing_items_json, conflicts_json, matched_rules_json,
                parser_mode, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                seed_notice_id,
                source_channel,
                extracted["raw_text"],
                extracted["title"],
                extracted["category"],
                extracted["target_audience"],
                extracted["deadline"],
                extracted["event_start"],
                extracted["event_end"],
                extracted["location"],
                json.dumps(extracted["materials"], ensure_ascii=False),
                json.dumps(extracted["prerequisites"], ensure_ascii=False),
                match_res["relevance"],
                match_res["relevance_reason"],
                1 if match_res["is_noise"] else 0,
                json.dumps(match_res["missing_items"], ensure_ascii=False),
                json.dumps(match_res["conflicts"], ensure_ascii=False),
                json.dumps(matched_rules, ensure_ascii=False),
                extracted.get("parser_mode", "demo_extractor"),
                ts,
            ),
        )
        for t in tasks:
            conn.execute(
                """
                INSERT INTO action_tasks (
                    task_id, event_id, title, task_type, due_at, location,
                    relevance, is_archived, is_done, has_conflict, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    t["task_id"],
                    t["event_id"],
                    t["title"],
                    t["task_type"],
                    t["due_at"],
                    t["location"],
                    t["relevance"],
                    t["is_archived"],
                    t["is_done"],
                    t["has_conflict"],
                    t["notes"],
                    ts,
                ),
            )

    event_obj = get_event_by_id(event_id)
    return {
        "event": event_obj,
        "tasks": tasks,
        "auto_archived": bool(match_res["is_noise"] or match_res["relevance"] == "IRRELEVANT"),
    }


@app.get("/api/tasks")
def api_get_tasks(include_archived: bool = Query(False)) -> Dict[str, Any]:
    tasks = _list_tasks(include_archived=include_archived)
    events = _list_events(limit=80)
    active_cnt = sum(1 for t in tasks if not t["is_archived"] and not t["is_done"])
    conflict_cnt = sum(1 for e in events if e.get("conflicts"))
    archived_cnt = sum(1 for e in events if e.get("is_noise") or e.get("relevance") == "IRRELEVANT")
    return {
        "tasks": tasks,
        "events": events,
        "summary": {
            "active_tasks": active_cnt,
            "total_tasks": len(tasks),
            "conflict_events": conflict_cnt,
            "filtered_noise_events": archived_cnt,
        },
    }


@app.patch("/api/tasks/{task_id}")
def api_patch_task(task_id: str, req: TaskPatchRequest) -> Dict[str, Any]:
    updates = []
    params: List[Any] = []
    if req.is_done is not None:
        updates.append("is_done = ?")
        params.append(1 if req.is_done else 0)
    if req.is_archived is not None:
        updates.append("is_archived = ?")
        params.append(1 if req.is_archived else 0)
    if not updates:
        raise HTTPException(status_code=400, detail="未提供更新字段")

    params.append(task_id)
    with db_session() as conn:
        cur = conn.execute(f"UPDATE action_tasks SET {', '.join(updates)} WHERE task_id = ?", params)
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"未找到任务 {task_id}")
        row = conn.execute("SELECT * FROM action_tasks WHERE task_id = ?", (task_id,)).fetchone()
    d = dict(row)
    d["is_done"] = bool(d["is_done"])
    d["is_archived"] = bool(d["is_archived"])
    d["has_conflict"] = bool(d["has_conflict"])
    return d


@app.get("/api/tasks/export.ics")
def api_export_ics(event_id: Optional[str] = Query(None)) -> Response:
    tasks = _list_tasks(include_archived=False)
    if event_id:
        tasks = [t for t in tasks if t["event_id"] == event_id]
    ics_content = build_ics_calendar(tasks)
    return Response(
        content=ics_content.encode("utf-8"),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="campuspulse_tasks.ics"'},
    )


@app.post("/api/action/draft")
def api_action_draft(req: DraftRequest) -> Dict[str, Any]:
    event = get_event_by_id(req.event_id)
    if not event:
        raise HTTPException(status_code=404, detail=f"未找到事件 {req.event_id}")
    profile = get_profile()
    draft = generate_communication_draft(event, profile, req.draft_type)
    draft_id = f"drf_{uuid.uuid4().hex[:8]}"
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO action_drafts (id, event_id, draft_type, recipient, subject_line, body, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                draft_id,
                req.event_id,
                draft["draft_type"],
                draft["recipient"],
                draft["subject_line"],
                draft["body"],
                ts,
            ),
        )
    return {"id": draft_id, "event_id": req.event_id, "created_at": ts, **draft}


@app.post("/api/rules/ask")
def api_rules_ask(req: RuleAskRequest) -> Dict[str, Any]:
    profile = get_profile()
    return answer_rule_question(req.question, profile, save_log=True)


@app.get("/api/rules/list")
def api_rules_list() -> Dict[str, Any]:
    rules = rule_rag.list_all_rules()
    return {
        "total": len(rules),
        "seed_count": sum(1 for r in rules if not r.get("is_custom")),
        "custom_count": sum(1 for r in rules if r.get("is_custom")),
        "rules": rules,
    }


@app.post("/api/rules/upload")
def api_rules_upload(req: RuleUploadRequest) -> Dict[str, Any]:
    title = (req.title or req.filename or "本校规章手册").strip()
    source_ref = (req.source_ref or f"《{title}》").strip()
    chunks = chunk_rule_text(
        title=title,
        content=req.content,
        category=req.category or "本校自定义规章",
        source_ref=source_ref,
    )
    if not chunks:
        raise HTTPException(status_code=400, detail="规章内容为空或无法切片")
    inserted = insert_custom_rules(chunks)
    total_rules = rule_rag.reload()
    return {
        "status": "ok",
        "inserted_chunks": inserted,
        "total_rules": total_rules,
        "chunks": chunks,
    }


@app.get("/api/report/weekly", response_class=HTMLResponse)
def api_weekly_report() -> HTMLResponse:
    profile = get_profile()
    events = _list_events(limit=100)
    tasks = _list_tasks(include_archived=False)
    return HTMLResponse(render_weekly_report_html(profile, events, tasks))


@app.get("/api/benchmark")
def api_benchmark() -> Dict[str, Any]:
    report_path = EVAL_DIR / "benchmark_report.json"
    if not report_path.exists():
        return {"available": False, "message": "尚未运行 eval/run_benchmark.py 生成评测报告"}
    return {"available": True, **json.loads(report_path.read_text(encoding="utf-8"))}


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=settings.port, reload=False)
