# 差评数据源 API 接入指南

> 配套脚本：`collect.py`（零依赖，只用标准库）（八个适配器 + `doctor` 自检）
> 统一输出：`radar.db` 里的 `items` 表（source / title / text / rating / url）
> 通用原则：**先跑 doctor 看谁通，再决定今天采哪几个源。**

---

## 0. 先看结论：七个源的体检结果（在你机器上重跑 `doctor` 会更新）

| 源 | 免 key | 沙箱实测 | 说明 |
|---|---|---|---|
| Hacker News (Algolia) | ✅ | ✅ 200 | 最稳，几乎不会挂 |
| App Store（iTunes RSS） | ✅ | ✅ 200，50 条/页 | 目前还能用，但官方已宣布废弃 |
| Stack Exchange 2.3 | ✅ | ✅ 200 | 无 key 300 次/天 |
| GitHub Search | 可选 | ✅ 200（本沙箱返回 0 条） | 数据中心 IP 的搜索索引可能降级，本机正常 |
| Steam appreviews | ✅ | ❌ 返回 HTML | 被地域/年龄门拦，本机一般可通 |
| Reddit OAuth | ❌ | 🔒 缺凭证 | 匿名 `.json` 已被大面积拦 |
| Trustpilot 公开页 | ❌ | 🔒 403 | Cloudflare，无公开 API |

**规律**：**免 key 的公开 JSON 端点最可靠；需要 OAuth 的最容易被拦；需要浏览器指纹的（Trustpilot/G2/豆瓣）基本别指望。**

---

## 1. Hacker News（Algolia）

**认证**：无。**申请**：不用申请。

```
GET https://hn.algolia.com/api/v1/search
    ?query=ai+music
    &tags=comment          # comment / story / ask_hn / show_hn / poll / front_page / author_xxx
    &numericFilters=created_at_i>1730000000
    &page=0
    &hitsPerPage=100       # 上限 100
```

- **另一个端点**：`/api/v1/search_by_date`（按时间排，适合"最近一周有什么抱怨"）
- **限额**：官方说明约 **10,000 请求/小时/IP**
- **坑**：
  - `comment_text` 里带 HTML 与 `&#x27;` 实体 → 必须 `html.unescape` + 去标签
  - 只有"点过赞/有关注度"的内容才进索引，冷门帖搜不到
  - **它返回的英文评论经常没有句号分段**，切句要按 `.` + 空格切，否则整段变成一句
- **信号特征**：**话题热，痛点亮**。适合发现"大家在吵什么"，不适合量化"缺什么功能"。

---

## 2. Reddit（必须走 OAuth2）

**匿名 `.json` 现在基本不通**（403/429），必须建应用。

### 申请（2 分钟）
1. 打开 `https://www.reddit.com/prefs/apps` → `create another app...`
2. 类型选 **script**
3. redirect uri 填 `http://localhost:8080`
4. 拿到两串：
   - `client_id`：应用名正下方那串短字符
   - `secret`

### 调用
```bash
# 换 token（client_credentials，只对 script 类型有效）
curl -X POST https://www.reddit.com/api/v1/access_token \
  -u "$REDDIT_ID:$REDDIT_SECRET" \
  -d grant_type=client_credentials \
  -A "pain-radar/0.2 by u/yourname"
# → {"access_token":"...","expires_in":86400}
```
```
GET https://oauth.reddit.com/r/SunoAI/top?t=year&limit=100&after=<游标>
Authorization: Bearer <token>
```

- **限额**：OAuth 免费档 **100 QPM**（每 client_id），响应头有 `X-Ratelimit-Used/Remaining/Reset`
- **坑**：
  - **必须带唯一 User-Agent**，否则直接 429
  - `after` 是游标，不是页码
  - 单次 `limit` 上限 100，深翻页会漏（Reddit 本身限制）
- **合规**：Reddit API Terms 禁止大规模商用抓取；用户内容版权归用户；**只做小规模研究可以，做产品要谈授权**。

---

## 3. Stack Exchange（技术型痛点最密集）

**认证**：key 可选。**申请**：`https://stackapps.com` → register an app。

```
GET https://api.stackexchange.com/2.3/search/advanced
    ?order=desc&sort=relevance
    &q=request+timeout
    &site=stackoverflow        # 或 serverfault / superuser / askubuntu
    &pagesize=100              # 上限 100
    &filter=withbody           # 不带 body 就只有标题
```

