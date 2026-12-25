#!/usr/bin/env bash
# File Chooser Plus integration for Xfce.
#
# Xfce has no shell extensions like Cinnamon, so this script is the
# equivalent of the Cinnamon extension's enable()/disable():
#
#   enable [--no-env]  point the FileChooser portal at filechooserplus
#                      in ~/.config/xdg-desktop-portal/xfce-portals.conf
#                      (preserving everything else in the file), export
#                      GTK_USE_PORTAL=1 for future sessions via
#                      ~/.config/environment.d/filechooserplus.conf and
#                      for the running systemd/D-Bus user environment,
#                      then restart xdg-desktop-portal.
#   disable            restore the previous FileChooser value (or remove
#                      the file if enable created it), drop the
#                      environment.d entry and restart the portal.
#   apply              re-apply at login (autostart): only does
#                      something if integration was left enabled.
#   status             print "enabled" or "disabled".
#   env-on / env-off   only toggle the GTK_USE_PORTAL export.
#
# State (previous value, whether we created the file) is kept in
# ~/.config/xdg-desktop-portal-filechooserplus/xfce-state.json so
# disable can undo exactly what enable did.
set -euo pipefail

CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
PORTAL_DIR="$CONFIG_HOME/xdg-desktop-portal"
PORTALS_CONF="$PORTAL_DIR/xfce-portals.conf"
BACKEND_CONF_DIR="$CONFIG_HOME/xdg-desktop-portal-filechooserplus"
STATE_FILE="$BACKEND_CONF_DIR/xfce-state.json"
ENV_DIR="$CONFIG_HOME/environment.d"
ENV_FILE="$ENV_DIR/filechooserplus.conf"
IFACE="org.freedesktop.impl.portal.FileChooser"
PORTAL="filechooserplus"

# Edit xfce-portals.conf by line, preserving comments and unrelated
# keys, mirroring the Cinnamon extension's GLib.KeyFile behaviour.
edit_portals_conf() {
    # $1 = set|restore|remove ; $2 = previous value (restore only)
    python3 - "$PORTALS_CONF" "$STATE_FILE" "$IFACE" "$PORTAL" "$1" "${2:-}" <<'PYEOF'
import json
import os
import re
import sys

conf, state_file, iface, portal, action, previous = sys.argv[1:7]
section_re = re.compile(r"^\s*\[(.*?)\]\s*$")
key_re = re.compile(r"^\s*" + re.escape(iface) + r"\s*=\s*(.*?)\s*$")
default_re = re.compile(r"^\s*default\s*=")

lines = []
if os.path.isfile(conf):
    with open(conf, encoding="utf-8") as f:
        lines = f.readlines()

if action == "set":
    created = not os.path.isfile(conf)
    old = None
    section = None
    has_default = False
    for line in lines:
        m = section_re.match(line)
        if m:
            section = m.group(1).strip()
            continue
        if section == "preferred":
            km = key_re.match(line)
            if km:
                old = km.group(1)
            if default_re.match(line):
                has_default = True
    if old == portal and os.path.isfile(state_file):
        sys.exit(0)  # already applied; keep the saved state
    if old == portal:
        old = None
    out = []
    section = None
    written = False
    for line in lines:
        m = section_re.match(line)
        if m:
            if section == "preferred" and not written:
                if not has_default:
                    out.append("default=*\n")
                out.append("%s=%s\n" % (iface, portal))
                written = True
            section = m.group(1).strip()
            out.append(line)
            continue
        if section == "preferred" and key_re.match(line):
            continue  # replaced below / at section end
        out.append(line)
    if not written:
        if section != "preferred":
            out.append("[preferred]\n")
        if not has_default:
            out.append("default=*\n")
        out.append("%s=%s\n" % (iface, portal))
    os.makedirs(os.path.dirname(conf), exist_ok=True)
    os.makedirs(os.path.dirname(state_file), exist_ok=True)
    tmp = conf + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(out)
    os.replace(tmp, conf)
    with open(state_file, "w", encoding="utf-8") as f:
        json.dump({"file": conf, "created": created, "previous": old}, f)
elif action in ("restore", "remove"):
    if not os.path.isfile(conf):
        sys.exit(0)
    out = []
    section = None
    for line in lines:
        m = section_re.match(line)
        if m:
            section = m.group(1).strip()
            out.append(line)
            continue
        if section == "preferred" and key_re.match(line):
            if action == "restore" and previous:
                out.append("%s=%s\n" % (iface, previous))
            continue
        out.append(line)
    meaningful = []
    for line in out:
        text = line.strip()
        if not text or text.startswith(("#", ";")):
            continue
        if text == "[preferred]" or re.match(r"default\s*=\s*\*$", text):
            continue
        meaningful.append(text)
    if action == "remove" and not meaningful:
        os.remove(conf)
    else:
        tmp = conf + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(out)
        os.replace(tmp, conf)
PYEOF
}

