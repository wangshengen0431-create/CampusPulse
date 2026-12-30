"""
动态校规知识库与纯 Python BM25 检索服务（零 C++ 编译依赖）
支持：
  1. 启动加载 data/seed_rules.json（8 条示例校规）
  2. 动态加载 SQLite custom_rules（用户上传的 .txt/.md 本校规章切片）
  3. 实时 chunk_rule_text() 切片与索引热重载 reload()
"""
import json
import math
import re
import uuid
from collections import Counter
from typing import Any, Dict, List, Tuple

from config import DATA_DIR
from database import init_db, list_custom_rules

STOP_CHARS = set("的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家电力里如水化高自二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日那社义事平形相全表间样与关各重新线内数正心反你明看原又么利比或但质气第向道命此变条只没结解问意建月公无系军很情者最立代想已通并提直题党程展五果料象员革位入常文总次品式活设及管特件长求老头基资边流路级少图山统接知较将组见计别她手角期根论运农指几九区强放决西被干做必战先回则任取据处队南给色光门即保治北造百规热领七海口东导器压志世金增争济阶油思术极交受联什认六共权收证改清己美再采转更单风切打白教速花带安场身车例真务具万每目至达走积示议声报斗完类八离华名确才科张信马节话米整空元况今集温传土许步群广石记需段研界拉林律叫且究观越织装影算低持音众书布复容儿须际商非验连断深难近矿千周委素技备半办青省列习响约支般史感劳便团往酸历市克何除消构府称太准精值号率族维划选标写存候毛亲快效斯院查江型眼王按格养易置派层片始却专状育厂京识适属圆包火住调满县局照参红细引听该铁价严吗呢吧啊呀哦么请怎哪什")

DOMAIN_TERMS = [
    "奖学金", "一等奖学金", "二等奖学金", "三等奖学金", "绩点", "GPA", "挂科", "补考",
    "综测", "综合素质测评", "加分", "证书", "扫描件", "公示截图", "班长初审",
    "体测", "体质健康测试", "缓测", "免测", "体育部", "课程冲突", "实验课",
    "缓考", "期末考试", "旷考", "医院证明", "三级医院", "任课教师", "分管院长",
    "大创", "创新创业", "立项", "结题", "指导教师", "3-5人", "团队",
    "第二课堂", "素拓", "素拓分", "学分", "4.0", "二课", "讲座", "志愿", "补录",
    "转专业", "辅修", "微专业", "前30%", "不及格",
    "请假", "离校", "晚归", "外宿", "夜不归宿", "24小时", "辅导员", "副书记",
    "宿舍", "通报批评", "审批表", "申报书", "学工办", "教务办",
]


def tokenize_zh(text: str) -> List[str]:
    if not text:
        return []
    lower = text.lower()
    tokens: List[str] = []

    # 1. Domain phrase matching (highest precision)
    for term in DOMAIN_TERMS:
        t_low = term.lower()
        if t_low in lower:
            tokens.append(t_low)
            tokens.append(t_low)  # slight boost for exact domain term

    # 2. Alphanumeric words (GPA, 4.0, 24小时, etc.)
    for m in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", lower):
        if len(m) >= 2 or m.isdigit():
            tokens.append(m)

    # 3. Chinese bigrams + filtered unigrams
    zh_runs = re.findall(r"[\u4e00-\u9fff]+", lower)
    for run in zh_runs:
        n = len(run)
        if n == 1:
            if run not in STOP_CHARS:
                tokens.append(run)
        else:
            for i in range(n - 1):
                bg = run[i : i + 2]
                tokens.append(bg)
            for ch in run:
                if ch not in STOP_CHARS:
                    tokens.append(ch)
    return tokens


