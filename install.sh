#!/usr/bin/env bash
# AnimWall installer — for the current user, no root needed
# (except to install system packages, with your consent).
#
#   ./install.sh              graphical installer (terminal if not possible)
#   ./install.sh -c           in the terminal
#   ./install.sh -c --yes     in the terminal, no questions
#   ./install.sh --remove     uninstall (add -c for the terminal)
#   ./install.sh --check      system and dependency status (script-readable)
#   ./install.sh --help
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN="$HOME/.local/bin"
APP_DIR="$DATA/animwall/app"
UUID="animwall@animwall"
APP_ID="app.animwall.AnimWall"
EXT_DIR="$DATA/gnome-shell/extensions/$UUID"
DESKTOP="$DATA/applications/$APP_ID.desktop"
ICONS="$DATA/icons/hicolor"
# Older identifiers, removed when updating.
OLD_UUIDS=("animwall@kakor")
OLD_DESKTOPS=("io.github.kakor.AnimWall.desktop")

MODE=install      # install | remove | check
UI=auto           # auto | cli | gui-backend
ASSUME_YES=0
WITH_DEPS=1

usage() {
    sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

for arg in "$@"; do
    case "$arg" in
        -c|--cli) UI=cli ;;
        -y|--yes) ASSUME_YES=1 ;;
        --remove|--uninstall) MODE=remove ;;
        --check) MODE=check ;;
        --no-deps) WITH_DEPS=0 ;;
        --gui-backend) UI=gui-backend; ASSUME_YES=1 ;;  # used by the GUI
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

# ------------------------------------------------------------------ output

if [[ -t 1 && $UI == cli ]]; then
    B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; D=$'\e[2m'; N=$'\e[0m'
else
    B=; G=; Y=; R=; D=; N=
fi
step()  { echo "${B}==>${N} ${B}$*${N}"; }
ok()    { echo "  ${G}✔${N} $*"; }
warn()  { echo "  ${Y}⚠${N} $*"; }
fail()  { echo "  ${R}✘${N} $*"; }

ask() {  # ask "question" → 0 for yes
    ((ASSUME_YES)) && return 0
    local answer
    read -r -p "  $1 [Y/n] " answer || return 1
    [[ -z $answer || $answer =~ ^[yYoO] ]]
}

# ------------------------------------------------------------ distribution

# The family comes from /etc/os-release (ID and ID_LIKE), so derivatives are
# recognized too: EndeavourOS → arch, Pop!_OS → debian, Nobara → fedora…
DISTRO_NAME="unknown"
DISTRO_ID=""
DISTRO_LOGO=""
FAMILY=""
PM=""
if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_NAME="${PRETTY_NAME:-${NAME:-unknown}}"
    DISTRO_ID="${ID:-}"
    DISTRO_LOGO="${LOGO:-}"
    case " ${ID:-} ${ID_LIKE:-} " in
        *" arch "*|*" archlinux "*|*" manjaro "*) FAMILY=arch; PM=pacman ;;
        *" debian "*|*" ubuntu "*) FAMILY=debian; PM=apt-get ;;
        *" fedora "*|*" rhel "*|*" centos "*) FAMILY=fedora; PM=dnf ;;
        *suse*) FAMILY=suse; PM=zypper ;;
        *" void "*) FAMILY=void; PM=xbps-install ;;
    esac
fi
# Unknown os-release: guess from the package manager that is present.
if [[ -z $PM ]]; then
    for candidate in pacman apt-get dnf zypper xbps-install; do
        if command -v "$candidate" >/dev/null 2>&1; then
            PM=$candidate
            case $candidate in
                pacman) FAMILY=arch ;; apt-get) FAMILY=debian ;; dnf) FAMILY=fedora ;;
                zypper) FAMILY=suse ;; xbps-install) FAMILY=void ;;
            esac
            break
        fi
    done
fi
# The family's package manager must really be there.
if [[ -n $PM ]] && ! command -v "$PM" >/dev/null 2>&1; then
    PM=""
fi

