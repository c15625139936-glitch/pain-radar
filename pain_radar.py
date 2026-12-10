#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
痛点雷达 Pain Radar v0.1
--------------------------------------
把「渠道上的真实差评」变成「可排序的需求清单」。

设计原则（与训练式创业一致）：
  1. 幂等     —— 同一条评论无论抓几次，只入库一次（id 由内容哈希生成）
  2. 有 loss  —— 每个需求簇都有分数、有等级，能被排序，不靠感觉
  3. 可替换   —— 采集适配器 / 抽取器 / 评分器都是独立的，可以逐层升级

用法：
  python3 pain_radar.py demo                      # 内置样例，离线可跑
  python3 pain_radar.py csv  --path reviews.csv   # 导入你自己的评论导出
  python3 pain_radar.py hn   --query "ai music app" --n 100
  python3 pain_radar.py reddit --query "ai music sucks" --n 100
  python3 pain_radar.py report                    # 只用库里已有数据重算报告

  # 可选：接大模型做抽取（OpenAI 兼容接口）
  export LLM_BASE=https://api.openai.com/v1
  export LLM_KEY=sk-xxx
  export LLM_MODEL=gpt-4o-mini
"""

import argparse
import csv
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except Exception:  # 没有 sklearn 也能跑，只是少了代表句挑选
    TfidfVectorizer = None
    cosine_similarity = None

HERE = Path(__file__).resolve().parent
DB = Path(os.getenv("RADAR_DB", str(HERE / "radar.db")))

# ---------------------------------------------------------------- 词典
NEG_WORDS = [
    "太贵", "贵", "不值", "坑", "骗", "垃圾", "垃圾的", "差", "很差", "烂", "难用", "难",
    "不会用", "看不懂", "看不懂的", "不方便", "麻烦", "繁琐", "卡", "卡顿", "慢", "延迟",
    "崩", "闪退", "崩溃", "报错", "失败", "丢", "丢失", "没有", "不支持", "不能", "无法",
    "广告", "弹窗", "收费", "退款", "维权", "客服", "没人", "等太久", "不发货",
    "都一样", "每次都", "永远是", "一模一样", "重复", "套路", "腻", "浪费", "闲置",
    "智商税", "占地方", "等不了", "拆不下来", "不专业", "全靠手感", "没用", "白买",
    "too expensive", "overpriced", "not worth", "scam", "garbage", "trash", "useless",
    "confusing", "slow", "laggy", "crash", "bug", "broken", "refund", "no way",
    "can't", "cannot", "doesn't work", "missing", "ads", "paywall", "rip-off",
    "same every time", "generic", "robotic", "forgettable", "every track",
    "worse", "downgrade", "soulless", "lifeless", "muffled", "muddy", "subpar",
    "disappointed", "regret", "burned", "wasted", "失望", "后悔", "降级", "退化",
    "变差", "难听", "听不清", "对不上", "随机", "抽卡", "烧额度",
]

WTP_WORDS = [
    "愿意", "付费", "花钱", "多少钱", "值这个价", "订阅", "premium", "would pay",
    "worth paying", "subscription", "one-time", "买断", "按次",
]

ALT_WORDS = [
    "替代", "换成", "换了", "转去", "改用", "竞品", "其他家", "别家", "同行",
    "instead", "alternative", "switched to", "moved to", "competitor",
]

# 痛点对象：受控词表（领域可按你的项目改）
TAXONOMY = {
    "价格": ["价格", "收费", "贵", "订阅费", "月费", "paywall", "price", "pricing", "expensive"],
    "物流履约": ["物流", "发货", "快递", "配送", "多久到", "shipping", "delivery", "arrived"],
    "质量": ["质量", "耐用", "做工", "材质", "品质", "变形", "quality", "durable", "material"],
    "客服售后": ["客服", "售后", "退款", "退货", "投诉", "人工", "support", "refund", "return"],
    "上手与界面": ["界面", "操作", "上手", "学习成本", "看不懂", "复杂", "ui", "ux", "onboarding",
                   "confusing", "interface"],
    "稳定性": ["崩", "闪退", "报错", "卡死", "bug", "crash", "stable", "freeze"],
    "速度性能": ["卡顿", "慢", "延迟", "加载", "转圈", "slow", "lag", "latency", "performance"],
    "广告与打扰": ["广告", "弹窗", "推送", "打扰", "ads", "popup", "spam"],
    "数据与隐私": ["隐私", "权限", "数据", "上传", "导出", "删号", "privacy", "permission",
                   "export", "delete account"],
    "内容质量": ["音质", "效果好", "生成", "质量不行", "模板", "output quality", "sounds bad",
                 "generic", "same every time", "都一样", "套路", "重复", "一模一样", "混音",
                 "人声", "vocal", "chord", "melody", "旋律", "编曲"],
    "功能缺失": ["没有", "不支持", "不能", "无法", "缺", "missing", "no support", "can't", "cannot"],
    "搜索与发现": ["搜索", "找不到", "推荐不准", "search", "can't find"],
    "同步与多端": ["同步", "不同步", "多端", "sync", "across devices"],
}

DESIRE_PATTERNS = [
    r"希望(?:能|可以|有)?(.{2,20})", r"要是(?:能|可以)(.{2,20})", r"能不能(.{2,20})",
    r"为什么(?:不能|没有)(.{2,20})", r"应该(?:能|可以|加)(.{2,20})", r"期待(.{2,20})",
    r"\b(?:need|should|wish|hope)\b(.{2,24})", r"\bwould be (?:great|nice) if(.{2,24})",
]

STOP_HEAD = "但是我我就也都还很太真挺的了是在有"


# ---------------------------------------------------------------- 采集适配器
DEMO_ITEMS = [
    ("appstore", "AI 音乐 App 差评合集", "生成出来的歌每一首感觉都一样，副歌永远是同一个套路，听两遍就腻了。", 2),
    ("appstore", "", "不能导出 MIDI，只能导 mp3，我想拿去自己再编曲完全做不到。", 1),
    ("appstore", "", "每月 68 块，只给我 30 首，比我找人代做还贵，不值。", 2),
    ("appstore", "", "希望可以锁定某一段歌词重新生成，现在只能整首重来，太浪费额度。", 3),
    ("reddit", "r/aimusic", "the vocals sound robotic and every track uses the same chord progression. no way to edit stems.", 2),
    ("reddit", "", "I would pay double if it let me keep a consistent artist persona across songs.", 3),
    ("playstore", "", "闪退，每次生成到 80% 就崩，已经三天没法用了。", 1),
    ("playstore", "", "客服根本没人回，退款申请两周了还在处理中，太差了。", 1),
    ("hn", "", "The UI is confusing, took me 20 minutes to find where to upload a reference track.", 3),
    ("hn", "", "No API. I can't batch generate 200 tracks for a game soundtrack, so I switched to another tool.", 2),
    ("taobao", "竞品差评：便携咖啡机", "出水太慢，早上赶时间根本等不了，预热要三分钟。", 2),
    ("taobao", "", "清洗麻烦，滤网拆不下来，用两次就闲置了。", 2),
    ("taobao", "", "希望能做小一点，放办公桌太占地方。", 3),
    ("jd", "", "质量一般，密封圈一个月就老化漏气，售后还不肯换。", 1),
    ("xiaohongshu", "", "价格贵，同样的东西别家便宜一半，感觉被收智商税。", 2),
    ("zhihu", "", "为什么不能直接连手机 App 看萃取时间？现在全靠手感，太不专业了。", 3),
]


def _mk(source, title, text, rating):
    return {"source": source, "title": title or "", "text": text, "rating": rating}


def fetch_demo(_args):
    return [_mk(*t) for t in DEMO_ITEMS]


def fetch_csv(args):
    rows = []
    with open(args.path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            text = (r.get("text") or r.get("content") or r.get("评论") or "").strip()
            if not text:
                continue
            rows.append({
                "source": r.get("source") or r.get("平台") or "csv",
                "title": r.get("title") or "",
                "text": text,
                "rating": int(float(r["rating"])) if str(r.get("rating", "")).strip().replace(".", "").isdigit() else None,
                "url": r.get("url") or "",
            })
    return rows


def fetch_hn(args):
    import requests
    rows, url = [], "https://hn.algolia.com/api/v1/search"
    for tag in ("comment", "story"):
        try:
            resp = requests.get(url, params={"query": args.query, "tags": tag, "hitsPerPage": args.n},
                                headers={"User-Agent": "pain-radar/0.1"}, timeout=20)
            resp.raise_for_status()
            for h in resp.json().get("hits", []):
                txt = h.get("comment_text") or h.get("story_text") or h.get("title") or ""
                txt = html.unescape(re.sub(r"<[^>]+>", "", txt)).strip()
                if len(txt) < 12:
                    continue
                rows.append({"source": "hn", "title": h.get("title") or "", "text": txt,
                             "rating": None,
                             "url": f"https://news.ycombinator.com/item?id={h.get('objectID')}"})
        except Exception as e:
            print(f"  [warn] HN 采集失败：{e}", file=sys.stderr)
    return rows


def fetch_reddit(args):
    import requests
    rows = []
    try:
        resp = requests.get("https://www.reddit.com/search.json",
                            params={"q": args.query, "limit": args.n, "sort": "relevance", "t": "year"},
                            headers={"User-Agent": "pain-radar/0.1 by indie-dev"}, timeout=20)
        resp.raise_for_status()
        for c in resp.json().get("data", {}).get("children", []):
            d = c.get("data", {})
            body = (d.get("selftext") or d.get("title") or "").strip()
            if len(body) < 12:
                continue
            rows.append({"source": "reddit", "title": d.get("title") or "", "text": body,
                         "rating": None, "url": "https://reddit.com" + (d.get("permalink") or "")})
    except Exception as e:
        print(f"  [warn] Reddit 采集失败：{e}", file=sys.stderr)
    return rows


ADAPTERS = {"demo": fetch_demo, "csv": fetch_csv, "hn": fetch_hn, "reddit": fetch_reddit}


# ---------------------------------------------------------------- 存储（幂等）
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,          -- 内容哈希 = 幂等键
  source TEXT, title TEXT, text TEXT, rating INTEGER, url TEXT, ts TEXT
);
"""