- **限额**：**无 key 300 次/天/IP；有 key 10,000 次/天**
- **坑**：
  - 响应是 **gzip**，`requests` 默认会解，`curl` 要加 `--compressed`
  - 返回里有 `backoff` 字段 → **必须按它给的秒数停**，否则触发 `throttle_violation`
  - 返回 `quota_remaining`，自己记账
- **信号特征**：**"我照着文档做，但它报错了"** —— 这是最精确的技术痛点，因为提问者已经把上下文写清了。

---

## 4. GitHub（Issue = 用户投诉的富矿）

**认证**：token 强烈建议（未认证搜索 10 次/分钟，认证 30 次/分钟）。

### 申请
`https://github.com/settings/tokens` → Fine-grained token → 只勾 **Public repositories (read)** 即可。

```
GET https://api.github.com/search/issues
    ?q=repo:openai/whisper+is:issue+label:bug+-label:duplicate
    &per_page=100&sort=created&order=desc
Accept: application/vnd.github+json
Authorization: Bearer <token>
```

- **限额**：搜索 API **未认证 10/min、认证 30/min**；结果最多 **1000 条**（翻不过去）
- **另一条路（更省额度）**：`/repos/{owner}/{repo}/issues?state=all&per_page=100`，走核心限额（认证 **5000/h**）
- **坑**：
  - Issue body 是 Markdown，混着模板（"Describe the bug / To Reproduce"）→ 要切掉模板段
  - 大量 bot 自动开单、重复单 → 加 `-label:duplicate -author:app/dependabot`
  - PR 也会混进 `/issues`（加 `is:issue` 排除）
- **信号特征**：**愿意写 issue 的人是重度用户**，他们的抱怨价值最高——**但也最不代表大众**（这是幸存者偏差的典型样本）。

---

## 5. App Store（两条路，先走免费的）

### 路线 A：iTunes customerreviews RSS（免 key，最快）
```
https://itunes.apple.com/{cc}/rss/customerreviews/page={1..10}/id={appid}/sortBy=mostRecent/json
```
- **每页最多 50 条，最多 10 页 = 单国 500 条**
- 字段：`feed.entry[].content.label`（正文）、`im:rating.label`（星级）、`title.label`
- **坑**：
  - **Apple 已宣布废弃该 RSS 体系**（目前仍能返回，但不保证长期）
  - 有的 app 返回空 `feed`（评价少或被限）
  - 只给"最新"，**没有历史区间查询**
  - `cc` 换国家可拿到不同语种评价（做跨境选品时很有用）

### 路线 B：App Store Connect API（自己的 App，正式口径）
1. `App Store Connect → 用户和访问 → 密钥 → App Store Connect API` 生成 **.p8 私钥**
2. 记下 **Issuer ID**、**Key ID**（私钥只能下载一次）
3. 用 ES256 签 JWT（`iss`/`kid`/`iat`/`exp`≤20min/`aud=appstoreconnect-v1`）
4. 调：
```
GET https://api.appstoreconnect.apple.com/v1/apps/{appId}/customerReviews
Authorization: Bearer <JWT>
```
- 还有 `customerReviewSummaries`（AI 摘要），适合快速看主题
- **坑**：JWT 过期极快（建议 15 分钟）；key 需要 **Admin/App Manager** 角色才能建
- **合规**：只能看**你自己**的 App，这是硬边界。

---

## 6. Google Play（**没有公开评价 API**，别找了）

- 旧的 `androidpublisher` 里的 reviews 资源早已下线，现在 Play Console 有评价，但**没有对外 API**
- 三条替代：
  1. **Play Console → 评价 → 导出 CSV**（自己的 App，官方唯一合规路径）
  2. `pip install google-play-scraper`（非官方，抓商店页面，**灰区**，会随页面改版失效）
  3. 第三方（AppFollow / Sensor Tower / AppTweak）

> 这是最容易浪费时间的一格：**先确认"官方到底有没有"，再动手。**

---

## 7. Steam（免 key，但要看得到商店）

```
GET https://store.steampowered.com/appreviews/{appid}?json=1
    &cursor=*                # 首次传 *，之后用返回的 cursor
    &num_per_page=100
    &language=all
    &purchase_type=all       # all / steam（只算 Steam 购买）
    &filter=recent           # recent / updated / all
```

- 返回 `reviews[]`（`review` 正文、`voted_up` 好评与否、`timestamp`）+ `query_summary`（总数/好评数）
- **坑**：
  - **年龄门**（成人内容 App）要求 `birthtime` cookie，否则跳转
  - 部分地区/机房 IP 直接返回商店首页 HTML（沙箱实测就是这种）
  - `cursor` 是 base64 串，跨请求必须**原样传回**