family_label() {
    case "$FAMILY" in
        arch) echo "Arch family" ;; debian) echo "Debian/Ubuntu family" ;;
        fedora) echo "Fedora family" ;; suse) echo "openSUSE family" ;;
        void) echo "Void" ;; *) echo "unsupported family" ;;
    esac
}

# Packages per family. Names missing from the repositories are skipped: what
# really works is checked afterwards (check_deps).
packages_for() {
    case "$FAMILY" in
        arch) echo python-gobject python-cairo gtk4 libadwaita gstreamer \
                   gst-plugins-base gst-plugins-good gst-plugins-bad \
                   gst-plugin-gtk4 gst-plugin-va gst-libav ffmpeg yt-dlp ;;
        debian) echo python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-4.0 \
                     gir1.2-adw-1 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
                     gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
                     gstreamer1.0-plugins-bad gstreamer1.0-libav gstreamer1.0-gtk4 \
                     ffmpeg yt-dlp ;;
        fedora) echo python3-gobject python3-cairo gtk4 libadwaita gstreamer1 \
                     gstreamer1-plugins-base gstreamer1-plugins-good \
                     gstreamer1-plugins-bad-free gstreamer1-plugin-gtk4 \
                     gstreamer1-plugin-libav ffmpeg-free yt-dlp ;;
        suse) echo python3-gobject python3-gobject-cairo python3-cairo \
                   typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 typelib-1_0-Gst-1_0 \
                   gstreamer-plugins-base gstreamer-plugins-good \
                   gstreamer-plugins-bad gstreamer-plugins-libav \
                   gstreamer-plugin-gtk4 gstreamer-plugins-rs ffmpeg yt-dlp ;;
        void) echo python3-gobject python3-cairo gtk4 libadwaita \
                   gstreamer1 gst-plugins-base1 gst-plugins-good1 \
                   gst-plugins-bad1 gst-libav gst-plugins-rs1 ffmpeg yt-dlp ;;
    esac
}

package_exists() {
    case "$PM" in
        pacman) pacman -Si "$1" >/dev/null 2>&1 || pacman -Qi "$1" >/dev/null 2>&1 ;;
        apt-get) [[ -n "$(apt-cache policy "$1" 2>/dev/null | awk '/Candidate:/ && $2 != "(none)"')" ]] ;;
        dnf) rpm -q "$1" >/dev/null 2>&1 || dnf -q info "$1" >/dev/null 2>&1 ;;
        zypper) zypper --non-interactive -q info "$1" 2>/dev/null | grep -q '^Name' ;;
        xbps-install) xbps-query -R "$1" >/dev/null 2>&1 ;;
        *) return 1 ;;
    esac
}

# ------------------------------------------------------------- dependencies

# Each check: name|level|description|command. Level: required or optional.
CHECKS=(
    "python|required|Python 3 with PyGObject|python3 -c 'import gi'"
    "gtk4|required|GTK 4.14 or later|python3 -c 'import gi; gi.require_version(\"Gtk\",\"4.0\"); from gi.repository import Gtk; assert (Gtk.get_major_version(), Gtk.get_minor_version()) >= (4, 14)'"
    "adwaita|required|libadwaita 1.5 or later|python3 -c 'import gi; gi.require_version(\"Adw\",\"1\"); from gi.repository import Adw; assert Adw.get_minor_version() >= 5'"
    "cairo|required|PyGObject cairo bindings|python3 -c 'import gi; gi.require_foreign(\"cairo\"); import cairo'"
    "gstreamer|required|GStreamer (introspection)|python3 -c 'import gi; gi.require_version(\"Gst\",\"1.0\"); from gi.repository import Gst'"
    "gtk4sink|required|GTK 4 video sink (gtk4paintablesink)|gst-inspect-1.0 gtk4paintablesink"
    "playbin|required|File playback (gst-plugins-base)|gst-inspect-1.0 playbin"
    "vaapi|optional|VA-API hardware decoding (vah264dec)|gst-inspect-1.0 vah264dec"
    "ffmpeg|optional|ffmpeg (thumbnails, still image, optimization)|command -v ffmpeg && command -v ffprobe"
    "ytdlp|optional|yt-dlp (add videos from a link)|command -v yt-dlp"
)
MISSING_REQUIRED=0
MISSING_OPTIONAL=0

