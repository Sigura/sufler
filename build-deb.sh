#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# build-deb.sh — Debian package build script for the Sufler hub
#
# Builds the hub (Python) and its page (TypeScript) into one .deb and puts it
# in ./release. The package holds the hub with its Python libraries under
# /opt/<name>, a launcher and a menu entry. It runs on the system's python3.
# The speech service (speech/) is not packaged: it runs from the checkout.
#
# Usage:
#   ./build-deb.sh [OPTIONS]
#
# Options:
#   --clean             Remove earlier build output before building
#   --smoke-test        Unpack the .deb, start the hub for a few seconds and
#                       fetch its page
#   --install           Install the .deb with apt after a successful build
#   --no-color          Disable colored output (for CI)
#   --ci                CI mode: --no-color and no sudo prompt for --install
#   --help, -h          Show this help message
#
# Prerequisite auto-detection & repair:
#   • Linux with dpkg  — a .deb can't be built on another system
#   • python3 3.12+    — the system one: the package depends on its version
#   • uv               — builds the wheel and collects the Python libraries
#   • node and npm     — compile the page; the TypeScript
#                        compiler is installed into node_modules when missing
#   • dpkg-deb         — builds the .deb
#
#   When prerequisites are missing, the script prints the command that
#   installs them and exits with a clear error message.
#
# The package is built for this machine's architecture and for the minor
# version of its python3: build on the release you install it on.
#
# Examples:
#   ./build-deb.sh                          # package in ./release
#   ./build-deb.sh --smoke-test             # package, started once
#   ./build-deb.sh --clean --install        # rebuild and install
#   ./build-deb.sh --ci --smoke-test        # CI pipeline
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# The project root is the nearest folder with pyproject.toml: the script may live in scripts/.
PROJECT_DIR="$SCRIPT_DIR"
while [[ ! -f "$PROJECT_DIR/pyproject.toml" && "$PROJECT_DIR" != "/" ]]; do
    PROJECT_DIR="$(dirname "$PROJECT_DIR")"
done
if [[ ! -f "$PROJECT_DIR/pyproject.toml" ]]; then
    echo "No pyproject.toml found in ${SCRIPT_DIR} or above it."
    echo "Put this script in the project root or in a folder inside the project."
    exit 1
fi
cd "$PROJECT_DIR"
# Usage: project_field <key>   (a quoted value of the [project] table)
project_field() {
    awk -v key="$1" '/^\[/ { in_project = ($0 == "[project]") }
        in_project && $1 == key && $2 == "=" { sub(/^[^"]*"/, ""); sub(/".*$/, ""); print; exit }' pyproject.toml
}
PROJECT_NAME="$(project_field name)"
PROJECT_NAME="${PROJECT_NAME:-$(basename "$PROJECT_DIR")}"
PROJECT_VERSION="$(project_field version)"
PROJECT_DESCRIPTION="$(project_field description)"

# ── Defaults ────────────────────────────────────────────────────────────────
DO_CLEAN=false
DO_SMOKE=false
DO_INSTALL=false
USE_COLOR=true
CI_MODE=false
SHOW_HELP=false
REQUIRED_PYTHON_MINOR=12
SMOKE_SECONDS=5
BUILD_DIR="build/deb"

# ── Parse arguments ─────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
    case "$1" in
        --clean)
            DO_CLEAN=true
            shift
            ;;
        --smoke-test)
            DO_SMOKE=true
            shift
            ;;
        --install)
            DO_INSTALL=true
            shift
            ;;
        --no-color)
            USE_COLOR=false
            shift
            ;;
        --ci)
            CI_MODE=true
            USE_COLOR=false
            shift
            ;;
        --help|-h)
            SHOW_HELP=true
            shift
            ;;
        *)
            echo "Unknown option: $1"
            echo "Run '$0 --help' for usage."
            exit 1
            ;;
    esac
done

