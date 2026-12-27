#!/usr/bin/env bash
# `install.sh --refresh`: update the files of components that are already
# installed. Packages call it on upgrade, because the running copies live under
# /usr/local, outside the package. It asks nothing and keeps shortcuts,
# settings and disabled services as they are.

_REFRESH_UNITS=(asus-hotkey-daemon.service asus-settings.service asus-touchpad-share.service)

_refresh_has_unit() {
    local unit="$1"
    [[ -f "$SYS_DIR/$unit" ]]
    return $?
}

_refresh_wmi() {
    local src_dir="$1"
    _refresh_has_unit asus-hotkey-daemon.service || return 0
    _refresh_wmi_files "$src_dir" || return 1
    _refresh_settings_unit "$src_dir" || return 1
    _copy_install_file "$src_dir/systemd/asus-hotkey-daemon.service" "$SYS_DIR/"
}

_refresh_wmi_files() {
    local src_dir="$1"
    _deploy_wmi_binaries "$src_dir" || return 1
    _deploy_wmi_static_assets "$src_dir" || return 1
    _deploy_settings_files "$src_dir"
}

_refresh_settings_unit() {
    # Added after 1.0.13: enable it once, then respect a user who disables it.
    local src_dir="$1" is_new=1
    _refresh_has_unit "$_ASUS_SETTINGS_UNIT" && is_new=0
    _copy_install_file "$src_dir/systemd/$_ASUS_SETTINGS_UNIT" "$SYS_DIR/" || return 1
    _refresh_settings_needs_enable "$is_new" || return 0
    _refresh_enable_settings_unit || return 1
    _REFRESH_START_SETTINGS=1
}

_refresh_enable_settings_unit() {
    _refresh_systemctl enable "$_ASUS_SETTINGS_UNIT" || return 1
    _asus_settings_drop_old_boot_link
    return $?
}

_refresh_settings_needs_enable() {
    # The old boot link means enabled, but possibly dropped by systemd at boot.
    local is_new="$1"
    [[ "$is_new" = "1" ]] || [[ -L "$(_asus_settings_old_boot_link)" ]]
    return $?
}

_refresh_touchpad() {
    local src_dir="$1"
    _refresh_has_unit asus-touchpad-share.service || return 0
    _deploy_touchpad_binaries "$src_dir" || return 1
    _copy_install_file "$src_dir/systemd/asus-touchpad-share.service" "$SYS_DIR/"
}

_refresh_sound() {
    local src_dir="$1"
    _refresh_has_unit asus-sound-fix.service || return 0
    _deploy_sound_files "$src_dir"
}

_refresh_gnome_settings_key() {
    # Free the MyASUS key only where an older install bound it.
    local user="$1" bus="$2" config_dir="$3" current
    [[ -S "$bus" ]] || return 0
    current=$(_user_gsettings "$user" "unix:path=$bus" get \
        "$_ASUS_GNOME_MEDIA_KEYS_SCHEMA" "$_ASUS_GNOME_SETTINGS_KEY" 2>/dev/null) || return 0
    [[ "$current" = "$_ASUS_GNOME_OLD_SETTINGS_BINDING" ]] || return 0
    _backup_gnome_static_settings_key "$user" "$bus" "$config_dir" || return 1
    _gnome_release_settings_keys "$user" "$bus"
}

_refresh_gnome_user() {
    local src_dir="$1" config_dir="$2" user home_dir uid="${2##*/}"
    [[ "$(cat "$config_dir/desktop_family" 2>/dev/null)" = "gnome" ]] || return 0
    user=$(cat "$config_dir/target_user" 2>/dev/null) || return 0
    home_dir=$(_gnome_resolve_user_home "$user") || return 1
    _gnome_copy_window_swap_extension_files "$user" "$home_dir" \
        "$src_dir/gnome/$ASUS_GNOME_WINDOW_SWAP_UUID" "$ASUS_GNOME_WINDOW_SWAP_UUID" || return 1
    _refresh_gnome_settings_key "$user" "$(_resolve_bus_path_for_user "$uid")" "$config_dir"
}

_refresh_desktop() {
    local src_dir="$1" config_dir failed=0
    for config_dir in "$STATE_DIR"/*; do
        [[ -d "$config_dir" ]] || continue
        _refresh_gnome_user "$src_dir" "$config_dir" || failed=1
    done
    return "$failed"
}

_refresh_systemd_is_live() {
    # Judge by the printed state: a degraded system is live but exits nonzero.
    local state
    state=$("$SYSTEMCTL" is-system-running 2>/dev/null || true)
    case "$state" in
        running|degraded|starting|maintenance) return 0 ;;
        *) return 1 ;;
    esac
}

_refresh_systemctl() {
    _run_command_with_timeout "${INSTALL_COMMAND_TIMEOUT:-5}" "$SYSTEMCTL" "$@"
    return $?
}

_refresh_start_new_settings_unit() {
    [[ "${_REFRESH_START_SETTINGS:-0}" = "1" ]] || return 0
    _refresh_systemctl start "$_ASUS_SETTINGS_UNIT"
}

_refresh_restart_units() {
    # try-restart leaves a stopped or disabled service stopped.
    local unit failed=0
    for unit in "${_REFRESH_UNITS[@]}"; do
        _refresh_systemctl try-restart "$unit" || failed=1
    done
    return "$failed"
}

_refresh_apply_units() {
    local failed=0
    _refresh_systemd_is_live || return 0
    _refresh_systemctl daemon-reload || return 1
    _refresh_restart_units || failed=1
    _refresh_start_new_settings_unit || failed=1
    return "$failed"
}

_refresh_component_files() {
    local src_dir="$1" component failed=0
    for component in wmi touchpad sound desktop; do
        if ! "_refresh_$component" "$src_dir"; then
            echo "  ✗ Failed to refresh the $component component." >&2
            failed=1
        fi
    done
    return "$failed"
}

_refresh_anything_installed() {
    local unit
    while IFS= read -r unit; do
        _refresh_has_unit "$unit" && return 0
    done < <(_asus_manifest_sys_unit_basenames)
    return 1
}

refresh_installed_components() {
    local src_dir="$1" failed=0
    _refresh_anything_installed || return 0
    _prepare_install_runtime "$src_dir"
    _refresh_component_files "$src_dir" || failed=1
    _refresh_apply_units || failed=1
    [[ "$failed" = "0" ]] || return 1
    _install_component_print_ok "$(_asus_gettext "Installed components updated.")"
}