check_deps() {  # check_deps [machine] → prints the status, updates MISSING_*
    MISSING_REQUIRED=0
    MISSING_OPTIONAL=0
    local entry name level label cmd
    for entry in "${CHECKS[@]}"; do
        IFS='|' read -r name level label cmd <<<"$entry"
        if bash -c "$cmd" >/dev/null 2>&1; then
            [[ ${1:-} == machine ]] && echo "CHECK|$name|ok|$level|$label" || ok "$label"
        else
            if [[ $level == required ]]; then MISSING_REQUIRED=1; else MISSING_OPTIONAL=1; fi
            if [[ ${1:-} == machine ]]; then
                echo "CHECK|$name|missing|$level|$label"
            elif [[ $level == required ]]; then
                fail "$label ${D}(required)${N}"
            else
                warn "$label ${D}(optional)${N}"
            fi
        fi
    done
}

check_session() {  # check_session [machine]
    local shell_version="" major=0
    if command -v gnome-shell >/dev/null 2>&1; then
        shell_version="$(gnome-shell --version 2>/dev/null | grep -oE '[0-9]+(\.[0-9]+)*' | head -1)"
        major="${shell_version%%.*}"
    fi
    if [[ ${1:-} == machine ]]; then
        echo "INFO|distro|$DISTRO_NAME"
        echo "INFO|family|$(family_label)"
        echo "INFO|logo|${DISTRO_LOGO:-${DISTRO_ID:+${DISTRO_ID}-logo}}"
        echo "INFO|pm|${PM:-none}"
        echo "INFO|gnome|${shell_version:-missing}"
        echo "INFO|session|${XDG_SESSION_TYPE:-unknown}"
        return
    fi
    if [[ -n $FAMILY ]]; then
        ok "Detected: ${B}$DISTRO_NAME${N} — $(family_label), packages with ${PM:-?}"
    else
        warn "Detected: $DISTRO_NAME — unsupported family: dependencies must be installed by hand"
    fi
    if [[ -z $shell_version ]]; then
        fail "GNOME Shell not found: AnimWall is a GNOME extension."
    elif ((major < 45)); then
        fail "GNOME $shell_version: GNOME 45 or later is required."
    else
        ok "GNOME $shell_version"
    fi
    if [[ ${XDG_SESSION_TYPE:-} == wayland ]]; then
        ok "Wayland session"
    else
        warn "${XDG_SESSION_TYPE:-unknown} session: AnimWall is made for GNOME on Wayland."
    fi
}

install_deps() {
    if [[ -z $PM ]]; then
        warn "No supported package manager: install the items marked ✘ by hand."
        return
    fi
    local wanted=() pkg
    for pkg in $(packages_for); do
        package_exists "$pkg" && wanted+=("$pkg")
    done
    if ((${#wanted[@]} == 0)); then
        warn "No package found in the repositories."
        return
    fi

    local sudo=()
    if ((EUID != 0)); then
        if [[ $UI == gui-backend ]]; then
            sudo=(pkexec)       # graphical password prompt
        elif command -v sudo >/dev/null 2>&1; then
            sudo=(sudo)
        else
            sudo=(pkexec)
        fi
    fi
    local cmd=()
    case "$PM" in
        pacman) cmd=(pacman -S --needed) ; ((ASSUME_YES)) && cmd+=(--noconfirm) ;;
        apt-get) cmd=(apt-get install) ; ((ASSUME_YES)) && cmd+=(-y) ;;
        dnf) cmd=(dnf install) ; ((ASSUME_YES)) && cmd+=(-y) ;;
        zypper) cmd=(zypper) ; ((ASSUME_YES)) && cmd+=(--non-interactive) ; cmd+=(install) ;;
        xbps-install) cmd=(xbps-install -S) ; ((ASSUME_YES)) && cmd+=(-y) ;;
    esac
    echo "  ${D}${sudo[*]} ${cmd[*]} ${wanted[*]}${N}"
    if ! "${sudo[@]}" "${cmd[@]}" "${wanted[@]}"; then
        warn "Installing the packages failed or was cancelled."
    fi

    case "$FAMILY" in
        fedora) warn "Fedora: for H.264 hardware decoding, enable RPM Fusion and install mesa-va-drivers-freeworld (AMD/Intel)." ;;
        suse) warn "openSUSE: full H.264 decoding needs the Packman repository." ;;
    esac
}

