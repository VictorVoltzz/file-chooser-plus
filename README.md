# File Chooser Plus

An `xdg-desktop-portal` FileChooser backend in GTK3, with integration
for **Cinnamon** (shell extension) and **Xfce** (helper script,
autostart entry and settings GUI).

- Path bar by folders (double-click or Ctrl+L to type/paste a path);
  preview panel (F11)
- Own side panel with Places / Favorites / Devices sections in
  configurable order (favorites = `~/.config/gtk-3.0/bookmarks`, the
  same file Nemo uses); add/remove favorites with the right button
- When saving, appends the selected filter's extension (or the
  suggested name's) if missing; "all files" leaves the name alone
- Zoom (slider, Ctrl+wheel, Ctrl +/-), grid/list, thumbnails, name filter
- Mounted drives/partitions (e.g. `/mnt/hd2`) directly in the side panel
- Context menu (right button): open, rename, trash, delete, copy path,
  new folder; F2 and Delete shortcuts
- Filters, choices, save, save multiple, select folder, new folder
- Remembers last view/zoom; configuration in
  `~/.config/xdg-desktop-portal-filechooserplus/config.ini`
- Translations: gettext (`po/` for the backend and the extension;
  pt_BR included, `.pot` for new languages)

## Install

    sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 gir1.2-gnomedesktop-3.0
    ./install.sh

This installs the portal backend, the Cinnamon extension (into your
user account) and the Xfce component (`filechooserplus-xfce`,
`filechooserplus-settings`, a settings entry and an autostart entry).

### Cinnamon

Enable "File Chooser Plus" under System Settings > Extensions; its
configure button is the options GUI. If it was already active when
reinstalling, restart Cinnamon (Ctrl+Alt+Esc) or disable/re-enable the
extension so the new code loads.

### Xfce

Xfce has no shell extensions, so the equivalent control is:

    filechooserplus-xfce enable     # turn integration on
    filechooserplus-xfce disable    # restore the previous chooser
    filechooserplus-xfce status

or open **File Chooser Plus Settings** in the Xfce settings and use
the integration switch there - the GUI edits the same `config.ini`
with the same options as the Cinnamon extension. An autostart entry
(`~/.config/autostart/filechooserplus-xfce.desktop`, `OnlyShowIn=XFCE`)
re-applies the integration at login if it was left enabled.

## What the integration does

Enabling writes
`org.freedesktop.impl.portal.FileChooser=filechooserplus` into
`~/.config/xdg-desktop-portal/<desktop>-portals.conf`
(`xfce-portals.conf` on Xfce; on Cinnamon the system file is copied
into the user folder first, never editing `/usr`), preserving the rest
of the file, restarts `xdg-desktop-portal`, and exports
`GTK_USE_PORTAL=1` - on Cinnamon for apps started by the shell and the
systemd user/D-Bus environment; on Xfce via
`~/.config/environment.d/filechooserplus.conf` (future sessions) plus
the running systemd/D-Bus environment.

Disabling restores the previous FileChooser value (or deletes the file
the integration created) and removes the `GTK_USE_PORTAL` export - on
Cinnamon restoring whatever value existed before; in the D-Bus
activation environment, which has no unset, it becomes
`GTK_USE_PORTAL=0`. `./uninstall.sh` undoes the same state (the
`*-portals.conf` line, the environment, installed `.mo` files, the
Xfce autostart/component), stops the backend and restarts
`xdg-desktop-portal`.

## Activation and logs

The service (`xdg-desktop-portal-filechooserplus`) only speaks D-Bus:
it claims the name immediately and loads GTK
(`xdg_desktop_portal_filechooserplus_ui.py`) on the first dialog, so
activation by `xdg-desktop-portal` never waits for graphical startup.
It runs as a systemd user service (Type=dbus) with fallback to direct
D-Bus activation. Logs:
`journalctl --user -u xdg-desktop-portal-filechooserplus` and
`~/.cache/xdg-desktop-portal-filechooserplus.log`.

## Session start

`xdg-desktop-portal` picks the `*-portals.conf` from the
`XDG_CURRENT_DESKTOP` of the environment it starts in; without that
variable it does not export the FileChooser. The Cinnamon extension
exports the session environment to systemd/D-Bus and only restarts the
portal when the configuration changed or the running portal has no
FileChooser; on Xfce the autostart entry does the same re-apply. On
Cinnamon restart/session end the configuration is kept (it is only
reverted when the user disables the extension).

## Notes

- GTK3 apps only use the portal with `GTK_USE_PORTAL=1` **and** if they
  request the dialog through the `GtkFileChooserNative` API (or talk
  to the portal directly, like Firefox/Flatpak/Qt). Apps that
  instantiate `GtkFileChooserDialog`/`GtkFileChooserWidget`/
  `GtkFileChooserButton` draw the chooser inside their own process and
  never go through the portal - no environment variable changes that;
  only the app switching APIs does (e.g. xed and the `filechooser`
  widgets in Cinnamon settings use the internal dialog). For
  `GTK_USE_PORTAL=1` to apply from login, including in terminals, also
  put it in `~/.xsessionrc`.
- Flatpak/Electron/Qt apps already use the portal by default.
- Manual test: run `/usr/libexec/xdg-desktop-portal-filechooserplus`
  and call `OpenFile` via gdbus.
