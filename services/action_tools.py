"""
行动工具集：
  1. 隐含前置条件拆解与任务清单构建
  2. RFC 5545 标准 .ics 日历文件生成（含 VALARM 提前 30 分钟提醒）
  3. 辅导员/缓测/缓考/导师沟通草稿一键生成
  4. 可打印周度校园行动清单 HTML 渲染
"""
import html
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List

from config import settings
from services.llm_client import chat_completion


def build_action_tasks(
    event_id: str,
    extracted: Dict[str, Any],
    match_result: Dict[str, Any],
) -> List[Dict[str, Any]]:
    relevance = match_result["relevance"]
    is_archived = 1 if (relevance == "IRRELEVANT" or match_result.get("is_noise")) else 0
    has_conflict = 1 if match_result.get("conflicts") else 0

    tasks: List[Dict[str, Any]] = []
    # Main task
    main_due = extracted.get("deadline") or extracted.get("event_start") or ""
    main_note = match_result.get("relevance_reason", "")
    tasks.append(
        {
            "task_id": f"tsk_{uuid.uuid4().hex[:10]}",
            "event_id": event_id,
            "title": extracted.get("title", "校园事项"),
            "task_type": "MAIN",
            "due_at": main_due,
            "location": extracted.get("location", ""),
            "relevance": relevance,
            "is_archived": is_archived,
            "is_done": 0,
            "has_conflict": has_conflict,
            "notes": main_note,
        }
    )

    # Implicit prerequisite sub-tasks (only for non-archived notices)
    if not is_archived:
        for pr in extracted.get("prerequisites") or []:
            tasks.append(
                {
                    "task_id": f"tsk_{uuid.uuid4().hex[:10]}",
                    "event_id": event_id,
                    "title": f"【前置】{pr.get('title', '前置准备')}",
                    "task_type": "PREREQ",
                    "due_at": pr.get("due_at") or main_due,
                    "location": extracted.get("location", ""),
                    "relevance": relevance,
                    "is_archived": 0,
                    "is_done": 0,
                    "has_conflict": 0,
                    "notes": pr.get("lead_note", ""),
                }
            )
    return tasks


