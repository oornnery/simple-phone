#!/usr/bin/env bash
# Static PIC PJSIP + Python-independent SWIG wrapper.
# PJSIP_VERSION=2.18; PJSIP_TLS=1|0; PJSIP_JOBS=<parallel make jobs>
# OPENSSL_VERSION=3.5.10 (LTS), built static into the prefix when TLS is on.
# PJSIP_PREFIX=<repo>/build/pjsip; PJSIP_SRC=<repo>/build/pjproject
# PJSIP_TARGET=android-x86_64|android-arm64_v8a cross-builds with the NDK of
# ANDROID_HOME (unset: this machine).
# --check only validates existing outputs; it never downloads or compiles.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="${PJSIP_VERSION:-2.18}"
PREFIX="${PJSIP_PREFIX:-$ROOT/build/pjsip}"
SRC="${PJSIP_SRC:-$ROOT/build/pjproject}"
OUT="$ROOT/src/simple_phone/_native"
# absolute, without `realpath -m` (GNU only): the paths may not exist yet
absolute() { case "$1" in /*) echo "$1" ;; *) echo "$PWD/$1" ;; esac; }
PREFIX="$(absolute "$PREFIX")"
SRC="$(absolute "$SRC")"
TLS="${PJSIP_TLS:-1}"
OPENSSL_VERSION="${OPENSSL_VERSION:-3.5.10}"
OPENSSL_SRC="$ROOT/build/openssl"
SSL_PREFIX="$PREFIX/openssl"
TARGET="${PJSIP_TARGET:-}"
case "$TARGET" in
    "") ;;
    android-x86_64) HOST=x86_64-linux-android; SSL_TARGET=android-x86_64 ;;
    android-arm64_v8a) HOST=aarch64-linux-android; SSL_TARGET=android-arm64 ;;
    *) echo "Unknown PJSIP_TARGET: $TARGET" >&2; exit 2 ;;
esac
case "$TLS" in 0|1) ;; *) echo "PJSIP_TLS must be 0 or 1" >&2; exit 2 ;; esac
case "${1:-}" in
    ""|--check) ;;
    *) echo "Usage: bash scripts/build_pjsip.sh [--check]" >&2; exit 2 ;;
esac

check_outputs() {
    for file in "$OUT/pjsua2.py" "$OUT/pjsua2_wrap.cpp" "$OUT/_build.py" \
        "$PREFIX/lib/pkgconfig/libpjproject.pc" "$PREFIX/include/pj/config_site.h" \
        "$PREFIX/include/pj/compat/os_auto.h"; do
        [[ -f "$file" ]] || { echo "Native build missing: $file" >&2; return 1; }
    done
    grep -Fq "PJSIP_VERSION = \"$VERSION\"" "$OUT/_build.py" || {
        echo "Native wrapper version differs from PJSIP_VERSION=$VERSION" >&2; return 1;
    }
    grep -Eq "^Version: ${VERSION//./\\.}$" "$PREFIX/lib/pkgconfig/libpjproject.pc" || return 1
    cmp -s "$ROOT/packaging/config_site.h" "$PREFIX/include/pj/config_site.h" || {
        echo "Native limits differ from packaging/config_site.h" >&2; return 1;
    }
    local compiled_tls=0
    if grep -Eq '^#define PJ_HAS_SSL_SOCK[[:space:]]+1' "$PREFIX/include/pj/compat/os_auto.h"; then
        compiled_tls=1
    fi
    [[ "$compiled_tls" == "$TLS" ]] || {
        echo "Native TLS configuration differs from PJSIP_TLS=$TLS" >&2; return 1;
    }
    [[ "$TLS" == 0 ]] || grep -qs "^Version: ${OPENSSL_VERSION//./\\.}$" \
        "$SSL_PREFIX/lib/pkgconfig/openssl.pc" || {
        echo "Native OpenSSL differs from OPENSSL_VERSION=$OPENSSL_VERSION" >&2; return 1;
    }
    compgen -G "$PREFIX/lib/libpjsua2*.a" >/dev/null || return 1
    grep -q "def redirectTarget" "$OUT/pjsua2.py" || {
        echo "Native wrapper predates packaging/pjsua2_extra.i" >&2; return 1;
    }
}

if [[ "${1:-}" == --check ]]; then
    check_outputs
    exit
fi
HOST_ARGS=()
FLAGS="-O2 -fPIC -DNDEBUG"
if [[ -n "$TARGET" ]]; then
    # The NDK and the API level that CPython's Android/android-env.sh uses.
    NDK_VERSION=27.3.13750724
    API="${ANDROID_API_LEVEL:-24}"
    export ANDROID_NDK_ROOT="${ANDROID_HOME:?}/ndk/$NDK_VERSION"
    if [[ ! -f "$ANDROID_NDK_ROOT/package.xml" ]]; then
        yes | "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" "ndk;$NDK_VERSION" >/dev/null
    fi
    TOOLS="$ANDROID_NDK_ROOT/toolchains/llvm/prebuilt/linux-x86_64/bin"
    export PATH="$TOOLS:$PATH"
    export CC="$TOOLS/$HOST$API-clang" CXX="$TOOLS/$HOST$API-clang++"
    export AR="$TOOLS/llvm-ar" RANLIB="$TOOLS/llvm-ranlib"
    export TARGET_ABI="${TARGET#android-}"
    # 16 KB pages, which Google Play asks for
    export LDFLAGS="-Wl,-z,max-page-size=16384"
    FLAGS+=" -D__BIONIC_NO_PAGE_SIZE_MACRO"
    # OpenSL ES: the only sound back end that needs neither the JVM nor Java
    FLAGS+=" -DPJMEDIA_AUDIO_DEV_HAS_OPENSL=1 -DPJMEDIA_AUDIO_DEV_HAS_ANDROID_JNI=0"
    HOST_ARGS=(--host="$HOST")
fi
for tool in git make pkg-config swig "${CC:-cc}" "${CXX:-c++}"; do
    command -v "$tool" >/dev/null || { echo "Missing build tool: $tool" >&2; exit 1; }
done
swig_version="$(swig -version | awk '/SWIG Version/{print $3}')"
IFS=. read -r swig_major swig_minor _ <<< "$swig_version"
if (( swig_major < 4 || (swig_major == 4 && swig_minor < 2) )); then
    echo "SWIG >= 4.2 required; found $swig_version" >&2
    exit 1
fi
if [[ "$(uname)" == Linux && -z "$TARGET" ]]; then  # macOS uses CoreAudio
    pkg-config --exists alsa || { echo "Install the ALSA development headers first." >&2; exit 1; }
fi
JOBS="${PJSIP_JOBS:-$(getconf _NPROCESSORS_ONLN)}"
[[ "$JOBS" =~ ^[1-9][0-9]*$ ]] || { echo "PJSIP_JOBS must be positive." >&2; exit 2; }
mkdir -p "$OUT" "$(dirname "$SRC")" "$PREFIX"
# Static, so a wheel needs no OpenSSL of the system (and no other version of it
# can take its place). Only the libraries: no programs, tests or manuals.
build_openssl() {
    [[ -f "$SSL_PREFIX/lib/pkgconfig/openssl.pc" ]] \
        && grep -q "^Version: ${OPENSSL_VERSION//./\\.}$" "$SSL_PREFIX/lib/pkgconfig/openssl.pc" \
        && return
    local source="$OPENSSL_SRC-$OPENSSL_VERSION"
    if [[ ! -d "$source" ]]; then
        git clone --depth 1 --branch "openssl-$OPENSSL_VERSION" \
            https://github.com/openssl/openssl.git "$source"
    fi
    (
        cd "$source"
        ./Configure ${SSL_TARGET:+"$SSL_TARGET" "-D__ANDROID_API__=$API"} \
            --prefix="$SSL_PREFIX" --openssldir=/etc/ssl --libdir=lib \
            no-shared no-module no-apps no-tests no-docs -fPIC
        make -j"$JOBS"
        make install_dev
    )
}
SSL_ARGS=(--disable-ssl)
if [[ "$TLS" == 1 ]]; then
    build_openssl
    SSL_ARGS=(--with-ssl="$SSL_PREFIX")
    # A static libcrypto needs dlopen and pthread, not in libc before glibc 2.34
    # (manylinux_2_28): without them, configure finds no OpenSSL.
    if [[ -n "$TARGET" ]]; then
        SSL_ARGS+=(LIBS="-ldl")
    elif [[ "$(uname)" == Linux ]]; then
        SSL_ARGS+=(LIBS="-ldl -lpthread")
    fi
fi
if [[ ! -d "$SRC" ]]; then
    git clone --depth 1 --branch "$VERSION" https://github.com/pjsip/pjproject.git "$SRC"
fi
[[ -f "$SRC/configure" ]] || { echo "PJSIP_SRC is not a PJPROJECT checkout: $SRC" >&2; exit 1; }
source_part() {
    sed -n "s/^export PJ_VERSION_$1[[:space:]]*:=[[:space:]]*//p" "$SRC/version.mak"
}
source_version="$(source_part MAJOR).$(source_part MINOR)"
revision="$(source_part REV)"
[[ -z "$revision" ]] || source_version+=".$revision"
source_version+="$(source_part SUFFIX)"
[[ "$source_version" == "$VERSION" ]] || {
    echo "PJSIP_SRC contains $source_version, but PJSIP_VERSION requests $VERSION" >&2
    exit 1
}
# Reconfiguration changes (TLS/limits/compiler flags) must not reuse old objects.
if [[ -f "$SRC/build.mak" ]]; then
    make -C "$SRC" distclean
