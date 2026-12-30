"""
校规问答防幻觉拒答护栏（基于动态 BM25 RAG + 语义覆盖度校验 + 强制条款引用）
"""
from typing import Any, Dict, List

from config import settings
from database import log_rule_qa
from services.llm_client import chat_completion
from services.rule_rag import rule_rag

OUT_OF_SCOPE_SIGNALS = [
    "食堂", "降价", "菜价", "麻辣香锅", "好吃", "外卖",
    "空调", "维修", "报修", "wifi", "wi-fi", "密码", "校园网",
    "快递", "理发", "超市", "天气", "下雨", "放假几天", "机票",
    "学费退还", "退学费", "水电费", "洗澡", "澡堂", "图书馆几点开门",
]

REFUSAL_TEXT = (
    "未在当前校规库中查到相关依据。为避免编造校园政策或误导决策，CampusPulse 诚实拒答该问题。\n"
    "建议：您可以核实学校教务处/学工部官网原件，或点击右上角「📚 导入本校规章」上传对应制度文本后再次提问。"
)


def _profile_eligibility_hint(question: str, top_rule: Dict[str, Any], profile: Dict[str, Any]) -> str:
    q = question.lower()
    cat = top_rule.get("category", "")
    gpa = float(profile.get("gpa", 3.45))
    failed = int(profile.get("failed_courses", 0))
    sc = float(profile.get("second_class_credits", 2.5))
    sc_req = float(profile.get("second_class_required", 4.0))
    year_label = profile.get("year_label", "大三")

    if "奖学金" in q or cat == "奖学金与综测":
        ok = (gpa >= 3.20) and (failed == 0)
        status = "满足一、二等奖学金绩点与零挂科核心条件" if ok else "暂未同时满足一、二等奖学金核心条件（可核对三等奖 3.00 门槛）"
        return f"【结合您的校园画像】当前 GPA {gpa:.2f}、挂科 {failed} 门：{status}；另请确认体测及格且按时找辅导员签字。"
    if "第二课堂" in q or "素拓" in q or cat == "第二课堂":
        gap = max(0.0, round(sc_req - sc, 2))
        return f"【结合您的校园画像】当前已修第二课堂学分 {sc:.1f} / {sc_req:.1f} 分，还差 {gap:.1f} 分，且需确保三大模块均大于 0 分。"
    if "转专业" in q or cat == "学籍与转专业":
        if year_label in ("大一", "大二"):
            return f"【结合您的校园画像】您为 {year_label}，GPA {gpa:.2f}、挂科 {failed} 门，符合基本年级与成绩参考门槛。"
        return f"【结合您的校园画像】您当前为「{year_label}」，转专业通常面向大一/大二，您可重点关注辅修微专业政策。"
    if "大创" in q or cat == "科研与大创":
        ok_y = year_label in ("大二", "大三")
        return f"【结合您的校园画像】您当前为「{year_label}」，{'符合大创负责人年级要求（大二/大三在读本科生）' if ok_y else '请确认是否可作为团队成员参与'}。"
    return ""


def answer_rule_question(
    question: str,
    profile: Dict[str, Any],
    save_log: bool = True,
) -> Dict[str, Any]:
    q = (question or "").strip()
    q_low = q.lower()
    retrieved = rule_rag.retrieve(q, top_k=3)
    top_score = retrieved[0]["score"] if retrieved else 0.0
    top_overlap = retrieved[0].get("overlap_count", 0) if retrieved else 0

    # Check if any retrieved custom/seed rule explicitly contains the out-of-scope keyword
    has_oos_signal = any(sig in q_low for sig in OUT_OF_SCOPE_SIGNALS)
    oos_actually_in_rules = False
    if has_oos_signal and retrieved:
        top_text = (retrieved[0].get("topic", "") + retrieved[0].get("content", "")).lower()
        oos_actually_in_rules = any(sig in q_low and sig in top_text for sig in OUT_OF_SCOPE_SIGNALS)

    should_refuse = (
        not retrieved
        or (has_oos_signal and not oos_actually_in_rules)
        or top_score < 2.2
        or top_overlap < 2
    )

    if should_refuse:
        if save_log:
            log_rule_qa(q, REFUSAL_TEXT, True, top_score, [])
        return {
            "question": q,
            "refused": True,
            "answer": REFUSAL_TEXT,
            "citations": [],
            "matched_rules": [],
            "top_score": round(top_score, 3),
            "mode": "guardrail_refusal",
        }

    top_rule = retrieved[0]
    citations = [r["source_ref"] for r in retrieved[:2] if r["score"] >= max(2.2, top_score * 0.55)]
    if not citations:
        citations = [top_rule["source_ref"]]

    # Live LLM grounded synthesis
    answer_text = ""
    mode = "demo_rag_grounded"
    if not settings.demo_mode:
        context_str = "\n\n".join(
            f"[{i+1}] 来源：{r['source_ref']}\n主题：{r['topic']}\n原文：{r['content']}"
            for i, r in enumerate(retrieved[:2])
        )
        llm_reply = chat_completion(
            [
                {
                    "role": "system",
                    "content": (
                        "你是严谨的高校校规问答助手。仅允许依据给定的校规条款原文作答，"
                        "必须在回答中明确标注《条款出处》；若条款未提及则明确说明未查到依据，严禁编造。"
                    ),
                },
                {
                    "role": "user",
                    "content": f"学生画像：{profile.get('grade')} {profile.get('year_label')} {profile.get('education')}，GPA={profile.get('gpa')}，挂科={profile.get('failed_courses')}，第二课堂={profile.get('second_class_credits')}/{profile.get('second_class_required')}\n\n检索到的校规：\n{context_str}\n\n学生问题：{q}",
                },
            ]
        )
        if llm_reply:
            answer_text = llm_reply.strip()
            mode = f"live_rag:{settings.reasoning_model}"

    # Deterministic grounded synthesis (DEMO_MODE & fallback)
    if not answer_text:
        reqs = "、".join(top_rule.get("key_requirements") or [])
        hint = _profile_eligibility_hint(q, top_rule, profile)
        lines = [
            f"根据 {top_rule['source_ref']}（{top_rule['topic']}）：",
            top_rule["content"],
            f"关键核对要点：{reqs}。" if reqs else "",
            hint,
        ]
        if len(retrieved) > 1 and retrieved[1]["score"] >= top_score * 0.65:
            r2 = retrieved[1]
            lines.append(f"相关补充条款（{r2['source_ref']}）：{r2['content']}")
        answer_text = "\n".join(ln for ln in lines if ln)

    if save_log:
        log_rule_qa(q, answer_text, False, top_score, citations)

    return {
        "question": q,
        "refused": False,
        "answer": answer_text,
        "citations": citations,
        "matched_rules": [
            {
                "id": r["id"],
                "category": r["category"],
                "topic": r["topic"],
                "source_ref": r["source_ref"],
                "score": r["score"],
                "is_custom": bool(r.get("is_custom", False)),
            }
            for r in retrieved
        ],
        "top_score": round(top_score, 3),
        "mode": mode,
    }
