#!/bin/bash
# Replace Debian's vulnerable libexpat1 with the upstream fix for CVE-2026-137992.
#
# Trixie, trixie-security, and sid still ship expat <= 2.11.0 with no fixed
# package (Debian tracker: unfixed). The worker cannot drop the library:
# tesseract, cairo, and fontconfig need libexpat.so.1. Upstream commit
# ae1ada35 (PR 1537) fixes the duplicate-attribute check; 2.12.0 is not
# released yet, so the shared library is built from that commit and the
# Debian package is removed from the image.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

EXPAT_COMMIT=ae1ada35c87169f48202ac37b007c27c92cc5a61
EXPAT_SHA256=9291641bd1850a47efd0682ba3c5f4cab645c9d20595588d71aeb0657de7b149
EXPAT_URL="https://github.com/libexpat/libexpat/archive/${EXPAT_COMMIT}.tar.gz"

apt-get install -y --no-install-recommends \
  autoconf \
  automake \
  g++ \
  gcc \
  libtool \
  make \
  pkg-config

workdir="$(mktemp -d)"
trap 'rm -rf -- "$workdir"' EXIT
curl -fsSL --retry 3 --max-time 120 -o "$workdir/expat.tar.gz" "$EXPAT_URL"
echo "${EXPAT_SHA256}  $workdir/expat.tar.gz" | sha256sum -c
tar -xzf "$workdir/expat.tar.gz" -C "$workdir"
src="$workdir/libexpat-${EXPAT_COMMIT}/expat"
# Vulnerable 2.11.0 only de-duplicates ATTLIST entries when the declaration
# has a default value or is an ID. The fix looks the name up unconditionally.
if grep -F 'if (value || isId)' "$src/lib/xmlparse.c" >/dev/null; then
  echo "expat source still has the CVE-2026-137992 guard" >&2
  exit 1
fi
if ! grep -F 'lookup(parser, &(type->defaultAttForName), attId->name, 0);' \
  "$src/lib/xmlparse.c" >/dev/null; then
  echo "expat source is missing the duplicate-attribute lookup" >&2
  exit 1
fi

(
  cd "$src"
  ./buildconf.sh
  ./configure --prefix=/usr/local --disable-static
  make -j"$(nproc)"
  make install
)
ldconfig

cat >"$workdir/expat-smoke.c" <<'EOF'
#include <expat.h>
#include <stdio.h>
#include <string.h>
static const char doc[] =
    "<?xml version=\"1.0\"?><!DOCTYPE a [<!ELEMENT a EMPTY>"
    "<!ATTLIST a x CDATA #IMPLIED>]><a/>";
int main(void) {
  XML_Parser parser = XML_ParserCreate(NULL);
  enum XML_Status status = XML_Parse(parser, doc, (int)strlen(doc), 1);
  printf("%s\n", XML_ExpatVersion());
  XML_ParserFree(parser);
  return status == XML_STATUS_OK ? 0 : 1;
}
EOF
gcc -O2 -o "$workdir/expat-smoke" "$workdir/expat-smoke.c" \
  -I/usr/local/include -L/usr/local/lib -lexpat -Wl,-rpath,/usr/local/lib
"$workdir/expat-smoke" | grep -F 'expat_2.11.0'

apt-get purge -y autoconf automake g++ gcc libtool make pkg-config
apt-get autoremove -y --purge

# Drop the vulnerable Debian package only after the patched SONAME is installed.
# Later apt operations in this image would try to restore it, so this stays last.
dpkg --purge --force-depends libexpat1
ldconfig

if dpkg-query -W -f='${db:Status-Status}' libexpat1 2>/dev/null | grep -qx installed; then
  echo "libexpat1 Debian package is still installed" >&2
  exit 1
fi

shopt -s nullglob
fontconfig_matches=(/usr/lib/*/libfontconfig.so.1)
if [ "${#fontconfig_matches[@]}" -ne 1 ]; then
  echo "expected exactly one libfontconfig.so.1" >&2
  printf '%s\n' "${fontconfig_matches[@]}" >&2
  exit 1
fi
fontconfig="${fontconfig_matches[0]}"
if ! ldd "$fontconfig" | grep -F 'libexpat.so.1 => /usr/local/lib/libexpat.so.1'; then
  echo "fontconfig is not using the patched libexpat" >&2
  ldd "$fontconfig" >&2 || true
  exit 1
fi
echo "CVE-2026-137992: Debian libexpat1 removed; fontconfig uses /usr/local/lib/libexpat.so.1"
