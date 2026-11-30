#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$PROJECT_ROOT/.venv"
WEB_DIR="$PROJECT_ROOT/apps/web"
API_HOST="127.0.0.1"
API_PORT="${API_PORT:-8000}"
WEB_HOST="127.0.0.1"
WEB_PORT="${WEB_PORT:-5173}"
API_URL=""
WEB_URL=""
OPEN_BROWSER=true
FORCE_INSTALL=false
ENABLE_RELOAD=false
API_PID=""
WEB_PID=""

usage() {
  cat <<'EOF'
用法：./start-local.sh [选项]

一键启动本地排课系统（SQLite + FastAPI + Vite）。

选项：
  --no-open       启动后不自动打开浏览器
  --reinstall     强制重新安装 Python 和前端依赖
  --reload        开启后端代码热重载（开发时使用）
  -h, --help      显示帮助

可选环境变量：
  PYTHON_BIN              Python 命令，默认 python3
  LOCAL_ADMIN_PASSWORD    首次建库时的 admin 密码，默认 admin123
  LOCAL_DATABASE_URL      独立 SQLite 数据库 URL
  LOCAL_STORAGE_ROOT      独立文件存储目录
  API_PORT                 后端首选端口，默认 8000；占用时自动顺延
  WEB_PORT                 前端首选端口，默认 5173；占用时自动顺延
EOF
}

info() {
  printf '\033[1;34m[本地启动]\033[0m %s\n' "$*"
}

success() {
  printf '\033[1;32m[已就绪]\033[0m %s\n' "$*"
}

fail() {
  printf '\033[1;31m[启动失败]\033[0m %s\n' "$*" >&2
  exit 1
}

cleanup() {
  trap - EXIT INT TERM
  if [[ -n "$WEB_PID" ]] && kill -0 "$WEB_PID" 2>/dev/null; then
    kill "$WEB_PID" 2>/dev/null || true
  fi
  if [[ -n "$API_PID" ]] && kill -0 "$API_PID" 2>/dev/null; then
    kill "$API_PID" 2>/dev/null || true
  fi
  if [[ -n "$WEB_PID" ]]; then
    wait "$WEB_PID" 2>/dev/null || true
  fi
  if [[ -n "$API_PID" ]]; then
    wait "$API_PID" 2>/dev/null || true
  fi
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-open)
      OPEN_BROWSER=false
      ;;
    --reinstall)
      FORCE_INSTALL=true
      ;;
    --reload)
      ENABLE_RELOAD=true
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      fail "未知选项：$1"
      ;;
  esac
  shift
done

cd "$PROJECT_ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" >/dev/null 2>&1 \
  || fail "未找到 Python 3。请先安装 Python 3.12～3.14。"
command -v node >/dev/null 2>&1 \
  || fail "未找到 Node.js。请先安装 Node.js 20.19+ 或 22.12+。"
command -v npm >/dev/null 2>&1 \
  || fail "未找到 npm。请重新安装包含 npm 的 Node.js。"

"$PYTHON_BIN" -c \
  'import sys; raise SystemExit(0 if (3, 12) <= sys.version_info[:2] < (3, 15) else 1)' \
  || fail "Python 版本不兼容：$("$PYTHON_BIN" --version 2>&1)。需要 3.12～3.14。"

node -e '
  const [major, minor] = process.versions.node.split(".").map(Number);
  process.exit((major === 20 && minor >= 19) || (major >= 22 && (major > 22 || minor >= 12)) ? 0 : 1);
' || fail "Node.js 版本不兼容：$(node --version)。需要 20.19+ 或 22.12+。"

file_hash() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    return 1
  fi
}

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  info "首次运行：创建 Python 虚拟环境..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

VENV_PYTHON="$VENV_DIR/bin/python"
PYPROJECT_HASH="$(
  file_hash "$PROJECT_ROOT/pyproject.toml"
  file_hash "$PROJECT_ROOT/requirements.lock"
)"
PYPROJECT_HASH="${PYPROJECT_HASH//$'\n'/}"
PYTHON_STAMP="$VENV_DIR/.course-scheduler-pyproject.sha256"
NEED_PYTHON_INSTALL="$FORCE_INSTALL"

