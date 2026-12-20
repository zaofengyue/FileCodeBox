#!/usr/bin/env bash
set -euo pipefail

# FileCodeBox VPS 一键安装/升级/卸载脚本（无需 Docker，基于 systemd + Python venv）
# 用法：
#   安装或升级：curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo bash
#   指定端口：  curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo env PORT=8080 bash
#   卸载：      curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo bash -s -- uninstall

REPO="${REPO:-zaofengyue/FileCodeBox}"
INSTALL_DIR="${INSTALL_DIR:-/opt/filecodebox}"
SERVICE_NAME="${SERVICE_NAME:-filecodebox}"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
RUN_AS_USER="${RUN_AS_USER:-filecodebox}"
TAG="${TAG:-}"
ACTION="${1:-install}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*" >&2; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
  error "请使用 root 权限运行（例如在命令前加 sudo）"
fi

if [ "$ACTION" = "uninstall" ]; then
  info "正在停止并卸载 ${SERVICE_NAME}..."
  systemctl stop "$SERVICE_NAME" 2>/dev/null || true
  systemctl disable "$SERVICE_NAME" 2>/dev/null || true
  rm -f "$SERVICE_FILE"
  systemctl daemon-reload
  warn "程序目录 ${INSTALL_DIR}（含 data/ 数据库与文件）已保留，如需彻底删除请手动执行：rm -rf ${INSTALL_DIR}"
  info "卸载完成。"
  exit 0
fi

# 升级时若未显式传入 HOST / PORT / FORWARDED_ALLOW_IPS，优先继承已有 systemd 服务配置
read_existing_env() {
  local key="$1"
  if [ -f "$SERVICE_FILE" ]; then
    sed -n "s/^Environment=\"${key}=\(.*\)\"$/\1/p" "$SERVICE_FILE" | head -n1
  fi
}

if [ -z "${HOST+x}" ]; then
  EXISTING_HOST="$(read_existing_env HOST)"
  HOST="${EXISTING_HOST:-0.0.0.0}"
fi
if [ -z "${PORT+x}" ]; then
  EXISTING_PORT="$(read_existing_env PORT)"
  PORT="${EXISTING_PORT:-12345}"
fi
if [ -z "${FORWARDED_ALLOW_IPS+x}" ]; then
  EXISTING_FWD="$(read_existing_env FORWARDED_ALLOW_IPS)"
  FORWARDED_ALLOW_IPS="${EXISTING_FWD:-127.0.0.1,::1}"
fi
if [ -z "${LOG_LEVEL+x}" ]; then
  EXISTING_LOG_LEVEL="$(read_existing_env LOG_LEVEL)"
  LOG_LEVEL="${EXISTING_LOG_LEVEL:-warning}"
fi
if [ -z "${ACCESS_LOG+x}" ]; then
  EXISTING_ACCESS_LOG="$(read_existing_env ACCESS_LOG)"
  ACCESS_LOG="${EXISTING_ACCESS_LOG:-false}"
fi

# 保留用户在已有 systemd unit 中手动添加的其他 Environment= 行
EXTRA_ENV_LINES=""
if [ -f "$SERVICE_FILE" ]; then
  EXTRA_ENV_LINES="$(grep '^Environment=' "$SERVICE_FILE" | grep -vE '^Environment="(APP_ENV|LOG_LEVEL|ACCESS_LOG|MALLOC_TRIM_THRESHOLD_|HOST|PORT|FORWARDED_ALLOW_IPS)=' || true)"
fi

install_sys_deps() {
  if command -v apt-get >/dev/null 2>&1; then
    info "检测到 Debian/Ubuntu，安装基础依赖..."
    apt-get update -qq
    apt-get install -y -qq curl tar python3 python3-venv python3-pip ca-certificates
  elif command -v dnf >/dev/null 2>&1; then
    info "检测到 RHEL/Fedora/Rocky/Alma，安装基础依赖..."
    dnf install -y -q curl tar python3 python3-pip ca-certificates
  elif command -v yum >/dev/null 2>&1; then
    info "检测到 CentOS/YUM，安装基础依赖..."
    yum install -y -q curl tar python3 python3-pip ca-certificates
  else
    warn "未识别的包管理器，请确保已安装 curl、tar、python3 (>=3.10) 和 venv 模块"
  fi
}

select_python_bin() {
  local candidate
  for candidate in "${PYTHON_BIN:-}" python3.13 python3.12 python3.11 python3.10 python3; do
    [ -n "$candidate" ] || continue
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
        PYTHON_CMD="$(command -v "$candidate")"
        info "使用 Python 解释器: ${PYTHON_CMD} ($("$PYTHON_CMD" --version 2>&1))"
        return 0
      fi
    fi
  done
  error "未找到 Python >= 3.10（当前系统版本过低），请先安装 Python 3.10–3.13 后通过 PYTHON_BIN=/path/to/python3 重试"
}

