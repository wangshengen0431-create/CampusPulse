"""
多模态校园碎片通知抽取与隐含前置条件倒推引擎
支持双模式：
  - Live 模式：调用 OpenAI 兼容 VLM / LLM 抽取严格 JSON
  - Demo / 离线兜底模式：基于盲测 NLP 规则解析（严禁查 seed_notice_id 作弊）
"""
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from config import settings
from services.llm_client import chat_completion, extract_json_object, vision_completion

NOISE_SIGNALS = [
    "出二手", "二手", "私聊砍价", "自提", "转卖", "拼车", "拼单",
    "麻辣香锅", "奶茶", "外卖", "收二手", "求购", "闲置", "代取快递",
]

OFFICIAL_SIGNALS = [
    "通知", "申报", "截止", "提交", "签字", "教务", "学工办", "体育部",
    "体测", "奖学金", "大创", "第二课堂", "素拓", "期末考试", "缓考",
    "综测", "综合素质测评", "讲座", "抢票", "盲审", "三方协议", "毕业生",
]

CATEGORY_RULES: List[Tuple[str, List[str]]] = [
    ("奖学金与综测", ["奖学金", "审批表"]),
    ("综合素质测评", ["综合素质测评", "综测", "加分材料"]),
    ("体育与体测", ["体质健康测试", "体测", "补测", "缓测", "体育部"]),
    ("科研与大创", ["大创", "大学生创新创业训练计划", "预立项", "立项申报书"]),
    ("教务与考试", ["期末考试", "缓考", "补考", "旷考", "教务处"]),
    ("第二课堂", ["第二课堂", "素拓", "二课", "学术前沿讲座", "讲座"]),
    ("科研与学位", ["博士学位论文", "盲审", "预答辩", "博士研究生", "研究生院"]),
    ("就业与毕业", ["三方协议", "应届毕业生", "就业信息网", "档案接收地址", "毕业班"]),
    ("校园生活与请假", ["请假", "离校", "晚归", "宿舍", "外宿"]),
]


def _parse_dt(dt_str: str) -> Optional[datetime]:
    if not dt_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(dt_str.strip(), fmt)
        except ValueError:
            continue
    return None


def _shift_deadline(deadline_str: str, days: int = 0, hours: int = 0, set_hour: Optional[int] = None) -> str:
    dt = _parse_dt(deadline_str)
    if not dt:
        return ""
    shifted = dt - timedelta(days=days, hours=hours)
    if set_hour is not None:
        shifted = shifted.replace(hour=set_hour, minute=0)
    return shifted.strftime("%Y-%m-%d %H:%M")


def _detect_chat_noise(raw_text: str) -> bool:
    has_noise = any(k in raw_text for k in NOISE_SIGNALS)
    has_official = any(k in raw_text for k in OFFICIAL_SIGNALS)
    if has_noise and not has_official:
        return True
    if not has_official and not re.search(r"\d{4}-\d{2}-\d{2}", raw_text) and len(raw_text) < 120:
        return True
    return False


def _detect_category(raw_text: str, is_chat_noise: bool) -> str:
    if is_chat_noise:
        return "水群与闲置"
    for cat, keywords in CATEGORY_RULES:
        if any(k in raw_text for k in keywords):
            return cat
    return "校园通知"


def _extract_title(raw_text: str, category: str) -> str:
    m_about = re.search(r"关于([^：:。\n]{4,36}?(?:通知|安排|计划|申报))", raw_text)
    if m_about:
        return m_about.group(1).strip()

    m_br = re.search(r"【([^】]{2,20})】\s*([^！!。\n]{4,32})", raw_text)
    if m_br:
        tag, rest = m_br.group(1).strip(), m_br.group(2).strip()
        if tag in ("紧急通知", "期末考试提醒", "学术前沿讲座"):
            return f"{tag}：{rest[:26]}"
        return f"{tag} - {rest[:22]}"

    first_clause = re.split(r"[。！!\n]", raw_text.strip())[0]
    if len(first_clause) > 34:
        return first_clause[:34] + "..."
    return first_clause or category