# ------------------------------------------------------------- installation

remove_old_versions() {
    local old
    for old in "${OLD_UUIDS[@]}"; do
        if [[ -d "$DATA/gnome-shell/extensions/$old" ]]; then
            gnome-extensions disable "$old" >/dev/null 2>&1 || true
            rm -rf "${DATA:?}/gnome-shell/extensions/$old"
            ok "Old extension $old removed"
        fi
    done
    for old in "${OLD_DESKTOPS[@]}"; do
        rm -f "$DATA/applications/$old"
    done
}

install_icons() {
    mkdir -p "$ICONS/scalable/apps"
    cp "$SRC/data/icons/$APP_ID.svg" "$ICONS/scalable/apps/$APP_ID.svg"
    local size
    for size in 512 256 128 64 48 32; do
        if [[ -f "$SRC/data/icons/logo-$size.png" ]]; then
            mkdir -p "$ICONS/${size}x${size}/apps"
            cp "$SRC/data/icons/logo-$size.png" "$ICONS/${size}x${size}/apps/$APP_ID.png"
        fi
    done
    gtk-update-icon-cache -q -t -f "$ICONS" >/dev/null 2>&1 || true
}

remove_icons() {
    rm -f "$ICONS/scalable/apps/$APP_ID.svg" "$ICONS"/*/apps/"$APP_ID.png"
}

install_files() {
    mkdir -p "$APP_DIR" "$BIN" "$EXT_DIR" "$(dirname "$DESKTOP")"
    rm -rf "$APP_DIR/animwall"
    cp -r "$SRC/animwall" "$APP_DIR/"
    find "$APP_DIR" -name __pycache__ -prune -exec rm -rf {} +
    ok "App → $APP_DIR"

    local name module
    for name in animwall animwall-renderer; do
        module=app
        [[ $name == animwall-renderer ]] && module=renderer
        cat > "$BIN/$name" <<EOF
#!/bin/sh
export PYTHONPATH="$APP_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m animwall.$module "\$@"
EOF
        chmod +x "$BIN/$name"
    done
    ok "Commands → $BIN/animwall, $BIN/animwall-renderer"

    rm -rf "${EXT_DIR:?}"/*
    cp -r "$SRC/extension/$UUID"/. "$EXT_DIR/"
    glib-compile-schemas "$EXT_DIR/schemas" 2>/dev/null \
        || warn "glib-compile-schemas failed: keyboard shortcuts will not work"
    ok "GNOME extension → $EXT_DIR"

    install_icons
    sed "s|@BIN@|$BIN|" "$SRC/data/$APP_ID.desktop" > "$DESKTOP"
    update-desktop-database "$(dirname "$DESKTOP")" >/dev/null 2>&1 || true
    ok "Launcher and icon → applications menu"
}

enable_extension() {
    if gnome-extensions info "$UUID" >/dev/null 2>&1; then
        gnome-extensions enable "$UUID" && ok "Extension enabled"
        [[ $UI == gui-backend ]] && echo "RELOGIN|update"
    else
        # GNOME Wayland only discovers new extensions when the session
        # starts: mark it as enabled so it starts by itself.
        local current
        current="$(gsettings get org.gnome.shell enabled-extensions 2>/dev/null || echo "@as []")"
        if [[ $current != *"'$UUID'"* ]]; then
            if [[ $current == "@as []" || $current == "[]" ]]; then
                gsettings set org.gnome.shell enabled-extensions "['$UUID']" 2>/dev/null || true
            else
                gsettings set org.gnome.shell enabled-extensions "${current%]}, '$UUID']" 2>/dev/null || true
            fi
        fi
        ok "Extension ready: it will start at your next login"
        [[ $UI == gui-backend ]] && echo "RELOGIN|new"
    fi
    return 0
}

do_install() {
    step "Checking your system"
    check_session
    check_deps
    if ((MISSING_REQUIRED || MISSING_OPTIONAL)) && ((WITH_DEPS)); then
        echo
        if ask "Install the missing packages with ${PM:-your package manager}?"; then
            step "Installing dependencies"
            install_deps
            echo
            step "Checking again"
            check_deps
        fi
    fi
    if ((MISSING_REQUIRED)); then
        echo
        fail "Required items are missing: AnimWall will not work."
        ask "Install the AnimWall files anyway?" || exit 1
    fi

    echo
    step "Installing AnimWall"
    remove_old_versions
    install_files
    enable_extension
    echo
    step "Done"
    echo "  Log out and back in, then open \"AnimWall\" from the applications menu."
}

do_remove() {
    step "Uninstalling AnimWall"
    gnome-extensions disable "$UUID" >/dev/null 2>&1 || true
    remove_old_versions
    rm -rf "$APP_DIR" "$EXT_DIR" "$BIN/animwall" "$BIN/animwall-renderer" "$DESKTOP"
    remove_icons
    # Give GNOME its original background back if AnimWall replaced it.
    python3 - <<'EOF' 2>/dev/null || true
import json, os, subprocess
path = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                    "animwall", "config.json")
try:
    prev = json.load(open(path, encoding="utf-8")).get("previous_background") or {}
except (OSError, ValueError):
    prev = {}
for key, value in prev.items():
    subprocess.run(["gsettings", "set", "org.gnome.desktop.background", key, value])
EOF
    ok "AnimWall uninstalled (settings kept in ~/.config/animwall)"
}

# ------------------------------------------------------------------- start

if [[ $MODE == check ]]; then
    check_session machine
    check_deps machine
    exit 0
fi

# Graphical installer when possible: graphical desktop, no -c, and GTK 4 +
# libadwaita already present (the installer needs them to show up).
if [[ $UI == auto ]]; then
    UI=cli
    if [[ -n ${WAYLAND_DISPLAY:-}${DISPLAY:-} ]] \
            && python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("Adw","1"); from gi.repository import Gtk, Adw' >/dev/null 2>&1; then
        python3 "$SRC/installer/installer_gui.py" "$([[ $MODE == remove ]] && echo --remove || echo --install)"
        exit $?
    elif [[ -n ${WAYLAND_DISPLAY:-}${DISPLAY:-} ]] && command -v zenity >/dev/null 2>&1 \
            && [[ ! -t 0 ]]; then
        # Started from the file manager, without a terminal: use zenity.
        if [[ $MODE == remove ]]; then
            zenity --question --title=AnimWall --text="Uninstall AnimWall?" || exit 0
            "$0" --gui-backend --remove | zenity --progress --pulsate --auto-close --title=AnimWall --text="Uninstalling…"
            zenity --info --title=AnimWall --text="AnimWall has been uninstalled."
        else
            zenity --question --title=AnimWall --width=420 \
                --text="Detected: $DISTRO_NAME ($(family_label)).\n\nInstall AnimWall and the packages it needs?\nYour password will be asked for system packages." || exit 0
            log="$(mktemp)"
            "$0" --gui-backend | tee "$log" | zenity --progress --pulsate --auto-close --title=AnimWall --text="Installing…"
            zenity --text-info --title="AnimWall — log" --width=640 --height=480 --filename="$log"
            rm -f "$log"
        fi
        exit 0
    fi
fi

if [[ $MODE == remove ]]; then
    do_remove
else
    do_install
fi
