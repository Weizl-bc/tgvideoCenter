#!/bin/zsh
set -euo pipefail
project="${0:A:h:h}"
python="$project/code/backend/.venv/bin/python"
if [[ ! -x "$python" ]]; then
  print -u2 "请先运行准备环境.command。"
  exit 1
fi
cd "$project/code/backend"
"$python" -B -m localmedia.maintenance prune
read -r "answer?仅删除超过 2 GiB 上限的本站缩略图，输入 YES 确认："
if [[ "$answer" == "YES" ]]; then
  "$python" -B -m localmedia.maintenance prune --confirm
else
  print "未删除缓存。"
fi
