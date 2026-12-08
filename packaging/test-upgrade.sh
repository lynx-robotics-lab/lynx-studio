#!/usr/bin/env bash
# The rename's upgrade path, in a clean container: lynx-recorder 0.4.8 from the public apt repository, then `apt upgrade`
# from a local repository holding dist/'s lynx-studio and transitional lynx-recorder 1.0 debs for that release.
# Usage: packaging/test-upgrade.sh <ubuntu:22.04|ubuntu:24.04>
set -euo pipefail
image="${1:?usage: $0 <ubuntu:22.04|ubuntu:24.04>}"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
case "$image" in ubuntu:22.04) codename=jammy ;; ubuntu:24.04) codename=noble ;; *) echo "unsupported image: $image" >&2; exit 2 ;; esac
version="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$repo/app/lynx_studio/__init__.py")"
debs=("$repo/dist/lynx-studio_${version}~${codename}_amd64.deb" "$repo/dist/lynx-recorder_1.0~${codename}_all.deb")
for d in "${debs[@]}"; do [ -f "$d" ] || { echo "missing $d: build it first" >&2; exit 1; }; done
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
cp "${debs[@]}" "$work/"
docker run --rm -e CODENAME="$codename" -v "$work:/debs:ro" "$image" bash -euc '
fail() { echo "FAIL: $*" >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null; apt-get install -y -qq curl ca-certificates apt-utils >/dev/null
# 0.4.8 from its release, through the old repository URL (GitHub redirects it since the rename): apt indexes only the newest
OLD=https://github.com/lynx-robotics-lab/lynx-recorder/releases/download
curl -fsSLo /tmp/lynx-recorder_0.4.8.deb "$OLD/v0.4.8/lynx-recorder_0.4.8.${CODENAME}_amd64.deb" || fail "could not download 0.4.8"
apt-get install -y -qq /tmp/lynx-recorder_0.4.8.deb >/dev/null 2>&1 || fail "could not install lynx-recorder 0.4.8"
echo "installed: $(dpkg-query -W -f="\${Package} \${Version}" lynx-recorder)"
useradd -m tester; usermod -aG lynx-recorder tester
install -d -o tester /home/tester/.config/lynx-recorder
printf "[ui]\ntheme=White\n" > /home/tester/.config/lynx-recorder/settings.ini
echo "{\"livox_to_hesai\": {}}" > /home/tester/.config/lynx-recorder/calibration.json
chown -R tester /home/tester/.config
mkdir /repo && cp /debs/*.deb /repo && (cd /repo && apt-ftparchive packages . > Packages)
echo "deb [trusted=yes] file:/repo ./" > /etc/apt/sources.list.d/local.list
apt-get update -qq >/dev/null
apt upgrade -y -q 2>/dev/null | grep -E "^(The following|  |Inst|Setting up|Unpacking)" | head -20 || true
dpkg-query -W -f="\${Package} \${Version} \${Status}\n" lynx-studio lynx-recorder
dpkg-query -W -f="\${Version}" lynx-studio | grep -q "^1\." || fail "lynx-studio not installed by apt upgrade"
[ "$(dpkg-query -W -f="\${Version}" lynx-recorder)" = 1.0 ] || fail "lynx-recorder is not the transitional 1.0"
[ "$(readlink /usr/bin/lynx-recorder)" = lynx-studio ] || fail "/usr/bin/lynx-recorder is not the alias"
for f in /usr/bin/lynx-studio /usr/libexec/lynx-recorder/lynx-rig-helper /usr/share/polkit-1/actions/com.lynxrobotics.recorder.policy \
         /etc/security/limits.d/90-lynx-recorder.conf /etc/linuxptp/lynx-ptp4l.conf /opt/lynx-studio/bin/rigd; do
  test -e "$f" || fail "missing $f after the upgrade"; done
! test -e /opt/lynx-recorder || fail "/opt/lynx-recorder left behind"
id -nG tester | grep -qw lynx-recorder || fail "tester lost the lynx-recorder group"
runuser -u tester -- env HOME=/home/tester lynx-recorder --self-test >/dev/null || fail "self-test through the old command"
runuser -u tester -- env HOME=/home/tester QT_QPA_PLATFORM=offscreen /opt/lynx-studio/venv/bin/python -c \
  "from lynx_studio.settings import config_dir; print(config_dir())" 2>/dev/null | grep -q lynx-studio || fail "config_dir"
test -f /home/tester/.config/lynx-studio/calibration.json || fail "calibration not copied to ~/.config/lynx-studio"
grep -q White /home/tester/.config/lynx-studio/settings.ini || fail "settings not copied"
apt-get remove -y -qq lynx-recorder >/dev/null 2>&1
dpkg-query -W -f="\${Status}" lynx-studio | grep -q "install ok installed" || fail "removing the transitional package removed lynx-studio"
echo "upgrade OK: 0.4.8 -> lynx-studio $(dpkg-query -W -f="\${Version}" lynx-studio), helper, polkit, group, settings kept"
'
