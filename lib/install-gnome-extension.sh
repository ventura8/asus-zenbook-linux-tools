#!/usr/bin/env bash
# ASUS Window Swap Shell extension helpers, sourced by install-gnome.sh.

ASUS_GNOME_WINDOW_SWAP_UUID="asus-window-swap@ventura8.github.com"

_gnome_window_swap_extension_src() {
    local root="${INSTALL_SOURCE_DIR:-}"
    if [[ -z "$root" ]] && [[ -n "${BASH_SOURCE[0]:-}" ]]; then
        root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
    fi
    printf '%s\n' "$root/gnome/$ASUS_GNOME_WINDOW_SWAP_UUID"
    return $?
}

_gsettings_enabled_ext_add() {
    local current="$1" uuid="$2"
    _gsettings_as_array_op merge "$current" "$uuid"
    return $?
}

_gsettings_enabled_ext_remove() {
    local current="$1" uuid="$2"
    _gsettings_as_array_op drop "$current" "$uuid"
    return $?
}

_gnome_mark_extension_enabled() {
    local user="$1" bus="$2" uuid="$3" current next
    current=$(_user_gsettings "$user" "$bus" get org.gnome.shell enabled-extensions 2>/dev/null) || return 1
    next=$(_gsettings_enabled_ext_add "$current" "$uuid")
    [[ -n "$next" ]] || return 1
    [[ "$next" = "$current" ]] && return 0
    _user_gsettings "$user" "$bus" set org.gnome.shell enabled-extensions "$next"
}

_gnome_mark_extension_disabled() {
    local user="$1" bus="$2" uuid="$3" current next
    current=$(_user_gsettings "$user" "$bus" get org.gnome.shell enabled-extensions 2>/dev/null) || return 0
    next=$(_gsettings_enabled_ext_remove "$current" "$uuid")
    [[ -n "$next" ]] || return 0
    [[ "$next" = "$current" ]] && return 0
    _user_gsettings "$user" "$bus" set org.gnome.shell enabled-extensions "$next" || true
}

_gnome_disable_extension_cli() {
    local target_user="$1" bus="$2" uuid="$3"
    if [[ -n "$bus" ]]; then
        _asus_soft _run_as_user_on_session_bus "$target_user" "$bus" \
            gnome-extensions disable "$uuid"
        return 0
    fi
    _asus_soft _install_run_as_user "$target_user" gnome-extensions disable "$uuid"
}

_gnome_copy_window_swap_extension_files() {
    local target_user="$1" home_dir="$2" src="$3" uuid="$4"
    # Overwrite in place — never rm -rf an active dest. On Wayland, disable+rm
    # drops /AsusWindowSwap and Shell cannot ReloadExtension until logout.
    _install_run_as_user "$target_user" env HOME="$home_dir" bash -c '
        set -e
        src="$1"
        home="$2"
        uuid="$3"
        dest="$home/.local/share/gnome-shell/extensions/$uuid"
        mkdir -p "$dest"
        cp -a "$src/extension.js" "$src/metadata.json" "$dest/"
    ' _ "$src" "$home_dir" "$uuid"
    return $?
}

_gnome_hint_wayland_extension_reload() {
    local target_user="$1"
    [[ "$(asus_session_type "$target_user" 2>/dev/null || true)" = "wayland" ]] || return 0
    echo "  → On Wayland, log out and back in before the extension is active in Shell."
}

_gnome_resolve_user_home() {
    local target_user="$1" home_dir
    home_dir=$(getent passwd "$target_user" | cut -d: -f6 || true)
    [[ -n "$home_dir" ]] || {
        echo "  ✗ Failed to resolve home directory for $target_user." >&2
        return 1
    }
    printf '%s\n' "$home_dir"
}

_gnome_enable_window_swap_extension() {
    local target_user="$1" bus="$2" uuid="$3"
    if ! _gnome_mark_extension_enabled "$target_user" "$bus" "$uuid"; then
        echo "  ✗ Failed to mark $uuid enabled in org.gnome.shell" >&2
        return 1
    fi
    # Global kill switch leaves extensions "enabled" but inactive (no D-Bus).
    _asus_soft _run_as_user_on_session_bus "$target_user" "$bus" \
        gsettings set org.gnome.shell disable-user-extensions false
    _asus_soft _run_as_user_on_session_bus "$target_user" "$bus" \
        gnome-extensions enable "$uuid"
}

_gnome_window_swap_extension_src_ok() {
    local src="$1"
    [[ -f "$src/metadata.json" ]] || return 1
    [[ -f "$src/extension.js" ]]
}

_install_gnome_window_swap_extension() {
    local target_user="$1" bus="$2" src uuid="$ASUS_GNOME_WINDOW_SWAP_UUID" home_dir
    src="$(_gnome_window_swap_extension_src)"
    _gnome_window_swap_extension_src_ok "$src" || return 1
    home_dir=$(_gnome_resolve_user_home "$target_user") || return 1
    # Do not gnome-extensions disable before copy on a live session: Wayland cannot
    # ReloadExtension, so disable drops ShowOsd until logout. In-place overwrite
    # keeps a loaded D-Bus export; new JS applies after the next login.
    _gnome_copy_window_swap_extension_files "$target_user" "$home_dir" "$src" \
        "$uuid" || return 1
    # Enable via the live session bus. Bare sudo -u has no DBUS_SESSION_BUS_ADDRESS,
    # so gnome-extensions falls back to dbus-launch (often missing) and dconf fails
    # while install still looks successful.
    _gnome_enable_window_swap_extension "$target_user" "$bus" "$uuid" || return 1
    printf '  ✓ %s\n' "$(_asus_gettext "GNOME ASUS Window Swap extension installed.")"
    _gnome_hint_wayland_extension_reload "$target_user"
}

remove_gnome_window_swap_extension() {
    local target_user="$1" bus="${2:-}" uuid="$ASUS_GNOME_WINDOW_SWAP_UUID" home_dir
    home_dir=$(_gnome_resolve_user_home "$target_user") || return 0
    if [[ -n "$bus" ]]; then
        _asus_soft _gnome_mark_extension_disabled "$target_user" "$bus" "$uuid"
    fi
    _gnome_disable_extension_cli "$target_user" "$bus" "$uuid"
    _asus_soft _install_run_as_user "$target_user" env HOME="$home_dir" bash -c '
        home="$1"
        uuid="$2"
        rm -rf "$home/.local/share/gnome-shell/extensions/$uuid"
    ' _ "$home_dir" "$uuid"
}