import_environment() {
    # xdg-desktop-portal picks *-portals.conf from XDG_CURRENT_DESKTOP
    # in its own environment; make sure the session values reach the
    # systemd/D-Bus user environment before (re)starting it.
    local names="" n
    for n in XDG_CURRENT_DESKTOP DISPLAY WAYLAND_DISPLAY XAUTHORITY GTK_USE_PORTAL; do
        [ -n "${!n:-}" ] && names="$names $n"
    done
    [ -n "$names" ] || return 0
    # shellcheck disable=SC2086
    dbus-update-activation-environment --systemd $names 2>/dev/null \
        || systemctl --user import-environment $names 2>/dev/null || true
}

restart_portal() {
    systemctl --user restart xdg-desktop-portal 2>/dev/null \
        || pkill -x xdg-desktop-portal 2>/dev/null || true
}

env_on() {
    mkdir -p "$ENV_DIR"
    printf 'GTK_USE_PORTAL=1\n' > "$ENV_FILE"
    export GTK_USE_PORTAL=1
    dbus-update-activation-environment --systemd GTK_USE_PORTAL=1 2>/dev/null \
        || systemctl --user set-environment GTK_USE_PORTAL=1 2>/dev/null || true
}

env_off() {
    rm -f "$ENV_FILE"
    systemctl --user unset-environment GTK_USE_PORTAL 2>/dev/null || true
    # The D-Bus activation environment has no unset; =0 is closest.
    dbus-update-activation-environment GTK_USE_PORTAL=0 2>/dev/null || true
}

cmd_enable() {
    local with_env=1
    [ "${1:-}" = "--no-env" ] && with_env=0
    edit_portals_conf set
    if [ "$with_env" = 1 ]; then
        env_on
    fi
    import_environment
    restart_portal
    echo "File Chooser Plus integration enabled for Xfce."
}

cmd_disable() {
    if [ -f "$STATE_FILE" ]; then
        local created previous
        created="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("created"))' "$STATE_FILE" 2>/dev/null || echo False)"
        previous="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("previous") or "")' "$STATE_FILE" 2>/dev/null || echo "")"
        if [ "$created" = "True" ]; then
            rm -f "$PORTALS_CONF"
        elif [ -n "$previous" ]; then
            edit_portals_conf restore "$previous"
        else
            edit_portals_conf remove
        fi
        rm -f "$STATE_FILE"
    else
        edit_portals_conf remove
    fi
    env_off
    restart_portal
    echo "File Chooser Plus integration disabled for Xfce."
}

cmd_apply() {
    # Autostart at login: only re-apply if left enabled. Re-export the
    # session environment and restart the portal only if it came up
    # without the FileChooser interface.
    [ -f "$STATE_FILE" ] || exit 0
    [ -f "$ENV_FILE" ] && export GTK_USE_PORTAL=1
    import_environment
    if command -v gdbus >/dev/null; then
        if ! gdbus introspect --session \
                --dest org.freedesktop.portal.Desktop \
                --object-path /org/freedesktop/portal/desktop 2>/dev/null \
                | grep -q "org.freedesktop.portal.FileChooser"; then
            restart_portal
        fi
    fi
}

cmd_status() {
    if [ -f "$STATE_FILE" ]; then
        echo enabled
    else
        echo disabled
    fi
}

case "${1:-}" in
    enable)  shift; cmd_enable "$@" ;;
    disable) cmd_disable ;;
    apply)   cmd_apply ;;
    status)  cmd_status ;;
    env-on)  env_on ;;
    env-off) env_off ;;
    *)
        echo "Usage: $0 {enable [--no-env]|disable|apply|status|env-on|env-off}" >&2
        exit 2
        ;;
esac
