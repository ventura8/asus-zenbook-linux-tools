#!/usr/bin/env bash
# kcov driver: exercise lib/install-refresh.sh and lib/install-settings-app.sh.
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$REPO_ROOT" || exit 1

# shellcheck source=scripts/coverage/drivers/kcov_driver_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/kcov_driver_common.sh"

tmp="$(mktemp -d "${TMPDIR:-/tmp}/asus-kcov-refresh.XXXXXX")"
trap 'rm -rf "'"$tmp"'"' EXIT
uid="$(id -u)"
user="$(id -un)"
mkdir -p "$tmp/bin" "$tmp/home"

_kcov_make_stub "$tmp/bin/systemctl" 'case "$1" in is-system-running) echo "${KCOV_STATE:-running}" ;; "${KCOV_FAIL:-none}") exit 1 ;; esac'
_kcov_make_stub "$tmp/bin/busctl" 'exit 0'
_kcov_make_stub "$tmp/bin/msgfmt" 'exit 0'
_kcov_make_stub "$tmp/bin/getent" "echo '$user:x:$uid:$uid:t:$tmp/home:/bin/sh'"
PATH="$tmp/bin:$PATH"

export ASUS_TEST_MODE=1 SKIP_ROOT_CHECK=1 ASUS_INSTALL_SOURCE_ONLY=1 INSTALL_SOURCE_DIR="$REPO_ROOT"
export INSTALL_COMMAND_TIMEOUT=1 INSTALL_SKIP_TIMEOUT_WRAPPER=1 SYSTEMCTL_CMD="$tmp/bin/systemctl"
export DESTDIR="$tmp/dest" DBUS_BUS_ROOT="$tmp/run"
# shellcheck source=install.sh
_driver_source_required "$REPO_ROOT/install.sh" refresh_helpers

_gsettings_stub() {
    # $1 is what GNOME's Settings shortcut currently holds.
    printf '%s\n' "$1" > "$tmp/binding"
    _kcov_make_stub "$tmp/bin/gsettings" \
        "case \"\$1\" in get) cat '$tmp/binding' ;; list-keys) echo control-center-static ;; esac"
}

_run_refresh_nothing_installed() {
    _soft_expect 0 refresh_installed_components "$REPO_ROOT"
}

_run_refresh_component_paths() {
    mkdir -p "$SYS_DIR"
    touch "$SYS_DIR/asus-hotkey-daemon.service" "$SYS_DIR/asus-touchpad-share.service" "$SYS_DIR/asus-sound-fix.service"
    _soft_expect 0 _run_installer_mode --refresh
    # The second refresh finds the settings unit and leaves it as it is.
    _REFRESH_START_SETTINGS=0
    _soft_expect 0 refresh_installed_components "$REPO_ROOT"
    _soft_expect 1 _refresh_component_files "$tmp/missing"
    KCOV_FAIL=try-restart _soft_expect 1 refresh_installed_components "$REPO_ROOT"
    KCOV_FAIL=start _REFRESH_START_SETTINGS=1 _soft_expect 1 _refresh_apply_units
    KCOV_STATE=offline _soft_expect 0 _refresh_apply_units
}

_run_refresh_gnome_paths() {
    local config_dir="$STATE_DIR/$uid"
    mkdir -p "$config_dir" "$tmp/run/$uid"
    printf 'kde\n' > "$config_dir/desktop_family"
    _soft_expect 0 _refresh_desktop "$REPO_ROOT"
    printf 'gnome\n' > "$config_dir/desktop_family"
    printf '%s\n' "$user" > "$config_dir/target_user"
    _gsettings_stub "$_ASUS_GNOME_OLD_SETTINGS_BINDING"
    _soft_expect 0 _refresh_desktop "$REPO_ROOT"
    _driver_bind_required "$tmp/run/$uid/bus" refresh_helpers
    _soft_expect 0 _refresh_desktop "$REPO_ROOT"
    _gsettings_stub "['<Super>i']"
    _soft_expect 0 _refresh_desktop "$REPO_ROOT"
    _soft_expect 1 _refresh_desktop "$tmp/missing"
}

_run_settings_app_paths() {
    local -x failed=0
    _soft_expect 0 deploy_settings_app "$REPO_ROOT"
    KCOV_FAIL=restart _soft_expect 1 deploy_settings_app "$REPO_ROOT"
    _soft_expect 0 _asus_remove_settings_files failed
    _soft_expect 0 test "$failed" = 0
    # Without a staged root the bus is asked to read the new policy (stubbed here).
    PREFIX="" _soft_expect 0 _asus_reload_dbus_config
}

export KCOV_FAIL="" KCOV_STATE=running
_run_refresh_nothing_installed
_run_refresh_component_paths
_run_refresh_gnome_paths
_run_settings_app_paths
