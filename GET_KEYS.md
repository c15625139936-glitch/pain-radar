# 拿钥匙：逐平台实操（可直接复制）

## 先讲清："免 key" 到底免的是什么

**key（API key / token）= 一张实名会员卡。** 平台靠它做三件事：
① 知道你是谁（出事能找到人）；② 给你单独记账（额度、计费）；③ 需要时封你。

**"免 key" = 这张卡不要了，走匿名通道。** 平台改用 **IP 地址** 当身份：
一个 IP 每小时能拉多少次，超了就 429（限流）或直接 403。

所以"免 key"不是"没限制"，而是 **"限制从'你是谁'变成了'你从哪来'"**。这带来两个后果：

| | 有 key | 免 key |
|---|---|---|
| 额度按谁算 | 账号 | **IP**（换网络=换额度） |
| 会不会静默失效 | 报 401，很清楚 | **可能直接返回空数据，不报错** |
| 要不要注册 | 要 | 不要 |
| 适合谁 | 长期跑、量大 | 试水、小样本、一次跑完 |

**怎么操作？三步，全在终端：**

1. **不用注册任何东西** —— 免 key 的源没有"申请"这一步，你只需要发一个 HTTP 请求。
2. **用 `curl` 先看一眼原始返回**（下面第 2 步给了三条命令），确认拿到的真是数据。
3. **交给 `collect.py` 入库** —— `python3 collect.py hn --query "xxx" --n 60`。

> 我沙箱里实测：HN 免 key 拉到 `nbHits=709186`、StackExchange 无 key 剩 299 次/天、
> App Store 免 key 每页 50 条 —— **三个都是零申请直接可用**。

---

> 目标：把 9 个平台一次性验证完，能用的一把钥匙都不漏，拿不到的给你替代方案。
> 全程在**你的 Mac** 上做（终端 = zsh）。预计耗时：**25 分钟**，其中 8 分钟是真的要申请。

---

## 第 0 步：搭工位（**不需要 pip，不需要 venv**）

```bash
mkdir -p ~/痛点雷达
tar -xzf ~/Downloads/pain_radar_toolkit.tar.gz -C ~/痛点雷达
cd ~/痛点雷达
cp .env.example .env
ls
```

期望看到：`collect.py  pain_radar.py  verify_keys.py  .env  GET_KEYS.md`

> **为什么不用 pip**：`collect.py` / `pain_radar.py` / `verify_keys.py` 三个脚本已全部改成
> **只用 Python 自带库**（`urllib` + `sqlite3` + `re`），你 Mac 上被 PEP 668 锁住的
> Homebrew Python 直接跑就行。唯一例外是 App Store Connect 那条路要 `pyjwt`，
> 但你没有自己的上架 App 就永远用不到它。

---

## 第 1 步：先跑一次体检（30 秒，不改一行代码）

```bash
cd ~/痛点雷达 && python3 verify_keys.py
```

你会看到类似这样（**这是我在沙箱里实跑的真实输出**）：

```
Hacker News         ✅ 可用        免 key。返回 nbHits=709174
Stack Exchange      ✅ 可用        无 key（300/天），剩余 299 次
GitHub              ✅ 可用        无 token，搜索额度 10/10（10 次/分钟）
Reddit              🔒 待申请       缺 REDDIT_ID / REDDIT_SECRET
App Store           ✅ 可用        免 key。微信 iOS 第 1 页取到 50 条
Steam               ❌ 不对        ReadTimeout...
App Store Connect   🔒 待申请       缺 ASC_KEY_PATH / ASC_ISSUER_ID / ASC_KEY_ID
Trustpilot          ❌ 不对        403 Cloudflare
Google Play         🔒 待申请       官方没有评价 API
```

**先跑这一步的意义**：你的 Mac 在国内网络下，Steam/Trustpilot 的结果会跟沙箱不一样——
**先知道谁通，再决定要不要花时间申请。** 别上来就注册六个账号。

---

## 第 2 步：HN + App Store + Steam —— **零申请，直接能用**

这三个**没有任何钥匙**，直接验证：