# ── Help ─────────────────────────────────────────────────────────────────────
if $SHOW_HELP; then
    awk '/^# =+$/ { n++; next } n == 1 { sub(/^# ?/, ""); print }' "$0"
    exit 0
fi

# ── Color helpers ───────────────────────────────────────────────────────────
if $USE_COLOR; then
    RED='\033[0;31m'
    GREEN='\033[0;32m'
    YELLOW='\033[1;33m'
    BLUE='\033[0;34m'
    BOLD='\033[1m'
    NC='\033[0m'
else
    RED=''; GREEN=''; YELLOW=''; BLUE=''; BOLD=''; NC=''
fi

# ── Logging helpers ─────────────────────────────────────────────────────────
info()    { echo -e "${GREEN}[info]${NC}  $*"; }
warn()    { echo -e "${YELLOW}[warn]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*"; }
header()  { echo -e "\n${BLUE}${BOLD}═══ $* ═══${NC}\n"; }
success() { echo -e "\n${GREEN}${BOLD}✓ $*${NC}\n"; }
fix()     { echo -e "  ${BLUE}💡 Fix:${NC} $*"; }

# Usage: fail_check "description" "fix instruction"
fail_check() {
    MISSING+=("$1")
    FIXES+=("$2")
}

# ── Banner ──────────────────────────────────────────────────────────────────
header "Debian Package Builder: ${PROJECT_NAME}"
echo "  Project:       ${PROJECT_DIR}"
echo "  Version:       ${PROJECT_VERSION}"
echo "  Clean:         ${DO_CLEAN}"
echo "  Smoke test:    ${DO_SMOKE}"
echo "  Install:       ${DO_INSTALL}"
echo "  CI mode:       ${CI_MODE}"
echo ""

# =============================================================================
# PREREQUISITE CHECKS
# =============================================================================
header "Checking prerequisites"

MISSING=()
FIXES=()
APT_PACKAGES=()

# ── Operating system ────────────────────────────────────────────────────────
if [[ "$(uname -s)" != "Linux" ]]; then
    error "A .deb can only be built on Linux (this is $(uname -s))."
    fix "Run this script on Ubuntu or Debian, on the architecture the package is for."
    exit 1
fi
if command -v dpkg &>/dev/null; then
    DEB_ARCH="$(dpkg --print-architecture)"
    info "System: $(. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-Linux}"), ${DEB_ARCH}"
else
    DEB_ARCH=""
    fail_check "dpkg not found: this is not a Debian-based system" \
        "Build on Ubuntu or Debian. On other distributions run the hub from the checkout: uv run sufler run"
fi

# ── Project files ───────────────────────────────────────────────────────────
if [[ -z "$PROJECT_VERSION" ]]; then
    fail_check "pyproject.toml has no version in [project]" "Add version = \"...\" to the [project] table."
fi
for needed in web/page.ts package.json; do
    if [[ ! -f "$needed" ]]; then
        fail_check "${needed} not found in ${PROJECT_DIR}" "Run the script from a full checkout of the repository."
    fi
done

# ── System Python ───────────────────────────────────────────────────────────
# The package runs on /usr/bin/python3, so its libraries are collected for that one,
# not for a Python from uv, conda or a virtual environment that is first on PATH.
SYSTEM_PYTHON="/usr/bin/python3"
PYTHON_MINOR=""
info "Required: python3 3.${REQUIRED_PYTHON_MINOR}+ at ${SYSTEM_PYTHON}"
if [[ -x "$SYSTEM_PYTHON" ]]; then
    PYTHON_MINOR="$("$SYSTEM_PYTHON" -c 'import sys; print(sys.version_info.minor)')"
    if [[ "$PYTHON_MINOR" -ge "$REQUIRED_PYTHON_MINOR" ]]; then
        info "Python: 3.${PYTHON_MINOR} at ${SYSTEM_PYTHON}"
    else
        fail_check "${SYSTEM_PYTHON} is Python 3.${PYTHON_MINOR}; the hub needs 3.${REQUIRED_PYTHON_MINOR}+" \
            "Build on a release with python3 3.${REQUIRED_PYTHON_MINOR} or newer (Ubuntu 24.04, Debian 13)."
    fi
