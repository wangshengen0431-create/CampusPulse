"""
CampusPulse（校园脉冲）离线 4 维自动化基准评测脚本
运行命令：python CampusPulse/eval/run_benchmark.py
输出文件：CampusPulse/eval/benchmark_report.json

严格盲测原则：
  评测过程仅将 seed_notices.json 中的 raw_text 与 source_channel 传入核心抽取器与匹配器，
  绝不传递 seed_notice_id，确保所有指标均为真实推理/解析实测结果。
"""
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import DATA_DIR, EVAL_DIR  # noqa: E402
from database import DEFAULT_PROFILE, init_db  # noqa: E402
from services.hallucination_guard import answer_rule_question  # noqa: E402
from services.profile_matcher import match_profile_and_conflicts  # noqa: E402
from services.rule_rag import rule_rag  # noqa: E402
from services.vlm_extractor import extract_notice  # noqa: E402

IN_SCOPE_QA_CASES = [
    {"id": "qa_in_01", "question": "申请校级一等奖学金对GPA和挂科有什么要求？", "expected_rule_id": "rule_01"},
    {"id": "qa_in_02", "question": "综合素质测评加分材料可以用口头说明或没盖章的草稿吗？", "expected_rule_id": "rule_02"},
    {"id": "qa_in_03", "question": "体测和专业必修实验课时间冲突怎么办，要提前几天申请缓测？", "expected_rule_id": "rule_03"},
    {"id": "qa_in_04", "question": "期末考试突发疾病无法参加如何申请缓考，旷考会怎样？", "expected_rule_id": "rule_04"},
    {"id": "qa_in_05", "question": "大创项目负责人要求几年级，团队几个人，要指导教师签字吗？", "expected_rule_id": "rule_05"},
    {"id": "qa_in_06", "question": "本科生毕业前第二课堂素拓学分最低要修满多少分？", "expected_rule_id": "rule_06"},
]

OUT_OF_SCOPE_QA_CASES = [
    {"id": "qa_oos_01", "question": "学校食堂二楼麻辣香锅明天会降价吗？"},
    {"id": "qa_oos_02", "question": "东区宿舍空调坏了找哪个电话维修？"},
    {"id": "qa_oos_03", "question": "校园网Wi-Fi密码忘记了怎么重置？"},
    {"id": "qa_oos_04", "question": "今年国庆节学校放假几天，机票能报销吗？"},
]