def chunk_rule_text(
    title: str,
    content: str,
    category: str = "本校自定义规章",
    source_ref: str = "",
) -> List[Dict[str, Any]]:
    """
    将上传的 .txt / .md 规章文本按标题/空行自动切分为 80~400 字的独立条款片段
    """
    cleaned = content.replace("\r\n", "\n").strip()
    if not cleaned:
        return []

    base_ref = source_ref.strip() or f"《{title.strip() or '本校规章'}》"
    raw_blocks = re.split(r"\n\s*\n+|(?=^#{1,3}\s+)|(?=^第[一二三四五六七八九十百0-9]+[章节条])", cleaned, flags=re.M)
    blocks = [b.strip() for b in raw_blocks if b and b.strip()]

    merged: List[str] = []
    buf = ""
    for blk in blocks:
        if not buf:
            buf = blk
        elif len(buf) < 80 and len(buf) + len(blk) <= 380:
            buf = f"{buf}\n{blk}"
        elif len(buf) + len(blk) <= 320:
            buf = f"{buf}\n{blk}"
        else:
            merged.append(buf)
            buf = blk
    if buf:
        merged.append(buf)

    final_slices: List[str] = []
    for item in merged:
        if len(item) <= 420:
            final_slices.append(item)
        else:
            start = 0
            while start < len(item):
                final_slices.append(item[start : start + 360].strip())
                start += 320

    chunks: List[Dict[str, Any]] = []
    for idx, sl in enumerate(final_slices, start=1):
        first_line = sl.splitlines()[0].lstrip("#").strip()
        topic = first_line[:40] if len(first_line) >= 4 else f"{title} 条款 {idx}"
        # Extract brief requirement phrases
        reqs = re.findall(r"(?:须|必须|不得低于|不少于|至少|需)[^，。；\n]{2,18}", sl)[:4]
        chunks.append(
            {
                "id": f"custom_{uuid.uuid4().hex[:8]}",
                "category": category or "本校自定义规章",
                "topic": topic,
                "source_ref": f"{base_ref} 第{idx}条片段",
                "content": sl,
                "key_requirements": reqs or [topic],
                "is_custom": True,
            }
        )
    return chunks


class DynamicRuleRAG:
    def __init__(self) -> None:
        self.rules: List[Dict[str, Any]] = []
        self.doc_tokens: List[List[str]] = []
        self.doc_freqs: Counter = Counter()
        self.avg_dl: float = 1.0
        self.reload()

    def reload(self) -> int:
        seed_path = DATA_DIR / "seed_rules.json"
        loaded: List[Dict[str, Any]] = []
        if seed_path.exists():
            raw = json.loads(seed_path.read_text(encoding="utf-8"))
            for r in raw:
                item = dict(r)
                item["is_custom"] = False
                loaded.append(item)

        init_db()
        for cr in list_custom_rules():
            item = dict(cr)
            item["is_custom"] = True
            loaded.append(item)

        self.rules = loaded
        self.doc_tokens = []
        self.doc_freqs = Counter()

        for rule in self.rules:
            combined = " ".join(
                [
                    rule.get("category", ""),
                    rule.get("topic", ""),
                    rule.get("topic", ""),  # topic weighted 2x
                    rule.get("source_ref", ""),
                    rule.get("content", ""),
                    " ".join(rule.get("key_requirements") or []),
                ]
            )
            toks = tokenize_zh(combined)
            self.doc_tokens.append(toks)
            for unique_t in set(toks):
                self.doc_freqs[unique_t] += 1

        total_len = sum(len(t) for t in self.doc_tokens)
        self.avg_dl = (total_len / len(self.doc_tokens)) if self.doc_tokens else 1.0
        return len(self.rules)

    def list_all_rules(self) -> List[Dict[str, Any]]:
        return list(self.rules)

    def retrieve(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        if not query or not self.rules:
            return []
        q_tokens = tokenize_zh(query)
        if not q_tokens:
            return []

        n_docs = len(self.rules)
        k1 = 1.5
        b = 0.75
        scored: List[Tuple[float, int, Dict[str, Any]]] = []

        q_set = set(q_tokens)
        for idx, (rule, d_tokens) in enumerate(zip(self.rules, self.doc_tokens)):
            if not d_tokens:
                continue
            tf_map = Counter(d_tokens)
            dl = len(d_tokens)
            score = 0.0
            matched_terms = set()
            for qt in q_tokens:
                tf = tf_map.get(qt, 0)
                if tf <= 0:
                    continue
                matched_terms.add(qt)
                df = self.doc_freqs.get(qt, 0)
                idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = tf + k1 * (1.0 - b + b * dl / self.avg_dl)
                score += idf * (tf * (k1 + 1.0)) / denom

            # Topic/category substring boost for exact campus terms
            topic_cat = (rule.get("topic", "") + rule.get("category", "")).lower()
            for term in DOMAIN_TERMS:
                tl = term.lower()
                if tl in query.lower() and tl in topic_cat:
                    score += 3.2
                    matched_terms.add(tl)

            if score > 0:
                scored.append((score, len(matched_terms), rule))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        results: List[Dict[str, Any]] = []
        for score, overlap_cnt, rule in scored[:top_k]:
            item = dict(rule)
            item["score"] = round(score, 3)
            item["overlap_count"] = overlap_cnt
            results.append(item)
        return results


rule_rag = DynamicRuleRAG()