def open_db():
    con = sqlite3.connect(DB)
    con.execute(SCHEMA)
    return con


def norm_text(t):
    t = re.sub(r"\s+", " ", t or "").strip().lower()
    t = re.sub(r"[“”‘’\"'`]", "", t)
    return t


def item_id(source, text):
    return hashlib.sha1((source + "|" + norm_text(text)).encode("utf-8")).hexdigest()[:16]


def save_items(con, rows):
    new = 0
    for r in rows:
        iid = item_id(r["source"], r["text"])
        cur = con.execute(
            "INSERT OR IGNORE INTO items(id,source,title,text,rating,url,ts) VALUES(?,?,?,?,?,?,?)",
            (iid, r["source"], r.get("title", ""), r["text"], r.get("rating"),
             r.get("url", ""), time.strftime("%Y-%m-%d")))
        new += cur.rowcount
    con.commit()
    return new


# ---------------------------------------------------------------- 抽取
def contains(text, words):
    low = text.lower()
    return any(w.lower() in low for w in words)


def pick_object(sentence):
    for obj, kws in TAXONOMY.items():
        if contains(sentence, kws):
            return obj
    return "其他"


def pick_desire(sentence):
    for p in DESIRE_PATTERNS:
        m = re.search(p, sentence, flags=re.I) if not p.startswith(r"\b") \
            else re.search(p, sentence, flags=re.I)
        if m:
            hit = m.group(1).strip("，。,.!？ \"'")
            if len(hit) >= 2 and "&#" not in hit:
                return hit[:24]
    return ""