else
    fail_check "${SYSTEM_PYTHON} not found" "Install the 'python3' package."
    APT_PACKAGES+=("python3")
fi

# ── Build tools ─────────────────────────────────────────────────────────────
# Usage: need_tool <command> <apt package or ""> <what uses it> [fix when not in apt]
need_tool() {
    if command -v "$1" &>/dev/null; then
        info "$1: $(command -v "$1")"
    elif [[ -n "$2" ]]; then
        fail_check "$1 not found ($3)" "Install the '$2' package."
        APT_PACKAGES+=("$2")
    else
        fail_check "$1 not found ($3)" "$4"
    fi
}
need_tool uv "" "builds the wheel and collects the Python libraries" \
    "Install uv: curl -LsSf https://astral.sh/uv/install.sh | sh"
need_tool node nodejs "runs the TypeScript compiler"
need_tool npm npm "installs and runs the TypeScript compiler"
need_tool dpkg-deb dpkg "builds the .deb"

# ── Smoke test and install tools (only when asked for) ──────────────────────
if $DO_SMOKE; then
    need_tool curl curl "--smoke-test fetches the hub's page with it"
fi

SUDO=()
if $DO_INSTALL; then
    if ! command -v apt-get &>/dev/null; then
        fail_check "--install needs apt-get" "Install the package by hand: sudo dpkg -i release/<file>.deb"
    elif [[ "$(id -u)" -ne 0 ]]; then
        if ! command -v sudo &>/dev/null; then
            fail_check "--install needs root or sudo" "Run the script as root, or install sudo."
        elif $CI_MODE; then
            # No terminal in CI: fail instead of waiting for a password.
            SUDO=(sudo -n)
        else
            SUDO=(sudo)
        fi
    fi
fi