- **合规**：公开端点，限速 ≤1 req/s

---

## 8. Trustpilot / G2 / Capterra（**没有可用的公开评论 API**）

| 平台 | 官方 API | 现实 |
|---|---|---|
| Trustpilot | 有 **Business API**，但需 API key + 你必须是该 business 的 owner | 别人的站看不了；公开页 Cloudflare 403 |
| G2 | **partner-only**，不对外 | 403 |
| Capterra | Gartner Digital Markets 的 vendor API，需商务合作 | 无公开入口 |

**三条替代（按推荐度）**：
1. **手动导出**：小样本（50–100 条）完全够用，30 分钟能复制完——**比破解 Cloudflare 便宜**
2. **第三方聚合**：Reviews.ai 这类声称覆盖 60+ 源（Amazon/G2/Trustpilot/App Store 等），有 CSV/JSON 导出与 API
3. **Apify / Bright Data 的 actor**：按条计费（约 $1.5–6 / 1000 条），**数据他们抓、责任你担**

> **一句话**：B 端差评的金矿确实在 G2/Capterra，但**金矿的门是商务合作，不是 API key**。

---

## 9. 豆瓣（现状：基本关闭）

- API v2 多数端点需要 `apikey`，且新申请通道长期不开放
- 公开页现在会 **302 跳转到 sec.douban.com**（反爬验证）
- **替代**：手动复制短评；或用第三方（新榜/蝉妈妈类工具，均需付费）

---

## 10. CSV（万能兜底，也是唯一 100% 合规的路）

任何渠道只要能导出成表格，就进这条路。

```csv
source,text,rating,url,title
小红书手动导出,用了两天就卡死，客服也不回,1,,
```

```bash
python3 collect.py csv --path my_reviews.csv
```

---

## 11. 通用工作流：为什么这八个源能拼成一套

因为它们只要符合三个"不变"，就能进同一条流水线：

| 不变 | 具体做法 | 代码位置 |
|---|---|---|
| **统一 schema** | 一切源都压成 `source/title/text/rating/url` 五个字段 | `mk()` |
| **幂等入库** | `id = sha1(source + 归一化文本)`，抓十次只存一次 | `save()` |
| **礼貌访问** | 每源一个令牌桶 + 指数退避 + 读 `Retry-After` | `Limiter` / `get_json()` |

**四层架构：**

```
[1 适配器层]  8 个源 → 各自的认证/翻页/字段差异
      ↓ 全部产出 mk() 的统一对象
[2 净化层]    html.unescape → 去标签 → 压空白 → 长度/空值过滤
      ↓
[3 存储层]    SQLite + 内容哈希幂等（items 表）
      ↓
[4 分析层]    pain_radar.py：抽句 → 聚类 → 打分 → 报告
```

**关键设计**：采集器与分析器**不互相依赖**，只通过 `radar.db` 交接。
→ 加一个新源，只写一个 `a_xxx()` 函数；**分析层一行都不用改**。

---

## 12. 限额与礼貌（一张表，照这个设 qps）

| 源 | 官方限额 | 代码里设的 qps | 备注 |
|---|---|---|---|
| HN | ~10,000/h | 1.0 | 其实很宽松 |
| StackExchange | 300/天（无 key） | 1.0 | 看 `backoff` 字段 |
| GitHub | 10 或 30/min | 0.2 | 慢就是快 |
| App Store RSS | 未公开 | 1.0 | 10 页就够 |
| Steam | 未公开 | 0.7 | 别并发 |
| Reddit | 100 QPM | 1.0 | 必带 UA |
| Trustpilot | 无公开 | 0.5 | 被 403 就停，别硬刚 |

> **回扣之前那条**："一个 JSON 请求不贵，但一千个人每秒拉一次就是 DoS"。
> **你的采集器要有上限、要退避、要缓存——否则你就是那个"正常用户造成的 DoS"。**

---

## 13. 合规红线（每次跑之前默念）

1. 只采**公开可访问**的内容，不绕登录/验证码/反爬。
2. 电商评价走**商家后台导出**或官方授权 API。
3. 入库前脱敏：手机号、订单号、地址一律去掉。
4. 抓取频率 ≤ 官方限额，遵守 `robots.txt`。
5. **不转售原始数据**——自己研究可以，做成产品卖数据要另谈授权。
