#!/bin/zsh
set -euo pipefail
project="${0:A:h:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
export PYTHONDONTWRITEBYTECODE=1 PIP_CONFIG_FILE=/dev/null
export PIP_CACHE_DIR="$project/code/backend/.pip-cache"
export npm_config_cache="$project/code/front/.npm-cache"
export npm_config_logs_dir="$project/code/front/.npm-logs"
export npm_config_update_notifier=false
python_path=""
for candidate in python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    python_path="$(command -v "$candidate")"
    break
  fi
done
if [[ -z "$python_path" ]] || ! command -v npm >/dev/null 2>&1; then
  print -u2 "需要 Python 3.11 以上和 Node.js 20.19 以上。"
  exit 1
fi
if [[ ! -x "$project/code/backend/.venv/bin/python" ]]; then
  "$python_path" -m venv "$project/code/backend/.venv"
fi
"$project/code/backend/.venv/bin/python" -m pip install -r "$project/code/backend/requirements.txt"
npm --prefix "$project/code/front" install --no-audit --no-fund
npm --prefix "$project/code/front" run build
print "项目依赖和前端构建已准备完成。"
