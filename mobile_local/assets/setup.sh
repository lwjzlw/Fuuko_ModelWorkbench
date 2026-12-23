# Launched as a visible Termux session after the user confirms the component.
set -euo pipefail
cd "$HOME"
trap 'r=$?; if [ "$r" -ne 0 ]; then echo "安装未完成。请检查上方错误，再从 MW 重新检查环境。"; fi; exit "$r"' EXIT
export PATH="$PREFIX/bin:/system/bin"
apt-get update
tools=(python git libc++ npm openssh)
if dpkg-query -W -f='${Status}' nodejs 2>/dev/null | grep -q 'install ok installed'; then
  tools+=(nodejs)
else
  tools+=(nodejs-lts)
fi
case "$1" in
  base) ;;
  codex) tools+=(codex) ;;
  claude|qoder) tools+=(proot-distro) ;;
  *) echo "不支持的安装类型"; exit 2 ;;
esac
apt-get install --no-remove --no-install-recommends -y "${tools[@]}"
python --version
git --version
node --version
npm --version
if [ "$1" = codex ]; then
  codex --version
elif [ "$1" = claude ] || [ "$1" = qoder ]; then
  state="$HOME/.local/share/mw/created-ubuntu-24.04"
  if ! proot-distro list --quiet | grep -qx mw-cli; then
    proot-distro install --name mw-cli ubuntu:24.04
    mkdir -p "$HOME/.local/share/mw"
    touch "$state"
  elif [ ! -f "$state" ]; then
    echo "已有独立的 mw-cli 容器，未修改。请手动检查 @TERMUX_GUEST_HOME@/.local/bin。"
    exit 2
  fi
  cat "$PREFIX/etc/tls/cert.pem" | proot-distro login --isolated mw-cli -- /bin/bash -ec '
    . /etc/os-release
    if [ "$ID" != ubuntu ] || [ "$VERSION_ID" != 24.04 ]; then
      echo "mw-cli 已存在，但不是 Ubuntu 24.04，请在 Termux 核对后再安装。"; exit 2
    fi
    export DEBIAN_FRONTEND=noninteractive
    sed -i "s|^URIs: http://|URIs: https://|" /etc/apt/sources.list.d/ubuntu.sources
    cert=$(mktemp)
    cat > "$cert"; chmod 644 "$cert"
    apt-get -o Acquire::https::CaInfo="$cert" update
    apt-get -o Acquire::https::CaInfo="$cert" install --no-remove -y --no-install-recommends ca-certificates curl git bash python3 python-is-python3 xz-utils libstdc++6
    rm -f "$cert"
    if ! id mw >/dev/null 2>&1; then useradd -m -s /bin/bash mw; fi
    mkdir -p /workspace
    chown mw:mw /workspace
  '
  proot-distro login --isolated --user mw mw-cli -- /bin/bash -ec '
    set -o pipefail
    cd "$HOME"
    export PATH="$HOME/.local/bin:$PATH"
    python --version
    git --version
    # Linux binaries in this Ubuntu guest use glibc. Do not reuse Android native modules.
    if ! command -v node >/dev/null; then
      case "$(uname -m)" in
        x86_64)  arch=x64;   digest=e18f625c59096773a08eabc889e41a9b44a265478ca3ad36441b66f8216dde17 ;;
        aarch64) arch=arm64; digest=1d72b6c0f94bed300f455af7a57c373b1b899cf6768c51176b336a200db5de31 ;;
        *) echo "Ubuntu 开发环境需要 arm64 或 x86_64"; exit 2 ;;
      esac
      archive=node-v24.24.0-linux-$arch.tar.xz
      mkdir -p "$HOME/.local/bin" "$HOME/.local/share"
      temp=$(mktemp -d "$HOME/.local/share/mw-node.XXXXXXXX")
      cd "$temp"
      curl --proto "=https" --proto-redir "=https" -fSL --retry 2 "https://nodejs.org/dist/v24.24.0/$archive" -o "$archive"
      printf "%s  %s\n" "$digest" "$archive" | sha256sum -c -
      tar -xJf "$archive" --strip-components=1
      rm -f "$archive"
      for name in node npm npx; do
        ln -s "$temp/bin/$name" "$HOME/.local/bin/$name"
      done
      cd "$HOME"
    fi
    node --version
    npm --version
    if [ "$1" = qoder ]; then
      # China edition uses the campus account. Keep the Node entry point for PRoot.
      npm install --prefix "$HOME/.local" --global --no-audit --no-fund --ignore-scripts @qodercn-ai/qoderclicn@1.2.3
      "$HOME/.local/bin/qoderclicn" --version
    else
      curl --proto "=https" --proto-redir "=https" -fsSL https://claude.ai/install.sh | bash
      "$HOME/.local/bin/claude" --version
    fi
  ' mw-setup "$1"
fi
echo "安装完成。请在 MW 的开发环境中检查版本或登录。"
