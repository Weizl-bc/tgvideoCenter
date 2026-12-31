#!/bin/zsh
set -euo pipefail
project="${0:A:h:h}"
python="$project/code/backend/.venv/bin/python"
if [[ ! -x "$python" ]]; then
  print -u2 "请先运行准备环境.command 并启动视频站。"
  exit 1
fi
cd "$project/code/backend"
exec "$python" -B -m localmedia.maintenance scan "$@"
