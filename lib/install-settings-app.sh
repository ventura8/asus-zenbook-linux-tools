#!/usr/bin/env bash
# ZenBook Settings: file lists, deploy and removal for the app and its service.
# Sourced by install-file-manifest.sh, so install and uninstall share the lists.

_ASUS_SETTINGS_UNIT="asus-settings.service"
_ASUS_SETTINGS_DBUS_CONF="org.github.ventura8.AsusZenBook.conf"
_ASUS_SETTINGS_DBUS_ACTIVATION="org.github.ventura8.AsusZenBook.service"
_ASUS_SETTINGS_POLICY="org.github.ventura8.AsusZenBook.policy"
_ASUS_SETTINGS_DESKTOP="org.github.ventura8.AsusZenBookSettings.desktop"
_ASUS_SETTINGS_ICON="asus-zenbook-linux-tools.svg"

_asus_settings_bin_basenames() {
    printf '%s\n' \
        asus_settings_service.py \
        asus_settings_app.py \
        asus_settings_client.py \
        asus_settings_core.py \
        asus_settings_cpu.py \
        asus_settings_fan_percent.py \
        asus_settings_follower.py \
        asus_settings_curve_model.py \
        asus_settings_curve_page.py \
        asus_settings_curve_view.py \
        asus_settings_gpu.py \
        asus_settings_gtk.py \
        asus_settings_hardware.py \
        asus_settings_idle.py \
        asus_settings_pages.py \
        asus_settings_percent_rows.py \
        asus_settings_rates.py \
        asus_settings_reading_rows.py \
        asus_settings_store.py \
        asus_settings_widgets.py \
        asus_fan_curve.py \
        asus_fan_duty.py
    return $?
}

_asus_settings_static_dests() {
    # Source path and destination directory, tab separated.
    local prefix="${PREFIX:-}"
    printf '%s\t%s\n' \
        "assets/dbus/$_ASUS_SETTINGS_DBUS_CONF" "$prefix/etc/dbus-1/system.d" \
        "assets/dbus/$_ASUS_SETTINGS_DBUS_ACTIVATION" "$prefix/usr/share/dbus-1/system-services" \
        "assets/polkit/$_ASUS_SETTINGS_POLICY" "$prefix/usr/share/polkit-1/actions" \
        "assets/applications/$_ASUS_SETTINGS_DESKTOP" "$prefix/usr/local/share/applications" \
        "assets/icons/$_ASUS_SETTINGS_ICON" "$prefix/usr/local/share/icons/hicolor/scalable/apps"
    return $?
}

_asus_reload_dbus_config() {
    # The bus reads new policy files only on request; a staged root has no bus.
    [[ -z "${PREFIX:-}" ]] && command -v busctl >/dev/null 2>&1 || return 0
    _asus_soft _run_command_with_timeout "${INSTALL_COMMAND_TIMEOUT:-5}" busctl --quiet call \
        org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig 2>/dev/null
}

_deploy_settings_static_files() {
    local src_dir="$1" relpath dest
    while IFS=$'\t' read -r relpath dest; do
        install -D -m 0644 "$src_dir/$relpath" "$dest/${relpath##*/}" || return 1
    done < <(_asus_settings_static_dests)
}

_deploy_settings_files() {
    local src_dir="$1" name
    local -a relpaths=()
    while IFS= read -r name; do
        relpaths+=("bin/$name")
    done < <(_asus_settings_bin_basenames)
    _copy_daemon_files "$src_dir" "${relpaths[@]}" || return 1
    chmod +x "$BIN_DIR/asus_settings_service.py" "$BIN_DIR/asus_settings_app.py" || return 1
    _deploy_settings_static_files "$src_dir" || return 1
    _asus_reload_dbus_config
}

_asus_settings_old_boot_link() {
    # 1.1.0 enabled the unit here, which made an ordering cycle at boot.
    printf '%s\n' "$SYS_DIR/multi-user.target.wants/$_ASUS_SETTINGS_UNIT"
    return $?
}

_asus_settings_drop_old_boot_link() {
    # Call after enabling: "systemctl enable" adds new links but keeps old ones.
    rm -f "$(_asus_settings_old_boot_link)"
    return $?
}

deploy_settings_app() {
    local src_dir="$1"
    _deploy_settings_files "$src_dir" || return 1
    if ! _install_unit "$src_dir" "$_ASUS_SETTINGS_UNIT" "restart" 1; then
        echo "  ✗ ZenBook Settings service failed to start after installation." >&2
        return 1
    fi
    _asus_settings_drop_old_boot_link || return 1
    _install_component_print_ok "$(_asus_gettext "ZenBook Settings installed.")"
}

_asus_remove_settings_files() {
    local -n _failed_ref="$1"
    local relpath dest
    while IFS=$'\t' read -r relpath dest; do
        rm -f "$dest/${relpath##*/}" || _failed_ref=1
    done < <(_asus_settings_static_dests)
    # Saved settings and the random telemetry ID are ours alone.
    [[ -z "${STATE_DIR:-}" ]] || rm -f "$STATE_DIR/settings.json" "$STATE_DIR/installation-id" || _failed_ref=1
    _asus_reload_dbus_config
}
