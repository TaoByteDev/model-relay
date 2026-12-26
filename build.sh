#!/usr/bin/env bash
# 一键出两个包：dist/modelrelay.exe 和 dist/model-relay_<ver>_all.deb
set -euo pipefail
cd "$(dirname "$0")"

VER=$(sed -n 's/^Version: *//p' packaging/debian/control | head -1)
VER=${VER:-1.0.0}
OUT=dist
PKGROOT=build/model-relay_${VER}_all

# 版本一致性：relay.py / translate.py / 客户端必须和 control 里一致，不然发出去的包自相矛盾
for f in relay.py translate.py; do
    got=$(sed -n 's/^VERSION *= *"\(.*\)"/\1/p' "$f" | head -1)
    if [ "$got" != "$VER" ]; then
        echo "!! $f 版本是 $got，control 里是 $VER（先统一再打包）" >&2
        exit 1
    fi
done
got=$(sed -n 's/^const version = "\(.*\)"/\1/p' client/main.go | head -1)
if [ "$got" != "$VER" ]; then
    echo "!! client/main.go 版本是 $got，control 里是 $VER" >&2
    exit 1
fi
echo "==> 版本 $VER（relay / translate / client 一致）"
rm -rf "$OUT" build
mkdir -p "$OUT" "$PKGROOT"/{DEBIAN,opt/model-relay,lib/systemd/system,usr/bin,etc/model-relay}

echo "==> 1/2 编译 Windows 客户端"
if ! command -v go >/dev/null 2>&1 && [ -x /opt/go/bin/go ]; then
    export PATH="/opt/go/bin:$PATH"
fi
(
    cd client
    GOOS=windows GOARCH=amd64 CGO_ENABLED=0 \
        go build -trimpath -ldflags "-s -w" -o "../$OUT/modelrelay.exe" .
)
echo "    $OUT/modelrelay.exe  $(du -h "$OUT/modelrelay.exe" | cut -f1)"

echo "==> 2/2 打 deb"
cp relay.py                                   "$PKGROOT/opt/model-relay/relay.py"
cp translate.py                               "$PKGROOT/opt/model-relay/translate.py"
cp packaging/debian/model-relay.service       "$PKGROOT/lib/systemd/system/model-relay.service"
cp packaging/debian/model-relay-translate.service "$PKGROOT/lib/systemd/system/model-relay-translate.service"
cp packaging/debian/model-relay               "$PKGROOT/usr/bin/model-relay"
cp packaging/debian/relay.env                 "$PKGROOT/etc/model-relay/relay.env"
cp packaging/debian/control                   "$PKGROOT/DEBIAN/control"
cp packaging/debian/postinst                  "$PKGROOT/DEBIAN/postinst"
cp packaging/debian/prerm                     "$PKGROOT/DEBIAN/prerm"
cp packaging/debian/postrm                    "$PKGROOT/DEBIAN/postrm"

chmod 755 "$PKGROOT/usr/bin/model-relay" \
          "$PKGROOT/DEBIAN/postinst" "$PKGROOT/DEBIAN/prerm" "$PKGROOT/DEBIAN/postrm"
chmod 644 "$PKGROOT/opt/model-relay/relay.py" "$PKGROOT/opt/model-relay/translate.py" \
          "$PKGROOT/lib/systemd/system/model-relay.service" \
          "$PKGROOT/lib/systemd/system/model-relay-translate.service" "$PKGROOT/DEBIAN/control"
chmod 600 "$PKGROOT/etc/model-relay/relay.env"

echo "/etc/model-relay/relay.env" > "$PKGROOT/DEBIAN/conffiles"

(
    cd "$PKGROOT"
    find . -type f ! -path './DEBIAN/*' | sed 's|^\./||' | sort \
        | xargs md5sum > DEBIAN/md5sums
)
dpkg-deb --root-owner-group -Zxz --build "$PKGROOT" \
    "$OUT/model-relay_${VER}_all.deb" >/dev/null
echo "    $OUT/model-relay_${VER}_all.deb  $(du -h "$OUT/model-relay_${VER}_all.deb" | cut -f1)"

echo
echo "完成。两个文件都在 $OUT/"
ls -la "$OUT"
