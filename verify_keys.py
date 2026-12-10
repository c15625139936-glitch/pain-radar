#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
钥匙验证器 v2（零依赖：只用 Python 自带库，不需要 pip install）
======================================
逐个实测你的 API 凭证，告诉你：哪把钥匙生效了、哪把填错了、哪把还没申请。

用法：
  python3 verify_keys.py            # 全部验一遍（读同目录 .env）
  python3 verify_keys.py github     # 只验某一把（子串匹配）

退出码：0 = 一把都没设，或全部正常。
"""

import base64
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
TIMEOUT = 12


def load_dotenv():
    """零依赖读 .env；已存在的环境变量优先（空值视为未设置）。"""
    f = HERE / ".env"
    if not f.exists():
        return False
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip("'\"")
        if k and v and not os.environ.get(k):
            os.environ[k] = v
    return True


def env(k):
    return (os.getenv(k) or "").strip()


def _open(url, headers=None, params=None, data=None, timeout=TIMEOUT):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    h = {"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h,
                                 method="POST" if data is not None else "GET")

    def body(resp=None, err=None):
        raw = err.read() if err else resp.read()
        hdr = (err.headers if err else resp.headers)
        if hdr.get("Content-Encoding") == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return raw.decode("utf-8", "replace")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, body(r)
    except urllib.error.HTTPError as e:
        return e.code, body(None, e)


OK, NEED, BAD, WARN = "✅ 可用", "🔒 待申请", "❌ 不对", "⚠ 可疑"


# ------------------------------------------------------------------ 各把钥匙
def check_hn():
    st, tx = _open("https://hn.algolia.com/api/v1/search",
                   params={"query": "test", "hitsPerPage": 1})
    if st != 200:
        return BAD, f"HTTP {st}", "换网络再试"
    return OK, f"免 key。返回 nbHits={json.loads(tx).get('nbHits')}", "不用做任何事"


def check_se():
    key = env("SE_KEY")
    p = {"site": "stackoverflow", "pagesize": 1}
    if key:
        p["key"] = key
    st, tx = _open("https://api.stackexchange.com/2.3/questions", params=p)
    try:
        j = json.loads(tx)
    except Exception:
        return BAD, f"无法解析（HTTP {st}）", "换网络再试"
    if "error_id" in j:
        msg = j.get("error_message", "")
        hint = "key 无效，去 stackapps.com 核对" if "key" in msg.lower() else msg
        return BAD, f"SE 报错：{msg}", hint
    has = "有 key（1万/天）" if key else "无 key（300/天）"
    return OK, f"{has}，剩余 {j.get('quota_remaining')} 次", \
        "可选：stackapps.com/apps/oauth/register 拿 key"


def check_github():
    tok = env("GITHUB_TOKEN")
    h = {"Accept": "application/vnd.github+json"}
    if tok:
        h["Authorization"] = "Bearer " + tok
    st, tx = _open("https://api.github.com/rate_limit", headers=h)
    if st == 401:
        return BAD, "token 被拒（401）", "token 复制错或已过期，重新生成"
    if st != 200:
        return BAD, f"HTTP {st}", "换网络再试"
    s = json.loads(tx)["resources"]["search"]
    tag = "token 已生效" if tok else "无 token"
    return OK, f"{tag}，搜索额度 {s['remaining']}/{s['limit']} 次/分钟", \
        "可选：settings/tokens 建 Fine-grained token，只勾 public read"


def check_reddit():
    cid, sec = env("REDDIT_ID"), env("REDDIT_SECRET")
    if not (cid and sec):
        return NEED, "缺 REDDIT_ID / REDDIT_SECRET", \
            "reddit.com/prefs/apps → create app → type 选 script → 拿 client_id 与 secret"
    b64 = base64.b64encode(f"{cid}:{sec}".encode()).decode()
    st, tx = _open("https://www.reddit.com/api/v1/access_token",
                   headers={"Authorization": "Basic " + b64,
                            "Content-Type": "application/x-www-form-urlencoded"},
                   data=b"grant_type=client_credentials")
    if st == 401:
        return BAD, "401 unauthorized", "检查：应用类型必须是 script；client_id 是名字下方那串短字符"
    if st != 200:
        return BAD, f"HTTP {st}", "换网络再试（国内直连 Reddit 常被拦）"
    try:
        j = json.loads(tx)
    except Exception:
        return BAD, f"返回非 JSON：{tx[:80]}", "同上"
    tok = j.get("access_token", "")
    if not tok:
        return BAD, f"没拿到 token：{tx[:120]}", "同上"
    st2, tx2 = _open("https://oauth.reddit.com/r/all/top", params={"limit": 1},
                     headers={"Authorization": "Bearer " + tok})
    n = 0
    if st2 == 200:
        try:
            n = len(json.loads(tx2).get("data", {}).get("children", []))
        except Exception:
            pass
    return OK, f"token 已生效（{j.get('expires_in', 0)}s），实测取到 {n} 条", "可以开始抓了"


def check_appstore():
    """Apple 会随机返回空 feed（实测同一 URL 连打三次：0 / 50 / 50），所以重试 3 次。"""
    n, st = 0, 0
    for i in range(3):
        st, tx = _open("https://itunes.apple.com/cn/rss/customerreviews/page=1/id=414478124/sortBy=mostRecent/json")
        if st != 200:
            return BAD, f"HTTP {st}", "换个 cc（us/jp）再试"
        try:
            n = len(json.loads(tx).get("feed", {}).get("entry", []) or [])
        except Exception:
            return BAD, "返回不是 JSON", "同上"
        if n:
            break
        if i < 2:
            time.sleep(4)
    if n == 0:
        return WARN, "免 key，但连试 3 次都是 0 条（Apple 随机限流，不是接口挂了）", \
            "过一会儿再跑；collect.py 里已内置 4 次重试"
    return OK, f"免 key。微信 iOS 第 1 页取到 {n} 条（重试 {i + 1} 次命中）", \
        "不用做任何事（Apple 已宣布废弃该 RSS）"


def check_steam():
    st, tx = _open("https://store.steampowered.com/appreviews/413150",
                   params={"json": 1, "num_per_page": 1, "language": "all"})
    if not tx.lstrip().startswith("{"):
        return BAD, f"返回 HTML 不是 JSON（HTTP {st}）", \
            "被年龄门/地域拦：浏览器先打开一次该商店页，或换网络"
    try:
        j = json.loads(tx)
    except Exception:
        return BAD, "JSON 解析失败", "同上"
    return OK, f"免 key。total_reviews={j.get('query_summary', {}).get('total_reviews')}", \
        "不用做任何事"


def check_trustpilot():
    st, tx = _open("https://www.trustpilot.com/review/www.apple.com")
    if st == 403:
        return BAD, "403 Cloudflare", "无公开 API。改手动导出 / Apify / Reviews.ai"
    return OK, f"HTTP {st}（能读到页面）", "页面解析器很脆，优先手动导出"


def check_asc():
    p8, iss, kid = env("ASC_KEY_PATH"), env("ASC_ISSUER_ID"), env("ASC_KEY_ID")
    if not (p8 and iss and kid):
        return NEED, "缺 ASC_KEY_PATH / ASC_ISSUER_ID / ASC_KEY_ID", \
            "仅当你有自己的 App：ASC → 用户和访问 → 密钥 → App Store Connect API"
    try:
        import jwt  # noqa  需要 pip install pyjwt
    except ImportError:
        return NEED, "缺 pyjwt（只有这条链路要第三方库）", \
            "python3 -m venv .venv && .venv/bin/pip install pyjwt，之后用 .venv/bin/python 跑"
    path = Path(p8)
    if not path.is_absolute():
        path = HERE / p8
    if not path.exists():
        return BAD, f"找不到私钥 {path}", "把 AuthKey_XXX.p8 放到本项目目录，路径写对"
    token = jwt.encode({"iss": iss, "iat": int(time.time()), "exp": int(time.time()) + 900,
                        "aud": "appstoreconnect-v1"}, path.read_text(),
                       algorithm="ES256", headers={"kid": kid})
    st, tx = _open("https://api.appstoreconnect.apple.com/v1/apps",
                   headers={"Authorization": "Bearer " + token})
    if st == 401:
        return BAD, "401（JWT 无效）", "核对 Issuer ID 与 Key ID 是否配对；私钥是否被改过"
    if st != 200:
        return BAD, f"HTTP {st}", "同上"
    return OK, f"JWT 通过，可见 {len(json.loads(tx).get('data', []))} 个 App", \
        "可以查自己的 customerReviews"


def check_gplay():
    return NEED, "官方没有评价 API", "Play Console → 评价 → 导出 CSV，再 collect.py csv --path"


CHECKS = {"hn": ("Hacker News", check_hn), "se": ("Stack Exchange", check_se),
          "github": ("GitHub", check_github), "reddit": ("Reddit", check_reddit),
          "appstore": ("App Store", check_appstore), "steam": ("Steam", check_steam),
          "asc": ("App Store Connect", check_asc), "trustpilot": ("Trustpilot", check_trustpilot),
          "gplay": ("Google Play", check_gplay)}


def main():
    used = load_dotenv()
    only = sys.argv[1].lower() if len(sys.argv) > 1 else None
    print(f".env {'已读取' if used else '不存在（只用系统环境变量）'}")
    print(f"Python {sys.version.split()[0]}｜本脚本零依赖，不需要 pip install\n")
    print(f"{'源':<20}{'状态':<12}说明")
    print("-" * 78)
    good = 0
    for k, (name, fn) in CHECKS.items():
        if only and only not in k:
            continue
        try:
            st, detail, fix = fn()
        except Exception as e:
            st, detail, fix = BAD, f"{type(e).__name__}: {str(e)[:60]}", "网络不通或超时，换网络再试"
        if st == OK:
            good += 1
        print(f"{name:<20}{st:<12}{detail}")
        if st != OK:
            print(f"{'':<32}↳ {fix}")
    print("-" * 78)
    print(f"可用 {good} 把。接着跑：python3 collect.py doctor")


if __name__ == "__main__":
    main()