resolve_download_url() {
  local api_url
  if [ -n "$TAG" ]; then
    api_url="https://api.github.com/repos/${REPO}/releases/tags/${TAG}"
  else
    api_url="https://api.github.com/repos/${REPO}/releases/latest"
  fi

  info "正在查询 GitHub Release: ${api_url}"
  DOWNLOAD_URL="$(curl -fsSL "$api_url" | grep -oE '"browser_download_url":[[:space:]]*"[^"]+\.tar\.gz"' | head -n1 | cut -d'"' -f4)"
  if [ -z "$DOWNLOAD_URL" ]; then
    error "未在 Release 中找到 .tar.gz 发布包，请确认仓库 ${REPO} 的 Release 已构建完成"
  fi
  info "下载地址: ${DOWNLOAD_URL}"
}

install_sys_deps
select_python_bin
resolve_download_url

mkdir -p "$INSTALL_DIR"
TMP_ARCHIVE="$(mktemp /tmp/filecodebox-XXXXXX.tar.gz)"
trap 'rm -f "$TMP_ARCHIVE"' EXIT

info "正在下载预编译发布包..."
curl -fL --progress-bar "$DOWNLOAD_URL" -o "$TMP_ARCHIVE"

# 升级前若服务在运行，先停止以安全替换文件（不会影响 data/ 目录）
if systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null; then
  info "停止旧版服务..."
  systemctl stop "$SERVICE_NAME"
fi

info "正在清理旧版程序与前端静态文件（保留 data/ 与 .venv/）..."
rm -rf "${INSTALL_DIR:?}/apps" "${INSTALL_DIR:?}/core" "${INSTALL_DIR:?}/themes"
tar -xzf "$TMP_ARCHIVE" -C "$INSTALL_DIR"
chmod +x "$INSTALL_DIR/alwaysdata_start.sh" 2>/dev/null || true

info "正在配置 Python 虚拟环境并安装依赖..."
if [ ! -x "$INSTALL_DIR/.venv/bin/python" ] || ! "$INSTALL_DIR/.venv/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
  rm -rf "${INSTALL_DIR:?}/.venv"
  "$PYTHON_CMD" -m venv "$INSTALL_DIR/.venv"
fi
"$INSTALL_DIR/.venv/bin/pip" install --no-cache-dir --upgrade pip -q
"$INSTALL_DIR/.venv/bin/pip" install --no-cache-dir -r "$INSTALL_DIR/requirements.txt"

ensure_service_user() {
  if [ "$RUN_AS_USER" = "root" ]; then
    warn "以 root 身份运行服务（不推荐），如需低权限运行请勿覆盖 RUN_AS_USER"
    return 0
  fi
  if ! id -u "$RUN_AS_USER" >/dev/null 2>&1; then
    info "创建低权限系统用户 ${RUN_AS_USER}..."
    NOLOGIN_BIN="$(command -v nologin || echo /usr/sbin/nologin)"
    useradd --system --no-create-home --shell "$NOLOGIN_BIN" "$RUN_AS_USER"
  fi
  chown -R "${RUN_AS_USER}:${RUN_AS_USER}" "$INSTALL_DIR"
}

ACCESS_LOG_ARG="--no-access-log"
ACCESS_LOG_LOWER="$(printf '%s' "$ACCESS_LOG" | tr '[:upper:]' '[:lower:]')"
if [[ "$ACCESS_LOG_LOWER" =~ ^(1|true|yes|on)$ ]]; then
  ACCESS_LOG_ARG="--access-log"
fi

ensure_service_user

info "正在写入 systemd 服务 ${SERVICE_FILE}..."
{
  cat <<EOF
[Unit]
Description=FileCodeBox (No-Docker Service)
After=network.target

[Service]
Type=simple
User=${RUN_AS_USER}
WorkingDirectory=${INSTALL_DIR}
Environment="APP_ENV=production"
Environment="LOG_LEVEL=${LOG_LEVEL}"
Environment="ACCESS_LOG=${ACCESS_LOG}"
Environment="MALLOC_TRIM_THRESHOLD_=65536"
Environment="HOST=${HOST}"
Environment="PORT=${PORT}"
Environment="FORWARDED_ALLOW_IPS=${FORWARDED_ALLOW_IPS}"
EOF
  if [ -n "$EXTRA_ENV_LINES" ]; then
    printf '%s\n' "$EXTRA_ENV_LINES"
  fi
  cat <<EOF
ExecStart=${INSTALL_DIR}/.venv/bin/uvicorn main:app --host ${HOST} --port ${PORT} --workers 1 --log-level ${LOG_LEVEL} ${ACCESS_LOG_ARG} --timeout-keep-alive 5 --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS}"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
} > "$SERVICE_FILE"

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null
systemctl restart "$SERVICE_NAME"

sleep 2
if systemctl is-active --quiet "$SERVICE_NAME"; then
  SERVER_IP="$(curl -fsS --max-time 3 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
  echo ""
  info "=========================================="
  info "FileCodeBox 安装并启动成功！（无需 Docker）"
  info "访问地址：http://${SERVER_IP}:${PORT}"
  info "数据目录：${INSTALL_DIR}/data"
  info "查看状态：systemctl status ${SERVICE_NAME}"
  info "查看日志：journalctl -u ${SERVICE_NAME} -f"
  info "重启服务：systemctl restart ${SERVICE_NAME}"
  info "=========================================="
else
  error "服务启动失败，请执行 journalctl -u ${SERVICE_NAME} -n 50 --no-pager 查看日志"
fi