```bash
# HN：搜 100 条关于 ai music 的评论
curl -s "https://hn.algolia.com/api/v1/search?query=ai+music&tags=comment&hitsPerPage=2" \
  | python3 -m json.tool | head -20

# App Store：微信 iOS 最新一页评价（50 条）
curl -s "https://itunes.apple.com/cn/rss/customerreviews/page=1/id=414478124/sortBy=mostRecent/json" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print('条数:', len(d['feed'].get('entry',[])))"

# Steam：先看能不能拿到 JSON（Mac 上大概率可以）
curl -s "https://store.steampowered.com/appreviews/413150?json=1&num_per_page=3&language=all" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print('总评价:', d['query_summary']['total_reviews'])"
```

- Steam 报 `Welcome to Steam` / 非 JSON → 说明撞年龄门或地域限制，**先浏览器打开一次该商店页**，再重试。
- Steam 换成你想查的游戏时，`413150` 换成 `store.steampowered.com/app/<这个数字>/`。

---

## 第 3 步：Stack Exchange（**建议申请**，300/天 → 1万/天）

### 申请（3 分钟）
1. 打开 **https://stackapps.com/apps/oauth/register**
2. 用你的 Stack Overflow 账号登录（没有就现场注册一个，免费）
3. 填表：

| 字段 | 填什么 |
|---|---|
| Application Name | `pain-radar` |
| Description | `personal research tool` |
| OAuth Domain | 留空 / `localhost` |
| Application Website | 留空 |
| Stack Apps Post | **Optional，可留空** |

4. 提交后进入应用详情页，页面上有一行 **Key**（约 20 位字母数字），**这就是你要的**。

### 填进去 + 验证
```bash
cd ~/痛点雷达
echo 'SE_KEY=你的key' >> .env

python3 verify_keys.py se
# 期望：✅ 可用  有 key（1万/天），剩余 9997 次
```

> **注意**：SE 的响应是 gzip，`requests` 会自动解，`curl` 要加 `--compressed`，否则你看到的是乱码。

---

## 第 4 步：GitHub（**建议申请**，10 次/分 → 30 次/分）

### 申请（3 分钟）
1. 打开 **https://github.com/settings/tokens** → 右上 `Generate new token` → 选 **Fine-grained tokens**
2. 填：
   - Token name: `pain-radar`
   - Expiration: `90 days`（够用了，到期再换）
   - Repository access: **Public repositories (read-only)** ← 只勾这个
   - Permissions: 什么都不用勾（读公开 issue 不需要额外权限）
3. 生成后**立刻复制**（只显示一次），形如 `github_pat_11ABC...`

### 填进去 + 验证
```bash
cd ~/痛点雷达
echo 'GITHUB_TOKEN=github_pat_你的token' >> .env

python3 verify_keys.py github
# 期望：✅ 可用  token 已生效，搜索额度 30/30（30 次/分钟）
```

> 顺手提一句：**搜索 API 有 1000 条上限**，翻不过去。想深挖某个仓库时改用
> `https://api.github.com/repos/owner/name/issues?state=all&per_page=100`（走核心限额 5000/小时）。

---

## 第 5 步：Reddit（**唯一必须自己动手的一步**，5 分钟）

匿名 `.json` 现在基本 403，必须建应用。

### 申请
1. 打开 **https://www.reddit.com/prefs/apps**（需先登录 Reddit）
2. 滑到底，点 **`are you a developer? create an app...`**
3. 表单（**四个格子，只有类型最关键**）：

| 字段 | 填什么 |
|---|---|
| name | `pain-radar` |
| **type** | **选 `script`** ← 选错这个，后面必然 401 |
| description | 随便 |
| about url | 留空 |
| redirect uri | `http://localhost:8080`（**必填，不填不给提交**） |

4. 点 `create app`。回到应用列表，你会看到一个小方块：

```
pain-radar
script
personal use script          ← 这行小字的位置是 client_id（约 14 位，如 pXaBcD1eFgH2iJ）
<secret>                     ← 这行是 secret（约 25 位）
```

**认位置的口诀**：`client_id` 在应用名**正下方**、字很小；`secret` 在 `edit` 按钮**上方**一行。

