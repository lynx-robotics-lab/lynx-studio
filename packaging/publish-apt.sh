#!/usr/bin/env bash
# Publish the signed apt index for a version that is already a GitHub Release (v<VERSION>, both debs attached).
# Usage: packaging/publish-apt.sh <VERSION> [FORGE_VERSION]     e.g. packaging/publish-apt.sh 1.0.0 0.3.0
# Indexes lynx-studio (release v<VERSION>), the transitional lynx-recorder 1.0 (release v1.0.0) and Lynx Forge.
# Each codename is a flat apt repo in release tag apt-<codename> holding only Packages/Release/InRelease and the key.
# Its Filename entries point at ../v<VERSION>/<deb> (GitHub resolves the dot-dot), so no deb is uploaded twice.
# Lynx Forge is indexed too, from its forge-v<FORGE_VERSION> release here (default: the newest forge-v* release), so
# publishing a Recorder version never drops Forge from apt; its deb is taken from ../lynx-forge/dist or downloaded.
set -euo pipefail
VERSION="${1:?usage: $0 <VERSION> [FORGE_VERSION]}"
REPO=lynx-robotics-lab/lynx-studio  # was lynx-recorder (GitHub redirects the old URLs)
FORGE="${2:-$(gh api "repos/$REPO/releases?per_page=100" --jq '[.[].tag_name|select(startswith("forge-v"))][0] // ""' | sed 's/^forge-v//')}"
KEY_UID="Lynx Recorder apt signing"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# ponytail: unprotected signing key in this user's ~/.gnupg; back it up (gpg --export-secret-keys), move to CI if others release.
gpg --list-secret-keys "$KEY_UID" >/dev/null 2>&1 || gpg --batch --passphrase '' --quick-gen-key "$KEY_UID" ed25519 sign never
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
gpg --export "$KEY_UID" > "$W/lynx-recorder.gpg"

for CODENAME in jammy noble; do
  DEB="$PWD/dist/lynx-studio_${VERSION}~${CODENAME}_amd64.deb"
  ASSET="lynx-studio_${VERSION}.${CODENAME}_amd64.deb"   # GitHub turns ~ into . in asset names
  [ -f "$DEB" ] || { echo "missing $DEB" >&2; exit 1; }
  have="$(gh api "repos/$REPO/releases/tags/v$VERSION" --jq ".assets[]|select(.name==\"$ASSET\").digest")"
  [ "$have" = "sha256:$(sha256sum "$DEB" | cut -d' ' -f1)" ] \
    || { echo "$ASSET on release v$VERSION is missing or differs from $DEB" >&2; exit 1; }

  R="$W/$CODENAME"; mkdir -p "$R/scan"; ln -s "$DEB" "$R/scan/$ASSET"
  # the transitional lynx-recorder 1.0 (the name before the rename) is the one file on release v1.0.0, whatever VERSION is:
  # one version number, one file (it depends on lynx-studio >= 1.0.0, which every later version satisfies)
  TA="lynx-recorder_1.0.${CODENAME}_all.deb"; TD="$W/$TA"
  gh release download v1.0.0 -R "$REPO" -p "$TA" -D "$W"
  ln -s "$TD" "$R/scan/$TA"
  if [ -n "$FORGE" ]; then  # Lynx Forge, from its own release in this repo
    FA="lynx-forge_${FORGE}.${CODENAME}_amd64.deb"
    FD="$PWD/../lynx-forge/dist/lynx-forge_${FORGE}~${CODENAME}_amd64.deb"
    [ -f "$FD" ] || { gh release download "forge-v$FORGE" -R "$REPO" -p "$FA" -D "$W"; FD="$W/$FA"; }
    fhave="$(gh api "repos/$REPO/releases/tags/forge-v$FORGE" --jq ".assets[]|select(.name==\"$FA\").digest")"
    [ "$fhave" = "sha256:$(sha256sum "$FD" | cut -d' ' -f1)" ] \
      || { echo "$FA on release forge-v$FORGE is missing or differs from $FD" >&2; exit 1; }
    ln -s "$FD" "$R/scan/$FA"
  fi
  ( cd "$R/scan" && apt-ftparchive packages . ) \
    | sed -e "s|^Filename: \./lynx-forge_|Filename: ../forge-v$FORGE/lynx-forge_|" -e "s|^Filename: \./lynx-recorder_|Filename: ../v1.0.0/lynx-recorder_|" \
          -e "s|^Filename: \./|Filename: ../v$VERSION/|" > "$R/Packages"
  gzip -9nk "$R/Packages"
  ( cd "$R" && apt-ftparchive -o APT::FTPArchive::Release::Origin="Lynx Robotics Lab" \
      -o APT::FTPArchive::Release::Label="Lynx Robotics Lab" -o APT::FTPArchive::Release::Suite="$CODENAME" \
      -o APT::FTPArchive::Release::Codename="$CODENAME" -o APT::FTPArchive::Release::Architectures=amd64 \
      release . > "$W/Release.$CODENAME" ) && mv "$W/Release.$CODENAME" "$R/Release"
  gpg --batch --yes --local-user "$KEY_UID" --clearsign -o "$R/InRelease" "$R/Release"
  gpg --batch --yes --local-user "$KEY_UID" -abs -o "$R/Release.gpg" "$R/Release"

  gh release view "apt-$CODENAME" -R "$REPO" >/dev/null 2>&1 || gh release create "apt-$CODENAME" -R "$REPO" --prerelease \
    --title "apt repository (Ubuntu $CODENAME)" --notes "apt index for Lynx Studio and Lynx Forge on Ubuntu $CODENAME. Not a release: see the README's Install section."
  gh release upload "apt-$CODENAME" -R "$REPO" --clobber \
    "$R/Packages" "$R/Packages.gz" "$R/Release" "$R/InRelease" "$R/Release.gpg" "$W/lynx-recorder.gpg"
  echo "apt-$CODENAME -> lynx-studio $VERSION, lynx-recorder 1.0 (transitional)${FORGE:+, lynx-forge $FORGE}"
done
