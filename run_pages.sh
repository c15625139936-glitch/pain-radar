#!/usr/bin/env bash
# 用法：python3 复制的整页文本存进 pages/，文件名 平台_痛点.txt，然后 bash run_pages.sh
# 命名：rd/xhs/dy + half/credit/daw，如 rd_half.txt、xhs_credit.txt、dy_daw2.txt
set -u
cd "$(dirname "$0")"
export RADAR_DB="${RADAR_DB:-$PWD/决策.db}"

title_of() { case "$1" in
  half)   echo "后段崩（越后越糊）";; credit) echo "抽卡额度成本";;
  daw)    echo "导出与DAW衔接";;     *) echo "";; esac; }

must_of() { case "$1" in
  rd)  echo "cancel,refund,switched,gave up,not renewing,not worth,unsubscribed,done with,quit";;
  xhs) echo "退了,退款,退订,弃了,换回,不做了,不续,卸载,不值,放弃,白充,白花";;
  dy)  echo "白花钱,白花,不续,改用,卸载,退了,退款,退订,弃了,不值,放弃,白充";;
  *)   echo "";; esac; }

source_of() { case "$1" in rd) echo "reddit";; xhs) echo "小红书";; dy) echo "抖音评论";; *) echo "";; esac; }

shopt -s nullglob
files=(pages/*.txt)
if [ ${#files[@]} -eq 0 ]; then echo "pages/ 里还没有 txt。"; exit 1; fi

for f in "${files[@]}"; do
  name=$(basename "$f" .txt)
  plat=${name%%_*}
  rest=${name#*_}
  pain=${rest%%_*}
  pain=${pain%%[0-9]*}
  site=$(source_of "$plat"); ttl=$(title_of "$pain"); must=$(must_of "$plat")
  if [ -z "$site" ] || [ -z "$ttl" ]; then
    echo "[跳过] $(basename "$f") —— 文件名要写成 平台_痛点.txt（rd/xhs/dy + half/credit/daw）"; continue
  fi
  python3 collect.py txt --path "$f" --site "$site" --title "$ttl" --must "$must" 2>&1 | head -1
done

echo "--- 汇总 ---"
python3 pain_radar.py report --tax taxonomy_music.json --out out_决策 | tail -12
echo "--- 抽出的原句（按簇） ---"
python3 - <<'PY'
import sqlite3, collections, os
con=sqlite3.connect(os.environ.get("RADAR_DB","决策.db"))
d=collections.defaultdict(list)
for s,t,x in con.execute("select source,title,text from items order by title"):
    d[(t or "未标注")].append((s,x))
for k,v in sorted(d.items(), key=lambda kv:-len(kv[1])):
    print(f"\n【{k}】{len(v)} 条 / {len(set(s for s,_ in v))} 源")
    for s,x in v[:6]:
        print(f"  - [{s}] {x[:90]}")
PY
