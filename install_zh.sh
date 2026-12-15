#!/usr/bin/env bash

# Re-exec under a real bash: dash/sh (no BASH_VERSION) and bash running as "sh" (POSIX mode).
[ -n "${BASH_VERSION:-}" ] && ! shopt -oq posix 2>/dev/null || exec bash "$0" "$@"

set -euo pipefail

REPO_SLUG="${FLOCKS_REPO_SLUG:-flocks/flocks}"
DEFAULT_BRANCH="${FLOCKS_DEFAULT_BRANCH:-main}"
VERSION="${VERSION:-$DEFAULT_BRANCH}"
INSTALL_TUI=0
FORCE_INSTALL="${FLOCKS_INSTALL_FORCE:-0}"
TMP_DIR=""
DEFAULT_INSTALL_DIR="${PWD%/}/flocks"
INSTALL_DIR="${FLOCKS_INSTALL_DIR:-$DEFAULT_INSTALL_DIR}"
RAW_INSTALL_ZH_SH_URL="${FLOCKS_RAW_INSTALL_ZH_SH_URL:-https://gitee.com/flocks/flocks/raw/main/install_zh.sh}"
RAW_INSTALL_ZH_PS1_URL="${FLOCKS_RAW_INSTALL_ZH_PS1_URL:-https://gitee.com/flocks/flocks/raw/main/install_zh.ps1}"

info() {
  printf '[flocks-bootstrap-zh] %s\n' "$1" >&2
}

fail() {
  printf '[flocks-bootstrap-zh] 错误: %s\n' "$1" >&2
  exit 1
}

has_cmd() {
  command -v "$1" >/dev/null 2>&1
}

# $1 的属主；$1 还不存在时取它上面最近一个已存在目录的属主。
nearest_owner() {
  local dir="$1"
  while [[ ! -e "$dir" && "$dir" != "/" && "$dir" != "." ]]; do
    dir="$(dirname "$dir")"
  done
  ls -ld "$dir" | awk '{print $3}'
}

# 在自己的目录里 `sudo bash install_zh.sh`，装出来是 root 的：拷贝归 root，scripts/install.sh 又把
# flocks 命令和数据放进 root 的主目录，执行 sudo 的那个账号用不了。
refuse_sudo_into_own_directory() {
  local parent
  [[ "$(id -u)" == "0" && -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]] || return 0
  parent="$(dirname "$INSTALL_DIR")"
  [[ "$(nearest_owner "$parent")" == "${SUDO_USER}" ]] || return 0
  fail "现在是用 sudo 以 root 身份在 ${SUDO_USER} 自己的目录（${parent}）里安装：装出来是 root 的（程序文件归 root，flocks 命令和数据在 root 的主目录），${SUDO_USER} 用不了。请去掉 sudo，用 ${SUDO_USER} 自己运行，需要管理员权限的步骤脚本会自己调用 sudo；确实要装给 root 用，先 sudo -i，再到 root 自己的目录（如 /root、/opt）里运行。"
}

cleanup() {
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
  fi
}

print_usage() {
  cat <<EOF
用法: install_zh.sh [--with-tui] [--version <标签或分支>] [--force]

Flocks 中国用户一键安装脚本。
该脚本会从 Gitee 下载仓库源码压缩包，解压到临时目录后复制到持久化安装目录，
然后转交 scripts/install_zh.sh 继续安装。默认会在当前工作目录下创建 "flocks" 子目录。

默认会为 install_zh 注入国内软件源与 uv 安装镜像。
  npm 源: https://registry.npmmirror.com/
  nvm 源: https://gitee.com/mirrors/nvm/raw/v0.40.3/install.sh
  uv 备用源: https://uv.agentsmirror.com/install-cn.sh
  uv 官方回退: https://astral.sh/uv/install.sh

远程使用：
  curl -fsSL $RAW_INSTALL_ZH_SH_URL | bash
  curl -fsSL $RAW_INSTALL_ZH_SH_URL | bash -s -- --with-tui
  powershell -c "irm $RAW_INSTALL_ZH_PS1_URL | iex"

选项：
  --with-tui, -t         同时安装 TUI 依赖。
  --version <value>      指定标签或分支。默认值: $DEFAULT_BRANCH
  --force                安装目录已存在时继续安装：旧目录会改名保留为 <目录>.bak-<时间戳>，不会被删除。
  --help, -h             显示帮助信息。

环境变量：
  VERSION                等同于 --version。
  FLOCKS_INSTALL_DIR     指定持久化安装目录。默认值: $INSTALL_DIR
  FLOCKS_INSTALL_FORCE   设为 1 等同于 --force（适合 curl | bash 场景）。
  FLOCKS_REPO_SLUG       指定 Gitee 仓库，例如 owner/repo。
  FLOCKS_DEFAULT_BRANCH  指定默认分支。默认值: $DEFAULT_BRANCH
EOF
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --with-tui|-t)
        INSTALL_TUI=1
        ;;
      --version)
        [[ $# -ge 2 ]] || fail "--version 需要提供取值。"
        VERSION="$2"
        shift
        ;;
      --force)
        FORCE_INSTALL=1
        ;;
      --help|-h)
        print_usage
        exit 0
        ;;
      *)
        print_usage
        fail "不支持的参数: $1"
        ;;
    esac
    shift
  done
}

