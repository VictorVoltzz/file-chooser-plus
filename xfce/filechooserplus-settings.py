#!/usr/bin/env python3
"""File Chooser Plus settings for Xfce (GTK3).

Xfce equivalent of the Cinnamon extension's settings page: edits the
same backend config (~/.config/xdg-desktop-portal-filechooserplus/
config.ini, section [general], same keys/defaults as the extension's
settings-schema.json) and toggles the Xfce integration through the
filechooserplus-xfce helper script installed next to this file (or on
PATH).
"""
import configparser
import os
import shutil
import subprocess
import sys

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

CONF_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "xdg-desktop-portal-filechooserplus")
CONF_FILE = os.path.join(CONF_DIR, "config.ini")

# Same keys and defaults as the Cinnamon extension / backend.
DEFAULTS = {
    "default_view": "icons",
    "default_icon_size": "96",
    "remember_view": "true",
    "thumbnails": "true",
    "thumbnail_max_mb": "64",
    "sort_by": "name",
    "sort_descending": "false",
    "folders_first": "true",
    "show_hidden": "false",
    "show_all_mounts": "true",
    "nemo_custom_icons": "true",
    "show_preview": "false",
    "sidebar_order": "places,favorites,devices",
    "width": "1000",
    "height": "640",
}


def helper_path():
    here = os.path.dirname(os.path.realpath(__file__))
    for cand in (os.path.join(here, "filechooserplus-xfce.sh"),
                 os.path.join(here, "filechooserplus-xfce"),
                 shutil.which("filechooserplus-xfce") or ""):
        if cand and os.path.isfile(cand):
            return cand
    return None