# ── Report ──────────────────────────────────────────────────────────────────
if [[ ${#MISSING[@]} -gt 0 ]]; then
    echo ""
    error "${#MISSING[@]} prerequisite(s) missing:"
    for i in "${!MISSING[@]}"; do
        echo -e "  ${RED}✗${NC} ${MISSING[$i]}"
        fix "${FIXES[$i]}"
    done
    if [[ ${#APT_PACKAGES[@]} -gt 0 ]]; then
        echo ""
        echo "  Install everything at once:"
        echo "    sudo apt install ${APT_PACKAGES[*]}"
    fi
    exit 1
fi
success "All prerequisites met"

# =============================================================================
# BUILD
# =============================================================================
PKG_NAME="$PROJECT_NAME"
STAGE="${BUILD_DIR}/${PKG_NAME}_${PROJECT_VERSION}_${DEB_ARCH}"
APP_DIR="${STAGE}/opt/${PKG_NAME}"
DEB_SRC="${BUILD_DIR}/${PKG_NAME}_${PROJECT_VERSION}_${DEB_ARCH}.deb"

if $DO_CLEAN; then
    header "Cleaning previous build artifacts"
    rm -rf "$BUILD_DIR" src/"${PKG_NAME}"/web/*.js
    info "Removed ${BUILD_DIR}/ and the compiled page"
fi

header "Building .deb"
BUILD_START=$SECONDS

# A package or a file left by an earlier build must not be picked up below.
rm -rf "$STAGE" "$DEB_SRC" "${BUILD_DIR}/wheel"
mkdir -p "$APP_DIR/bin" "$APP_DIR/lib" \
    "$STAGE/usr/bin" "$STAGE/usr/share/applications" "$STAGE/DEBIAN"

info "Compiling the page (TypeScript)"
if [[ ! -x node_modules/.bin/tsc || ! -f node_modules/mermaid/dist/mermaid.min.js ]]; then
    npm install --no-audit --no-fund \
        || {
            error "npm install failed."
            fix "The TypeScript compiler comes from the npm registry: check the network or the proxy,
           then run:  npm install"
            exit 1
        }
fi
npm run --silent build \
    || {
        error "TypeScript build failed."
        fix "The compiler's messages are above. The same build runs with:  npm run build"
        exit 1
    }

info "Building the wheel"
uv build --wheel --out-dir "${BUILD_DIR}/wheel" \
    || {
        error "uv build failed."
        fix "Common causes and solutions:
           • The build backend could not be downloaded → check the network or the proxy
           • pyproject.toml is not valid → uv's message above names the line"
        exit 1
    }
shopt -s nullglob
WHEELS=("${BUILD_DIR}"/wheel/*.whl)
shopt -u nullglob
if [[ ${#WHEELS[@]} -ne 1 ]]; then
    error "Expected one wheel in ${BUILD_DIR}/wheel, found ${#WHEELS[@]}."
    exit 1
fi

info "Collecting the hub and its libraries for Python 3.${PYTHON_MINOR}"
uv pip install --quiet --python "$SYSTEM_PYTHON" --target "$APP_DIR/lib" "${WHEELS[0]}" \
    || {
        error "Collecting the Python libraries failed."
        fix "Common causes and solutions:
           • A library could not be downloaded → check the network or the proxy
           • No wheel of a library for Python 3.${PYTHON_MINOR} on ${DEB_ARCH} → uv's message above names it"
        exit 1
    }
# The console scripts written by the installer point at the build machine's paths.
rm -rf "$APP_DIR/lib/bin"

# The launcher finds the libraries beside itself, so it also runs from an unpacked package.
cat > "$APP_DIR/bin/${PKG_NAME}" <<LAUNCHER
#!/bin/sh
here="\$(dirname "\$(readlink -f "\$0")")"
PYTHONPATH="\$here/../lib" exec ${SYSTEM_PYTHON} -m ${PKG_NAME} "\$@"
LAUNCHER
chmod 755 "$APP_DIR/bin/${PKG_NAME}"
ln -s "/opt/${PKG_NAME}/bin/${PKG_NAME}" "$STAGE/usr/bin/${PKG_NAME}"

cat > "$STAGE/usr/share/applications/${PKG_NAME}.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Sufler
Comment=${PROJECT_DESCRIPTION}
Exec=/opt/${PKG_NAME}/bin/${PKG_NAME} run --open
Icon=audio-input-microphone
Terminal=false
Categories=Office;
DESKTOP

cat > "$STAGE/usr/share/applications/${PKG_NAME}-meet.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Sufler Meet
Comment=Google Meet in the browser's Sufler profile
Exec=/opt/${PKG_NAME}/bin/${PKG_NAME} meet %u
Icon=camera-web
Terminal=false
Categories=Office;
Actions=teams;

[Desktop Action teams]
Name=Microsoft Teams
Exec=/opt/${PKG_NAME}/bin/${PKG_NAME} meet teams
DESKTOP

MAINTAINER="$(git config user.name 2>/dev/null || true) <$(git config user.email 2>/dev/null || true)>"
[[ "$MAINTAINER" == " <>" || "$MAINTAINER" == *"<>" || "$MAINTAINER" == " <"* ]] && MAINTAINER="Unknown <unknown@example.com>"
cat > "$STAGE/DEBIAN/control" <<CONTROL
Package: ${PKG_NAME}
Version: ${PROJECT_VERSION}
Section: utils
Priority: optional
Architecture: ${DEB_ARCH}
Maintainer: ${MAINTAINER}
Depends: python3 (>= 3.${PYTHON_MINOR}), python3 (<< 3.$((PYTHON_MINOR + 1)))
Installed-Size: $(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)
Description: ${PROJECT_DESCRIPTION}
 The hub with its page. The speech service is not included.
CONTROL

find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE" -type f ! -path "$APP_DIR/bin/*" -exec chmod 644 {} +
dpkg-deb --root-owner-group --build "$STAGE" "$DEB_SRC" >/dev/null \
    || {
        error "dpkg-deb failed."
        fix "Its message is above. The files it packs are in ${STAGE}/"
        exit 1
    }

BUILD_DURATION=$((SECONDS - BUILD_START))

# =============================================================================
# VERIFY & COLLECT ARTIFACT
# =============================================================================
header "Checking the package"

PKG_NAME="$(dpkg-deb -f "$DEB_SRC" Package)"
PKG_VERSION="$(dpkg-deb -f "$DEB_SRC" Version)"
PKG_ARCH="$(dpkg-deb -f "$DEB_SRC" Architecture)"
PKG_INSTALLED_KB="$(dpkg-deb -f "$DEB_SRC" Installed-Size)"
PKG_DEPENDS="$(dpkg-deb -f "$DEB_SRC" Depends)"
PKG_MAINTAINER="$(dpkg-deb -f "$DEB_SRC" Maintainer)"
PKG_FILES="$(dpkg-deb --contents "$DEB_SRC" | awk '{ print $6 }')"

CHECK_FAILED=false
check_pkg() {
    if eval "$2"; then
        info "$1"
    else
        error "$1: failed"
        CHECK_FAILED=true
    fi
}
LAUNCHER="$(grep -E '^\./opt/[^/]+/bin/[^/]+$' <<<"$PKG_FILES" | head -1 || true)"
DESKTOP_ENTRY="$(grep -E '\.desktop$' <<<"$PKG_FILES" | head -1 || true)"

check_pkg "Package name and version are set (${PKG_NAME} ${PKG_VERSION})" '[[ -n "$PKG_NAME" && -n "$PKG_VERSION" ]]'
check_pkg "Architecture matches this machine (${PKG_ARCH})" '[[ "$PKG_ARCH" == "$DEB_ARCH" ]]'
check_pkg "Launcher is in the package (${LAUNCHER#.})" '[[ -n "$LAUNCHER" ]]'
check_pkg "Menu entry is in the package (${DESKTOP_ENTRY#.})" '[[ -n "$DESKTOP_ENTRY" ]]'
check_pkg "Hub is in the package" 'grep -q "/lib/${PKG_NAME}/hub.py$" <<<"$PKG_FILES"'
check_pkg "Compiled page is in the package" 'grep -q "/lib/${PKG_NAME}/web/page.js$" <<<"$PKG_FILES"'
for module in common coding debug done; do
    check_pkg "Page module ${module}.js is in the package" "grep -q \"/lib/\${PKG_NAME}/web/${module}.js\$\" <<<\"\$PKG_FILES\""
done
check_pkg "Diagram renderer is in the package" 'grep -q "/lib/${PKG_NAME}/web/mermaid.js$" <<<"$PKG_FILES"'
check_pkg "WebSocket library is bundled" 'grep -q "/lib/websockets/__init__.py$" <<<"$PKG_FILES"'
if $CHECK_FAILED; then
    error "The package is incomplete: ${DEB_SRC}"
    exit 1
fi
if [[ "$PKG_MAINTAINER" == Unknown* || "$PKG_MAINTAINER" == *example.com* ]]; then
    warn "Maintainer is a placeholder (${PKG_MAINTAINER}): it is taken from git's user.name and user.email; set them before publishing."
fi

RELEASE_DIR="./release"
mkdir -p "$RELEASE_DIR"
DEB_DST="${RELEASE_DIR}/$(basename "$DEB_SRC")"
cp "$DEB_SRC" "$DEB_DST"
info "Package ready: ${DEB_DST}"

# =============================================================================
# OPTIONAL: SMOKE TEST
# =============================================================================
if $DO_SMOKE; then
    header "Smoke test"
    SMOKE_DIR="$(mktemp -d)"
    trap 'rm -rf "$SMOKE_DIR"' EXIT
    dpkg-deb -x "$DEB_DST" "$SMOKE_DIR/root"
    SMOKE_BIN="$SMOKE_DIR/root/${LAUNCHER#./}"
    SMOKE_LOG="$SMOKE_DIR/app.log"
    SMOKE_PORT="$("$SYSTEM_PYTHON" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
    mkdir -p "$SMOKE_DIR/config" "$SMOKE_DIR/runtime"

    info "Starting ${LAUNCHER#.} on port ${SMOKE_PORT} for ${SMOKE_SECONDS}s..."
    # Its own config and state folders: the smoke test must not pick up a meeting of the real hub.
    # setsid gives the hub its own process group, so all of it can be stopped.
    XDG_CONFIG_HOME="$SMOKE_DIR/config" XDG_RUNTIME_DIR="$SMOKE_DIR/runtime" \
        setsid "$SMOKE_BIN" run --port "$SMOKE_PORT" >"$SMOKE_LOG" 2>&1 &
    SMOKE_PID=$!
    SMOKE_ALIVE=true
    SMOKE_PAGE=false
    for _ in $(seq "$SMOKE_SECONDS"); do
        sleep 1
        if ! kill -0 "$SMOKE_PID" 2>/dev/null; then
            SMOKE_ALIVE=false
            break
        fi
        if ! $SMOKE_PAGE && curl -fsS -m 2 "http://127.0.0.1:${SMOKE_PORT}/" 2>/dev/null | grep -q "<title>Sufler</title>" \
            && curl -fsS -m 2 -o /dev/null "http://127.0.0.1:${SMOKE_PORT}/page.js" 2>/dev/null; then
            SMOKE_PAGE=true
        fi
    done

    if $SMOKE_ALIVE; then
        kill -TERM -- "-$SMOKE_PID" 2>/dev/null || true
        wait "$SMOKE_PID" 2>/dev/null || true
        if grep -qE 'Traceback|Error: ' "$SMOKE_LOG"; then
            error "The hub stayed up but logged an error:"
            sed 's/^/    /' "$SMOKE_LOG" | head -40
            exit 1
        fi
        if ! $SMOKE_PAGE; then
            error "The hub stayed up but did not serve its page on port ${SMOKE_PORT}. Its output:"
            sed 's/^/    /' "$SMOKE_LOG" | head -40
            exit 1
        fi
        success "Hub started from the package, served its page and ran for ${SMOKE_SECONDS}s"
    else
        SMOKE_EXIT=0
        wait "$SMOKE_PID" || SMOKE_EXIT=$?
        error "The hub exited after start (exit code ${SMOKE_EXIT}). Its output:"
        sed 's/^/    /' "$SMOKE_LOG" | head -40
        fix "A ModuleNotFoundError points at a library that is not in the package; a SyntaxError at a
           python3 older than the one the package was built for."
        exit 1
    fi
fi

# ── Build summary ───────────────────────────────────────────────────────────
DEB_SIZE=$(du -h "$DEB_DST" | cut -f1)
DEB_SHA256=$(sha256sum "$DEB_DST" | cut -d' ' -f1)

header "Build Summary"
echo "  Package:      ${DEB_DST}"
echo "  Name:         ${PKG_NAME}"
echo "  Version:      ${PKG_VERSION}"
echo "  Architecture: ${PKG_ARCH}"
echo "  Size:         ${DEB_SIZE} (installed: $((PKG_INSTALLED_KB / 1024)) MB)"
echo "  SHA256:       ${DEB_SHA256:0:16}..."
echo "  Duration:     ${BUILD_DURATION}s"
echo "  Depends:      ${PKG_DEPENDS}"
echo ""
echo "  Install:      sudo apt install ${DEB_DST}"
echo "  Remove:       sudo apt remove ${PKG_NAME}"
echo ""

success ".deb built successfully: ${DEB_DST}"

# =============================================================================
# OPTIONAL: INSTALL
# =============================================================================
if $DO_INSTALL; then
    header "Installing ${PKG_NAME} with apt"
    # apt needs a path with a slash to treat the argument as a file; --reinstall replaces the same version,
    # --allow-downgrades an older one.
    APT_LOG="${RELEASE_DIR}/apt-install.log"
    # dpkg rewrites the package's file list when it unpacks it: newer than this marker = this run installed it.
    APT_MARK="${RELEASE_DIR}/.apt-install-start"
    touch "$APT_MARK"
    if ! "${SUDO[@]}" apt-get install -y --reinstall --allow-downgrades "$DEB_DST" 2>&1 | tee "$APT_LOG"; then
        # apt's last line only says dpkg failed; dpkg's reason is further up, among the notices.
        error "apt install failed. What dpkg reported (all of apt's output is in ${APT_LOG}):"
        awk '/^dpkg|^E: |error processing|returned error exit status|Depends:|unmet/ &&
             !/^E: Sub-process \/usr\/bin\/dpkg returned/ { print "    " $0; if (++n == 20) exit }' "$APT_LOG"
        PKG_STATE=$(dpkg-query -W -f='${db:Status-Abbrev}' "$PKG_NAME" 2>/dev/null) || PKG_STATE="not installed"
        echo "    State of ${PKG_NAME} now: ${PKG_STATE} (ii = installed, rc = removed; anything else = left half-done)"
        # Read from dpkg's database, not apt's output: dpkg's messages follow the system language.
        OTHER_BROKEN=$(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 2>/dev/null |
            awk -v me="$PKG_NAME" '$2 != me && (substr($1, 2, 1) !~ /[incWt]/ || substr($1, 3, 1) == "R") { print $2 }')
        INSTALLED_VERSION=$(dpkg-query -W -f='${Version}' "$PKG_NAME" 2>/dev/null) || INSTALLED_VERSION=""
        ONLY_OTHERS_FAILED=false
        UNPACKED_NOW=false
        [[ /var/lib/dpkg/info/${PKG_NAME}.list -nt "$APT_MARK" ]] && UNPACKED_NOW=true
        [[ "$PKG_STATE" == ii* && "$INSTALLED_VERSION" == "$PKG_VERSION" && $UNPACKED_NOW == true && -n "$OTHER_BROKEN" ]] && ONLY_OTHERS_FAILED=true
        if $ONLY_OTHERS_FAILED; then
            warn "${PKG_NAME} itself installed fine. apt failed on other packages of this system, left half-configured:"
            echo "$OTHER_BROKEN" | sed 's/^/        /'
            fix "Not caused by ${PKG_NAME}: apt fails like this on every install until those packages configure.
           See their error with:  sudo dpkg --configure -a
           (kernel headers that fail usually mean a DKMS module, e.g. the NVIDIA driver, does not build
           for that kernel: the log is in /var/lib/dkms/<module>/<version>/build/make.log)"
        elif [[ "$PKG_STATE" != "not installed" && "$PKG_STATE" != ii* && "$PKG_STATE" != rc* ]]; then
            fix "An earlier install was left half-done. Clear it, then run this script again:
               sudo dpkg --remove --force-remove-reinstreq ${PKG_NAME}"
        else
            fix "Common solutions:
           • Unmet dependencies → the package was built for another python3 than this system has;
               rebuild it here
           • Inspect the package:  dpkg-deb --info ${DEB_DST}"
        fi
        $ONLY_OTHERS_FAILED || exit 1
    fi
    success "${PKG_NAME} ${PKG_VERSION} installed: start it from the applications menu or with '${PKG_NAME} run --open'"
fi

success "All done: ${DEB_DST}$($DO_INSTALL && echo " built and installed" || echo " built")"

