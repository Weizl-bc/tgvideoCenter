#!/bin/zsh
set -euo pipefail
project="${0:A:h:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
export npm_config_cache="$project/code/front/.npm-cache"
export npm_config_logs_dir="$project/code/front/.npm-logs"
export npm_config_update_notifier=false
python="$project/code/backend/.venv/bin/python"
if [[ ! -x "$python" || ! -d "$project/code/front/node_modules" ]]; then
  "$project/scripts/准备环境.command"
fi
runtime_dir="$HOME/Library/Application Support/tgVideoProject"
if [[ -f "$runtime_dir/server.lock" ]]; then
  if "$python" -B - "$runtime_dir/server.lock" <<'PY'
import fcntl, sys
with open(sys.argv[1], "rb") as handle:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(0)
sys.exit(1)
PY
  then
    open "http://127.0.0.1:8765"
    exit 0
  fi
fi
if [[ ! -d "${project:h}/tg_data" ]]; then
  print -u2 "提示：未检测到 ${project:h}/tg_data，服务将以离线模式启动，仅可查看已有索引。"
fi
if lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then
  print -u2 "8765 端口已被其他进程占用，请检查后重试。"
  exit 1
fi
npm --prefix "$project/code/front" run build
cd "$project/code/backend"
"$python" -B -m uvicorn localmedia.app:app --host 0.0.0.0 --port 8765 --workers 1 --no-access-log --log-level warning &
server_pid=$!
trap 'kill "$server_pid" 2>/dev/null || true' INT TERM
ready=0
for attempt in {1..60}; do
  if ! kill -0 "$server_pid" 2>/dev/null; then
    wait "$server_pid"
    exit 1
  fi
  if curl --noproxy '*' -fsS --max-time 1 "http://127.0.0.1:8765/api/v1/state" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" == 1 ]]; then
  print "本机访问：http://127.0.0.1:8765/"
  "$python" -B - <<'PY' || true
import subprocess
from localmedia.mobile import parse_interfaces
out = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, timeout=5).stdout
for iface in parse_interfaces(out):
    print(f"局域网访问（{iface.name}，仅浏览/播放/保存进度）：http://{iface.address}:8765/")
PY
  print "提示：接管、同步、下载、本机打开和访达定位仅限 Mac 本机操作。"
  open "http://127.0.0.1:8765"
else
  print -u2 "服务尚未就绪，请查看终端状态。"
fi
wait "$server_pid"