def _ics_escape(val: str) -> str:
    return (
        (val or "")
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _format_ics_dt(dt_str: str) -> tuple:
    now = datetime.now()
    dt = None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime((dt_str or "").strip(), fmt)
            break
        except ValueError:
            continue
    if dt is None:
        dt = now + timedelta(days=1)
        dt = dt.replace(hour=17, minute=0, second=0, microsecond=0)
    end_dt = dt + timedelta(minutes=45)
    return dt.strftime("%Y%m%dT%H%M00"), end_dt.strftime("%Y%m%dT%H%M00")


def build_ics_calendar(tasks: List[Dict[str, Any]]) -> str:
    """
    生成符合 RFC 5545 规范的 .ics 日历文件（含 VEVENT 与 VALARM 提醒）
    """
    dtstamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//CampusPulse//Campus Action Agent 1.0//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:CampusPulse 校园行动清单",
        "X-WR-TIMEZONE:Asia/Shanghai",
    ]

    for t in tasks:
        if t.get("is_archived"):
            continue
        dtstart, dtend = _format_ics_dt(t.get("due_at", ""))
        uid = f"{t.get('task_id', uuid.uuid4().hex)}@campuspulse.local"
        summary = _ics_escape(t.get("title", "校园任务"))
        location = _ics_escape(t.get("location", ""))
        desc = _ics_escape(
            f"类型：{'隐含前置子任务' if t.get('task_type') == 'PREREQ' else '主任务'} | "
            f"相关性：{t.get('relevance', 'RELEVANT')} | 备注：{t.get('notes', '')}"
        )
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{dtstamp}",
                f"DTSTART:{dtstart}",
                f"DTEND:{dtend}",
                f"SUMMARY:{summary}",
                f"LOCATION:{location}",
                f"DESCRIPTION:{desc}",
                "BEGIN:VALARM",
                "TRIGGER:-PT30M",
                "ACTION:DISPLAY",
                f"DESCRIPTION:提醒：{summary}",
                "END:VALARM",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def generate_communication_draft(
    event: Dict[str, Any],
    profile: Dict[str, Any],
    draft_type: str = "auto",
) -> Dict[str, str]:
    title = event.get("title", "校园事项")
    deadline = event.get("deadline", "近期")
    raw_text = event.get("raw_text", "")
    conflicts = event.get("conflicts") or []
    name = profile.get("student_name", "林同学").split("（")[0]
    grade = profile.get("grade", "2024级")
    major = profile.get("major_category", "工科")

    resolved_type = draft_type
    if resolved_type == "auto":
        if conflicts and ("体测" in raw_text or "体质健康" in raw_text):
            resolved_type = "defer_apply"
        elif "缓考" in raw_text:
            resolved_type = "defer_apply"
        elif "辅导员签字" in raw_text or "指导教师签字" in raw_text:
            resolved_type = "counselor_sign"
        else:
            resolved_type = "inquiry"

    if not settings.demo_mode:
        llm_body = chat_completion(
            [
                {
                    "role": "system",
                    "content": "你是高校学生沟通助手，请根据事件与学生信息生成礼貌、简洁、可直接发送给辅导员或老师的中文微信/邮件草稿。",
                },
                {
                    "role": "user",
                    "content": f"学生：{name}（{grade}{major}）\n事件：{title}（截止：{deadline}）\n冲突：{conflicts}\n草稿类型：{resolved_type}",
                },
            ]
        )
        if llm_body:
            return {
                "draft_type": resolved_type,
                "recipient": "辅导员 / 指导教师",
                "subject_line": f"关于「{title}」的沟通申请 - {grade}{name}",
                "body": llm_body.strip(),
            }

    if resolved_type == "defer_apply":
        if conflicts:
            c0 = conflicts[0]
            body = (
                f"老师您好！\n"
                f"我是{grade}{major}本科生{name}。经核对课表，{c0['date']} {c0['event_time']} 安排的「{title}」"
                f"与我的固定课程「{c0['schedule_title']}」（{c0['schedule_time']}，{c0.get('location') or '教学楼'}）存在时间冲突。\n"
                f"按照学校相关规定，我已准备好《缓测/调整申请表》及课程冲突说明，恳请老师抽空协助审核签字，我将按要求提前1个工作日交至相关部门备案。\n"
                f"请问老师今天下午或明天上午哪个时段方便找您签字？给您添麻烦了，非常感谢！"
            )
        else:
            body = (
                f"老师您好！\n"
                f"我是{grade}{major}本科生{name}。因特殊情况可能无法按原定时间参加「{title}」（{deadline}），"
                f"我已对照校规准备相关证明材料及申请表，特此提前向您报备并申请签字审批。\n"
                f"请问老师何时方便提交纸质材料？感谢您的理解与帮助！"
            )
        return {
            "draft_type": "defer_apply",
            "recipient": "辅导员 / 教务与体育部老师",
            "subject_line": f"关于「{title}」时间冲突缓办申请 - {grade}{name}",
            "body": body,
        }

    if resolved_type == "counselor_sign":
        target = "指导教师" if "指导教师" in raw_text else "辅导员"
        body = (
            f"{target}您好！\n"
            f"我是{grade}{major}本科生{name}。目前正在准备「{title}」相关申报材料（最终提交截止时间为 {deadline}）。\n"
            f"按照通知要求需提前完成您的审阅与签字盖章，目前电子版与纸质表格均已整理完毕。\n"
            f"请问老师今天或明天哪个时间段在办公室方便找您签字？非常感谢老师的指导与支持！"
        )
        return {
            "draft_type": "counselor_sign",
            "recipient": target,
            "subject_line": f"预约「{title}」材料审阅与签字 - {grade}{name}",
            "body": body,
        }

    body = (
        f"老师/学长您好！\n"
        f"我是{grade}{major}本科生{name}，看到关于「{title}」（截止：{deadline}）的通知，想向您确认下具体提交细节与材料要求，"
        f"确保一次性合规完成，不耽误汇总进度。期待您的回复，谢谢！"
    )
    return {
        "draft_type": "inquiry",
        "recipient": "通知发布老师 / 班委",
        "subject_line": f"咨询「{title}」办理细节 - {grade}{name}",
        "body": body,
    }


