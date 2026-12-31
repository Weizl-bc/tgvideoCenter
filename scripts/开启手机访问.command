#!/bin/zsh
set -u

project_dir="${0:A:h:h}"
python_path="$project_dir/code/backend/.venv/bin/python"
if [[ ! -x "$python_path" ]]; then
  print -u2 "缺少项目 Python 环境，请先按启动文档准备后端环境。"
  read -r "reply?按回车关闭。"
  exit 1
fi

cd "$project_dir/code/backend" || exit 1
exec "$python_path" -B -m localmedia.mobile
