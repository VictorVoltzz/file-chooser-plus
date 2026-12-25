"""
xdg_desktop_portal_filechooserplus_ui  (carregado sob demanda pelo serviço)

Backend de portal (org.freedesktop.impl.portal.FileChooser) escrito em GTK3.
Seletor de arquivos com slider de zoom, miniaturas, modo grade/lista, busca,
dispositivos montados na lateral e as demais funções do FileChooser do portal
(filtros, choices, salvar, salvar vários, selecionar pasta).

Configuração:  ~/.config/xdg-desktop-portal-filechooserplus/config.ini
Estado (zoom/visão lembrados): .../state.ini
"""
import os
import re
import glob
import locale
import sys
import signal
import fnmatch
import configparser
import traceback
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gtk, Gdk, Gio, GLib, GObject, GdkPixbuf, Pango  # noqa: E402

try:
    gi.require_version("GdkX11", "3.0")
    from gi.repository import GdkX11  # noqa: E402
except Exception:  # pragma: no cover
    GdkX11 = None

try:
    gi.require_version("GnomeDesktop", "3.0")
    from gi.repository import GnomeDesktop  # noqa: E402
except Exception:  # pragma: no cover
    GnomeDesktop = None

BUS_NAME = "org.freedesktop.impl.portal.desktop.filechooserplus"
OBJ_PATH = "/org/freedesktop/portal/desktop"
IDLE_QUIT_SECONDS = 120

CONF_DIR = os.path.join(GLib.get_user_config_dir(), "xdg-desktop-portal-filechooserplus")
CONF_FILE = os.path.join(CONF_DIR, "config.ini")
STATE_FILE = os.path.join(CONF_DIR, "state.ini")

# --------------------------------------------------------------------------
# Tradução (gettext): catálogo próprio e, como reserva, o catálogo do GTK
# --------------------------------------------------------------------------
DOMAIN = "xdg-desktop-portal-filechooserplus"
try:
    locale.setlocale(locale.LC_ALL, "")
except locale.Error:
    pass


def _find_localedir():
    here = os.path.dirname(os.path.realpath(__file__))
    for d in (os.environ.get("FCP_LOCALEDIR"),
              os.path.normpath(os.path.join(here, "..", "share", "locale")),
              "/usr/local/share/locale", "/usr/share/locale"):
        if d and glob.glob(os.path.join(d, "*", "LC_MESSAGES", DOMAIN + ".mo")):
            return d
    return "/usr/share/locale"


locale.bindtextdomain(DOMAIN, _find_localedir())
locale.bind_textdomain_codeset(DOMAIN, "UTF-8")


def G(msgid):
    """Texto do catálogo do próprio GTK (gtk30), já traduzido pelo sistema."""
    return GLib.dgettext("gtk30", msgid)


def _(msgid):
    """Catálogo próprio primeiro; se não houver tradução, tenta o do GTK; senão o original."""
    t = GLib.dgettext(DOMAIN, msgid)
    return t if t != msgid else G(msgid)


# --------------------------------------------------------------------------
# Configuração
# --------------------------------------------------------------------------
class Config:
    DEFAULTS = {
        "default_view": "icons",        # icons | list
        "default_icon_size": "96",      # 32..256
        "remember_view": "true",        # lembra última visão/zoom
        "show_hidden": "false",
        "folders_first": "true",
        "thumbnails": "true",
        "thumbnail_max_mb": "64",
        "show_all_mounts": "true",      # mostra HDs montados em /mnt etc. na lateral
        "nemo_custom_icons": "true",    # usa o ícone personalizado de pasta do Nemo
        "show_preview": "false",        # painel de pré-visualização
        "sidebar_order": "places,favorites,devices",   # ordem das seções da lateral
        "sort_by": "name",              # name | size | modified
        "sort_descending": "false",
        "width": "1000",
        "height": "640",
    }

    def __init__(self):
        self.cp = configparser.ConfigParser(interpolation=None)
        self.st = configparser.ConfigParser(interpolation=None)
        try:
            self.cp.read(CONF_FILE, encoding="utf-8")
            self.st.read(STATE_FILE, encoding="utf-8")
        except configparser.Error:
            pass

    def get(self, key):
        return self.cp.get("general", key, fallback=self.DEFAULTS[key]).strip()

    def b(self, key):
        return self.get(key).lower() in ("1", "true", "yes", "on")

    def i(self, key):
        try:
            return int(float(self.get(key)))
        except ValueError:
            return int(self.DEFAULTS[key])

    def state(self, key, fallback=None):
        return self.st.get("state", key, fallback=fallback)

    def save_state(self, **kw):
        if not self.st.has_section("state"):
            self.st.add_section("state")
        for k, v in kw.items():
            self.st.set("state", k, str(v))
        try:
            os.makedirs(CONF_DIR, exist_ok=True)
            with open(STATE_FILE, "w", encoding="utf-8") as fh:
                self.st.write(fh)
        except OSError:
            pass


# --------------------------------------------------------------------------
# Colunas do modelo
# --------------------------------------------------------------------------
(COL_NAME, COL_PIX, COL_URI, COL_ISDIR, COL_SIZE, COL_MTIME,
 COL_CTYPE, COL_HIDDEN, COL_SMALL, COL_ICON) = range(10)

ATTRS = ",".join([
    "standard::name", "standard::display-name", "standard::type",
    "standard::content-type", "standard::icon", "standard::size",
    "standard::is-hidden", "standard::is-backup", "time::modified",
    "thumbnail::path", "metadata::custom-icon",
])

SYSTEM_MOUNT_PREFIXES = (
    "/boot", "/sys", "/proc", "/dev", "/run/user", "/var", "/snap", "/usr",
    "/etc", "/tmp", "/opt", "/srv", "/nix", "/gnu", "/lib", "/bin", "/sbin",
)
SYSTEM_MOUNTS = {"/", "/home", "/root"}


def _bytes_to_path(v):
    if v is None:
        return None
    try:
        return os.fsdecode(bytes(v).rstrip(b"\0"))
    except Exception:
        return None


SIDEBAR_SECTIONS = ("places", "favorites", "devices")


def parse_sidebar_order(value):
    order = []
    for part in (value or "").lower().replace(";", ",").split(","):
        part = part.strip()
        if part in SIDEBAR_SECTIONS and part not in order:
            order.append(part)
    return order + [sec for sec in SIDEBAR_SECTIONS if sec not in order]


def bookmarks_path():
    candidates = [os.path.join(GLib.get_user_config_dir(), "gtk-3.0", "bookmarks"),
                  os.path.expanduser("~/.gtk-bookmarks")]
    return next((c for c in candidates if os.path.exists(c)), candidates[0])


def read_bookmarks():
    """Favoritos do GTK/Nemo (~/.config/gtk-3.0/bookmarks): lista de (uri, rótulo ou None)."""
    out = []
    try:
        with open(bookmarks_path(), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    uri, sep, label = line.partition(" ")
                    out.append((uri, label.strip() or None))
    except OSError:
        pass
    return out


def write_bookmarks(entries):
    path = bookmarks_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = "".join("%s%s\n" % (u, (" " + lb) if lb else "") for u, lb in entries)
    GLib.file_set_contents(path, data.encode("utf-8"))


class SidebarRow(Gtk.ListBoxRow):
    def __init__(self, section, item):
        super().__init__()
        self.section = section
        self.item = item


_MIME_EXTS = None


def _mime_extensions(mime):
    """Extensões conhecidas de um tipo MIME (banco shared-mime-info, por peso)."""
    global _MIME_EXTS
    if _MIME_EXTS is None:
        found = {}
        for base in list(GLib.get_system_data_dirs()) + [GLib.get_user_data_dir()]:
            try:
                with open(os.path.join(base, "mime", "globs2"), encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        parts = line.rstrip("\n").split(":")
                        if line.startswith("#") or len(parts) < 3:
                            continue
                        glob_ = parts[2]
                        if glob_.startswith("*.") and not any(c in glob_[2:] for c in "*?[]"):
                            try:
                                weight = int(parts[0])
                            except ValueError:
                                weight = 50
                            found.setdefault(parts[1], []).append((-weight, glob_[2:].lower()))
            except OSError:
                pass
        _MIME_EXTS = {m: [e for w, e in sorted(v)] for m, v in found.items()}
    return _MIME_EXTS.get(mime, [])


def filter_extensions(flt):
    """Extensões (sem ponto, minúsculas) que um filtro do portal descreve, na ordem."""
    exts = []
    for kind, pat in flt[1]:
        if kind == 0:
            pat = re.sub(r"\[([A-Za-z])[A-Za-z]\]", lambda m: m.group(1).lower(), pat)  # *.[pP][nN][gG]
            if pat.startswith("*.") and not any(c in pat[2:] for c in "*?[]"):
                exts.append(pat[2:].lower())
        elif kind == 1:
            exts.extend(_mime_extensions(pat))
    return list(dict.fromkeys(exts))


def is_all_files_filter(flt):
    return any(kind == 0 and pat in ("*", "*.*") for kind, pat in flt[1])


def extra_mount_points():
    """Pontos de montagem de discos "de usuário" que o gvfs costuma esconder (fstab)."""
    found = []
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, mp = parts[0], parts[1]
                mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), mp)
                if not dev.startswith("/dev/"):
                    continue
                if dev.startswith(("/dev/loop", "/dev/ram", "/dev/zram", "/dev/fuse")):
                    continue
                if mp in SYSTEM_MOUNTS or mp.startswith(SYSTEM_MOUNT_PREFIXES):
                    continue
                if mp not in found:
                    found.append(mp)
    except OSError:
        pass
    return found