### 填进去 + 验证
```bash
cd ~/痛点雷达
cat >> .env <<'EOF'
REDDIT_ID=你的client_id
REDDIT_SECRET=你的secret
EOF

python3 verify_keys.py reddit
# 期望：✅ 可用  token 已生效（有效期 86400s），实测取到 1 条
```

### 手动版（想先看一眼原始响应）
```bash
curl -s -X POST https://www.reddit.com/api/v1/access_token \
  -u "$REDDIT_ID:$REDDIT_SECRET" \
  -d grant_type=client_credentials \
  -A "pain-radar/0.2 by u/你的reddit用户名" | python3 -m json.tool
```

> **三个必踩的坑**：① 类型必须是 `script`；② 必须带自定义 User-Agent（否则 429）；
> ③ 单次 `limit` 上限 100，`after` 是游标不是页码。

---

## 第 6 步：App Store Connect（**只有"你自己的 App"才需要**）

如果你的 App 还没上架，**跳过这一步**——第 2 步的免费 RSS 已经够用。

### 申请（必须有付费开发者账号）
1. `App Store Connect` → 右上 **用户和访问** → 左侧 **密钥** → **App Store Connect API**
2. 点 `+` 生成密钥：名字填 `pain-radar`，权限选 **App Manager**
3. 生成后：
   - **Issuer ID**（页面顶部，一串 UUID）
   - **Key ID**（列表里那一列，10 位）
   - **下载 `.p8` 文件**（**只能下一次**，丢了只能重新生成）
4. 把文件放到 `~/痛点雷达/`，改名成 `AuthKey.p8`（省得路径带空格）

### 填进去 + 验证
```bash
cd ~/痛点雷达
cat >> .env <<'EOF'
ASC_KEY_PATH=AuthKey.p8
ASC_ISSUER_ID=你的issuer-id
ASC_KEY_ID=你的key-id
EOF

python3 verify_keys.py asc
# 期望：✅ 可用  JWT 通过，可见 N 个 App
```

> JWT 有效期最长 20 分钟，脚本里每次现签 15 分钟的，所以别自己缓存到文件里。

---

## 第 7 步：Google Play（**没有 API，只能导 CSV**，2 分钟）

官方从来没开放过评价 API（旧的 androidpublisher reviews 已下线）。

1. `Play Console` → 左侧 **评价**（Ratings/Reviews）
2. 右上 **导出** → 选 CSV → 下载
3. 扔进采集器：

```bash
cd ~/痛点雷达
python3 collect.py csv --path ~/Downloads/reviews.csv
```

> 没有自己的 App 想看竞品？用 `google-play-scraper`（`pip install google-play-scraper`），
> 属于灰区、随页面改版会挂，**只做小规模研究**。

---

## 第 8 步：Trustpilot / G2 / Capterra（**别申请了，没有门**）

| 平台 | 真实情况 |
|---|---|
| Trustpilot | 只有 Business API，**必须你是该 business 的 owner**；别人的页面 Cloudflare 403 |
| G2 | partner-only，不对外 |
| Capterra | Gartner 的 vendor API，需商务合作 |

**三条路，按性价比排**：

1. **手抄 50 条**（30 分钟）——小样本本来就够用，`collect.py csv` 直接吃
2. **Apify / Bright Data 的现成 actor**（约 $1.5–6 / 1000 条）
3. **Reviews.ai 这类聚合平台**（CSV/JSON 导出，覆盖 60+ 源，付费）

---

## 第 9 步：豆瓣（现状：基本关闭）

页面会 302 到 `sec.douban.com` 反爬。**手抄短评 + csv 入库**，别折腾。

---

## 第 10 步：填完所有钥匙，跑最终确认

```bash
cd ~/痛点雷达
python3 verify_keys.py        # 看几把 ✅
python3 collect.py doctor     # 看采集器自己的判断

# 真跑一次（三个源混采，验证幂等）
python3 collect.py hn --query "suno ai music" --n 60
python3 collect.py appstore --app 414478124 --cc cn --pages 2
python3 collect.py hn --query "suno ai music" --n 60     # 再跑一次：应显示"去重跳过 60"

python3 pain_radar.py report --out out_check
```