if ! "$VENV_PYTHON" -c 'import fastapi, sqlalchemy, uvicorn, jsonschema' >/dev/null 2>&1; then
  NEED_PYTHON_INSTALL=true
elif [[ ! -f "$PYTHON_STAMP" ]] || [[ "$(tr -d '[:space:]' < "$PYTHON_STAMP")" != "$PYPROJECT_HASH" ]]; then
  NEED_PYTHON_INSTALL=true
fi

if [[ "$NEED_PYTHON_INSTALL" == true ]]; then
  info "安装/更新 Python 依赖..."
  "$VENV_PYTHON" -m pip install -r requirements.lock -e ".[dev]"
fi
if [[ -n "$PYPROJECT_HASH" ]]; then
  printf '%s\n' "$PYPROJECT_HASH" > "$PYTHON_STAMP"
fi

PACKAGE_HASH="$(file_hash "$WEB_DIR/package-lock.json" || true)"
WEB_STAMP="$WEB_DIR/node_modules/.course-scheduler-package-lock.sha256"
NEED_WEB_INSTALL="$FORCE_INSTALL"

if [[ ! -x "$WEB_DIR/node_modules/.bin/vite" ]] \
  || [[ ! -x "$WEB_DIR/node_modules/.bin/tsc" ]]; then
  NEED_WEB_INSTALL=true
elif [[ -n "$PACKAGE_HASH" && -f "$WEB_STAMP" ]] \
  && [[ "$(tr -d '[:space:]' < "$WEB_STAMP")" != "$PACKAGE_HASH" ]]; then
  NEED_WEB_INSTALL=true
fi

if [[ "$NEED_WEB_INSTALL" == true ]]; then
  info "安装/更新前端依赖..."
  (cd "$WEB_DIR" && npm ci)
fi
if [[ -n "$PACKAGE_HASH" ]]; then
  printf '%s\n' "$PACKAGE_HASH" > "$WEB_STAMP"
fi

find_available_port() {
  "$VENV_PYTHON" - "$1" "${2:-0}" <<'PY'
import socket
import sys

start_port = int(sys.argv[1])
excluded_port = int(sys.argv[2])

for port in range(start_port, min(start_port + 100, 65536)):
    if port == excluded_port:
        continue
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            continue
    print(port)
    raise SystemExit(0)

raise SystemExit(1)
PY
}

if [[ ! "$API_PORT" =~ ^[0-9]+$ ]] || (( API_PORT < 1 || API_PORT > 65535 )); then
  fail "API_PORT 必须是 1～65535 之间的端口号。"
fi
if [[ ! "$WEB_PORT" =~ ^[0-9]+$ ]] || (( WEB_PORT < 1 || WEB_PORT > 65535 )); then
  fail "WEB_PORT 必须是 1～65535 之间的端口号。"
fi

PREFERRED_API_PORT="$API_PORT"
API_PORT="$(find_available_port "$PREFERRED_API_PORT")" \
  || fail "端口 $PREFERRED_API_PORT 起连续 100 个端口均不可用。"
if [[ "$API_PORT" != "$PREFERRED_API_PORT" ]]; then
  info "后端端口 $PREFERRED_API_PORT 已被占用，自动改用 ${API_PORT}。"
fi

PREFERRED_WEB_PORT="$WEB_PORT"
WEB_PORT="$(find_available_port "$PREFERRED_WEB_PORT" "$API_PORT")" \
  || fail "端口 $PREFERRED_WEB_PORT 起连续 100 个端口均不可用。"
if [[ "$WEB_PORT" != "$PREFERRED_WEB_PORT" ]]; then
  info "前端端口 $PREFERRED_WEB_PORT 已被占用，自动改用 ${WEB_PORT}。"
fi

API_URL="http://$API_HOST:$API_PORT"
WEB_URL="http://$WEB_HOST:$WEB_PORT"

wait_for_url() {
  local url="$1"
  local process_pid="$2"
  local label="$3"
  local attempts=0
  while [[ "$attempts" -lt 80 ]]; do
    if ! kill -0 "$process_pid" 2>/dev/null; then
      return 1
    fi
    if "$VENV_PYTHON" - "$url" >/dev/null 2>&1 <<'PY'
import sys
import urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=0.5) as response:
    raise SystemExit(0 if response.status < 500 else 1)
