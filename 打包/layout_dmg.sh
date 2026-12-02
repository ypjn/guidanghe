#!/bin/zsh
# 把已签名的 .app 装进只读安装镜像，并排好 Finder 窗口。
# 用法：打包/layout_dmg.sh <app> <dmg> <background.png>
set -euo pipefail

if [[ $# -ne 3 ]]; then
  echo "用法：$0 <app> <dmg> <background.png>" >&2
  exit 2
fi

APP="$1"
DMG="$2"
BACKGROUND="$3"
VOLNAME="归档盒"
RW="$(mktemp "${TMPDIR:-/tmp}/archivebox-rw.XXXXXX.dmg")"
MOUNT="/Volumes/$VOLNAME"

cleanup() {
  if mount | awk -v target="$MOUNT" '$0 ~ target { found=1 } END { exit !found }'; then
    hdiutil detach "$MOUNT" >/dev/null 2>&1 || hdiutil detach -force "$MOUNT" >/dev/null 2>&1 || true
  fi
  rm -f "$RW"
}
trap cleanup EXIT

rm -f "$RW"
hdiutil create -size 900m -fs HFS+ -volname "$VOLNAME" "$RW" >/dev/null
hdiutil attach "$RW" -nobrowse -mountpoint "$MOUNT" >/dev/null

ditto "$APP" "$MOUNT/归档盒.app"
ln -s /Applications "$MOUNT/应用程序"
mkdir -p "$MOUNT/.background"
cp "$BACKGROUND" "$MOUNT/.background/background.png"

# 窗口 660×400，图标中心与 create-dmg 示例一致：(165, 200) 和 (495, 200)。
osascript <<EOF
tell application "Finder"
  tell disk "$VOLNAME"
    open
    delay 1
    set theXOrigin to 200
    set theYOrigin to 120
    set theWidth to 660
    set theHeight to 400
    tell container window
      set current view to icon view
      set toolbar visible to false
      set statusbar visible to false
      set pathbar visible to false
      set the bounds to {theXOrigin, theYOrigin, theXOrigin + theWidth, theYOrigin + theHeight}
      set position of every item to {theXOrigin + theWidth + 100, 80}
    end tell
    set viewOptions to the icon view options of container window
    tell viewOptions
      set icon size to 100
      set text size to 13
      set arrangement to not arranged
    end tell
    set background picture of viewOptions to file ".background:background.png"
    set position of item "归档盒.app" to {165, 200}
    set position of item "应用程序" to {495, 200}
    set the extension hidden of item "归档盒.app" to true
    close
    open
    delay 1
    set the extension hidden of item "归档盒.app" to true
    tell container window
      set statusbar visible to false
      set pathbar visible to false
      set toolbar visible to false
      set the bounds to {theXOrigin, theYOrigin, theXOrigin + theWidth, theYOrigin + theHeight}
    end tell
    update without registering applications
    delay 2
    close
  end tell
end tell
EOF

hdiutil detach "$MOUNT" >/dev/null
rm -f "$DMG"
hdiutil convert "$RW" -format UDZO -imagekey zlib-level=9 -o "$DMG" >/dev/null
hdiutil verify "$DMG" >/dev/null
echo "磁盘镜像：$DMG"