**第二次跑"去重跳过 60"** 就说明幂等入库生效了——这是整条流水线最容易被忽略、
但最值钱的一环：**抓十次和抓一次，库里还是那 60 条。**

---

## .env 长这样（最终形态）

```ini
# ~/痛点雷达/.env   —— 不要提交到 git
SE_KEY=xxxxxx
GITHUB_TOKEN=github_pat_xxxxxx
REDDIT_ID=xxxxxx
REDDIT_SECRET=xxxxxx
# 仅有自己 App 时才需要
# ASC_KEY_PATH=AuthKey.p8
# ASC_ISSUER_ID=xxxxxx
# ASC_KEY_ID=xxxxxx
```

`collect.py` 和 `verify_keys.py` 都会自动读这个文件（零依赖解析），不用 `source`。

---

## 拿不到时的降级表（别卡住）

| 缺什么 | 影响 | 降级方案 |
|---|---|---|
| SE_KEY | 300/天 → 只剩 300 次 | 够用；先跑，真不够再申 |
| GITHUB_TOKEN | 10 次/分 | 一次 `--n 100` 就够，别连跑 |
| Reddit 凭证 | **抓不了 Reddit** | HN 里搜 `site:reddit.com` 的转载；或手抄 |
| Steam 通不了 | 抓不了 Steam | 浏览器复制评论 → csv |
| ASC | 只能看免费 RSS 500 条 | 够用，除非你要全量历史 |

---

## 一句话总结

**真正要申请只有 3 把：SE key（3 分钟）、GitHub token（3 分钟）、Reddit script app（5 分钟）。**
其余 4 个免 key 直接用，2 个根本没有 API（改 CSV）。
`verify_keys.py` 是唯一入口——**先跑它，再决定花时间在哪。**

---

## 附：在 Mac 上会撞的三个坑（你刚撞过的那几个）

### 坑 1 · `error: externally-managed-environment`

Homebrew 的 Python 3.12+ 遵守 PEP 668，**禁止 `pip install` 往系统环境装包**。
三种解法（按推荐度）：

```bash
# 解法 A（推荐，且现在根本不需要了）：脚本零依赖，跳过安装
python3 verify_keys.py

# 解法 B：真要装包，用 venv
python3 -m venv .venv && .venv/bin/pip install requests pyjwt
.venv/bin/python verify_keys.py

# 解法 C：只在必要时强装（会污染 Homebrew 环境，不推荐）
python3 -m pip install --user --break-system-packages requests
```

### 坑 2 · 解压后文件名变成 `?????????.md`

Linux 打的 zip，中文名在 macOS 的 `unzip`（Info-ZIP）下会乱码。
**现在工具包已改用 `tar.gz` + 全 ASCII 文件名，不会再出现。**
如果之前已经解压出乱码文件，删掉重来即可：

```bash
rm -rf ~/痛点雷达 && mkdir -p ~/痛点雷达
tar -xzf ~/Downloads/pain_radar_toolkit.tar.gz -C ~/痛点雷达
```

### 坑 3 · `ls: #: No such file or directory`

zsh 交互模式**默认不开注释**，所以 `ls   # 期望：...` 里的 `#` 会被当成文件名参数。
**把注释单独放一行，或者干脆别在命令后面写 `#`。**

```bash
ls              # ✅ 这样写
# ls 期望：xxx  ❌ 这样写会报错
```

### 坑 4（隐藏的）· Apple 随机返回空 feed（已实测）

App Store 的 RSS **不报错，直接给你一个空 `feed`**。我做过对照实验：同一个 URL 连打三次，
分别返回 `0 / 50 / 50` 条 —— **是随机限流，不是接口关停，也不是你这个 App 没评论。**

所以现在脚本里内置了重试：
- `verify_keys.py` 连试 3 次（间隔 4s）
- `collect.py appstore` 连试 4 次（4s → 8s → 12s 退避）

**中一次就够了。** 连续 4 次全空才算失败，此时隔十几分钟再跑。