def run_helper(*args):
    helper = helper_path()
    if not helper:
        return False
    cmd = ["bash", helper] if helper.endswith(".sh") else [helper]
    try:
        return subprocess.run(cmd + list(args), timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def integration_enabled():
    helper = helper_path()
    if not helper:
        return os.path.isfile(os.path.join(CONF_DIR, "xfce-state.json"))
    cmd = ["bash", helper] if helper.endswith(".sh") else [helper]
    try:
        out = subprocess.run(cmd + ["status"], capture_output=True,
                             text=True, timeout=10)
        return out.stdout.strip() == "enabled"
    except (OSError, subprocess.TimeoutExpired):
        return False


def env_file_present():
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.isfile(os.path.join(
        config_home, "environment.d", "filechooserplus.conf"))


class Settings(Gtk.Window):
    def __init__(self):
        super().__init__(title="File Chooser Plus")
        self.set_default_size(560, 520)
        self.set_border_width(12)
        self.connect("destroy", Gtk.main_quit)

        self.cp = configparser.ConfigParser(interpolation=None)
        try:
            self.cp.read(CONF_FILE, encoding="utf-8")
        except configparser.Error:
            pass
        if not self.cp.has_section("general"):
            self.cp.add_section("general")
        self._loading = True

        notebook = Gtk.Notebook()
        self.add(notebook)
        notebook.append_page(self._general_page(), Gtk.Label(label="General"))
        notebook.append_page(self._view_page(), Gtk.Label(label="View"))
        notebook.append_page(self._places_page(), Gtk.Label(label="Places"))
        self._loading = False
        self.show_all()

    # -- config helpers -------------------------------------------------
    def get(self, key):
        return self.cp.get("general", key, fallback=DEFAULTS[key]).strip()

    def get_bool(self, key):
        return self.get(key).lower() in ("1", "true", "yes", "on")

    def get_int(self, key):
        try:
            return int(float(self.get(key)))
        except ValueError:
            return int(DEFAULTS[key])

    def set_value(self, key, value):
        if self._loading:
            return
        self.cp.set("general", key, str(value))
        os.makedirs(CONF_DIR, exist_ok=True)
        tmp = CONF_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            self.cp.write(f)
        os.replace(tmp, CONF_FILE)

    # -- widget builders ------------------------------------------------
    def _page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(12)
        return box

    def _switch(self, box, label, key=None, active=None, on_toggle=None):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl = Gtk.Label(label=label, xalign=0)
        lbl.set_hexpand(True)
        sw = Gtk.Switch()
        sw.set_active(self.get_bool(key) if key else bool(active))
        sw.set_valign(Gtk.Align.CENTER)

        def toggled(widget, _param):
            value = widget.get_active()
            if key:
                self.set_value(key, "true" if value else "false")
            if on_toggle:
                on_toggle(value)
        sw.connect("notify::active", toggled)
        row.pack_start(lbl, True, True, 0)
        row.pack_start(sw, False, False, 0)
        box.pack_start(row, False, False, 0)
        return sw

    def _spin(self, box, label, key, lo, hi, step, unit=""):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl = Gtk.Label(label=label + ((" (%s)" % unit) if unit else ""), xalign=0)
        lbl.set_hexpand(True)
        spin = Gtk.SpinButton.new_with_range(lo, hi, step)
        spin.set_value(self.get_int(key))
        spin.connect("value-changed",
                     lambda w: self.set_value(key, int(w.get_value())))
        row.pack_start(lbl, True, True, 0)
        row.pack_start(spin, False, False, 0)
        box.pack_start(row, False, False, 0)
        return spin

    def _combo(self, box, label, key, options):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl = Gtk.Label(label=label, xalign=0)
        lbl.set_hexpand(True)
        combo = Gtk.ComboBoxText()
        current = self.get(key)
        active = 0
        for i, (text, value) in enumerate(options):
            combo.append(value, text)
            if value == current:
                active = i
        combo.set_active(active)
        combo.connect("changed",
                      lambda w: self.set_value(key, w.get_active_id()))
        row.pack_start(lbl, True, True, 0)
        row.pack_start(combo, False, False, 0)
        box.pack_start(row, False, False, 0)
        return combo

    def _heading(self, box, text):
        lbl = Gtk.Label(xalign=0)
        lbl.set_markup("<b>%s</b>" % text)
        lbl.set_margin_top(8)
        box.pack_start(lbl, False, False, 0)

    # -- pages (same layout as the Cinnamon settings schema) ------------
    def _general_page(self):
        box = self._page()
        self._heading(box, "Integration")
        self._switch(
            box, "Use File Chooser Plus as the file chooser in Xfce",
            active=integration_enabled(),
            on_toggle=lambda on: run_helper("enable" if on else "disable"))
        self._switch(
            box, "Make GTK apps use the portal (GTK_USE_PORTAL=1)",
            active=env_file_present(),
            on_toggle=lambda on: run_helper("env-on" if on else "env-off"))
        self._spin(box, "Initial dialog width", "width", 600, 3000, 20, "px")
        self._spin(box, "Initial dialog height", "height", 400, 2000, 20, "px")
        note = Gtk.Label(
            label="Integration changes apply to apps started afterwards; "
                  "GTK_USE_PORTAL also needs a new login for some apps.",
            xalign=0)
        note.set_line_wrap(True)
        box.pack_start(note, False, False, 6)
        return box

    def _view_page(self):
        box = self._page()
        self._heading(box, "Appearance")
        self._combo(box, "Default view", "default_view",
                    [("Icons (grid)", "icons"), ("List", "list")])
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl = Gtk.Label(label="Default icon/thumbnail size", xalign=0)
        lbl.set_hexpand(True)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 32, 256, 8)
        scale.set_value(self.get_int("default_icon_size"))
        scale.set_digits(0)
        scale.set_size_request(180, -1)
        scale.connect("value-changed", lambda w: self.set_value(
            "default_icon_size", int(w.get_value())))
        row.pack_start(lbl, True, True, 0)
        row.pack_start(scale, False, False, 0)
        box.pack_start(row, False, False, 0)
        self._switch(box, "Remember view settings (view, zoom, hidden files, sorting)",
                     key="remember_view")
        self._switch(box, "Show image thumbnails (and video/PDF if a thumbnailer is available)",
                     key="thumbnails")
        self._spin(box, "Don't generate thumbnails for images larger than",
                   "thumbnail_max_mb", 1, 1024, 8, "MB")
        self._switch(box, "Show the preview panel by default", key="show_preview")
        self._switch(box, "Show custom folder icons set in Nemo",
                     key="nemo_custom_icons")
        self._heading(box, "Sorting and items")
        self._combo(box, "Sort by", "sort_by",
                    [("Name", "name"), ("Size", "size"),
                     ("Modification date", "modified")])
        self._switch(box, "Descending order", key="sort_descending")
        self._switch(box, "Folders first", key="folders_first")
        self._switch(box, "Show hidden files by default", key="show_hidden")
        return box

    def _places_page(self):
        box = self._page()
        self._heading(box, "Side panel")
        self._combo(box, "Side panel order", "sidebar_order", [
            ("Places → Favorites → Devices", "places,favorites,devices"),
            ("Places → Devices → Favorites", "places,devices,favorites"),
            ("Favorites → Places → Devices", "favorites,places,devices"),
            ("Favorites → Devices → Places", "favorites,devices,places"),
            ("Devices → Places → Favorites", "devices,places,favorites"),
            ("Devices → Favorites → Places", "devices,favorites,places"),
        ])
        self._switch(
            box, "List mounted drives/partitions directly in the side panel",
            key="show_all_mounts")
        return box


def main():
    Settings()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
