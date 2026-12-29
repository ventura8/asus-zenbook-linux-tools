#!/usr/bin/env bash
# kcov driver: exercise sourced control-center helper dispatch.
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$REPO_ROOT" || exit 1

# shellcheck source=scripts/coverage/drivers/kcov_driver_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/kcov_driver_common.sh"

# shellcheck source=bin/asus-control-center.sh
_driver_source_required "$REPO_ROOT/bin/asus-control-center.sh" control_center_helpers quiet

_run_zenbook_settings_launch() {
    # Our window opens first; --system-settings and a failed check skip it.
    local tmp="$1" me
    me="$(id -un)"
    export ASUS_DESKTOP_FAMILY=gnome
    export ASUS_SETTINGS_APP="$tmp/app"
    _soft_expect 0 _parse_control_center_args >/dev/null
    _soft_expect 0 _parse_control_center_args --system-settings >/dev/null
    _kcov_make_stub "$tmp/app" 'exit 0'
    _kcov_make_stub "$tmp/gdbus" 'exit 0'
    _kcov_make_stub "$tmp/systemd-run" 'exit 0'
    PATH="$tmp:$PATH"
    _soft_expect 0 launch_control_center "$me" "$tmp/bus"
    _kcov_make_stub "$tmp/systemd-run" 'exit 1'
    _soft_expect 0 launch_control_center "$me" "$tmp/bus"
    _soft_expect 0 launch_control_center "$me" "$tmp/bus" 1
    _kcov_make_stub "$tmp/app" 'exit 1'
    _soft_expect 0 launch_control_center "$me" "$tmp/bus"
    rm "$tmp/app"
    _soft_expect 1 _try_zenbook_settings_app "$me" "unix:path=$tmp/bus" "$(id -u)" "$tmp"
}

_run_control_center_dispatch_helpers() {
    local tmp family
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"; trap - RETURN' RETURN
    touch "$tmp/org.gnome.Settings.desktop" "$tmp/systemsettings.desktop" \
        "$tmp/xfce4-settings-manager.desktop" "$tmp/lxqt-config.desktop" \
        "$tmp/cinnamon-settings.desktop" "$tmp/mate-control-center.desktop"
    for family in kde xfce lxqt cinnamon mate gnome other; do
        _exercise _settings_cmds_for_family "$family" >/dev/null
        _exercise DESKTOP_DIR="$tmp" _desktop_file_for_family "$family" >/dev/null
    done
    _soft_expect 2 main unexpected >/dev/null
    _run_zenbook_settings_launch "$tmp"
}

_run_control_center_dispatch_helpers