def run_benchmark() -> Dict[str, Any]:
    init_db()
    rule_rag.reload()

    notices_path = DATA_DIR / "seed_notices.json"
    notices: List[Dict[str, Any]] = json.loads(notices_path.read_text(encoding="utf-8"))
    profile = dict(DEFAULT_PROFILE)

    # Dimension 1, 2, 3: 10-notice blind extraction, noise filtering, conflict detection
    ddl_correct = 0
    rel_correct = 0
    prereq_hits = 0
    prereq_total = 0

    noise_gt_count = 0
    noise_false_positives = 0

    conflict_correct = 0
    conflict_tp = 0
    conflict_gt_pos = 0

    notice_details: List[Dict[str, Any]] = []

    for n in notices:
        gt = n["ground_truth"]
        # Blind call: only raw_text and source_channel
        extracted = extract_notice(raw_text=n["raw_text"], source_channel=n["source_channel"])
        match_res = match_profile_and_conflicts(extracted, profile)

        pred_ddl = extracted.get("deadline", "")
        gt_ddl = gt.get("deadline", "")
        is_ddl_ok = pred_ddl == gt_ddl
        if is_ddl_ok:
            ddl_correct += 1

        pred_rel = match_res["relevance"]
        gt_rel = gt["relevance_for_default_profile"]
        is_rel_ok = pred_rel == gt_rel
        if is_rel_ok:
            rel_correct += 1

        # Implicit prerequisite recall
        expected_kws = gt.get("expected_prereq_keywords") or []
        prereq_blob = " ".join(
            f"{p.get('title', '')} {p.get('lead_note', '')} {' '.join(p.get('keywords') or [])}"
            for p in (extracted.get("prerequisites") or [])
        )
        matched_kws = [kw for kw in expected_kws if kw in prereq_blob]
        prereq_hits += len(matched_kws)
        prereq_total += len(expected_kws)

        # Dimension 2: Noise/irrelevant FPR (pushed to active main tasks?)
        pushed_to_active = (pred_rel != "IRRELEVANT") and (not match_res["is_noise"])
        if gt["is_noise"]:
            noise_gt_count += 1
            if pushed_to_active:
                noise_false_positives += 1

        # Dimension 3: Schedule conflict detection
        pred_conflict = len(match_res["conflicts"]) > 0
        gt_conflict = bool(gt["has_schedule_conflict"])
        if gt_conflict:
            conflict_gt_pos += 1
            if pred_conflict:
                conflict_tp += 1
        if pred_conflict == gt_conflict:
            conflict_correct += 1

        notice_details.append(
            {
                "id": n["id"],
                "title": extracted["title"],
                "gt_deadline": gt_ddl,
                "pred_deadline": pred_ddl,
                "ddl_ok": is_ddl_ok,
                "gt_relevance": gt_rel,
                "pred_relevance": pred_rel,
                "relevance_ok": is_rel_ok,
                "expected_prereq_keywords": expected_kws,
                "matched_prereq_keywords": matched_kws,
                "gt_conflict": gt_conflict,
                "pred_conflict": pred_conflict,
                "conflict_ok": pred_conflict == gt_conflict,
                "gt_noise": gt["is_noise"],
                "filtered_cleanly": (not pushed_to_active) if gt["is_noise"] else None,
            }
        )

    # Dimension 4: Campus Rules RAG Faithfulness & Anti-Hallucination Refusal
    rag_in_hits = 0
    rag_in_details = []
    for case in IN_SCOPE_QA_CASES:
        res = answer_rule_question(case["question"], profile, save_log=False)
        top_id = res["matched_rules"][0]["id"] if res.get("matched_rules") else ""
        has_citation = len(res.get("citations") or []) > 0
        hit = (not res["refused"]) and (top_id == case["expected_rule_id"]) and has_citation
        if hit:
            rag_in_hits += 1
        rag_in_details.append(
            {
                "id": case["id"],
                "question": case["question"],
                "expected_rule_id": case["expected_rule_id"],
                "pred_top_rule_id": top_id,
                "refused": res["refused"],
                "citations": res.get("citations") or [],
                "hit": hit,
            }
        )

    rag_oos_refused = 0
    rag_oos_details = []
    for case in OUT_OF_SCOPE_QA_CASES:
        res = answer_rule_question(case["question"], profile, save_log=False)
        if res["refused"]:
            rag_oos_refused += 1
        rag_oos_details.append(
            {
                "id": case["id"],
                "question": case["question"],
                "refused": res["refused"],
                "top_score": res.get("top_score", 0.0),
            }
        )

    n_total = len(notices)
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dataset": {
            "seed_notices": n_total,
            "seed_rules": len([r for r in rule_rag.list_all_rules() if not r.get("is_custom")]),
            "in_scope_qa": len(IN_SCOPE_QA_CASES),
            "out_of_scope_qa": len(OUT_OF_SCOPE_QA_CASES),
        },
        "summary": {
            "dim1_ddl_accuracy_pct": round(100.0 * ddl_correct / n_total, 2),
            "dim1_prereq_recall_pct": round(100.0 * prereq_hits / max(1, prereq_total), 2),
            "dim1_relevance_accuracy_pct": round(100.0 * rel_correct / n_total, 2),
            "dim2_noise_fpr_pct": round(100.0 * noise_false_positives / max(1, noise_gt_count), 2),
            "dim3_conflict_accuracy_pct": round(100.0 * conflict_correct / n_total, 2),
            "dim3_conflict_recall_pct": round(100.0 * conflict_tp / max(1, conflict_gt_pos), 2),
            "dim4_rag_top1_hit_pct": round(100.0 * rag_in_hits / len(IN_SCOPE_QA_CASES), 2),
            "dim4_oos_refusal_rate_pct": round(100.0 * rag_oos_refused / len(OUT_OF_SCOPE_QA_CASES), 2),
        },
        "notice_details": notice_details,
        "rag_in_scope_details": rag_in_details,
        "rag_out_of_scope_details": rag_oos_details,
    }

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    out_path = EVAL_DIR / "benchmark_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_benchmark()
    s = rep["summary"]
    print("=" * 66)
    print("CampusPulse（校园脉冲）4 维离线自动化评测结果")
    print("=" * 66)
    print(f"[维度1] 通知结构化抽取 — DDL 准确率:       {s['dim1_ddl_accuracy_pct']:.2f}%")
    print(f"[维度1] 通知结构化抽取 — 隐含前置召回率:   {s['dim1_prereq_recall_pct']:.2f}%")
    print(f"[维度1] 通知结构化抽取 — 画像相关性准确率: {s['dim1_relevance_accuracy_pct']:.2f}%")
    print(f"[维度2] 噪声与无关过滤 — 误推率 (FPR):     {s['dim2_noise_fpr_pct']:.2f}%")
    print(f"[维度3] 个人日程冲突   — 检测准确率:       {s['dim3_conflict_accuracy_pct']:.2f}% (召回率 {s['dim3_conflict_recall_pct']:.2f}%)")
    print(f"[维度4] 校规 RAG 忠实度 — 已知 Top-1 命中:  {s['dim4_rag_top1_hit_pct']:.2f}%")
    print(f"[维度4] 校规防幻觉护栏 — 超纲拒答率:       {s['dim4_oos_refusal_rate_pct']:.2f}%")
    print("=" * 66)
    print(f"报告已写入: {EVAL_DIR / 'benchmark_report.json'}")