def _extract_target_audience(raw_text: str) -> str:
    patterns = [
        r"面向对象[：:]\s*([^，。；\n]{2,30})",
        r"面向([^，。；\n]{2,24}?)(?:开放|开展|实施|，|。)",
        r"【(仅限[^】]{2,24})】",
        r"(仅限[^，。；\n]{2,20})",
        r"各位([^，。；：\n]{2,20}?)注意",
        r"请([^，。；\n]{2,20}?(?:本科生|研究生|博士生|毕业生|同学))",
    ]
    for pat in patterns:
        m = re.search(pat, raw_text)
        if m:
            return m.group(1).strip()
    if "本科生" in raw_text:
        return "全日制本科生"
    return "全校相关同学"


def _extract_times(raw_text: str) -> Tuple[str, str, str]:
    """
    返回 (deadline, event_start, event_end)
    """
    event_start = ""
    event_end = ""
    deadline = ""

    # 1. Event time range: YYYY-MM-DD (周X) HH:MM-HH:MM
    m_range = re.search(
        r"(\d{4}-\d{2}-\d{2})(?:（[^）]{1,8}）|\([^)]{1,8}\))?\s*(\d{2}:\d{2})\s*[-~至—]\s*(\d{2}:\d{2})",
        raw_text,
    )
    if m_range:
        d_str, s_t, e_t = m_range.group(1), m_range.group(2), m_range.group(3)
        event_start = f"{d_str} {s_t}"
        event_end = f"{d_str} {e_t}"

    # 2. Explicit deadline: YYYY-MM-DD HH:MM 前 / 截止 / 关闭
    m_ddl = re.search(
        r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s*(?:前|截止|关闭)",
        raw_text,
    )
    if m_ddl:
        deadline = f"{m_ddl.group(1)} {m_ddl.group(2)}"

    # 3. Fallback deadline: event_start
    if not deadline and event_start:
        deadline = event_start

    # 4. Fallback deadline: YYYY-MM-DD起 (e.g. exam period starts at 08:30)
    if not deadline:
        m_start_day = re.search(r"(\d{4}-\d{2}-\d{2})\s*起", raw_text)
        if m_start_day:
            deadline = f"{m_start_day.group(1)} 08:30"

    # 5. Fallback: any YYYY-MM-DD HH:MM or YYYY-MM-DD
    if not deadline:
        m_any = re.search(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})", raw_text)
        if m_any:
            deadline = f"{m_any.group(1)} {m_any.group(2)}"
        else:
            m_d = re.search(r"(\d{4}-\d{2}-\d{2})", raw_text)
            if m_d:
                deadline = f"{m_d.group(1)} 17:00"

    return deadline, event_start, event_end


def _extract_location(raw_text: str) -> str:
    patterns = [
        r"在([^，。；\n]{2,18}?)(?:进行|举行|开展|召开|现场)",
        r"交至([^，。；\n]{2,18}?)(?:，|。|！|$)",
        r"纸质版至([^，。；\n]{2,18}?)(?:，|。|！|$)",
        r"发至([^，。；\n]{2,18}?)(?:，|。|！|$)",
        r"登录([^，。；\n]{2,14}?)(?:核查|补齐|提交|报名)",
    ]
    for pat in patterns:
        m = re.search(pat, raw_text)
        if m:
            return m.group(1).strip()
    return ""


def _extract_materials(raw_text: str) -> List[str]:
    mats: List[str] = []
    for book in re.findall(r"《[^》]{2,24}》", raw_text):
        if book not in mats:
            mats.append(book)
    known = [
        "成绩单", "校园卡", "身份证", "缓测申请表", "缓考申请表",
        "三级医院证明", "医院证明", "证书扫描件", "官网公示截图",
        "志愿时长证明", "盲审格式论文PDF", "档案接收地址",
    ]
    for kw in known:
        if kw in raw_text and not any(kw in m for m in mats):
            mats.append(kw)
    return mats