def split_sentences(text):
    # 中文句末标点 + 英文句号后跟空格 + 换行，三种都切
    parts = re.split(r"(?<=[。！？!?；;])|\n+|(?<=[.])\s+", text)
    return [p.strip() for p in parts if p and len(p.strip()) >= 6]


def extract_rules(text):
    """规则抽取：返回若干条 pain 记录。"""
    out = []
    for s in split_sentences(text):
        if len(s) > 160:      # 段落/无序列表粘连，丢弃（不是抱怨句）
            continue
        desire = pick_desire(s)
        # 纯诉求句（"希望/能不能/要是能…"）也要抽，不要求带负面词
        if not (contains(s, NEG_WORDS) or desire
                or contains(s, WTP_WORDS) or contains(s, ALT_WORDS)):
            continue
        obj = pick_object(s)
        out.append({"obj": obj,
                    "ptype": "诉求" if desire else "抱怨",
                    "desired": desire,
                    "quote": s,
                    "wtp": contains(s, WTP_WORDS),
                    "alt": contains(s, ALT_WORDS)})
    return out


def extract_llm(text):
    """可选：用大模型抽取，输出严格 JSON。失败自动回落规则。"""
    base, key = os.getenv("LLM_BASE"), os.getenv("LLM_KEY")
    if not (base and key):
        return None
    import requests
    prompt = (
        "你是产品需求分析员。从下面这段用户评价中抽取痛点，只输出 JSON 数组，不要解释。\n"
        "每项字段：obj(痛点对象，从「价格/物流履约/质量/客服售后/上手与界面/稳定性/速度性能/"
        "广告与打扰/数据与隐私/内容质量/功能缺失/搜索与发现/同步与多端/其他」中选一个)、"
        "ptype(抱怨/诉求)、desired(用户希望怎样，没有就空串)、quote(原文中最能代表的一句)、"
        "wtp(是否表达付费意愿 true/false)、alt(是否表达已换用别家 true/false)。\n"
        "没有真实痛点就返回 []。\n\n评价：\n" + text
    )
    try:
        resp = requests.post(base.rstrip("/") + "/chat/completions",
                             headers={"Authorization": f"Bearer {key}"},
                             json={"model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
                                   "messages": [{"role": "user", "content": prompt}],
                                   "temperature": 0},
                             timeout=40)
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"]
        m = re.search(r"\[.*\]", raw, flags=re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:
        print(f"  [warn] LLM 抽取失败，回落规则：{e}", file=sys.stderr)
        return None


# ---------------------------------------------------------------- 聚类与代表句
def representative_quotes(quotes, k=3):
    if TfidfVectorizer is None or len(quotes) <= k:
        return quotes[:k]
    try:
        v = TfidfVectorizer(analyzer="char", ngram_range=(2, 3), min_df=1)
        X = v.fit_transform(quotes)
        sim = cosine_similarity(X)
        center = sim.mean(axis=1)
        order = center.argsort()[::-1]
        return [quotes[i] for i in order[:k]]
    except Exception:
        return quotes[:k]


# ---------------------------------------------------------------- 评分
WEIGHTS = {"freq": 0.35, "severe": 0.30, "wtp": 0.20, "alt": 0.15}


def grade(score):
    if score >= 8.5:
        return "S"
    if score >= 7.0:
        return "A"
    if score >= 5.5:
        return "B"
    return "C"


def analyze(con):
    rows = con.execute("SELECT id,source,text,rating FROM items").fetchall()
    pains = []
    for iid, src, text, rating in rows:
        got = extract_llm(text)
        if got is None:
            got = extract_rules(text)
        for p in got:
            p.update({"item_id": iid, "source": src, "rating": rating})
            pains.append(p)

    clusters = {}
    for p in pains:
        clusters.setdefault(p["obj"], []).append(p)

    result = []
    for obj, ps in clusters.items():
        n = len(ps)
        srcs = len({p["source"] for p in ps})
        severe = sum(1 for p in ps if (p.get("rating") or 5) <= 2)
        severe += sum(1 for p in ps if contains(p["quote"], ["崩", "闪退", "骗", "退款", "垃圾", "crash"]))
        wtp = sum(1 for p in ps if p.get("wtp"))
        alt = sum(1 for p in ps if p.get("alt"))
        result.append({
            "obj": obj, "n": n, "srcs": srcs, "severe": severe, "wtp": wtp, "alt": alt,
            "quotes": representative_quotes([p["quote"] for p in ps]),
            "desires": [p["desired"] for p in ps if p.get("desired")][:3],
            "types": sorted({p["ptype"] for p in ps}),
        })

    # 归一化后加权（n 的对数化，避免大簇垄断）
    if not result:
        return []
    for r in result:
        r["freq"] = min(1.0, (r["n"] ** 0.5) / (max(x["n"] for x in result) ** 0.5))
        r["severe_n"] = min(1.0, r["severe"] / max(1, r["n"])
                            + (0.2 if r["srcs"] >= 3 else 0))
        r["wtp_n"] = min(1.0, r["wtp"] / max(1, r["n"] * 0.6))
        r["alt_n"] = min(1.0, r["alt"] / max(1, r["n"] * 0.6))
        r["score"] = round(10 * (WEIGHTS["freq"] * r["freq"]
                                 + WEIGHTS["severe"] * r["severe_n"]
                                 + WEIGHTS["wtp"] * r["wtp_n"]
                                 + WEIGHTS["alt"] * r["alt_n"]), 1)
        # 纪律 1：单一来源不算"需求"，只算"某个平台上的抱怨"
        #   1 个源 → 分数封顶 5.4（最高只能 C），并标记待交叉验证
        if r["srcs"] < 2:
            r["score"] = min(r["score"], 5.4)
            r["cross"] = False
        else:
            r["cross"] = True
        r["grade"] = grade(r["score"])
        # 纪律 2：样本 < 3 条时不给 S/A（避免小样本假装是机会）
        r["caveat"] = r["n"] < 3
        if r["caveat"] and r["grade"] in ("S", "A"):
            r["grade"] = "B"
        # 纪律 3：1 源 + <3 条 → 直接降到 C
        if r["srcs"] < 2 and r["n"] < 3:
            r["grade"] = "C"
    return sorted(result, key=lambda x: -x["score"])


# ---------------------------------------------------------------- 报告
ACTION_HINT = {
    "S": "立刻做：先手工交付给 5 个人，验证付费",
    "A": "做小工具：两周内出一个能跑通的最小版本",
    "B": "观察：加入监控，等频次上行再动手",
    "C": "暂不做：信号太弱，先记录",
    "其他": "",
}


def build_report(result, stats, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    md = []
    md.append("# 痛点雷达报告\n")
    md.append(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M')}")
    md.append(f"- 原始条目：{stats['raw']}，去重后入库：{stats['uniq']}（去重率 "
              f"{(1 - stats['uniq'] / max(1, stats['raw'])) * 100:.0f}%）")
    md.append(f"- 抽取到的痛点句：{stats['pains']}，聚类成 {stats['clusters']} 个需求簇")
    md.append(f"- 来源分布：{stats['by_source']}\n")

    md.append("## 需求簇排行（按机会分）\n")
    md.append("| 排名 | 等级 | 需求簇 | 机会分 | 出现次数 | 来源数 | 付费意愿 | 已换别家 | 建议动作 |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(result, 1):
        # 语料 < 200 条时，绝对分不可靠 —— 前 3 名按"相对排名"给动作
        hint = "优先验证：先手工交付 5 个人" if i <= 3 else \
            (ACTION_HINT.get(r["grade"], ACTION_HINT.get(r["obj"], "")) or "")
        flag = "⚠" if r.get("caveat") else ""
        md.append(f"| {i} | **{r['grade']}**{flag} | {r['obj']} | {r['score']} | {r['n']} | {r['srcs']} | "
                  f"{r['wtp']} | {r['alt']} | {hint} |")

    md.append("\n## 逐簇证据\n")
    for i, r in enumerate(result, 1):
        md.append(f"### {i}. {r['obj']}（{r['grade']} / {r['score']} 分）\n")
        if r["desires"]:
            md.append("用户自己说的诉求：")
            for d in r["desires"]:
                md.append(f"- 「{d}」")
            md.append("")
        md.append("代表原话（按与簇中心的相似度选出）：")
        for q in r["quotes"]:
            md.append(f"> {q}")
            md.append("")
        cross = "✅ 已交叉验证" if r.get("cross") else "⚠ 仅单一来源，需第二源确认"
        md.append(f"抱怨/诉求：{r['types']}；命中次数 {r['n']}，覆盖 {r['srcs']} 个来源（{cross}）。\n")
        md.append("---\n")

    md.append("## 分数怎么来的\n")
    md.append("```\nscore = 10 × ( 0.35·频次 + 0.30·严重度 + 0.20·付费意愿 + 0.15·已换别家 )\n"
              "频次     = 命中条数开平方后归一（防止大簇垄断）\n"
              "严重度   = 低星占比 + 极端词占比（崩/退款/骗），来源≥3 加 0.2\n"
              "付费意愿 = 出现「愿意付费/多少钱/订阅」的比例\n"
              "已换别家 = 出现「换成/替代/switched to」的比例 —— 这是最强的需求证据\n```\n")
    md.append("> 判读原则：**「已换别家」比「抱怨」值钱十倍**。抱怨只是不满，换别家是已经产生了替代成本。\n")

    path = out_dir / "痛点雷达报告.md"
    path.write_text("\n".join(md), encoding="utf-8")

    csvp = out_dir / "需求簇.csv"
    with open(csvp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["等级", "需求簇", "机会分", "出现次数", "来源数",
                                         "付费意愿", "已换别家", "代表原话"])
        w.writeheader()
        for r in result:
            w.writerow({"等级": r["grade"], "需求簇": r["obj"], "机会分": r["score"],
                        "出现次数": r["n"], "来源数": r["srcs"], "付费意愿": r["wtp"],
                        "已换别家": r["alt"], "代表原话": (r["quotes"] or [""])[0][:120]})
    return path, csvp


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="把差评变成需求清单")
    ap.add_argument("mode", choices=["demo", "csv", "hn", "reddit", "report"], nargs="?", default="demo")
    ap.add_argument("--path", default="")
    ap.add_argument("--query", default="")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--tax", default="", help="领域词表 JSON，覆盖默认 TAXONOMY")
    ap.add_argument("--out", default="out")
    a = ap.parse_args()

    if a.tax:
        import json as _json
        with open(a.tax, encoding="utf-8") as f:
            custom = _json.load(f)
        neg_extra = custom.pop("_negative", [])
        globals()["TAXONOMY"] = {**custom, **TAXONOMY}   # 领域词表优先
        if neg_extra:
            globals()["NEG_WORDS"] = NEG_WORDS + list(neg_extra)
            print(f"[0/4] 载入领域词表：{a.tax}（{len(custom)} 个对象 + "
                  f"{len(neg_extra)} 个领域负面词）")
        else:
            print(f"[0/4] 载入领域词表：{a.tax}（{len(custom)} 个对象，优先于默认表）")

    con = open_db()
    raw = 0
    if a.mode != "report":
        rows = ADAPTERS[a.mode](a)
        raw = len(rows)
        print(f"[1/4] 采集：{a.mode} → {raw} 条")
        new = save_items(con, rows)
        print(f"[2/4] 入库：新增 {new} 条（幂等去重，重复条目已跳过）")

    total = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    if total == 0:
        print("库里没数据，先跑 demo 或导入 csv", file=sys.stderr)
        return 1

    result = analyze(con)
    pains = sum(r["n"] for r in result)
    by_source = {}
    for s, c in con.execute("SELECT source,COUNT(*) FROM items GROUP BY source"):
        by_source[s] = c
    stats = {"raw": raw or total, "uniq": total, "pains": pains,
             "clusters": len(result), "by_source": by_source}
    print(f"[3/4] 抽取：{pains} 条痛点句 → 聚成 {len(result)} 个需求簇")

    p1, p2 = build_report(result, stats, HERE / a.out)
    print(f"[4/4] 报告：{p1}\n      清单：{p2}\n")
    for r in result[:6]:
        print(f"  {r['grade']} {r['score']:>4}  {r['obj']}  ({r['n']} 条 / {r['srcs']} 源)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
