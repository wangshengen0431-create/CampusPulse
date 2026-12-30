"""
个人校园画像精准匹配、资格差距诊断与日程时间冲突检测引擎
"""
import re
from typing import Any, Dict, List, Optional, Tuple


def _to_minutes(hhmm: str) -> Optional[int]:
    try:
        h, m = hhmm.strip().split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def _split_date_time(dt_str: str) -> Tuple[str, str]:
    if not dt_str or " " not in dt_str:
        return "", ""
    parts = dt_str.strip().split(" ", 1)
    return parts[0], parts[1][:5]


def match_profile_and_conflicts(
    extracted: Dict[str, Any],
    profile: Dict[str, Any],
) -> Dict[str, Any]:
    raw_text = extracted.get("raw_text", "")
    is_chat_noise = bool(extracted.get("is_chat_noise", False))

    grade = str(profile.get("grade", "2024级"))
    year_label = str(profile.get("year_label", "大三"))
    education = str(profile.get("education", "本科生"))
    major_category = str(profile.get("major_category", "工科"))
    gpa = float(profile.get("gpa", 3.45))
    failed_courses = int(profile.get("failed_courses", 0))
    sc_credits = float(profile.get("second_class_credits", 2.5))
    sc_required = float(profile.get("second_class_required", 4.0))

    relevance = "RELEVANT"
    relevance_reason = f"面向群体与您的画像（{grade} {year_label} {major_category}{education}）高度匹配。"
    is_noise = False
    missing_items: List[str] = []
    conflicts: List[Dict[str, Any]] = []

    # 1. Chat / ad noise
    if is_chat_noise:
        return {
            "relevance": "IRRELEVANT",
            "relevance_reason": "识别为闲置交易/水群杂音，无官方校园任务属性，已自动折叠过滤。",
            "is_noise": True,
            "missing_items": [],
            "conflicts": [],
        }

    # 2. Education level exclusion (PhD / Master only vs Undergraduate)
    if "本科生" in education:
        if (
            re.search(r"仅限[^，。】]*博士", raw_text)
            or "本科生及硕士生无需操作" in raw_text
            or ("博士研究生" in raw_text and "本科生" not in extracted.get("target_audience", ""))
        ):
            return {
                "relevance": "IRRELEVANT",
                "relevance_reason": f"该通知仅面向博士研究生，您当前画像为「{education}」，已自动折叠过滤。",
                "is_noise": True,
                "missing_items": [],
                "conflicts": [],
            }

    # 3. Grade / graduating class exclusion
    if "非毕业班同学请忽略" in raw_text or re.search(r"仅限[^，。】]*应届毕业生", raw_text):
        if year_label != "大四":
            return {
                "relevance": "IRRELEVANT",
                "relevance_reason": f"该通知仅面向应届毕业班，您当前画像为「{grade} {year_label}」，已自动折叠过滤。",
                "is_noise": True,
                "missing_items": [],
                "conflicts": [],
            }

    m_only_grades = re.search(r"仅限\s*((?:\d{4}级[、,，和及]?)+)", raw_text)
    if m_only_grades:
        allowed_grades = re.findall(r"\d{4}级", m_only_grades.group(1))
        if allowed_grades and grade not in allowed_grades:
            return {
                "relevance": "IRRELEVANT",
                "relevance_reason": f"该通知仅限 {'/'.join(allowed_grades)}，您当前画像为「{grade}」，已自动折叠过滤。",
                "is_noise": True,
                "missing_items": [],
                "conflicts": [],
            }

    # 4. Conditional trigger (e.g., exam deferral only if suddenly ill)
    if (
        ("因突发疾病" in raw_text or "因病" in raw_text)
        and ("无法参考" in raw_text or "缓考" in raw_text)
        and "期末考试" in raw_text
    ):
        relevance = "CONDITIONAL"
        relevance_reason = (
            "属于期末考试常规提醒与条件触发型流程：正常应考同学只需按时参加；"
            "仅在突发疾病或重大不可抗力无法参考时，才需启动考前缓考审批流程。"
        )
        missing_items.append("若需申请缓考：须提前备齐三级医院证明、《缓考申请表》并经任课教师及分管院长签字")

    # 5. Eligibility & gap diagnostics against profile
    m_gpa = re.search(r"GPA\s*(?:不低于|>=|≥)\s*(\d+(?:\.\d+)?)", raw_text, re.I)
    if m_gpa:
        req_gpa = float(m_gpa.group(1))
        if gpa >= req_gpa:
            relevance_reason = f"您的画像 GPA {gpa:.2f} ≥ {req_gpa:.2f} 且满足年级要求，高度符合申报条件。"
        else:
            relevance = "CONDITIONAL"
            relevance_reason = f"通知要求 GPA ≥ {req_gpa:.2f}，您当前画像 GPA 为 {gpa:.2f}，存在绩点差距。"
            missing_items.append(f"GPA 差距：要求 ≥ {req_gpa:.2f}，当前 {gpa:.2f}（差 {req_gpa - gpa:.2f}）")

    if "无挂科" in raw_text:
        if failed_courses > 0:
            relevance = "CONDITIONAL"
            missing_items.append(f"挂科限制：要求无挂科，您当前画像记录挂科 {failed_courses} 门")

    if "第二课堂" in raw_text or "素拓" in raw_text:
        gap = round(max(0.0, sc_required - sc_credits), 2)
        if gap > 0:
            missing_items.append(
                f"第二课堂学分缺口：当前已修 {sc_credits:.1f} / {sc_required:.1f} 分，还差 {gap:.1f} 分，请重点关注本通知"
            )
            if "0.5个第二课堂" in raw_text:
                missing_items.append(f"本场讲座可加 0.5 分，参加后学分将升至 {sc_credits + 0.5:.1f} / {sc_required:.1f} 分")

    for mat in extracted.get("materials") or []:
        if not any(mat in x for x in missing_items):
            missing_items.append(f"待备材料：{mat}")

    # 6. Schedule conflict detection against user_profile.schedule
    ev_start = extracted.get("event_start", "")
    ev_end = extracted.get("event_end", "")
    if ev_start and ev_end:
        ev_date, s_hhmm = _split_date_time(ev_start)
        _, e_hhmm = _split_date_time(ev_end)
        ev_s = _to_minutes(s_hhmm)
        ev_e = _to_minutes(e_hhmm)
        if ev_date and ev_s is not None and ev_e is not None:
            for sch in profile.get("schedule") or []:
                if sch.get("date") != ev_date:
                    continue
                sch_s = _to_minutes(sch.get("start_time", ""))
                sch_e = _to_minutes(sch.get("end_time", ""))
                if sch_s is None or sch_e is None:
                    continue
                if ev_s < sch_e and sch_s < ev_e:
                    suggestion = (
                        "建议立即提前1个工作日提交缓测申请表并找辅导员签字备案，避免体测缺考记0分。"
                        if "体测" in raw_text or "体质健康" in raw_text
                        else "存在明确时间重叠，建议优先保障必修/答辩安排，或提前与主办方/辅导员沟通请假调换。"
                    )
                    conflicts.append(
                        {
                            "schedule_id": sch.get("id", ""),
                            "schedule_title": sch.get("title", "固定日程"),
                            "date": ev_date,
                            "schedule_time": f"{sch.get('start_time')}-{sch.get('end_time')}",
                            "event_time": f"{s_hhmm}-{e_hhmm}",
                            "location": sch.get("location", ""),
                            "suggestion": suggestion,
                        }
                    )

    if conflicts:
        c0 = conflicts[0]
        relevance_reason += f" ⚠️ 检测到与固定日程「{c0['schedule_title']}」（{c0['date']} {c0['schedule_time']}）时间冲突！"

    return {
        "relevance": relevance,
        "relevance_reason": relevance_reason,
        "is_noise": is_noise,
        "missing_items": missing_items,
        "conflicts": conflicts,
    }
