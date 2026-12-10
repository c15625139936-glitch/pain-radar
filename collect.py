#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用差评采集器 v0.2
======================================
八个适配器 + 自检模式，统一写入 radar.db（与 pain_radar.py 共用一张表）。

用法：
  python3 collect.py doctor                                   # 体检：谁通谁不通
  python3 collect.py hn        --query "ai music" --n 100
  python3 collect.py appstore  --app 414478124 --cc cn --pages 3
  python3 collect.py steam     --app 413150 --n 100
  python3 collect.py se        --site stackoverflow --query "request timeout"
  python3 collect.py github    --q "repo:openai/whisper is:issue label:bug" --n 100
  python3 collect.py reddit    --sub SunoAI --t year --n 100
  python3 collect.py reddit_rss --sub SunoAI --n 100            # 免 token 的 RSS 路
  python3 collect.py reddit_rss --sub SunoAI --n 100 --mode comments
  python3 collect.py trustpilot --domain www.apple.com
  python3 collect.py csv       --path reviews.csv

可选环境变量（缺了就用匿名/无凭证模式，能力会退化）：
  GITHUB_TOKEN    GitHub PAT（public_repo 即可）
  SE_KEY          StackExchange API key
  REDDIT_ID       Reddit script app 的 client_id
  REDDIT_SECRET   Reddit script app 的 secret
"""

import argparse
import hashlib
import json
import os
import random
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
import gzip
import base64
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_dotenv():
    """零依赖读取同目录 .env，已存在的环境变量优先（.env 只是兜底）。"""
    f = HERE / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip("'\"")
        if k and v and not os.environ.get(k):
            os.environ[k] = v


load_dotenv()
DB = Path(os.getenv("RADAR_DB", str(HERE / "radar.db")))
CACHE = HERE / ".etag_cache.json"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")


def _open(url, headers=None, params=None, data=None, timeout=25):
    """零依赖 HTTP：返回 (status, headers, text)。不抛 HTTPError，交给上层判断。"""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    h = {"User-Agent": UA, "Accept-Encoding": "gzip"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h,
                                 method="POST" if data is not None else "GET")

    def _body(resp, err=None):
        raw = err.read() if err else resp.read()
        if (err.headers if err else resp.headers).get("Content-Encoding") == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return raw.decode("utf-8", "replace")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), _body(r)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), _body(None, e)

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY, source TEXT, title TEXT, text TEXT,
  rating INTEGER, url TEXT, ts TEXT
);
"""


# ---------------------------------------------------------------- 基础设施
class Limiter:
    """令牌桶：每个源一个，礼貌比速度重要。"""
    def __init__(self, qps=1.0):
        self.gap = 1.0 / qps if qps > 0 else 0
        self.last = 0.0

    def wait(self):
        dt = time.time() - self.last
        if dt < self.gap:
            time.sleep(self.gap - dt)
        self.last = time.time()


LIMITERS = {}


def limiter(name, qps=1.0):
    if name not in LIMITERS:
        LIMITERS[name] = Limiter(qps)
    return LIMITERS[name]


def get_json(url, name, headers=None, params=None, tries=4, timeout=25, qps=1.0):
    """带退避重试 + 读 Retry-After + ETag 缓存的 GET。"""
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    lt = limiter(name, qps)
    for i in range(tries):
        lt.wait()
        try:
            status, hdrs, text = _open(url, headers=h, params=params, timeout=timeout)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(min(30, 2 ** i) + random.uniform(0, 1))
            continue
        if status == 200:
            ct = hdrs.get("Content-Type", "")
            if "json" not in ct and not text.lstrip().startswith(("{", "[")):
                raise ValueError(f"{name}: 返回的不是 JSON（可能被反爬/地域限制）")
            return json.loads(text)
        if status in (429, 503):
            wait = float(hdrs.get("Retry-After") or min(60, 2 ** i))
            print(f"   ⏳ {name} 限流 {status}，等 {wait:.0f}s", file=sys.stderr)
            time.sleep(wait + random.uniform(0, 1))
            continue
        if status in (401, 403):
            raise PermissionError(f"{name}: {status} 拒绝访问（需凭证或被反爬拦截）")
        if status == 404:
            raise LookupError(f"{name}: 404 路径/目标不存在")
        if i == tries - 1:
            raise RuntimeError(f"{name}: HTTP {status}")
        time.sleep(min(20, 2 ** i))
    raise RuntimeError(f"{name}: 重试耗尽")


