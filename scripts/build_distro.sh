#!/usr/bin/env bash
# Builds a service from a build bundle with Antigravity (agy) inside a WSL distro made fresh for
# that build, so the builder cannot see this repository, earlier builds, or the author's Docker.
#
#   bash scripts/build_distro.sh base                  make the base distro (once; downloads ~230MB)
#   bash scripts/build_distro.sh login                 sign agy in inside the base, then save base.tar
#   bash scripts/build_distro.sh build [bundle.zip] [name]
#                                                      new distro from base.tar, run agy, copy results
#                                                      out (default bundle: newest starter-pack*.zip
#                                                      in Windows Downloads)
#   bash scripts/build_distro.sh status                list build distros and base.tar
#   bash scripts/build_distro.sh clean <distro>|all    unregister build distros (and their Docker)
#
# Run from the author's Ubuntu WSL. Windows side is driven with wsl.exe --import/--export/--unregister.
# Distro disks and base.tar live in DISTRO_DIR (default C:\Users\<WIN_USER>\wsl\psp-builder).
# Inside a distro: no Windows drive mounts, no Windows interop, /mnt/wsl (shared by every distro,
# where Docker Desktop exposes other distros' bind mounts) covered by an empty tmpfs, and its own
# Docker engine, so containers, volumes and images disappear with the distro.
set -euo pipefail

WIN_USER="${WIN_USER:-141}"
DISTRO_DIR="${DISTRO_DIR:-/mnt/c/Users/$WIN_USER/wsl/psp-builder}"
BUILDS_DIR="${BUILDS_DIR:-$HOME/builds}"
DOWNLOADS="${DOWNLOADS:-/mnt/c/Users/$WIN_USER/Downloads}"
BASE=psp-builder-base
BASE_TAR="$DISTRO_DIR/base.tar"
UBUNTU_IMAGE="${UBUNTU_IMAGE:-ubuntu:26.04}"
NODE_VERSION="${NODE_VERSION:-v26.13.0}"
BUILDER=builder
TOKEN=/home/$BUILDER/.gemini/antigravity-cli/antigravity-oauth-token
WATCH_PORTS="5173 5174 8001"

# WSLENV from the calling shell would hand the distro Windows paths it cannot translate.
wsl() { env -u WSLENV wsl.exe "$@"; }
win() { wslpath -w "$1"; }
distros() { wsl -l -q | tr -d '\0\r'; }
has_distro() { distros | grep -qx "$1"; }
in_distro() { local d="$1" u="$2"; shift 2; wsl -d "$d" -u "$u" --cd "~" --exec "$@"; }

