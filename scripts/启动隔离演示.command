#!/bin/zsh
set -euo pipefail

project_dir="${0:A:h:h}"
python="$project_dir/code/backend/.venv/bin/python"
if [[ ! -x "$python" ]]; then
  print -u2 "未找到新站后端虚拟环境，请先准备 code/backend/.venv。"
  exit 1
fi

# 清空子进程环境，避免继承真实站点路径、代理和凭据。
exec /usr/bin/env -i PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" \
  HOME="/private/tmp" TMPDIR="/private/tmp" LANG="en_US.UTF-8" \
  "$python" -I -B "$project_dir/code/backend/demo_server.py" "$@"