def clean(t):
    import html
    t = html.unescape(t or "")
    t = re.sub(r"<br\s*/?>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def mk(source, text, title="", rating=None, url=""):
    return {"source": source, "text": clean(text), "title": clean(title),
            "rating": rating, "url": url}


# ---------------------------------------------------------------- 适配器
def a_hn(q, n):
    """Hacker News · Algolia（免 key，约 1 万次/小时）"""
    rows = []
    for tag in ("comment", "story"):
        d = get_json("https://hn.algolia.com/api/v1/search",
                     "hn", params={"query": q, "tags": tag, "hitsPerPage": min(n, 100)},
                     qps=1)
        for h in d.get("hits", []):
            txt = h.get("comment_text") or h.get("story_text") or h.get("title") or ""
            if len(clean(txt)) < 12:
                continue
            rows.append(mk("hn", txt, h.get("title") or "",
                           url=f"https://news.ycombinator.com/item?id={h.get('objectID')}"))
    return rows


def a_appstore(q, n, pages=3, cc="cn"):
    """App Store · iTunes customerreviews RSS（免 key；官方已宣布废弃但当前可用）

    坑：Apple 会**随机**返回空 feed 当限流手段，不报错。所以空 feed 必须重试。
    """
    app_id = re.sub(r"\D", "", q)
    rows = []
    for p in range(1, int(pages) + 1):
        url = (f"https://itunes.apple.com/{cc}/rss/customerreviews/"
               f"page={p}/id={app_id}/sortBy=mostRecent/json")
        ents = []
        for attempt in range(4):
            try:
                d = get_json(url, "appstore", qps=0.5)
            except Exception:
                if p == 1 and attempt == 0:
                    raise
                break
            feed = d.get("feed", {}) if isinstance(d, dict) else {}
            ents = feed.get("entry", []) or []
            if isinstance(ents, dict):
                ents = [ents]
            if ents:
                break
            if attempt < 3:
                time.sleep(4 + attempt * 4)   # 4s → 8s → 12s
        if not ents:
            if p == 1:
                raise ValueError("appstore: 连续 4 次都返回空 feed（Apple 限流，或该 App 在该区无评论）")
            break
        for e in ents:
            body = e.get("content", {}).get("label", "")
            rating = e.get("im:rating", {}).get("label")
            if not body:
                continue
            rows.append(mk("appstore", body, e.get("title", {}).get("label", ""),
                           int(rating) if str(rating).isdigit() else None,
                           e.get("link", {}).get("attributes", {}).get("href", "")))
    return rows[:n]


def a_steam(appid, n, lang="all"):
    """Steam · store appreviews 公开 JSON（免 key，游标翻页）"""
    rows, cursor = [], "*"
    got = 0
    while got < n:
        d = get_json("https://store.steampowered.com/appreviews/%s" % appid,
                     "steam", qps=0.7,
                     params={"json": 1, "cursor": cursor, "num_per_page": min(100, n - got),
                             "language": lang, "purchase_type": "all", "filter": "recent"})
        if "reviews" not in d:
            raise ValueError("steam: 返回体无 reviews（可能触发了年龄门/地域限制）")
        for rv in d["reviews"]:
            body = rv.get("review", "")
            if len(clean(body)) < 12:
                continue
            rows.append(mk("steam", body, "", 5 - 2 if rv.get("voted_up") is False else 5,
                           f"https://steamcommunity.com/profiles/{rv.get('author', {}).get('steamid', '')}/recommended/"))
        got += len(d["reviews"])
        cursor = d.get("cursor", "")
        if not cursor or len(d["reviews"]) == 0:
            break
    return rows[:n]


def a_se(q, n, site="stackoverflow"):
    """Stack Exchange · API 2.3（无 key 300 次/天；有 key 1 万次/天，需 --compressed 即 gzip）"""
    params = {"order": "desc", "sort": "relevance", "q": q, "site": site,
              "pagesize": min(n, 100), "filter": "withbody"}
    if os.getenv("SE_KEY"):
        params["key"] = os.getenv("SE_KEY")
    d = get_json("https://api.stackexchange.com/2.3/search/advanced", "se",
                 params=params, qps=1)
    rows = []
    for it in d.get("items", []):
        body = it.get("body") or ""
        if len(clean(body)) < 12:
            continue
        rows.append(mk("stackoverflow", body, it.get("title", ""),
                       url=it.get("link", "")))
    if d.get("error_id"):
        print(f"   ⚠ StackExchange 报错：{d.get('error_id')} {d.get('error_message')}",
              file=sys.stderr)
    return rows


def a_github(q, n):
    """GitHub · Search Issues（无 token 10 次/分钟；有 token 30 次/分钟，结果上限 1000 条）"""
    h = {"Accept": "application/vnd.github+json"}
    if os.getenv("GITHUB_TOKEN"):
        h["Authorization"] = "Bearer " + os.getenv("GITHUB_TOKEN")
    d = get_json("https://api.github.com/search/issues", "github",
                 params={"q": q, "per_page": min(n, 100), "sort": "created"},
                 headers=h, qps=0.2)
    rows = []
    for it in d.get("items", []):
        body = it.get("body") or ""
        if len(clean(body)) < 12:
            continue
        rows.append(mk("github", body, it.get("title", ""),
                       url=it.get("html_url", "")))
    return rows


def a_reddit(sub, n, period="year"):
    """Reddit · OAuth2 client_credentials（免 key 的 .json 已被大面积拦截）"""
    cid, sec = os.getenv("REDDIT_ID"), os.getenv("REDDIT_SECRET")
    if not (cid and sec):
        raise PermissionError("reddit: 缺 REDDIT_ID / REDDIT_SECRET（去 reddit.com/prefs/apps 建 script 应用）")
    b64 = base64.b64encode(f"{cid}:{sec}".encode()).decode()
    st, _, tx = _open("https://www.reddit.com/api/v1/access_token",
                      headers={"Authorization": "Basic " + b64,
                               "Content-Type": "application/x-www-form-urlencoded"},
                      data=b"grant_type=client_credentials", timeout=20)
    if st != 200:
        raise PermissionError(f"reddit: 取 token 失败 {st}")
    tok = json.loads(tx)["access_token"]
    rows, after = [], None
    while len(rows) < n:
        params = {"t": period, "limit": min(100, n - len(rows))}
        if after:
            params["after"] = after
        d = get_json(f"https://oauth.reddit.com/r/{sub}/top", "reddit",
                     headers={"Authorization": "Bearer " + tok}, params=params, qps=1)
        ch = d.get("data", {}).get("children", [])
        if not ch:
            break
        for c in ch:
            dd = c.get("data", {})
            body = (dd.get("selftext") or "").strip() or (dd.get("title") or "")
            if len(clean(body)) < 12:
                continue
            rows.append(mk("reddit", body, dd.get("title", ""),
                           url="https://reddit.com" + (dd.get("permalink") or "")))
        after = d.get("data", {}).get("after")
        if not after:
            break
    return rows[:n]


def a_reddit_rss(sub, n, mode="top", period="year"):
    """Reddit · 公开 Atom RSS（不校验 app、不要 token）

    Reddit 一直在改 RSS 路径且经常 404/429，所以这里按候选顺序逐个试，
    第一个返回合法 Atom 的就用。实测：/r/{sub}/top/.rss 已 404，/.rss 仍可用。

    mode=top      → 帖子的正文（自述型吐槽）
    mode=comments → 评论流（差评最密集）
    """
    import xml.etree.ElementTree as ET

    # Reddit 已把 RSS 迁到 rss.reddit.com（老 www.reddit.com/r/x/.rss 全 404）
    if mode == "comments":
        cands = [f"https://rss.reddit.com/r/{sub}/comments",
                 f"https://rss.reddit.com/r/{sub}"]
    else:
        cands = [f"https://rss.reddit.com/r/{sub}/top?t={period}",
                 f"https://rss.reddit.com/r/{sub}/new",
                 f"https://rss.reddit.com/r/{sub}",
                 f"https://www.reddit.com/r/{sub}/.rss",
                 f"https://old.reddit.com/r/{sub}/.rss"]

    hdrs = {"Accept": "application/rss+xml,application/atom+xml,"
                      "application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9"}
    tx = None
    codes = []
    for url in cands:
        limiter("reddit_rss", 0.4).wait()
        st, _, body = _open(url, headers=hdrs, timeout=25)
        codes.append(f"{st}@{url.split('reddit.com')[-1]}")
        ok = (st == 200 and body.lstrip().startswith("<")
              and "<html" not in body[:400].lower()
              and "<title>Not Found</title>" not in body
              and "<entry" in body)
        if ok:
            tx = body
            print(f"   ✓ reddit_rss 命中 {url}", file=sys.stderr)
            break
        if st == 429:
            time.sleep(8)          # 撞限流就退一步，别连撞
    if tx is None:
        raise PermissionError("reddit_rss: 所有候选 URL 都没成功（" + "｜".join(codes) + "）")

    try:
        root = ET.fromstring(tx.encode("utf-8"))
    except ET.ParseError as e:
        raise ValueError(f"reddit_rss: Atom 解析失败（{e}）")
    ns = {"a": "http://www.w3.org/2005/Atom"}
    rows = []
    for ent in root.findall("a:entry", ns):
        title = (ent.findtext("a:title", default="", namespaces=ns) or "").strip()
        body_html = ent.findtext("a:content", default="", namespaces=ns) or ""
        body = clean(re.sub(r"<[^>]+>", " ", body_html))
        if len(body) < 15:
            body = title if len(title) >= 15 else ""
        if not body:
            continue
        le = ent.find("a:link", ns)
        link = le.get("href", "") if le is not None else ""
        rows.append(mk("reddit_rss", body, title, None, link))
    return rows[:n]


def a_trustpilot(domain, n=100):
    """Trustpilot · 公开页（无公开 API；页面有 Cloudflare，成功与否看网络环境）"""
    rows = []
    for p in range(1, 6):
        url = f"https://www.trustpilot.com/review/{domain}?page={p}"
        lt = limiter("trustpilot", 0.5)
        lt.wait()
        st, _, tx = _open(url, headers={"Accept-Language": "en-US,en"}, timeout=25)
        if st != 200:
            raise PermissionError(f"trustpilot: HTTP {st}（Cloudflare 拦截，改用手动导出）")
        # 极简解析：抓 review body 段落
        bodies = re.findall(r'data-service-review-text-typography="true"[^>]*>(.*?)</p>',
                            tx, flags=re.S)
        if not bodies:
            bodies = re.findall(r'<p class="typo-body-1[^"]*"[^>]*>(.*?)</p>', tx, flags=re.S)
        for b in bodies:
            b = clean(re.sub(r"<[^>]+>", "", b))
            if len(b) >= 20:
                rows.append(mk("trustpilot", b, "", url=url))
        if len(rows) >= n:
            break
    if not rows:
        raise ValueError("trustpilot: 页面结构变了或未拿到评论（建议改手动导出）")
    return rows[:n]


def a_csv(path):
    """万能兜底：任何渠道导出/手抄的 CSV。

    宽容模式：没有表头也能吃（按 source,text,url,title 的位置读），
    表头只要包含 text / content / 评论 任一就算有表头。
    """
    import csv as _csv
    with open(path, newline="", encoding="utf-8-sig") as f:
        raw = [r for r in _csv.reader(f) if r and any(c.strip() for c in r)]
    if not raw:
        return []
    head = [h.strip().lower() for h in raw[0]]
    has_header = any(h in ("text", "content", "评论", "内容") for h in head)
    body = raw[1:] if has_header else raw
    idx = {k: head.index(k) for k in head if k}
    rows = []
    for r in body:
        def get(*names, pos=None):
            for nm in names:
                if nm in idx and idx[nm] < len(r):
                    return r[idx[nm]].strip()
            if pos is not None and pos < len(r):
                return r[pos].strip()
            return ""
        text = get("text", "content", "评论", "内容", pos=1)
        if not text:
            continue
        rt = get("rating", "星级", pos=4).replace(".", "")
        rows.append(mk(get("source", "平台", pos=0) or "csv", text,
                       get("title", "标题", pos=3),
                       int(rt) if rt.isdigit() else None,
                       get("url", "链接", pos=2)))
    return rows


def a_txt(path, source="txt", title="", must=""):
    """整页复制 → 自动切句 → 只留含判据词的句子。

    用法：
      collect.py txt --path page.txt --source 小红书 --title 后段崩 --must "退了,弃了,换回"
    说明：把浏览器里 Ctrl+A 复制的整页文本存成 txt，别手抄。
          不传 --must 就全留（慎用，噪声极大）。
    """
    import re as _re
    keys = [k.strip() for k in _re.split(r"[,，|]", must) if k.strip()]
    txt = open(path, encoding="utf-8", errors="ignore").read()
    parts = _re.split(r"[。！？!?\n]+", txt)
    rows, seen = [], set()
    for s in parts:
        s = _re.sub(r"\s+", " ", s).strip(" \t\r-·•\"'\u201c\u201d\u2026:：")
        if not (6 <= len(s) <= 160):
            continue
        if keys and not any(k.lower() in s.lower() for k in keys):
            continue
        if s in seen:
            continue
        seen.add(s)
        rows.append(mk(source, s, title, None, ""))
    return rows


# ---------------------------------------------------------------- 存储
def open_db():
    con = sqlite3.connect(DB)
    con.execute(SCHEMA)
    return con


def norm(t):
    t = re.sub(r"\s+", " ", t or "").strip().lower()
    return re.sub(r"[“”‘’\"'`]", "", t)


def save(rows):
    con = open_db()
    new = 0
    for r in rows:
        if not r["text"] or len(r["text"]) < 8:
            continue
        iid = hashlib.sha1((r["source"] + "|" + norm(r["text"]))
                           .encode("utf-8")).hexdigest()[:16]
        new += con.execute(
            "INSERT OR IGNORE INTO items(id,source,title,text,rating,url,ts) VALUES(?,?,?,?,?,?,?)",
            (iid, r["source"], r["title"], r["text"], r["rating"], r["url"],
             time.strftime("%Y-%m-%d"))).rowcount
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    con.close()
    return new, total


# ---------------------------------------------------------------- 体检
DOCTOR = [
    ("hn", "Hacker News (Algolia)", "免 key", lambda: a_hn("suno", 5)),
    ("appstore", "App Store (iTunes RSS)", "免 key·官方已宣布废弃",
     lambda: a_appstore("414478124", 10, pages=1, cc="cn")),
    ("se", "Stack Exchange 2.3", "免 key 300/天",
     lambda: a_se("timeout", 5, "stackoverflow")),
    ("github", "GitHub Search", "token 可选（否则 10/min）",
     lambda: a_github("repo:openai/whisper is:issue", 5)),
    ("steam", "Steam appreviews", "免 key·需能访问商店",
     lambda: a_steam("413150", 10)),
    ("reddit", "Reddit OAuth", "需 REDDIT_ID/SECRET",
     lambda: a_reddit("SunoAI", 10)),
    ("reddit_rss", "Reddit RSS（免 token）", "免 token·能否通取决于你的网络",
     lambda: a_reddit_rss("SunoAI", 5, "top")),
    ("trustpilot", "Trustpilot 公开页", "无公开 API·Cloudflare",
     lambda: a_trustpilot("www.apple.com", 10)),
]


def doctor():
    print(f"{'源':<26}{'状态':<10}{'说明'}")
    print("-" * 78)
    ok = 0
    for key, name, note, fn in DOCTOR:
        try:
            rows = fn()
            status = f"✅ OK({len(rows)})"
            ok += 1
        except PermissionError as e:
            status = "🔒 需凭证"
            note = str(e)[:34]
        except Exception as e:
            status = "❌ 不通"
            note = f"{type(e).__name__}: {str(e)[:30]}"
        print(f"{name:<26}{status:<10}{note}")
    print("-" * 78)
    print(f"可用 {ok}/{len(DOCTOR)}。不通的源不代表没救，看《API接入指南》里对应的替代方案。")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", choices=["doctor", "hn", "appstore", "steam", "se",
                                       "github", "reddit", "reddit_rss", "trustpilot", "csv", "txt"])
    ap.add_argument("--query", default="")
    ap.add_argument("--q", default="")
    ap.add_argument("--sub", default="")
    ap.add_argument("--app", default="")
    ap.add_argument("--site", default="stackoverflow")
    ap.add_argument("--cc", default="cn")
    ap.add_argument("--pages", type=int, default=3)
    ap.add_argument("--t", default="year")
    ap.add_argument("--domain", default="")
    ap.add_argument("--mode", default="top")
    ap.add_argument("--path", default="")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--title", default="")
    ap.add_argument("--must", default="")
    a = ap.parse_args()

    if a.source == "doctor":
        doctor()
        return 0

    t0 = time.time()
    if a.source == "hn":
        rows = a_hn(a.query, a.n)
    elif a.source == "appstore":
        rows = a_appstore(a.app, a.n, pages=a.pages, cc=a.cc)
    elif a.source == "steam":
        rows = a_steam(a.app, a.n)
    elif a.source == "se":
        rows = a_se(a.query, a.n, a.site)
    elif a.source == "github":
        rows = a_github(a.q, a.n)
    elif a.source == "reddit":
        rows = a_reddit(a.sub, a.n, a.t)
    elif a.source == "reddit_rss":
        rows = a_reddit_rss(a.sub, a.n, a.mode, a.t)
    elif a.source == "trustpilot":
        rows = a_trustpilot(a.domain, a.n)
    elif a.source == "txt":
        rows = a_txt(a.path, a.site, a.title, a.must)
    else:
        rows = a_csv(a.path)

    new, total = save(rows)
    print(f"[{a.source}] 抓到 {len(rows)} 条 → 新增入库 {new} 条（去重跳过 {len(rows)-new}）"
          f"｜库内合计 {total} 条｜耗时 {time.time()-t0:.1f}s")
    print(f"下一步：python3 pain_radar.py report --tax <你的领域词表>.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