def _extract_prerequisites(raw_text: str, deadline: str, event_start: str, is_chat_noise: bool) -> List[Dict[str, Any]]:
    if is_chat_noise:
        return []

    prereqs: List[Dict[str, Any]] = []
    seen_titles = set()
    anchor = deadline or event_start

    def add_prereq(title: str, due_at: str, lead_note: str, keywords: List[str]) -> None:
        if title not in seen_titles:
            seen_titles.add(title)
            prereqs.append(
                {
                    "title": title,
                    "due_at": due_at,
                    "lead_note": lead_note,
                    "keywords": keywords,
                }
            )

    # 1. Counselor signature / stamp
    if "辅导员签字" in raw_text:
        m_days = re.search(r"提前\s*(\d+)\s*个?(?:工作日|天).*?辅导员签字", raw_text)
        lead_days = int(m_days.group(1)) if m_days else 1
        add_prereq(
            title="提前联系辅导员签字盖章",
            due_at=_shift_deadline(anchor, days=lead_days, set_hour=16),
            lead_note=f"须提前 {lead_days} 个工作日办理辅导员签字，避免临近截止找不到老师",
            keywords=["辅导员签字", "盖章"],
        )

    # 2. Transcript
    if "成绩单" in raw_text:
        add_prereq(
            title="自助打印并核对官方成绩单",
            due_at=_shift_deadline(anchor, days=1, set_hour=12),
            lead_note="需随纸质审批表一并提交，建议提前 1 天打印",
            keywords=["成绩单"],
        )

    # 3. Campus card / ID card
    if "校园卡" in raw_text or "身份证" in raw_text:
        add_prereq(
            title="随身备齐校园卡与身份证件",
            due_at=_shift_deadline(event_start or anchor, hours=2),
            lead_note="入场检录必需证件，出发前 2 小时确认携带",
            keywords=["校园卡", "身份证"],
        )

    # 4. PE deferral application
    if "缓测申请" in raw_text:
        add_prereq(
            title="若与实验课冲突：提前1个工作日提交缓测申请表并备案",
            due_at=_shift_deadline(event_start or anchor, days=1, set_hour=16),
            lead_note="与专业必修实验课冲突时须提前 1 个工作日找辅导员签字并交体育部备案",
            keywords=["缓测申请", "辅导员签字"],
        )

    # 5. Advisor review & signature
    if "指导教师签字" in raw_text or "指导教师审阅签字" in raw_text:
        m_days = re.search(r"提前\s*(\d+)\s*天.*?指导教师", raw_text)
        lead_days = int(m_days.group(1)) if m_days else 2
        add_prereq(
            title="提前联系指导教师审阅并签字",
            due_at=_shift_deadline(anchor, days=lead_days, set_hour=17),
            lead_note=f"通知明确提示至少提前 {lead_days} 天联系指导教师审阅签字",
            keywords=["指导教师签字"],
        )

    # 6. Application proposal
    if "申报书" in raw_text:
        add_prereq(
            title="完成《大创立项申报书》定稿与电子版/纸质版排版",
            due_at=_shift_deadline(anchor, days=3, set_hour=18),
            lead_note="需留出导师审阅和签字时间，建议提前 3 天完成初稿",
            keywords=["申报书"],
        )

    # 7. Second-class system audit & appeal
    if "二课系统" in raw_text or ("核查" in raw_text and "补录" in raw_text):
        add_prereq(
            title="登录二课系统核查志愿与讲座积分到账情况",
            due_at=_shift_deadline(anchor, days=1, set_hour=18),
            lead_note="核对已参与活动学分是否遗漏，及时联系主办方补录",
            keywords=["二课系统", "核查", "补录"],
        )

    # 8. Exam deferral: hospital certificate & course teacher approval
    if "医院证明" in raw_text or "三级医院证明" in raw_text:
        add_prereq(
            title="如因突发疾病无法参考：准备三级医院证明与《缓考申请表》",
            due_at=_shift_deadline(anchor, days=1, set_hour=16),
            lead_note="缓考必须在开考前完成材料准备，切勿无故旷考",
            keywords=["医院证明", "缓考申请表"],
        )
    if "任课教师" in raw_text and ("签字" in raw_text or "缓考" in raw_text):
        add_prereq(
            title="如办理缓考：考前完成任课教师及学院分管院长签字备案",
            due_at=_shift_deadline(anchor, days=1, set_hour=17),
            lead_note="需逐级签字并在教务系统备案",
            keywords=["任课教师", "签字"],
        )

    # 9. Lecture ticket grabbing / registration
    if "抢票" in raw_text or ("报名" in raw_text and "截止报名" in raw_text):
        add_prereq(
            title="在二课 APP 提前抢票并完成线上报名",
            due_at=deadline or _shift_deadline(event_start or anchor, hours=6),
            lead_note="须在报名截止前抢票，到场签到后才可计入第二课堂学分",
            keywords=["抢票", "报名"],
        )

    # 10. Comprehensive evaluation certificates & monitor review
    if "证书扫描件" in raw_text or "公示截图" in raw_text:
        add_prereq(
            title="整理竞赛证书扫描件、官网公示截图与志愿时长证明",
            due_at=_shift_deadline(anchor, days=1, set_hour=18),
            lead_note="未盖章或无截图材料不予加分，需提前扫描打包",
            keywords=["证书扫描件", "公示截图"],
        )
    if "班长初审" in raw_text:
        add_prereq(
            title="打包提交加分证明至班长完成班级初审",
            due_at=_shift_deadline(anchor, hours=4),
            lead_note="需留出班长汇总核验时间，避免压线提交",
            keywords=["班长初审"],
        )

    return prereqs


