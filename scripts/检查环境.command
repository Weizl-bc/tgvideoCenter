#!/bin/zsh
set -euo pipefail
project="${0:A:h:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
python="$project/code/backend/.venv/bin/python"
if [[ ! -x "$python" ]]; then
  print -u2 "请先运行准备环境.command。"
  exit 1
fi
cd "$project/code/backend"
exec "$python" -B -m localmedia.maintenance diagnose