fi
cp "$ROOT/packaging/config_site.h" "$SRC/pjlib/include/pj/config_site.h"
cd "$SRC"
./configure ${HOST_ARGS[@]+"${HOST_ARGS[@]}"} --prefix="$PREFIX" --disable-video \
    "${SSL_ARGS[@]}" CFLAGS="$FLAGS" CXXFLAGS="$FLAGS"
if [[ -n "$TARGET" ]]; then
    # guid_android.c asks Java for each Call-ID. Python loads the extension with
    # dlopen, so PJLIB has no JVM: use the generator written in C.
    sed -i 's/guid_android\.o/guid_simple.o/' pjlib/build/os-auto.mak
    grep -q 'guid_simple\.o' pjlib/build/os-auto.mak
fi
make dep
make -j"$JOBS"
make install
# pjsua2.i plus our additions; next to it, so its %include lines resolve.
INTERFACE="$SRC/pjsip-apps/src/swig/simple_phone_pjsua2.i"
cat "$SRC/pjsip-apps/src/swig/pjsua2.i" "$ROOT/packaging/pjsua2_extra.i" > "$INTERFACE"
swig -c++ -python -threads -doxygen -w312 \
    -I"$SRC/pjlib/include" -I"$SRC/pjlib-util/include" \
    -I"$SRC/pjmedia/include" -I"$SRC/pjsip/include" -I"$SRC/pjnath/include" \
    -outdir "$OUT" -o "$OUT/pjsua2_wrap.cpp" "$INTERFACE"
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
build_id="$(sha256 "$PREFIX"/lib/*.a | sha256 | awk '{print $1}')"
printf 'PJSIP_VERSION = "%s"\nPJSIP_TLS = %s\nPJSIP_BUILD_ID = "%s"\n' \
    "$VERSION" "$TLS" "$build_id" > "$OUT/_build.py"
check_outputs
echo "PJSIP $VERSION (TLS=$TLS) installed in $PREFIX; wrapper generated in $OUT"