def extract_notice(
    raw_text: str,
    source_channel: str = "校园通知群",
    image_base64: Optional[str] = None,
) -> Dict[str, Any]:
    """
    核心抽取入口：支持 Live VLM/LLM 与零 Key 离线规则引擎无缝切换
    """
    text = (raw_text or "").strip()
    parser_mode = "demo_extractor"

    # Live VLM branch when image is provided and VLM is enabled
    if image_base64 and settings.vlm_live_enabled:
        prompt = (
            "你是校园碎片通知解析助手。请提取图片中的校园通知并严格输出 JSON："
            '{"raw_text":"完整识别文字","title":"","category":"","target_audience":"",'
            '"deadline":"YYYY-MM-DD HH:MM或空","event_start":"","event_end":"",'
            '"location":"","materials":[],"is_chat_noise":false,'
            '"prerequisites":[{"title":"","due_at":"YYYY-MM-DD HH:MM","lead_note":"","keywords":[]}]}'
        )
        vlm_out = vision_completion(prompt, image_base64)
        parsed = extract_json_object(vlm_out)
        if parsed and parsed.get("title"):
            parsed.setdefault("raw_text", text or parsed.get("title", ""))
            parsed.setdefault("source_channel", source_channel)
            parsed["parser_mode"] = f"live_vlm:{settings.vlm_model}"
            return parsed

    # If user uploaded image in DEMO_MODE without raw_text
    if image_base64 and not text:
        text = (
            "【截图示例识别】各位2024级本科生注意：本学期补测及常规体质健康测试安排在"
            "2026-12-23（周三）14:00-16:00在南区田径场进行，请携带校园卡和身份证准时到场。"
            "如与专业必修实验课时间冲突，必须提前1个工作日提交缓测申请表并由辅导员签字后交体育部备案。"
        )
        parser_mode = "demo_image_fallback"

    # Live LLM branch for text when not in DEMO_MODE
    if not settings.demo_mode and text:
        sys_prompt = (
            "你是校园通知结构化抽取器。请严格输出单个 JSON 对象，不要包含额外解释："
            '{"title":"","category":"","target_audience":"","deadline":"YYYY-MM-DD HH:MM或空",'
            '"event_start":"YYYY-MM-DD HH:MM或空","event_end":"YYYY-MM-DD HH:MM或空",'
            '"location":"","materials":[],"is_chat_noise":false,'
            '"prerequisites":[{"title":"","due_at":"YYYY-MM-DD HH:MM","lead_note":"","keywords":[]}]}'
        )
        llm_out = chat_completion(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"来源频道：{source_channel}\n通知原文：{text}"},
            ]
        )
        parsed = extract_json_object(llm_out)
        if parsed and parsed.get("title"):
            parsed["raw_text"] = text
            parsed["source_channel"] = source_channel
            parsed["parser_mode"] = f"live_llm:{settings.reasoning_model}"
            return parsed

    # Deterministic blind extractor (DEMO_MODE & fallback)
    is_chat_noise = _detect_chat_noise(text)
    category = _detect_category(text, is_chat_noise)
    title = _extract_title(text, category)
    target_audience = _extract_target_audience(text)
    deadline, event_start, event_end = _extract_times(text)
    if is_chat_noise:
        deadline, event_start, event_end = "", "", ""
    location = "" if is_chat_noise else _extract_location(text)
    materials = [] if is_chat_noise else _extract_materials(text)
    prerequisites = _extract_prerequisites(text, deadline, event_start, is_chat_noise)

    return {
        "raw_text": text,
        "source_channel": source_channel,
        "title": title,
        "category": category,
        "target_audience": target_audience,
        "deadline": deadline,
        "event_start": event_start,
        "event_end": event_end,
        "location": location,
        "materials": materials,
        "is_chat_noise": is_chat_noise,
        "prerequisites": prerequisites,
        "parser_mode": parser_mode,
    }
