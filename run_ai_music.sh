#!/usr/bin/env bash
# AI 音乐差评雷达 · 一键跑
# 用法：  bash run_ai_music.sh
# 前置：  同目录有 collect.py / pain_radar.py / taxonomy_music.json / manual_ai_music.csv
#         可选：.env 里填好 SE_KEY / GITHUB_TOKEN（没有也能跑）
#         可选：终端需要代理时先 proxyon

set -u
cd "$(dirname "$0")"

echo "=================================================="
echo " AI 音乐差评雷达：多源采集 → 交叉验证 → 报告"
echo "=================================================="
echo

echo "[1/5] Hacker News（免 key）"
python3 collect.py hn --query "suno ai music" --n 60
python3 collect.py hn --query "udio ai music"  --n 40
python3 collect.py hn --query "ai music generation quality" --n 40
echo

echo "[2/5] App Store（免 key，Apple 会随机限流，脚本自动重试）"
python3 collect.py appstore --app 6480136315 --cc us --pages 2 --n 100   # Suno
python3 collect.py appstore --app 6511211165 --cc us --pages 2 --n 100   # Udio
echo

echo "[3/5] Stack Exchange（技术型痛点）"
python3 collect.py se --site stackoverflow --query "ai music generation" --n 30
python3 collect.py se --site stackoverflow --query "audio generation model" --n 30
echo

echo "[4/5] GitHub Issues（重度用户的报错）"
python3 collect.py github --q "repo:facebookresearch/audiocraft is:issue" --n 40
python3 collect.py github --q "repo:fishaudio/fish-speech is:issue" --n 40
echo

echo "[5/5] 分析（含领域词表 + 单源降级）"
python3 pain_radar.py report --tax taxonomy_music.json --out out_ai_music
echo

echo "完成。看这两个："
echo "  out_ai_music/痛点雷达报告.md"
echo "  out_ai_music/需求簇.csv"
echo
echo "记两条纪律："
echo "  1) 只有『≥2 源』的簇才算真需求（1 源已被封顶到 C）"
echo "  2) 『其他』簇 > 20% → 说明词表不合身，改 taxonomy_music.json 再跑"
echo "  3) 自动源只给线索；把 manual_ai_music.csv 填上真实原话，才能把簇抬到 B 以上"
echo
echo "下一步：编辑 manual_ai_music.csv（删掉示例行，粘 15~20 条真实差评），然后："
echo "  python3 collect.py csv --path manual_ai_music.csv"
echo "  python3 pain_radar.py report --tax taxonomy_music.json --out out_ai_music"