prepare_install_dir() {
  local backup_dir

  if [[ ! -e "$INSTALL_DIR" && ! -L "$INSTALL_DIR" ]]; then
    return 0
  fi

  if [[ -d "$INSTALL_DIR" && ! -L "$INSTALL_DIR" && -z "$(ls -A "$INSTALL_DIR" 2>/dev/null)" ]]; then
    rmdir "$INSTALL_DIR"
    return 0
  fi

  if [[ "$FORCE_INSTALL" != "1" ]]; then
    fail "安装目录已存在: $INSTALL_DIR。如需继续请加 --force（旧目录将改名保留为 ${INSTALL_DIR}.bak-<时间戳>），或用 FLOCKS_INSTALL_DIR 指定其他目录。"
  fi

  backup_dir="${INSTALL_DIR}.bak-$(date +%Y%m%d%H%M%S)"
  while [[ -e "$backup_dir" || -L "$backup_dir" ]]; do
    backup_dir="${backup_dir}-$RANDOM"
  done
  info "已有安装目录已改名保留（未删除）: $backup_dir"
  mv "$INSTALL_DIR" "$backup_dir"
}

ensure_dependencies() {
  has_cmd curl || fail "缺少 curl，无法下载 Gitee 源码压缩包。"
  has_cmd unzip || fail "缺少 unzip，无法解压 Gitee zip 源码包。"
  has_cmd bash || fail "缺少 bash，无法执行仓库内安装脚本。"
}

build_candidate_urls() {
  printf 'https://gitee.com/%s/repository/archive/%s.zip\n' "$REPO_SLUG" "$VERSION"
  printf 'https://gitee.com/%s/archive/refs/tags/%s.zip\n' "$REPO_SLUG" "$VERSION"
}

download_archive() {
  local archive_path="$1"
  local last_error=""
  local url=""

  # Candidate URLs contain no whitespace; a plain word loop keeps this POSIX-mode safe
  # (process substitution is unavailable when bash runs as sh).
  for url in $(build_candidate_urls); do
    [[ -n "$url" ]] || continue
    info "尝试下载源码压缩包: $url"
    if curl -fsSL "$url" -o "$archive_path"; then
      printf '%s' "$url"
      return 0
    fi
    last_error="$url"
  done

  fail "无法从 Gitee 下载版本 \"$VERSION\" 的源码压缩包。最后尝试的地址: ${last_error:-<none>}"
}

resolve_project_dir() {
  local candidate=""
  for candidate in "$TMP_DIR"/*; do
    [[ -d "$candidate" ]] || continue
    if [[ -f "$candidate/scripts/install_zh.sh" ]]; then
      printf '%s' "$candidate"
      return 0
    fi
  done

  return 1
}

configure_cn_environment() {
  export FLOCKS_INSTALL_LANGUAGE="${FLOCKS_INSTALL_LANGUAGE:-zh-CN}"
  export FLOCKS_NPM_REGISTRY="${FLOCKS_NPM_REGISTRY:-https://registry.npmmirror.com/}"
  export FLOCKS_NVM_INSTALL_SCRIPT_URL="${FLOCKS_NVM_INSTALL_SCRIPT_URL:-https://gitee.com/mirrors/nvm/raw/v0.40.3/install.sh}"
  export FLOCKS_UV_INSTALL_SH_URL="${FLOCKS_UV_INSTALL_SH_URL:-https://astral.org.cn/uv/install.sh}"
  export FLOCKS_UV_INSTALL_SH_FALLBACK_URL="${FLOCKS_UV_INSTALL_SH_FALLBACK_URL:-https://uv.agentsmirror.com/install-cn.sh}"
  export FLOCKS_UV_INSTALL_SH_SECONDARY_FALLBACK_URL="${FLOCKS_UV_INSTALL_SH_SECONDARY_FALLBACK_URL:-https://astral.sh/uv/install.sh}"
  export FLOCKS_UV_INSTALL_PS1_URL="${FLOCKS_UV_INSTALL_PS1_URL:-https://astral.org.cn/uv/install.ps1}"
  export FLOCKS_UV_INSTALL_PS1_SECONDARY_FALLBACK_URL="${FLOCKS_UV_INSTALL_PS1_SECONDARY_FALLBACK_URL:-https://astral.sh/uv/install.ps1}"
  export PUPPETEER_CHROME_DOWNLOAD_BASE_URL="${PUPPETEER_CHROME_DOWNLOAD_BASE_URL:-https://cdn.npmmirror.com/binaries/chrome-for-testing}"
}

main() {
  local archive_path download_url project_dir install_parent

  trap cleanup EXIT
  parse_args "$@"
  ensure_dependencies
  refuse_sudo_into_own_directory

  TMP_DIR="$(mktemp -d)"
  archive_path="$TMP_DIR/flocks.zip"

  info "仓库: $REPO_SLUG"
  info "版本: $VERSION"
  info "临时目录: $TMP_DIR"
  download_url="$(download_archive "$archive_path")"

  info "正在解压源码压缩包..."
  unzip -q "$archive_path" -d "$TMP_DIR"

  project_dir="$(resolve_project_dir)" || fail "压缩包已解压，但未找到 scripts/install_zh.sh。"

  configure_cn_environment
  # 动安装目录之前先问一遍能不能装；没有这一问的旧版本照旧安装。
  if grep -q -e '--preflight)' "$project_dir/scripts/install.sh"; then
    bash "$project_dir/scripts/install.sh" --preflight
  fi

  install_parent="$(dirname "$INSTALL_DIR")"
  mkdir -p "$install_parent"
  prepare_install_dir
  cp -R "$project_dir" "$INSTALL_DIR"

  info "下载来源: $download_url"
  info "安装目录: $INSTALL_DIR"
  info "开始执行: $INSTALL_DIR/scripts/install_zh.sh"

  if [[ "$INSTALL_TUI" -eq 1 ]]; then
    bash "$INSTALL_DIR/scripts/install_zh.sh" --with-tui
  else
    bash "$INSTALL_DIR/scripts/install_zh.sh"
  fi
}

main "$@"