make_base() {
  has_distro "$BASE" && { echo "$BASE 배포판이 이미 있어요. 다시 만들려면 먼저 wsl.exe --unregister $BASE" >&2; exit 1; }
  mkdir -p "$DISTRO_DIR"
  local rootfs="$DISTRO_DIR/rootfs.tar" cid
  echo "1/4 $UBUNTU_IMAGE 루트 파일 시스템을 받아요"
  docker pull -q "$UBUNTU_IMAGE" >/dev/null
  cid="$(docker create "$UBUNTU_IMAGE")"
  docker export "$cid" -o "$rootfs"
  docker rm "$cid" >/dev/null
  echo "2/4 $BASE 배포판으로 가져와요"
  wsl --import "$BASE" "$(win "$DISTRO_DIR/$BASE")" "$(win "$rootfs")" --version 2 >/dev/null
  rm -f "$rootfs"
  echo "3/4 도구를 설치해요 (apt, node $NODE_VERSION, uv, agy)"
  # uv and agy are self-contained binaries; copy the author's so the base matches what was tested.
  cat "$(command -v uv)" | in_distro "$BASE" root sh -c 'cat >/usr/local/bin/uv && chmod 755 /usr/local/bin/uv'
  cat "$(command -v agy)" | in_distro "$BASE" root sh -c 'cat >/usr/local/bin/agy && chmod 755 /usr/local/bin/agy'
  in_distro "$BASE" root env NODE_VERSION="$NODE_VERSION" BUILDER="$BUILDER" bash -s <<'SETUP'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates curl git python3 python3-venv \
  xz-utils unzip libatomic1 iproute2 iptables docker.io docker-compose-v2 docker-buildx >/dev/null
curl -fsSL "https://nodejs.org/dist/$NODE_VERSION/node-$NODE_VERSION-linux-x64.tar.xz" \
  | tar -xJ -C /usr/local --strip-components=1
id "$BUILDER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$BUILDER"
usermod -aG docker "$BUILDER"
cat >/usr/local/sbin/psp-boot <<'BOOT'
#!/bin/sh
# /mnt/wsl is one tmpfs shared by every WSL distro; Docker Desktop exposes other distros' bind
# mounts there. Keep a copy of the DNS settings WSL writes there (WSL's own resolv.conf link would
# point into the hidden folder), stop sharing mount events with the other distros, then hide it.
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cp --remove-destination /mnt/wsl/resolv.conf /etc/resolv.conf
mount --make-rprivate /mnt/wsl
mount -t tmpfs -o mode=755 psp-empty /mnt/wsl
nohup dockerd --userland-proxy-path=/usr/bin/docker-proxy >/var/log/dockerd.log 2>&1 &
BOOT
chmod 755 /usr/local/sbin/psp-boot
cat >/etc/wsl.conf <<CONF
[automount]
enabled = false
mountFsTab = false

[interop]
enabled = false
appendWindowsPath = false

[network]
generateResolvConf = false

[user]
default = $BUILDER

[boot]
command = /usr/local/sbin/psp-boot
CONF
apt-get clean
rm -rf /var/lib/apt/lists/*
SETUP
  wsl --terminate "$BASE" >/dev/null
  echo "4/4 기본 배포판을 만들었어요. 이제 agy에 로그인해 주세요: bash scripts/build_distro.sh login"
}

login() {
  has_distro "$BASE" || { echo "$BASE 배포판이 없어요. 먼저 base를 실행해 주세요." >&2; exit 1; }
  echo "빌드용 Google 계정으로 로그인하세요. 이 배포판에서는 Windows 브라우저를 열 수 없으니 agy가 보여 주는 주소를 직접 여세요."
  echo "로그인이 끝나면 agy를 종료하세요(/quit 또는 Ctrl+C 두 번)."
  in_distro "$BASE" "$BUILDER" agy || true
  in_distro "$BASE" "$BUILDER" test -f "$TOKEN" || { echo "로그인 토큰이 없어요. 다시 login을 실행해 주세요." >&2; exit 1; }
  # Nothing from the sign-in session but the token and settings goes into the base.
  in_distro "$BASE" "$BUILDER" sh -c 'cd ~/.gemini/antigravity-cli 2>/dev/null && rm -rf conversations brain implicit conversation_summaries.db *summaries*.pb persistent_terminals ../history'
  wsl --terminate "$BASE" >/dev/null
  wsl --export "$BASE" "$(win "$BASE_TAR")" >/dev/null
  echo "저장했어요: $BASE_TAR"
}

warn_ports() {
  local p open=""
  for p in $WATCH_PORTS; do
    ss -ltnH "sport = :$p" | grep -q . && open+=" $p"
  done
  [[ -z "$open" ]] && return 0
  echo "주의: 열려 있는 포트$open. 빌드 배포판은 네트워크를 같이 쓰므로 빌더가 이 앱에 접속할 수 있어요." >&2
  echo "      검토용 앱(5174/8001)과 compose 앱(5173)을 끄고 다시 시작하는 것을 권해요. 계속하려면 Enter." >&2
  read -r
}

build() {
  [[ -f "$BASE_TAR" ]] || { echo "base.tar가 없어요. base와 login을 먼저 실행해 주세요." >&2; exit 1; }
  local bundle="${1:-$(ls -t "$DOWNLOADS"/starter-pack*.zip 2>/dev/null | head -1 || true)}"
  [[ -n "$bundle" && -f "$bundle" ]] || { echo "빌드 묶음 zip을 찾지 못했어요. 경로를 넘겨 주세요." >&2; exit 1; }
  local name="${2:-build}-$(date +%m%d-%H%M)"
  local distro="psp-build-$name" out="$BUILDS_DIR/$name"
  warn_ports
  mkdir -p "$out"
  wsl --import "$distro" "$(win "$DISTRO_DIR/$distro")" "$(win "$BASE_TAR")" --version 2 >/dev/null
  in_distro "$distro" "$BUILDER" sh -c 'cat >/tmp/bundle.zip' <"$bundle"
  in_distro "$distro" "$BUILDER" bash -s <<'UNPACK'
set -euo pipefail
mkdir -p ~/work && cd ~/work
python3 -m zipfile -e /tmp/bundle.zip /tmp/unpack && rm /tmp/bundle.zip
# The bundle's files sit under one top folder (starter-pack/); bring them up into the work folder.
top="$(find /tmp/unpack -mindepth 1 -maxdepth 1)"
if [[ "$(echo "$top" | wc -l)" -eq 1 && -d "$top" ]]; then cp -a "$top"/. .; else cp -a /tmp/unpack/. .; fi
rm -rf /tmp/unpack
[[ -f BUILD.md ]] || { echo "묶음에 BUILD.md가 없어요." >&2; exit 1; }
UNPACK
  in_distro "$distro" "$BUILDER" sh -c 'cat >~/work/.first-message.txt' <"$(dirname "$0")/build_first_message.txt"
  printf 'bundle=%s\nstarted=%s\ntool=agy\ndistro=%s\n' "$(basename "$bundle")" "$(date -Iseconds)" "$distro" \
    >"$out/.build-trial.txt"
  echo "빌드 배포판: $distro (결과는 끝나면 $out 으로 복사해요)"
  wsl -d "$distro" -u "$BUILDER" --cd /home/$BUILDER/work --exec \
    bash -lc 'agy --new-project --prompt-interactive "$(cat .first-message.txt)"' || true
  # Heavy dependency folders are rebuilt from lock files; everything else is the result.
  in_distro "$distro" "$BUILDER" tar -C /home/$BUILDER/work --exclude=node_modules --exclude=.venv -cf - . \
    | tar -xf - -C "$out"
  mkdir -p "$out/.agy-conversation"
  in_distro "$distro" "$BUILDER" sh -c 'cd ~/.gemini/antigravity-cli/conversations 2>/dev/null && tar -cf - . || true' \
    | tar -xf - -C "$out/.agy-conversation" 2>/dev/null || true
  echo "결과를 복사했어요: $out"
  echo "결과물 띄워 보기: wsl.exe -d $distro  (그 안에서 cd ~/work 후 README대로 실행)"
  echo "다 봤으면 정리: bash scripts/build_distro.sh clean $distro"
}

status() {
  echo "기본 이미지: $([[ -f "$BASE_TAR" ]] && ls -lh "$BASE_TAR" | awk '{print $5, $6, $7, $8}' || echo 없음)"
  echo "빌드 배포판:"
  distros | grep -E '^psp-build-' | sed 's/^/  /' || echo "  없음"
}

clean() {
  local target="${1:-}" d list
  [[ -n "$target" ]] || { echo "정리할 배포판 이름이나 all을 넘겨 주세요." >&2; exit 1; }
  if [[ "$target" == all ]]; then list="$(distros | grep -E '^psp-build-' || true)"; else list="$target"; fi
  for d in $list; do
    [[ "$d" == psp-build-* ]] || { echo "psp-build-로 시작하는 배포판만 정리해요: $d" >&2; exit 1; }
    has_distro "$d" || { echo "없는 배포판이에요: $d" >&2; continue; }
    # Its Docker engine, containers and volumes live on the distro's disk and go with it.
    wsl --terminate "$d" >/dev/null
    wsl --unregister "$d" >/dev/null
    rm -rf "${DISTRO_DIR:?}/$d"
    echo "정리했어요: $d"
  done
}

case "${1:-}" in
  base) make_base ;;
  login) login ;;
  build) shift; build "$@" ;;
  status) status ;;
  clean) shift; clean "$@" ;;
  *) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