PY
    then
      return 0
    fi
    attempts=$((attempts + 1))
    sleep 0.5
  done
  printf '%s\n' "$label 启动超时。" >&2
  return 1
}

LOCAL_ADMIN_PASSWORD="${LOCAL_ADMIN_PASSWORD:-admin123}"
LOCAL_DATABASE_URL="${LOCAL_DATABASE_URL:-sqlite:///./scheduler-dev.db}"

info "检查并升级本地数据库..."
env \
  APP_ENV=development \
  DATABASE_URL="$LOCAL_DATABASE_URL" \
  "$VENV_PYTHON" -m alembic upgrade head \
  || fail "数据库升级失败。原数据库未删除，请查看上方迁移日志。"

info "启动后端 API：$API_URL"
if [[ "$ENABLE_RELOAD" == true ]]; then
  env \
    APP_ENV=development \
    DATABASE_URL="$LOCAL_DATABASE_URL" \
    OBJECT_STORAGE_DRIVER=local \
    USE_CELERY=false \
    AI_RUN_INLINE=true \
    SEED_DEMO=true \
    COOKIE_SECURE=false \
    WEB_ORIGIN="$WEB_URL" \
    BOOTSTRAP_ADMIN_PASSWORD="$LOCAL_ADMIN_PASSWORD" \
    "$VENV_PYTHON" -m uvicorn apps.api.main:app \
      --reload --host "$API_HOST" --port "$API_PORT" &
else
  env \
    APP_ENV=development \
    DATABASE_URL="$LOCAL_DATABASE_URL" \
    OBJECT_STORAGE_DRIVER=local \
    USE_CELERY=false \
    AI_RUN_INLINE=true \
    SEED_DEMO=true \
    COOKIE_SECURE=false \
    WEB_ORIGIN="$WEB_URL" \
    BOOTSTRAP_ADMIN_PASSWORD="$LOCAL_ADMIN_PASSWORD" \
    "$VENV_PYTHON" -m uvicorn apps.api.main:app \
      --host "$API_HOST" --port "$API_PORT" &
fi
API_PID=$!

wait_for_url "$API_URL/api/health" "$API_PID" "后端 API" \
  || fail "后端 API 未能启动，请查看上方日志。"

info "启动前端页面：$WEB_URL"
(
  cd "$WEB_DIR"
  env LOCAL_API_URL="$API_URL" \
    npm run dev -- --config vite.config.ts --host "$WEB_HOST" --port "$WEB_PORT" --strictPort
) &
WEB_PID=$!

wait_for_url "$WEB_URL" "$WEB_PID" "前端页面" \
  || fail "前端页面未能启动，请查看上方日志。"

success "排课系统已启动：$WEB_URL"
printf '          API 文档：%s/api/docs\n' "$API_URL"
printf '          首次建库账号：admin / %s\n' "$LOCAL_ADMIN_PASSWORD"
printf '          按 Ctrl+C 可同时停止前后端。\n\n'

if [[ "$OPEN_BROWSER" == true ]]; then
  case "$(uname -s)" in
    Darwin)
      open "$WEB_URL" >/dev/null 2>&1 || true
      ;;
    Linux)
      if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$WEB_URL" >/dev/null 2>&1 || true
      fi
      ;;
    MINGW*|MSYS*|CYGWIN*)
      cmd.exe /c start "" "$WEB_URL" >/dev/null 2>&1 || true
      ;;
  esac
fi

set +e
while kill -0 "$API_PID" 2>/dev/null && kill -0 "$WEB_PID" 2>/dev/null; do
  sleep 1
done

if ! kill -0 "$API_PID" 2>/dev/null; then
  wait "$API_PID"
  PROCESS_STATUS=$?
  printf '\n后端 API 已退出（状态码 %s）。\n' "$PROCESS_STATUS" >&2
else
  wait "$WEB_PID"
  PROCESS_STATUS=$?
  printf '\n前端页面已退出（状态码 %s）。\n' "$PROCESS_STATUS" >&2
fi
exit "$PROCESS_STATUS"