def render_weekly_report_html(
    profile: Dict[str, Any],
    events: List[Dict[str, Any]],
    tasks: List[Dict[str, Any]],
) -> str:
    active_tasks = [t for t in tasks if not t.get("is_archived")]
    archived_events = [e for e in events if e.get("relevance") == "IRRELEVANT" or e.get("is_noise")]
    conflict_events = [e for e in events if e.get("conflicts")]

    rows_html = []
    for t in active_tasks:
        badge = "前置子任务" if t.get("task_type") == "PREREQ" else "主任务"
        status = "已完成" if t.get("is_done") else ("⚠️ 存在冲突" if t.get("has_conflict") else "待办")
        rows_html.append(
            f"<tr>"
            f"<td>{html.escape(t.get('due_at') or '-')}</td>"
            f"<td><strong>{html.escape(t.get('title', ''))}</strong><div class='sub'>{html.escape(t.get('notes', ''))}</div></td>"
            f"<td>{badge}</td>"
            f"<td>{html.escape(t.get('location') or '-')}</td>"
            f"<td>{status}</td>"
            f"</tr>"
        )
    table_body = "\n".join(rows_html) or "<tr><td colspan='5' style='text-align:center;color:#64748b;'>暂无活跃行动任务，请先在收割台解析校园通知。</td></tr>"

    gen_time = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<title>CampusPulse 个人周度校园行动清单</title>
<style>
  body {{ font-family: "Microsoft YaHei", "PingFang SC", sans-serif; color: #0f172a; margin: 28px auto; max-width: 900px; line-height: 1.6; }}
  .head {{ display: flex; justify-content: space-between; align-items: flex-end; border-bottom: 2px solid #0f766e; padding-bottom: 12px; margin-bottom: 18px; }}
  .head h1 {{ margin: 0; font-size: 22px; color: #0f172a; }}
  .meta {{ font-size: 13px; color: #475569; }}
  .kpi-row {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 20px; }}
  .kpi {{ border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px 12px; background: #f8fafc; }}
  .kpi .v {{ font-size: 20px; font-weight: 700; color: #0f766e; }}
  .kpi .l {{ font-size: 12px; color: #64748b; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #f1f5f9; font-weight: 600; }}
  .sub {{ font-size: 12px; color: #64748b; margin-top: 3px; }}
  .toolbar {{ margin-bottom: 16px; }}
  .btn {{ background: #0f766e; color: #fff; border: none; padding: 8px 16px; border-radius: 6px; cursor: pointer; font-size: 13px; }}
  @media print {{ .toolbar {{ display: none; }} body {{ margin: 0; max-width: none; }} }}
</style>
</head>
<body>
  <div class="toolbar">
    <button class="btn" onclick="window.print()">🖨️ 打印 / 另存为 PDF</button>
  </div>
  <div class="head">
    <div>
      <h1>CampusPulse（校园脉冲）个人周度行动清单</h1>
      <div class="meta">画像：{html.escape(profile.get('student_name', ''))} · {html.escape(profile.get('grade', ''))} {html.escape(profile.get('year_label', ''))} {html.escape(profile.get('major_category', ''))}{html.escape(profile.get('education', ''))} · GPA {profile.get('gpa')} · 第二课堂 {profile.get('second_class_credits')}/{profile.get('second_class_required')} 分</div>
    </div>
    <div class="meta">生成时间：{gen_time}</div>
  </div>
  <div class="kpi-row">
    <div class="kpi"><div class="v">{len(active_tasks)}</div><div class="l">活跃待办（含前置子任务）</div></div>
    <div class="kpi"><div class="v" style="color:#dc2626;">{len(conflict_events)}</div><div class="l">日程冲突预警</div></div>
    <div class="kpi"><div class="v">{len(archived_events)}</div><div class="l">已自动过滤噪声通知</div></div>
    <div class="kpi"><div class="v">{len(events)}</div><div class="l">累计解析通知总数</div></div>
  </div>
  <table>
    <thead>
      <tr><th style="width:140px;">截止 / 倒推时间</th><th>任务与前置说明</th><th style="width:95px;">任务类型</th><th style="width:120px;">地点/渠道</th><th style="width:90px;">状态</th></tr>
    </thead>
    <tbody>
      {table_body}
    </tbody>
  </table>
</body>
</html>"""