# --------------------------------------------------------------------------
# Diálogo
# --------------------------------------------------------------------------
class Chooser(Gtk.Window):
    def __init__(self, kind, title, opts, parent_window, done_cb):
        super().__init__(title=title or "")
        self.kind = kind                # "open" | "save" | "savefiles"
        self.opts = opts
        self.done_cb = done_cb
        self.finished = False
        self.cfg = Config()

        self.multiple = bool(opts.get("multiple")) and kind == "open"
        self.dirs_only = kind == "savefiles" or (kind == "open" and bool(opts.get("directory")))
        self.names = [_bytes_to_path(n) for n in opts.get("files", [])] if kind == "savefiles" else []
        self.names = [n for n in self.names if n]

        remember = self.cfg.b("remember_view")
        st_hidden = self.cfg.state("show_hidden")
        self.show_hidden = (st_hidden == "true") if (remember and st_hidden in ("true", "false")) \
            else self.cfg.b("show_hidden")
        self.sort_by = (self.cfg.state("sort_by") if remember else None) or self.cfg.get("sort_by")
        st_desc = self.cfg.state("sort_descending")
        self.sort_desc = (st_desc == "true") if (remember and st_desc in ("true", "false")) \
            else self.cfg.b("sort_descending")
        self.folders_first = self.cfg.b("folders_first")
        st_pv = self.cfg.state("show_preview")
        self.show_preview = (st_pv == "true") if (remember and st_pv in ("true", "false")) \
            else self.cfg.b("show_preview")
        self.pv_timer, self.pv_gen, self.pv_base = 0, 0, []
        self.use_thumbs = self.cfg.b("thumbnails")
        self.use_custom = self.cfg.b("nemo_custom_icons")
        self.max_img = self.cfg.i("thumbnail_max_mb") * 1024 * 1024

        view = (self.cfg.state("view") if remember else None) or self.cfg.get("default_view")
        size = (self.cfg.state("icon_size") if remember else None) or self.cfg.get("default_icon_size")
        self.view_name = view if view in ("icons", "list") else "icons"
        try:
            self.icon_size = max(32, min(256, int(size)))
        except ValueError:
            self.icon_size = 96

        self.theme = Gtk.IconTheme.get_default()
        self.icon_cache = {}
        self.thumb_src = {}
        self.index = {}
        self.gen = 0
        self.cwd = None
        self.back_stack, self.fwd_stack = [], []
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.zoom_timer = 0
        self.factory = None
        if GnomeDesktop is not None and self.use_thumbs:
            try:
                self.factory = GnomeDesktop.DesktopThumbnailFactory.new(
                    GnomeDesktop.DesktopThumbnailSize.LARGE)
            except Exception:
                self.factory = None

        self._build_ui()
        self._setup_filters()
        self._setup_choices()

        # pasta/nome inicial
        start, name = None, opts.get("current_name") or ""
        cfile = _bytes_to_path(opts.get("current_file"))
        cfold = _bytes_to_path(opts.get("current_folder"))
        if cfile:
            start, name = os.path.dirname(cfile), os.path.basename(cfile)
        elif cfold:
            start = cfold
        if not start or not os.path.isdir(start):
            start = self.cfg.state("last_dir") or GLib.get_home_dir()
            if not os.path.isdir(start):
                start = GLib.get_home_dir()
        self.initial_name = name
        if kind == "save":
            self.name_entry.set_text(name)
        self.navigate(Gio.File.new_for_path(start), push=False)

        if opts.get("modal", True):
            self.set_modal(True)
        self._set_parent(parent_window)
        self.connect("delete-event", lambda *_: (self.finish(1, None), True)[1])
        self.connect("key-press-event", self._on_key)
        self.set_default_size(self.cfg.state("width") and int(self.cfg.state("width")) or self.cfg.i("width"),
                              self.cfg.state("height") and int(self.cfg.state("height")) or self.cfg.i("height"))
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.set_icon_name("document-save" if kind != "open" else "document-open")
        self.set_position(Gtk.WindowPosition.CENTER)

    # ------------------------------------------------------------------ UI
    def _icon_button(self, icon, tip, cb, toggle=False):
        btn = Gtk.ToggleButton() if toggle else Gtk.Button()
        btn.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
        btn.set_tooltip_text(tip)
        btn.set_relief(Gtk.ReliefStyle.NONE)
        btn.connect("toggled" if toggle else "clicked", cb)
        return btn

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        root.set_border_width(8)
        self.add(root)

        # barra superior ---------------------------------------------------
        bar = Gtk.Box(spacing=4)
        self.btn_back = self._icon_button("go-previous-symbolic", _("Back"), lambda *_: self.go_back())
        self.btn_fwd = self._icon_button("go-next-symbolic", _("Forward"), lambda *_: self.go_forward())
        self.btn_up = self._icon_button("go-up-symbolic", _("Parent folder"), lambda *_: self.go_up())
        for b in (self.btn_back, self.btn_fwd, self.btn_up):
            bar.pack_start(b, False, False, 0)

        # barra de caminho: botões por pasta; clique duplo (ou Ctrl+L) vira um campo de texto
        self.loc_stack = Gtk.Stack()
        self.crumb_box = Gtk.Box(spacing=0)
        self.crumb_box.get_style_context().add_class("linked")
        self.crumb_box.set_halign(Gtk.Align.START)
        self.crumb_scroll = Gtk.ScrolledWindow()
        self.crumb_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        self.crumb_scroll.set_shadow_type(Gtk.ShadowType.NONE)
        self.crumb_scroll.add(self.crumb_box)
        self.crumb_event = Gtk.EventBox()
        self.crumb_event.set_tooltip_text(_("Double-click to type a path (Ctrl+L)"))
        self.crumb_event.add(self.crumb_scroll)
        self._crumb_gesture = Gtk.GestureMultiPress.new(self.crumb_event)
        self._crumb_gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._crumb_gesture.set_button(1)
        self._crumb_gesture.connect("pressed", lambda g, n, x, y: self._on_crumb_double() if n == 2 else None)
        self._crumb_undo = None
        self.loc = Gtk.Entry()
        self.loc.connect("activate", self._on_loc_activate)
        self.loc.connect("focus-out-event", self._on_loc_focus_out)
        self.loc_stack.add_named(self.crumb_event, "crumbs")
        self.loc_stack.add_named(self.loc, "entry")
        bar.pack_start(self.loc_stack, True, True, 4)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text(_("Filter by name…"))
        self.search.set_size_request(180, -1)
        self.search.connect("search-changed", lambda *_: self.filtered.refilter())
        bar.pack_start(self.search, False, False, 0)

        if self.kind == "save":
            bar.pack_start(self._icon_button("folder-new-symbolic", _("New folder"),
                                             lambda *_: self.new_folder()), False, False, 0)

        self.btn_hidden = self._icon_button("view-reveal-symbolic", _("Show hidden files (Ctrl+H)"),
                                            self._on_hidden_toggled, toggle=True)
        self.btn_hidden.set_active(self.show_hidden)
        bar.pack_start(self.btn_hidden, False, False, 0)

        self.btn_grid = self._icon_button("view-grid-symbolic", _("Icons"), self._on_view_toggled, toggle=True)
        self.btn_list = self._icon_button("view-list-symbolic", _("List"), self._on_view_toggled, toggle=True)
        bar.pack_start(self.btn_grid, False, False, 0)
        bar.pack_start(self.btn_list, False, False, 0)
        pv_icon = next((n for n in ("view-dual-symbolic", "sidebar-show-right-symbolic",
                                    "image-x-generic-symbolic", "document-properties-symbolic")
                        if Gtk.IconTheme.get_default().has_icon(n)), "image-x-generic-symbolic")
        self.btn_preview = self._icon_button(pv_icon, _("Show preview panel (F11)"),
                                             self._on_preview_toggled, toggle=True)
        self.btn_preview.set_active(self.show_preview)
        bar.pack_start(self.btn_preview, False, False, 0)

        zoom_box = Gtk.Box(spacing=2)
        zoom_box.pack_start(Gtk.Image.new_from_icon_name("zoom-out-symbolic", Gtk.IconSize.BUTTON), False, False, 0)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 32, 256, 8)
        self.scale.set_draw_value(False)
        self.scale.set_size_request(140, -1)
        self.scale.set_value(self.icon_size)
        self.scale.set_tooltip_text(_("Zoom (Ctrl + mouse wheel)"))
        self.scale.connect("value-changed", self._on_zoom)
        zoom_box.pack_start(self.scale, False, False, 0)
        zoom_box.pack_start(Gtk.Image.new_from_icon_name("zoom-in-symbolic", Gtk.IconSize.BUTTON), False, False, 0)
        bar.pack_start(zoom_box, False, False, 6)
        root.pack_start(bar, False, False, 0)

        # corpo -------------------------------------------------------------
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_position(200)
        root.pack_start(paned, True, True, 0)

        self.sidebar = self._build_sidebar()
        paned.pack1(self.sidebar, False, False)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        paned.pack2(right, True, False)

        # modelo ------------------------------------------------------------
        self.store = Gtk.ListStore(str, GdkPixbuf.Pixbuf, str, bool, GObject.TYPE_INT64,
                                   GObject.TYPE_INT64, str, bool, GdkPixbuf.Pixbuf, str)
        self.filtered = self.store.filter_new()
        self.filtered.set_visible_func(self._visible)
        self.sorted = Gtk.TreeModelSort(model=self.filtered)
        for col in (COL_NAME, COL_SIZE, COL_MTIME):
            self.sorted.set_sort_func(col, self._sort, col)
        sort_col = {"name": COL_NAME, "size": COL_SIZE, "modified": COL_MTIME}.get(
            self.sort_by, COL_NAME)
        order = Gtk.SortType.DESCENDING if self.sort_desc else Gtk.SortType.ASCENDING
        self.sorted.set_sort_column_id(sort_col, order)

        sel_mode = Gtk.SelectionMode.MULTIPLE if self.multiple else Gtk.SelectionMode.SINGLE

        # visão em ícones
        self.iv = Gtk.IconView()
        self.iv.set_model(self.sorted)
        self.iv.set_selection_mode(sel_mode)
        self.iv.set_margin(8)
        self.iv.set_item_padding(4)
        self.iv.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.pix_cell = Gtk.CellRendererPixbuf()
        self.pix_cell.set_alignment(0.5, 0.5)
        self.txt_cell = Gtk.CellRendererText()
        self.txt_cell.set_property("alignment", Pango.Alignment.CENTER)
        self.txt_cell.set_property("xalign", 0.5)
        self.txt_cell.set_property("wrap-mode", Pango.WrapMode.WORD_CHAR)
        self.txt_cell.set_property("ellipsize", Pango.EllipsizeMode.END)
        self.iv.pack_start(self.pix_cell, False)
        self.iv.add_attribute(self.pix_cell, "pixbuf", COL_PIX)
        self.iv.pack_start(self.txt_cell, False)
        self.iv.add_attribute(self.txt_cell, "text", COL_NAME)
        self.iv.connect("item-activated", lambda v, p: self._activate(p))
        self.iv.connect("selection-changed", lambda *_: self._on_selection())
        self.iv.connect("scroll-event", self._on_scroll)
        self.iv.connect("button-press-event", self._on_button_press)
        self.iv.connect("popup-menu", lambda w: self._show_menu(None) or True)

        # visão em lista
        self.tv = Gtk.TreeView(model=self.sorted)
        self.tv.set_enable_search(False)
        self.tv.get_selection().set_mode(sel_mode)
        col = Gtk.TreeViewColumn(_("Name"))
        col.set_expand(True)
        col.set_resizable(True)
        r_pix = Gtk.CellRendererPixbuf()
        r_txt = Gtk.CellRendererText()
        r_txt.set_property("ellipsize", Pango.EllipsizeMode.END)
        col.pack_start(r_pix, False)
        col.pack_start(r_txt, True)
        col.add_attribute(r_pix, "pixbuf", COL_SMALL)
        col.add_attribute(r_txt, "text", COL_NAME)
        col.set_sort_column_id(COL_NAME)
        self.tv.append_column(col)
        r_size = Gtk.CellRendererText()
        c2 = Gtk.TreeViewColumn(_("Size"), r_size)
        c2.set_cell_data_func(r_size, self._size_cell)
        c2.set_sort_column_id(COL_SIZE)
        self.tv.append_column(c2)
        r_mod = Gtk.CellRendererText()
        c3 = Gtk.TreeViewColumn(_("Modified"), r_mod)
        c3.set_cell_data_func(r_mod, self._mtime_cell)
        c3.set_sort_column_id(COL_MTIME)
        self.tv.append_column(c3)
        self.tv.connect("row-activated", lambda v, p, c: self._activate(p))
        self.tv.get_selection().connect("changed", lambda *_: self._on_selection())
        self.tv.connect("button-press-event", self._on_button_press)
        self.tv.connect("popup-menu", lambda w: self._show_menu(None) or True)

        self.stack = Gtk.Stack()
        for name, w in (("icons", self.iv), ("list", self.tv)):
            sw = Gtk.ScrolledWindow()
            sw.set_shadow_type(Gtk.ShadowType.IN)
            sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            sw.add(w)
            self.stack.add_named(sw, name)
        self.pv_scroll = self._build_preview()
        self.view_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.view_paned.pack1(self.stack, True, False)
        self.view_paned.pack2(self.pv_scroll, False, False)
        right.pack_start(self.view_paned, True, True, 0)
        self.pv_scroll.set_no_show_all(True)
        self.pv_scroll.set_visible(self.show_preview)

        # linha do nome (salvar)
        if self.kind == "save":
            row = Gtk.Box(spacing=6)
            row.pack_start(Gtk.Label(label=_("Name") + ":"), False, False, 0)
            self.name_entry = Gtk.Entry()
            self.name_entry.set_activates_default(False)
            self.name_entry.connect("changed", lambda *_: self._update_accept())
            self.name_entry.connect("activate", lambda *_: self.try_accept())
            row.pack_start(self.name_entry, True, True, 0)
            right.pack_start(row, False, False, 0)
        elif self.kind == "savefiles":
            right.pack_start(Gtk.Label(label=_("Choose the destination folder for %d file(s)") % len(self.names), xalign=0), False, False, 0)

        # linha inferior: choices + filtro
        self.bottom = Gtk.Box(spacing=12)
        right.pack_start(self.bottom, False, False, 0)
        self.filter_combo = Gtk.ComboBoxText()
        self.filter_combo.connect("changed", self._on_filter_changed)

        # botões
        btns = Gtk.Box(spacing=6)
        btns.set_halign(Gtk.Align.END)
        cancel = Gtk.Button.new_with_mnemonic(_("_Cancel"))
        cancel.connect("clicked", lambda *_: self.finish(1, None))
        label = self.opts.get("accept_label")
        if label:
            self.accept = Gtk.Button.new_with_mnemonic(label)
        elif self.kind == "open":
            self.accept = Gtk.Button.new_with_mnemonic(
                _("_Select") if self.dirs_only else _("_Open"))
        elif self.kind == "save":
            self.accept = Gtk.Button.new_with_mnemonic(_("_Save"))
        else:
            self.accept = Gtk.Button.new_with_mnemonic(_("_Select"))
        self.accept.get_style_context().add_class("suggested-action")
        self.accept.connect("clicked", self.try_accept)
        btns.pack_start(cancel, False, False, 0)
        btns.pack_start(self.accept, False, False, 0)
        root.pack_start(btns, False, False, 0)

        # estado inicial das visões
        self._apply_zoom()
        self.btn_grid.set_active(self.view_name == "icons")
        self.btn_list.set_active(self.view_name == "list")
        self.stack.set_visible_child_name(self.view_name)
        self.scale.set_sensitive(self.view_name == "icons")

        self.volmon = Gio.VolumeMonitor.get()
        self._mon_ids = [self.volmon.connect(sig, lambda *a: self._schedule_sidebar())
                         for sig in ("mount-added", "mount-removed", "mount-changed",
                                     "volume-added", "volume-removed", "volume-changed")]
        self._sb_idle = 0
        try:
            self._bm_monitor = Gio.File.new_for_path(bookmarks_path()).monitor_file(
                Gio.FileMonitorFlags.NONE, None)
            self._bm_monitor.connect("changed", lambda *a: self._schedule_sidebar())
        except GLib.Error:
            self._bm_monitor = None
        self._refresh_sidebar()

    def _setup_filters(self):
        self.filters = self.opts.get("filters") or []
        self.cur_filter = None
        if self.dirs_only or not self.filters:
            return
        cur = self.opts.get("current_filter")
        for f in self.filters:
            self.filter_combo.append_text(_(f[0]))  # nomes genéricos (ex.: "All Files") vêm do app, em geral em inglês
        idx = 0
        if cur:
            for n, f in enumerate(self.filters):
                if f[0] == cur[0]:
                    idx = n
        self.cur_filter = self.filters[idx]
        self.filter_combo.set_active(idx)
        self.bottom.pack_end(self.filter_combo, False, False, 0)

    def _setup_choices(self):
        self.choice_widgets = []
        for cid, label, options, initial in (self.opts.get("choices") or []):
            if options:
                box = Gtk.Box(spacing=6)
                box.pack_start(Gtk.Label(label=label), False, False, 0)
                combo = Gtk.ComboBoxText()
                for oid, olabel in options:
                    combo.append(oid, olabel)
                if not combo.set_active_id(initial):
                    combo.set_active(0)
                box.pack_start(combo, False, False, 0)
                self.bottom.pack_start(box, False, False, 0)
                self.choice_widgets.append((cid, combo))
            else:
                chk = Gtk.CheckButton(label=label)
                chk.set_active(initial == "true")
                self.bottom.pack_start(chk, False, False, 0)
                self.choice_widgets.append((cid, chk))

    def _set_parent(self, parent_window):
        try:
            if parent_window.startswith("x11:") and GdkX11 is not None:
                xid = int(parent_window[4:], 16)
                disp = Gdk.Display.get_default()
                if isinstance(disp, GdkX11.X11Display):
                    self.realize()
                    foreign = GdkX11.X11Window.foreign_new_for_display(disp, xid)
                    if foreign is not None:
                        self.get_window().set_transient_for(foreign)
        except Exception:
            pass

    # ------------------------------------------------------------ ações UI
    def _on_view_toggled(self, btn):
        if not btn.get_active():
            # impede desmarcar o botão ativo
            other = self.btn_list if btn is self.btn_grid else self.btn_grid
            if not other.get_active():
                btn.set_active(True)
            return
        if btn is self.btn_grid:
            self.btn_list.set_active(False)
            self.view_name = "icons"
        else:
            self.btn_grid.set_active(False)
            self.view_name = "list"
        self.stack.set_visible_child_name(self.view_name)
        self.scale.set_sensitive(self.view_name == "icons")

    def _on_hidden_toggled(self, btn):
        self.show_hidden = btn.get_active()
        if getattr(self, "filtered", None) is not None:
            self.filtered.refilter()

    def _on_filter_changed(self, combo):
        idx = combo.get_active()
        if 0 <= idx < len(self.filters):
            self.cur_filter = self.filters[idx]
            self.filtered.refilter()

    def _on_zoom(self, scale):
        self.icon_size = int(scale.get_value())
        if self.zoom_timer:
            GLib.source_remove(self.zoom_timer)
        self.zoom_timer = GLib.timeout_add(70, self._apply_zoom)

    def _apply_zoom(self):
        self.zoom_timer = 0
        s = self.icon_size
        self.pix_cell.set_fixed_size(s, s)
        self.txt_cell.set_property("wrap-width", s + 8)
        self.iv.set_item_width(s + 16)
        for row in self.store:
            row[COL_PIX] = self._display_pixbuf(row[COL_URI], row[COL_ICON], s)
        self.iv.queue_resize()
        return False

    def _on_scroll(self, widget, ev):
        if not (ev.state & Gdk.ModifierType.CONTROL_MASK):
            return False
        d = 0
        if ev.direction == Gdk.ScrollDirection.UP:
            d = 1
        elif ev.direction == Gdk.ScrollDirection.DOWN:
            d = -1
        elif ev.direction == Gdk.ScrollDirection.SMOOTH:
            ok, dx, dy = ev.get_scroll_deltas()
            d = -1 if dy > 0 else (1 if dy < 0 else 0)
        if d:
            self.scale.set_value(self.scale.get_value() + d * 16)
        return True

    def _on_key(self, w, ev):
        kv = ev.keyval
        st = ev.state & Gtk.accelerator_get_default_mod_mask()
        ctrl = bool(st & Gdk.ModifierType.CONTROL_MASK)
        alt = bool(st & Gdk.ModifierType.MOD1_MASK)
        if kv == Gdk.KEY_Escape:
            if self.loc_stack.get_visible_child_name() == "entry":
                self._show_crumbs()
            else:
                self.finish(1, None)
            return True
        if ctrl and kv in (Gdk.KEY_l, Gdk.KEY_L):
            self._edit_location()
            return True
        if kv == Gdk.KEY_F11:
            self.btn_preview.set_active(not self.btn_preview.get_active())
            return True
        if ctrl and kv in (Gdk.KEY_h, Gdk.KEY_H):
            self.btn_hidden.set_active(not self.btn_hidden.get_active())
            return True
        if ctrl and kv in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            self.scale.set_value(self.scale.get_value() + 16)
            return True
        if ctrl and kv in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self.scale.set_value(self.scale.get_value() - 16)
            return True
        editing = isinstance(self.get_focus(), Gtk.Editable)
        if not editing and kv == Gdk.KEY_F2:
            self.rename_selected()
            return True
        if not editing and kv == Gdk.KEY_Delete:
            if st & Gdk.ModifierType.SHIFT_MASK:
                self.delete_selected()
            else:
                self.trash_selected()
            return True
        if alt and kv == Gdk.KEY_Up:
            self.go_up()
            return True
        if alt and kv == Gdk.KEY_Left:
            self.go_back()
            return True
        if alt and kv == Gdk.KEY_Right:
            self.go_forward()
            return True
        return False

    def _on_loc_activate(self, entry):
        text = os.path.expanduser(entry.get_text().strip())
        if not text:
            return
        f = Gio.File.new_for_commandline_arg(text)
        try:
            info = f.query_info("standard::type", Gio.FileQueryInfoFlags.NONE, None)
        except GLib.Error:
            if self.kind == "save" and f.get_parent() is not None and f.get_parent().query_exists(None):
                self.navigate(f.get_parent())
                self.name_entry.set_text(f.get_basename())
            return
        if info.get_file_type() == Gio.FileType.DIRECTORY:
            self.navigate(f)
        elif self.kind == "save":
            self.navigate(f.get_parent())
            self.name_entry.set_text(f.get_basename())
        elif self.kind == "open" and not self.dirs_only:
            self.finish_ok([f.get_uri()])

    # ------------------------------------------------------------ navegação
    def navigate(self, f, push=True):
        if self.cwd is not None and push and not f.equal(self.cwd):
            self.back_stack.append(self.cwd)
            self.fwd_stack.clear()
        self.cwd = f
        self.search.set_text("")
        self.loc.set_text(f.get_path() or f.get_uri())
        self._build_crumbs()
        self._show_crumbs()
        self._sb_select_current()
        self._update_nav_buttons()
        self._load_dir()
        self._update_accept()

    def go_back(self):
        if self.back_stack:
            self.fwd_stack.append(self.cwd)
            self.navigate(self.back_stack.pop(), push=False)

    def go_forward(self):
        if self.fwd_stack:
            self.back_stack.append(self.cwd)
            self.navigate(self.fwd_stack.pop(), push=False)

    def go_up(self):
        parent = self.cwd.get_parent()
        if parent is not None:
            self.navigate(parent)

    def _update_nav_buttons(self):
        self.btn_back.set_sensitive(bool(self.back_stack))
        self.btn_fwd.set_sensitive(bool(self.fwd_stack))
        self.btn_up.set_sensitive(self.cwd.get_parent() is not None)

    def new_folder(self):
        dlg = Gtk.Dialog(title=_("New folder"), transient_for=self, modal=True)
        dlg.add_button(_("_Cancel"), Gtk.ResponseType.CANCEL)
        ok = dlg.add_button(_("_OK"), Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        entry = Gtk.Entry(activates_default=True)
        entry.set_placeholder_text(_("New folder name"))
        box = dlg.get_content_area()
        box.set_border_width(10)
        box.add(entry)
        dlg.show_all()
        resp = dlg.run()
        name = entry.get_text().strip()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and name and "/" not in name:
            try:
                self.cwd.get_child(name).make_directory(None)
                self._load_dir()
            except GLib.Error as e:
                self._error(e.message)

    def _error(self, msg):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.ERROR,
                                buttons=Gtk.ButtonsType.CLOSE, text=msg)
        dlg.run()
        dlg.destroy()

    # ------------------------------------------------------ barra de caminho
    def _build_crumbs(self):
        for child in self.crumb_box.get_children():
            self.crumb_box.remove(child)
        home = Gio.File.new_for_path(GLib.get_home_dir())
        chain, f = [], self.cwd
        while f is not None:
            chain.append(f)
            if f.equal(home):
                break
            f = f.get_parent()
        chain.reverse()
        for i, f in enumerate(chain):
            last = i == len(chain) - 1
            icon = None
            if f.equal(home):
                label, icon = _("Home"), "user-home-symbolic"
            elif f.get_parent() is None:
                label = "/" if f.get_path() == "/" else (f.get_basename() or f.get_parse_name())
                icon = "drive-harddisk-symbolic" if f.get_path() == "/" else None
            else:
                label = f.get_basename() or f.get_parse_name()
            box = Gtk.Box(spacing=4)
            if icon:
                box.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU), False, False, 0)
            if not (icon and label == "/"):
                lab = Gtk.Label()
                lab.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                lab.set_max_width_chars(24)
                esc = GLib.markup_escape_text(label)
                lab.set_markup("<b>%s</b>" % esc if last else esc)
                box.pack_start(lab, False, False, 0)
            btn = Gtk.Button()
            btn.add(box)
            btn.connect("clicked", lambda b, target=f: self._on_crumb_clicked(target))
            self.crumb_box.pack_start(btn, False, False, 0)
        self.crumb_box.show_all()
        GLib.timeout_add(60, self._scroll_crumbs)

    def _on_crumb_clicked(self, target):
        # guarda onde estávamos: se for o 1º clique de um clique duplo, a navegação é desfeita
        self._crumb_undo = self.cwd
        GLib.timeout_add(700, self._clear_crumb_undo)
        self.navigate(target)

    def _clear_crumb_undo(self):
        self._crumb_undo = None
        return False

    def _on_crumb_double(self):
        prev = self._crumb_undo
        self._crumb_undo = None
        if prev is not None and not prev.equal(self.cwd):
            if self.back_stack and self.back_stack[-1].equal(prev):
                self.back_stack.pop()
            self.navigate(prev, push=False)
        self._edit_location()

    def _scroll_crumbs(self):
        adj = self.crumb_scroll.get_hadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    def _edit_location(self):
        self.loc.set_text(self.cwd.get_path() or self.cwd.get_uri())
        self.loc_stack.set_visible_child_name("entry")
        self.loc.grab_focus()
        self.loc.select_region(0, -1)

    def _show_crumbs(self):
        if self.loc_stack.get_visible_child_name() != "crumbs":
            self.loc_stack.set_visible_child_name("crumbs")
        return False

    def _on_loc_focus_out(self, widget, ev):
        GLib.idle_add(self._show_crumbs)
        return False

    # ------------------------------------------------- painel de pré-visualização
    def _build_preview(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(10)
        self.pv_image = Gtk.Image()
        self.pv_name = Gtk.Label(wrap=True, selectable=True, justify=Gtk.Justification.CENTER,
                                 max_width_chars=26)
        self.pv_name.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.pv_info = Gtk.Label(wrap=True, selectable=True, xalign=0, yalign=0, max_width_chars=30)
        self.pv_info.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.pv_text = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                                    wrap_mode=Gtk.WrapMode.CHAR)
        self.pv_text_sw = Gtk.ScrolledWindow()
        self.pv_text_sw.set_shadow_type(Gtk.ShadowType.IN)
        self.pv_text_sw.set_min_content_height(140)
        self.pv_text_sw.add(self.pv_text)
        self.pv_hint = Gtk.Label(label=_("Select a file to preview"), wrap=True, margin_top=24)
        self.pv_hint.get_style_context().add_class("dim-label")
        for w, fill in ((self.pv_image, False), (self.pv_name, False), (self.pv_info, False),
                        (self.pv_text_sw, True), (self.pv_hint, False)):
            box.pack_start(w, fill, fill, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_shadow_type(Gtk.ShadowType.IN)
        sw.set_size_request(250, -1)
        sw.add(box)
        sw.show_all()
        self.pv_text_sw.hide()
        return sw

    def _on_preview_toggled(self, btn):
        self.show_preview = btn.get_active()
        if not hasattr(self, "pv_scroll"):
            return
        self.pv_scroll.set_visible(self.show_preview)
        if self.show_preview:
            self._schedule_preview()

    def _schedule_preview(self):
        if self.finished or not self.show_preview or not hasattr(self, "pv_scroll"):
            return
        if self.pv_timer:
            GLib.source_remove(self.pv_timer)
        self.pv_timer = GLib.timeout_add(120, self._update_preview)

    def _pv_render(self, extra):
        lines = []
        for label, value in list(self.pv_base) + list(extra):
            v = GLib.markup_escape_text(value)
            lines.append("<b>%s</b>\n%s" % (GLib.markup_escape_text(label), v) if label else v)
        self.pv_info.set_markup("\n".join(lines))

    def _update_preview(self):
        self.pv_timer = 0
        if self.finished or not self.show_preview:
            return False
        sel = self._selected()
        self.pv_gen += 1
        gen = self.pv_gen
        self.pv_text_sw.hide()
        self.pv_image.clear()
        self.pv_base = []
        self.pv_info.set_text("")
        self.pv_name.set_text("")
        if not sel:
            self.pv_hint.show()
            return False
        self.pv_hint.hide()
        if len(sel) > 1:
            self.pv_name.set_text(GLib.dngettext(DOMAIN, "%d item selected", "%d items selected",
                                                 len(sel)) % len(sel))
            return False
        uri, is_dir, name = sel[0]
        n = self.index.get(uri)
        if n is None or n >= len(self.store):
            return False
        row = self.store[n]
        ctype, size, mtime, icon_s = row[COL_CTYPE], row[COL_SIZE], row[COL_MTIME], row[COL_ICON]
        self.pv_name.set_markup("<b>%s</b>" % GLib.markup_escape_text(name))
        base = [(_("Type"), Gio.content_type_get_description(ctype) if ctype else "")]
        if not is_dir:
            base.append((_("Size"), GLib.format_size(size)))
        if mtime:
            base.append((_("Modified"), GLib.DateTime.new_from_unix_local(mtime).format("%x %H:%M")))
        self.pv_base = base
        self._pv_render([])
        placeholder = self._display_pixbuf(uri, icon_s, 128)
        if placeholder is not None:
            self.pv_image.set_from_pixbuf(placeholder)
        path = Gio.File.new_for_uri(uri).get_path()
        if path:
            self.pool.submit(self._preview_job, gen, path, ctype, size, is_dir)
        return False

    def _preview_job(self, gen, path, ctype, size, is_dir):
        res = {"pb": None, "extra": [], "text": None}
        try:
            if is_dir:
                count = 0
                with os.scandir(path) as it:
                    for entry in it:
                        if self.show_hidden or not entry.name.startswith("."):
                            count += 1
                        if count >= 10000:
                            break
                res["extra"].append((None, GLib.dngettext(DOMAIN, "%d item", "%d items", count) % count))
            elif ctype.startswith("image/") and size <= self.max_img:
                info = GdkPixbuf.Pixbuf.get_file_info(path)
                if info and info[0] is not None:
                    res["extra"].append((_("Dimensions"), "%d × %d" % (info[1], info[2])))
                pb = GdkPixbuf.Pixbuf.new_from_file_at_size(path, 512, 512)
                res["pb"] = pb.apply_embedded_orientation() or pb
            elif size and ctype and Gio.content_type_is_a(ctype, "text/plain"):
                with open(path, "rb") as fh:
                    data = fh.read(2048)
                if b"\0" not in data:
                    res["text"] = data.decode("utf-8", "ignore")
        except Exception:
            pass
        GLib.idle_add(self._preview_done, gen, res)

    def _preview_done(self, gen, res):
        if gen != self.pv_gen or self.finished:
            return False
        self._pv_render(res["extra"])
        pb = res["pb"]
        if pb is not None:
            width = max(160, self.pv_scroll.get_allocated_width() - 30)
            scale = min(1.0, width / float(pb.get_width()), 300 / float(pb.get_height()))
            self.pv_image.set_from_pixbuf(pb.scale_simple(max(1, int(pb.get_width() * scale)),
                                                          max(1, int(pb.get_height() * scale)),
                                                          GdkPixbuf.InterpType.BILINEAR))
        if res["text"]:
            self.pv_text.get_buffer().set_text(res["text"])
            self.pv_text_sw.show()
        return False

    # ------------------------------------------------------ menu de contexto
    def _on_button_press(self, widget, ev):
        if ev.button != 3 or ev.type != Gdk.EventType.BUTTON_PRESS:
            return False
        x, y = int(ev.x), int(ev.y)
        if widget is self.iv:
            path = self.iv.get_path_at_pos(x, y)
            if path is not None:
                if not self.iv.path_is_selected(path):
                    self.iv.unselect_all()
                    self.iv.select_path(path)
            else:
                self.iv.unselect_all()
        else:
            hit = self.tv.get_path_at_pos(x, y)
            sel = self.tv.get_selection()
            if hit is not None:
                if not sel.path_is_selected(hit[0]):
                    sel.unselect_all()
                    sel.select_path(hit[0])
            else:
                sel.unselect_all()
        self._show_menu(ev)
        return True

    def _build_menu(self):
        sel = self._selected()
        menu = Gtk.Menu()

        def add(label, cb, check=None):
            if check is None:
                item = Gtk.MenuItem.new_with_label(label)
            else:
                item = Gtk.CheckMenuItem.new_with_label(label)
                item.set_active(check)
            item.connect("activate", lambda *a: cb())
            menu.append(item)
            return item

        if sel:
            if len(sel) == 1 and (sel[0][1] or self.kind == "open"):
                add(_("Open"), self._open_selected)
            if len(sel) == 1:
                add(_("Rename…"), self.rename_selected)
            if menu.get_children():
                menu.append(Gtk.SeparatorMenuItem())
            add(_("Move to Trash"), self.trash_selected)
            add(_("Delete"), self.delete_selected)
            menu.append(Gtk.SeparatorMenuItem())
            if len(sel) == 1 and sel[0][1] and sel[0][0] not in self.favorite_uris():
                add(_("Add to favorites"), lambda: self.add_favorite(Gio.File.new_for_uri(sel[0][0])))
            add(_("Copy location"), self.copy_locations)
        else:
            add(_("New folder"), self.new_folder)
            add(_("Refresh"), self._load_dir)
            if self.cwd.get_uri() not in self.favorite_uris():
                add(_("Add this folder to favorites"), lambda: self.add_favorite(self.cwd))
            menu.append(Gtk.SeparatorMenuItem())
            add(_("Show hidden files"),
                lambda: self.btn_hidden.set_active(not self.btn_hidden.get_active()),
                check=self.show_hidden)
        menu.show_all()
        return menu

    def _show_menu(self, ev):
        self._menu = self._build_menu()      # mantém referência enquanto aberto
        self._menu.popup_at_pointer(ev)

    def _open_selected(self):
        sel = self._selected()
        if len(sel) != 1:
            return
        uri, is_dir, name = sel[0]
        if is_dir:
            self.navigate(Gio.File.new_for_uri(uri))
        elif self.kind == "open":
            self.finish_ok([uri])

    def rename_selected(self):
        sel = self._selected()
        if len(sel) != 1:
            return
        uri, is_dir, name = sel[0]
        dlg = Gtk.Dialog(title=_("Rename"), transient_for=self, modal=True)
        dlg.add_button(_("_Cancel"), Gtk.ResponseType.CANCEL)
        dlg.add_button(_("_OK"), Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        entry = Gtk.Entry(activates_default=True, text=name, width_chars=38)
        box = dlg.get_content_area()
        box.set_border_width(10)
        box.add(entry)
        dlg.show_all()
        stem = len(name) if (is_dir or "." not in name.lstrip(".")) else name.rfind(".")
        entry.select_region(0, stem)
        resp = dlg.run()
        new = entry.get_text().strip()
        dlg.destroy()
        if resp != Gtk.ResponseType.OK or not new or new == name:
            return
        if "/" in new:
            self._error(_("Invalid name"))
            return
        try:
            Gio.File.new_for_uri(uri).set_display_name(new, None)
        except GLib.Error as e:
            self._error(e.message)
        self._load_dir()

    def trash_selected(self):
        sel = self._selected()
        if not sel:
            return
        errors = []
        for uri, is_dir, name in sel:
            try:
                Gio.File.new_for_uri(uri).trash(None)
            except GLib.Error as e:
                errors.append("%s: %s" % (name, e.message))
        self._load_dir()
        if errors:
            self._error("\n".join(errors))

    def delete_selected(self):
        sel = self._selected()
        if not sel:
            return
        if len(sel) == 1:
            text = _("Delete “%s” permanently? This cannot be undone.") % sel[0][2]
        else:
            text = _("Delete %d items permanently? This cannot be undone.") % len(sel)
        dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                message_type=Gtk.MessageType.WARNING, text=text)
        dlg.add_button(_("_Cancel"), Gtk.ResponseType.CANCEL)
        btn = dlg.add_button(_("Delete"), Gtk.ResponseType.ACCEPT)
        btn.get_style_context().add_class("destructive-action")
        dlg.set_default_response(Gtk.ResponseType.CANCEL)
        resp = dlg.run()
        dlg.destroy()
        if resp != Gtk.ResponseType.ACCEPT:
            return
        errors = []
        for uri, is_dir, name in sel:
            try:
                Gio.File.new_for_uri(uri).delete(None)   # pasta só se estiver vazia
            except GLib.Error as e:
                errors.append("%s: %s" % (name, e.message))
        self._load_dir()
        if errors:
            self._error("\n".join(errors))

    def copy_locations(self):
        out = []
        for uri, is_dir, name in self._selected():
            out.append(Gio.File.new_for_uri(uri).get_path() or uri)
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text("\n".join(out), -1)

    # ------------------------------------------------------ lateral/discos
    def _build_sidebar(self):
        self.sb_list = Gtk.ListBox()
        self.sb_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.sb_list.set_activate_on_single_click(True)
        self.sb_list.set_header_func(self._sb_header, None)
        self.sb_list.connect("row-activated", self._on_sb_activated)
        self.sb_list.connect("button-press-event", self._on_sb_press)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_shadow_type(Gtk.ShadowType.NONE)
        sw.set_size_request(170, -1)
        sw.get_style_context().add_class("sidebar")
        sw.add(self.sb_list)
        return sw

    def _sb_header(self, row, before, data):
        if before is None or before.section != row.section:
            title = {"places": _("Places"), "favorites": _("Favorites"), "devices": _("Devices")}[row.section]
            lab = Gtk.Label(xalign=0, margin_start=10, margin_end=6, margin_top=10 if before else 6,
                            margin_bottom=2)
            lab.set_markup("<small><b>%s</b></small>" % GLib.markup_escape_text(title))
            lab.get_style_context().add_class("dim-label")
            lab.show()
            row.set_header(lab)
        else:
            row.set_header(None)

    def _schedule_sidebar(self):
        if self.finished or self._sb_idle:
            return
        self._sb_idle = GLib.idle_add(self._refresh_sidebar)

    def _sb_items_places(self):
        home = GLib.get_home_dir()
        items = [dict(label=_("Home"), icon="user-home-symbolic", file=Gio.File.new_for_path(home))]
        for udir, icon in ((GLib.UserDirectory.DIRECTORY_DESKTOP, "user-desktop-symbolic"),
                           (GLib.UserDirectory.DIRECTORY_DOCUMENTS, "folder-documents-symbolic"),
                           (GLib.UserDirectory.DIRECTORY_DOWNLOAD, "folder-download-symbolic"),
                           (GLib.UserDirectory.DIRECTORY_MUSIC, "folder-music-symbolic"),
                           (GLib.UserDirectory.DIRECTORY_PICTURES, "folder-pictures-symbolic"),
                           (GLib.UserDirectory.DIRECTORY_VIDEOS, "folder-videos-symbolic")):
            path = GLib.get_user_special_dir(udir)
            if not path or path == home or not os.path.isdir(path):
                continue
            f = Gio.File.new_for_path(path)
            try:
                label = f.query_info("standard::display-name", Gio.FileQueryInfoFlags.NONE,
                                     None).get_display_name()
            except GLib.Error:
                label = os.path.basename(path)
            items.append(dict(label=label, icon=icon, file=f))
        return items

    def _sb_items_favorites(self):
        items = []
        for uri, label in read_bookmarks():
            f = Gio.File.new_for_uri(uri)
            if f.get_path() and not os.path.exists(f.get_path()):
                continue
            items.append(dict(label=label or f.get_basename() or uri, icon="folder-symbolic",
                              file=f, bookmark=uri))
        return items

    def _sb_items_devices(self):
        items = [dict(label=_("Computer"), icon="drive-harddisk-symbolic",
                      file=Gio.File.new_for_path("/"))]
        known = {"/"}
        for mount in self.volmon.get_mounts():
            if mount.is_shadowed():
                continue
            root = mount.get_default_location() or mount.get_root()
            if root.get_path() in known:
                continue
            if root.get_path():
                known.add(root.get_path())
            items.append(dict(label=mount.get_name(), gicon=mount.get_symbolic_icon(),
                              file=root, mount=mount))
        for vol in self.volmon.get_volumes():
            if vol.get_mount() is None and vol.can_mount():
                items.append(dict(label=vol.get_name(), gicon=vol.get_symbolic_icon(), volume=vol))
        if self.cfg.b("show_all_mounts"):
            for mp in extra_mount_points():
                if mp not in known:
                    known.add(mp)
                    items.append(dict(label=os.path.basename(mp) or mp, icon="drive-harddisk-symbolic",
                                      file=Gio.File.new_for_path(mp)))
        return items

    def _sb_row(self, section, item):
        row = SidebarRow(section, item)
        box = Gtk.Box(spacing=8, margin_start=8, margin_end=6, margin_top=4, margin_bottom=4)
        if item.get("gicon") is not None:
            img = Gtk.Image.new_from_gicon(item["gicon"], Gtk.IconSize.MENU)
        else:
            img = Gtk.Image.new_from_icon_name(item["icon"], Gtk.IconSize.MENU)
        lab = Gtk.Label(label=item["label"], xalign=0)
        lab.set_ellipsize(Pango.EllipsizeMode.END)
        box.pack_start(img, False, False, 0)
        box.pack_start(lab, True, True, 0)
        mount = item.get("mount")
        if mount is not None and (mount.can_eject() or mount.can_unmount()):
            btn = Gtk.Button.new_from_icon_name("media-eject-symbolic", Gtk.IconSize.MENU)
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.set_tooltip_text(_("Unmount"))
            btn.connect("clicked", lambda b, m=mount: self._unmount(m))
            box.pack_end(btn, False, False, 0)
        row.add(box)
        f = item.get("file")
        if f is not None:
            row.set_tooltip_text(f.get_path() or f.get_uri())
        return row

    def _refresh_sidebar(self):
        self._sb_idle = 0
        if self.finished:
            return False
        for row in self.sb_list.get_children():
            self.sb_list.remove(row)
        builders = {"places": self._sb_items_places, "favorites": self._sb_items_favorites,
                    "devices": self._sb_items_devices}
        for section in parse_sidebar_order(self.cfg.get("sidebar_order")):
            for item in builders[section]():
                self.sb_list.add(self._sb_row(section, item))
        self.sb_list.show_all()
        self._sb_select_current()
        return False

    def _sb_select_current(self):
        if self.cwd is None or not hasattr(self, "sb_list"):
            return
        for row in self.sb_list.get_children():
            f = row.item.get("file")
            if f is not None and f.equal(self.cwd):
                self.sb_list.select_row(row)
                return
        self.sb_list.unselect_all()

    def _on_sb_activated(self, listbox, row):
        item = row.item
        if item.get("file") is not None:
            self.navigate(item["file"])
        elif item.get("volume") is not None:
            item["volume"].mount(Gio.MountMountFlags.NONE, Gtk.MountOperation(parent=self), None,
                                 self._on_volume_mounted)

    def _on_volume_mounted(self, vol, res):
        try:
            vol.mount_finish(res)
        except GLib.Error as e:
            if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.FAILED_HANDLED):
                self._error(e.message)
            return
        mount = vol.get_mount()
        if mount is not None:
            self.navigate(mount.get_default_location())

    def _unmount(self, mount):
        op = Gtk.MountOperation(parent=self)
        if mount.can_eject():
            mount.eject_with_operation(Gio.MountUnmountFlags.NONE, op, None, self._on_unmounted, True)
        else:
            mount.unmount_with_operation(Gio.MountUnmountFlags.NONE, op, None, self._on_unmounted, False)

    def _on_unmounted(self, mount, res, ejected):
        try:
            if ejected:
                mount.eject_with_operation_finish(res)
            else:
                mount.unmount_with_operation_finish(res)
        except GLib.Error as e:
            if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.FAILED_HANDLED):
                self._error(e.message)
            return
        root = mount.get_root()
        if self.cwd is not None and (self.cwd.equal(root) or self.cwd.has_prefix(root)):
            self.navigate(Gio.File.new_for_path(GLib.get_home_dir()))

    def _on_sb_press(self, listbox, ev):
        if ev.button != 3:
            return False
        row = listbox.get_row_at_y(int(ev.y))
        if row is None:
            return False
        listbox.select_row(row)
        item = row.item
        menu = Gtk.Menu()
        if item.get("bookmark"):
            mi = Gtk.MenuItem.new_with_label(_("Remove from favorites"))
            mi.connect("activate", lambda *a, u=item["bookmark"]: self.remove_favorite(u))
            menu.append(mi)
        mount = item.get("mount")
        if mount is not None and (mount.can_eject() or mount.can_unmount()):
            mi = Gtk.MenuItem.new_with_label(_("Unmount"))
            mi.connect("activate", lambda *a, m=mount: self._unmount(m))
            menu.append(mi)
        if menu.get_children():
            menu.show_all()
            self._menu = menu
            menu.popup_at_pointer(ev)
        self._sb_select_current()
        return True

    def favorite_uris(self):
        return [u for u, label in read_bookmarks()]

    def add_favorite(self, f):
        entries = read_bookmarks()
        if f.get_uri() not in [u for u, label in entries]:
            entries.append((f.get_uri(), None))
            write_bookmarks(entries)
            self._schedule_sidebar()

    def remove_favorite(self, uri):
        write_bookmarks([(u, label) for u, label in read_bookmarks() if u != uri])
        self._schedule_sidebar()

    # ------------------------------------------------------------ listagem
    def _load_dir(self):
        self.gen += 1
        gen = self.gen
        # solta os modelos das views antes de limpar (evita avisos do GTK com itens selecionados)
        self.iv.unselect_all()
        self.tv.get_selection().unselect_all()
        self.iv.set_model(None)
        self.tv.set_model(None)
        self.store.clear()
        self.iv.set_model(self.sorted)
        self.tv.set_model(self.sorted)
        self.thumb_src.clear()
        self.index.clear()
        self.cwd.enumerate_children_async(
            ATTRS, Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT, None,
            lambda src, res: self._on_enum(src, res, gen))

    def _on_enum(self, f, res, gen):
        if gen != self.gen:
            return
        try:
            en = f.enumerate_children_finish(res)
        except GLib.Error as e:
            self._error(e.message)
            return
        self._next_batch(en, gen)

    def _next_batch(self, en, gen):
        en.next_files_async(200, GLib.PRIORITY_DEFAULT, None,
                            lambda src, res: self._on_batch(src, res, gen))

    def _on_batch(self, en, res, gen):
        try:
            infos = en.next_files_finish(res)
        except GLib.Error:
            infos = []
        if gen != self.gen or not infos:
            en.close_async(GLib.PRIORITY_DEFAULT, None, None)
            return
        for info in infos:
            self._add_info(info, gen)
        self._next_batch(en, gen)

    def _add_info(self, info, gen):
        name = info.get_name()
        display = info.get_display_name() or name
        child = self.cwd.get_child(name)
        uri = child.get_uri()
        is_dir = info.get_file_type() == Gio.FileType.DIRECTORY
        ctype = info.get_content_type() or ""
        hidden = info.get_is_hidden() or info.get_is_backup() or name.startswith(".")
        icon = info.get_icon()
        icon_s = icon.to_string() if icon is not None else ("folder" if is_dir else "text-x-generic")
        row = [display, self._icon_pixbuf(icon_s, self.icon_size), uri, is_dir, info.get_size(),
               int(info.get_attribute_uint64("time::modified")), ctype, hidden,
               self._icon_pixbuf(icon_s, 22), icon_s]
        self.index[uri] = len(self.store)
        self.store.append(row)
        if is_dir and self.use_custom:
            custom = info.get_attribute_string("metadata::custom-icon")
            cpath = None
            if custom:
                cpath = Gio.File.new_for_uri(custom).get_path() if "://" in custom else custom
            if cpath and os.path.isfile(cpath):
                self.pool.submit(self._thumb_job, gen, uri, cpath, None, "image/png",
                                 int(info.get_attribute_uint64("time::modified")))
        if self.use_thumbs and not is_dir and child.get_path():
            self.pool.submit(self._thumb_job, gen, uri, child.get_path(),
                             info.get_attribute_byte_string("thumbnail::path"), ctype,
                             int(info.get_attribute_uint64("time::modified")))

    # ------------------------------------------------------------- ícones
    def _icon_pixbuf(self, icon_str, size):
        key = (icon_str, size)
        pb = self.icon_cache.get(key)
        if pb is not None:
            return pb
        pb = None
        try:
            gicon = Gio.Icon.new_for_string(icon_str)
            info = self.theme.lookup_by_gicon(gicon, size, Gtk.IconLookupFlags.FORCE_SIZE)
            if info is not None:
                pb = info.load_icon()
        except Exception:
            pb = None
        if pb is None:
            try:
                pb = self.theme.load_icon("text-x-generic", size, Gtk.IconLookupFlags.FORCE_SIZE)
            except Exception:
                pb = None
        self.icon_cache[key] = pb
        return pb

    @staticmethod
    def _fit(pb, size):
        w, h = pb.get_width(), pb.get_height()
        s = size / float(max(w, h))
        return pb.scale_simple(max(1, int(w * s)), max(1, int(h * s)), GdkPixbuf.InterpType.BILINEAR)

    def _display_pixbuf(self, uri, icon_str, size):
        src = self.thumb_src.get(uri)
        if src is not None:
            return self._fit(src, size)
        return self._icon_pixbuf(icon_str, size)

    def _thumb_job(self, gen, uri, path, thumbpath, ctype, mtime):
        if gen != self.gen:
            return
        pb = None
        try:
            if thumbpath and os.path.exists(thumbpath):
                pb = GdkPixbuf.Pixbuf.new_from_file(thumbpath)
            elif ctype.startswith("image/") and os.path.getsize(path) <= self.max_img:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_size(path, 256, 256)
                pb = pb.apply_embedded_orientation() or pb
            elif self.factory is not None and self.factory.can_thumbnail(uri, ctype, mtime):
                pb = self.factory.lookup(uri, mtime) and \
                    GdkPixbuf.Pixbuf.new_from_file(self.factory.lookup(uri, mtime))
                if pb is None:
                    pb = self.factory.generate_thumbnail(uri, ctype)
                    if pb is not None:
                        self.factory.save_thumbnail(pb, uri, mtime)
        except Exception:
            pb = None
        if pb is not None:
            GLib.idle_add(self._thumb_done, gen, uri, pb)

    def _thumb_done(self, gen, uri, pb):
        if gen != self.gen:
            return False
        self.thumb_src[uri] = pb
        n = self.index.get(uri)
        if n is not None and n < len(self.store):
            self.store[n][COL_PIX] = self._fit(pb, self.icon_size)
            if self.store[n][COL_ISDIR]:
                self.store[n][COL_SMALL] = self._fit(pb, 22)
        return False

    # ----------------------------------------------- filtro/ordenação/células
    def _visible(self, model, it, _data):
        name = model.get_value(it, COL_NAME)
        if name is None:
            return False
        if model.get_value(it, COL_HIDDEN) and not self.show_hidden:
            return False
        is_dir = model.get_value(it, COL_ISDIR)
        if self.dirs_only and not is_dir:
            return False
        q = self.search.get_text().strip().lower()
        if q and q not in name.lower():
            return False
        if not is_dir and self.cur_filter and not self._match(name, model.get_value(it, COL_CTYPE)):
            return False
        return True

    def _match(self, name, ctype):
        lname = name.lower()
        for kind, pat in self.cur_filter[1]:
            if kind == 0 and fnmatch.fnmatchcase(lname, pat.lower()):
                return True
            if kind == 1 and ctype and Gio.content_type_is_a(ctype, pat):
                return True
        return False

    def _sort(self, model, a, b, col):
        da, db = model.get_value(a, COL_ISDIR), model.get_value(b, COL_ISDIR)
        if self.folders_first and da != db:
            r = -1 if da else 1
            order = self.sorted.get_sort_column_id()[-1]
            return r if order == Gtk.SortType.ASCENDING else -r
        if col == COL_NAME:
            return GLib.utf8_collate(model.get_value(a, COL_NAME), model.get_value(b, COL_NAME))
        va, vb = model.get_value(a, col), model.get_value(b, col)
        if va != vb:
            return -1 if va < vb else 1
        return GLib.utf8_collate(model.get_value(a, COL_NAME), model.get_value(b, COL_NAME))

    @staticmethod
    def _size_cell(col, cell, model, it, _d):
        is_dir = model.get_value(it, COL_ISDIR)
        cell.set_property("text", "" if is_dir else GLib.format_size(model.get_value(it, COL_SIZE)))

    @staticmethod
    def _mtime_cell(col, cell, model, it, _d):
        m = model.get_value(it, COL_MTIME)
        dt = GLib.DateTime.new_from_unix_local(m) if m else None
        cell.set_property("text", dt.format("%x %H:%M") if dt else "")

    # ---------------------------------------------------- seleção e aceitar
    def _selected(self):
        if self.stack.get_visible_child_name() == "icons":
            paths = sorted(self.iv.get_selected_items(), key=lambda p: p.get_indices())
        else:
            _m, paths = self.tv.get_selection().get_selected_rows()
        out = []
        for p in paths:
            it = self.sorted.get_iter(p)
            out.append((self.sorted.get_value(it, COL_URI), self.sorted.get_value(it, COL_ISDIR),
                        self.sorted.get_value(it, COL_NAME)))
        return out

    def _on_selection(self):
        sel = self._selected()
        if self.kind == "save" and len(sel) == 1 and not sel[0][1]:
            self.name_entry.set_text(sel[0][2])
        self._update_accept()
        self._schedule_preview()

    def _update_accept(self):
        if self.kind == "save":
            self.accept.set_sensitive(bool(self.name_entry.get_text().strip()))
        elif self.kind == "open" and not self.dirs_only:
            self.accept.set_sensitive(bool(self._selected()))
        else:
            self.accept.set_sensitive(True)

    def _activate(self, path):
        it = self.sorted.get_iter(path)
        uri = self.sorted.get_value(it, COL_URI)
        if self.sorted.get_value(it, COL_ISDIR):
            self.navigate(Gio.File.new_for_uri(uri))
        elif self.kind == "open":
            self.finish_ok([uri])
        elif self.kind == "save":
            self.name_entry.set_text(self.sorted.get_value(it, COL_NAME))
            self.try_accept()

    def _with_extension(self, name):
        """Acrescenta a extensão quando o nome não tem nenhuma: a do filtro selecionado (ou, entre as
        dele, a do nome sugerido pelo app); sem filtro útil, a do nome sugerido. Em "todos os arquivos"
        o nome fica como foi digitado."""
        if re.search(r".+\.[A-Za-z0-9]{1,8}$", name):
            return name
        exts = []
        if self.cur_filter:
            if is_all_files_filter(self.cur_filter):
                return name
            exts = filter_extensions(self.cur_filter)
        m = re.search(r".+\.([A-Za-z0-9]{1,8})$", self.initial_name or "")
        initial = m.group(1) if m else None
        if exts:
            ext = initial if (initial and initial.lower() in exts) else exts[0]
        elif initial:
            ext = initial
        else:
            return name
        return "%s.%s" % (name[:-1] if name.endswith(".") else name, ext)

    def try_accept(self, *_args):
        sel = self._selected()
        if self.kind == "open":
            if self.dirs_only:
                uris = [u for u, d, _n in sel if d] or [self.cwd.get_uri()]
            else:
                files = [u for u, d, _n in sel if not d]
                if not files:
                    if len(sel) == 1:
                        self.navigate(Gio.File.new_for_uri(sel[0][0]))
                    return
                uris = files if self.multiple else files[:1]
        elif self.kind == "save":
            name = self.name_entry.get_text().strip()
            if not name or "/" in name:
                return
            name = self._with_extension(name)
            if name != self.name_entry.get_text():
                self.name_entry.set_text(name)
            target = self.cwd.get_child(name)
            if target.query_exists(None):
                dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                        message_type=Gtk.MessageType.QUESTION,
                                        text=_("The file “%s” already exists. Replace it?") % name)
                dlg.add_button(_("_Cancel"), Gtk.ResponseType.CANCEL)
                dlg.add_button(_("Replace"), Gtk.ResponseType.ACCEPT)
                resp = dlg.run()
                dlg.destroy()
                if resp != Gtk.ResponseType.ACCEPT:
                    return
            uris = [target.get_uri()]
        else:
            uris = [self.cwd.get_child(n).get_uri() for n in self.names]
        self.finish_ok(uris)

    def finish_ok(self, uris):
        results = {"uris": GLib.Variant("as", uris)}
        if self.choice_widgets:
            vals = []
            for cid, w in self.choice_widgets:
                if isinstance(w, Gtk.ComboBoxText):
                    vals.append((cid, w.get_active_id() or ""))
                else:
                    vals.append((cid, "true" if w.get_active() else "false"))
            results["choices"] = GLib.Variant("a(ss)", vals)
        if self.cur_filter:
            results["current_filter"] = GLib.Variant(
                "(sa(us))", (self.cur_filter[0], [(int(k), p) for k, p in self.cur_filter[1]]))
        self.finish(0, results)

    def finish(self, response, results):
        if self.finished:
            return
        self.finished = True
        w, h = self.get_size()
        extra = {}
        try:
            col, order = self.sorted.get_sort_column_id()[-2:]
            extra["sort_by"] = {COL_NAME: "name", COL_SIZE: "size", COL_MTIME: "modified"}.get(col, "name")
            extra["sort_descending"] = str(order == Gtk.SortType.DESCENDING).lower()
        except Exception:
            pass
        self.cfg.save_state(view=self.view_name, icon_size=self.icon_size, width=w, height=h,
                            last_dir=self.cwd.get_path() or "",
                            show_hidden=str(self.show_hidden).lower(),
                            show_preview=str(self.show_preview).lower(), **extra)
        for mid in self._mon_ids:
            self.volmon.disconnect(mid)
        if self._bm_monitor is not None:
            self._bm_monitor.cancel()
        if self.pv_timer:
            GLib.source_remove(self.pv_timer)
            self.pv_timer = 0
        self.gen += 1
        self.pool.shutdown(wait=False)
        self.iv.set_model(None)
        self.tv.set_model(None)
        self.destroy()
        self.done_cb(response, results or {})


