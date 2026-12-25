// File Chooser Plus - liga/desliga o backend de portal "filechooserplus" e
// escreve a configuração dele a partir da página de configurações da extensão.
const GLib = imports.gi.GLib;
const Gio = imports.gi.Gio;
const Settings = imports.ui.settings;
const Util = imports.misc.util;

const IFACE = "org.freedesktop.impl.portal.FileChooser";
const PORTAL = "filechooserplus";
const BACKEND_CONF_DIR = GLib.build_filenamev([GLib.get_user_config_dir(), "xdg-desktop-portal-filechooserplus"]);
const BACKEND_CONF = GLib.build_filenamev([BACKEND_CONF_DIR, "config.ini"]);
const EXT_STATE = GLib.build_filenamev([BACKEND_CONF_DIR, "extension-state.json"]);
const USER_PORTAL_DIR = GLib.build_filenamev([GLib.get_user_config_dir(), "xdg-desktop-portal"]);

const KEYS = ["default_view", "default_icon_size", "remember_view", "thumbnails", "thumbnail_max_mb",
              "sort_by", "sort_descending", "folders_first", "show_hidden", "show_all_mounts", "nemo_custom_icons", "show_preview", "sidebar_order",
              "dialog_width", "dialog_height"];
const INT_KEYS = ["default_icon_size", "thumbnail_max_mb", "dialog_width", "dialog_height"];
const BOOL_KEYS = ["remember_view", "thumbnails", "sort_descending", "folders_first", "show_hidden", "show_all_mounts", "nemo_custom_icons", "show_preview"];
const CONF_NAME = { dialog_width: "width", dialog_height: "height" };

let ext = null;

function readFile(path) {
    try {
        let [ok, bytes] = GLib.file_get_contents(path);
        return ok ? imports.byteArray.toString(bytes) : null;
    } catch (e) { return null; }
}

function candidateFiles() {
    // ordem usada pelo xdg-desktop-portal: usuário, /etc, XDG_DATA_DIRS;
    // em cada pasta: <desktop>-portals.conf e depois portals.conf
    let desktops = (GLib.getenv("XDG_CURRENT_DESKTOP") || "").split(":")
        .map(s => s.toLowerCase()).filter(s => s.length > 0);
    let names = desktops.map(d => d + "-portals.conf").concat(["portals.conf"]);
    let dirs = [USER_PORTAL_DIR, "/etc/xdg-desktop-portal"];
    let data = (GLib.getenv("XDG_DATA_DIRS") || "/usr/local/share:/usr/share").split(":");
    data.forEach(d => dirs.push(GLib.build_filenamev([d, "xdg-desktop-portal"])));
    let out = [];
    dirs.forEach(d => names.forEach(n => out.push(GLib.build_filenamev([d, n]))));
    return out;
}

const ENV_NAMES = ["XDG_CURRENT_DESKTOP", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "GTK_USE_PORTAL"];

// O xdg-desktop-portal escolhe o arquivo de configuração pelo XDG_CURRENT_DESKTOP do ambiente em que
// é iniciado. Se subir cedo demais (sem essa variável) ele fica sem FileChooser. Por isso exporta o
// ambiente da sessão para o systemd/D-Bus antes de qualquer (re)início do portal.
function importEnvironment() {
    let names = ENV_NAMES.filter(n => GLib.getenv(n)).join(" ");
    if (!names) return;
    try {
        GLib.spawn_command_line_sync("sh -c 'dbus-update-activation-environment --systemd " + names +
            " 2>/dev/null || systemctl --user import-environment " + names + " 2>/dev/null'");
    } catch (e) { global.logError("filechooserplus: " + e); }
}

function restartPortal() {
    Util.spawnCommandLine("sh -c 'systemctl --user restart xdg-desktop-portal 2>/dev/null || pkill -x xdg-desktop-portal'");
}

// Só reinicia o portal quando é necessário: configuração acabou de mudar, ou o portal em execução
// não exporta o FileChooser (subiu sem a configuração). Em sessões normais não reinicia nada.
function ensurePortal(configChanged) {
    if (configChanged) { restartPortal(); return; }
    Gio.DBus.session.call("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
        "org.freedesktop.DBus.Introspectable", "Introspect", null, new GLib.VariantType("(s)"),
        Gio.DBusCallFlags.NONE, 10000, null, (conn, res) => {
            try {
                let xml = conn.call_finish(res).deep_unpack()[0];
                if (xml.indexOf("org.freedesktop.portal.FileChooser") < 0) restartPortal();
            } catch (e) { /* portal indisponível agora: não força */ }
        });
}

function activatePortalConfig() {
    let candidates = candidateFiles();
    let effective = candidates.find(f => GLib.file_test(f, GLib.FileTest.EXISTS)) || null;
    let desktops = (GLib.getenv("XDG_CURRENT_DESKTOP") || "x-cinnamon").split(":")[0].toLowerCase();
    let target, created = false, previous = null;

    if (effective && effective.startsWith(USER_PORTAL_DIR + "/")) {
        target = effective;
    } else {
        // não altera arquivos do sistema: copia o efetivo para a pasta do usuário
        let base = effective ? GLib.path_get_basename(effective) : desktops + "-portals.conf";
        target = GLib.build_filenamev([USER_PORTAL_DIR, base]);
        created = true;
    }
    GLib.mkdir_with_parents(USER_PORTAL_DIR, 493);
    GLib.mkdir_with_parents(BACKEND_CONF_DIR, 493);

    let kf = new GLib.KeyFile();
    try {
        let src = created ? effective : target;
        if (src) kf.load_from_file(src, GLib.KeyFileFlags.KEEP_COMMENTS);
    } catch (e) { /* arquivo vazio/novo */ }
    try { previous = kf.get_string("preferred", IFACE); } catch (e) { previous = null; }
    if (previous === PORTAL) {
        // já aplicado (ex.: Cinnamon reiniciou): reaproveita o estado salvo
        let old = readFile(EXT_STATE);
        if (old) return false;
    }
    if (previous === PORTAL) previous = null;
    try { kf.get_string("preferred", "default"); } catch (e) { kf.set_string("preferred", "default", "*"); }
    kf.set_string("preferred", IFACE, PORTAL);
    kf.save_to_file(target);

    GLib.file_set_contents(EXT_STATE, JSON.stringify({ file: target, created: created, previous: previous }));
    return true;
}

function deactivatePortalConfig() {
    let raw = readFile(EXT_STATE);
    if (!raw) return false;
    let st;
    try { st = JSON.parse(raw); } catch (e) { return false; }
    try {
        if (st.created) {
            Gio.File.new_for_path(st.file).delete(null);
        } else {
            let kf = new GLib.KeyFile();
            kf.load_from_file(st.file, GLib.KeyFileFlags.KEEP_COMMENTS);
            if (st.previous) kf.set_string("preferred", IFACE, st.previous);
            else kf.remove_key("preferred", IFACE);
            kf.save_to_file(st.file);
        }
    } catch (e) { global.logError("filechooserplus: " + e); }
    try { Gio.File.new_for_path(EXT_STATE).delete(null); } catch (e) {}
    return true;
}

function writeBackendConfig() {
    GLib.mkdir_with_parents(BACKEND_CONF_DIR, 493);
    let kf = new GLib.KeyFile();
    KEYS.forEach(k => {
        let v = ext[k];
        let name = CONF_NAME[k] || k;
        if (INT_KEYS.indexOf(k) >= 0) kf.set_integer("general", name, Math.round(v));
        else if (BOOL_KEYS.indexOf(k) >= 0) kf.set_boolean("general", name, !!v);
        else kf.set_string("general", name, String(v));
    });
    kf.save_to_file(BACKEND_CONF);
}

function init(meta) {
    ext = { meta: meta, setEnv: false, prevGtkUsePortal: null, prevCaptured: false };
}

function enable() {
    ext.settings = new Settings.ExtensionSettings(ext, ext.meta.uuid);
    KEYS.concat(["set_gtk_use_portal"]).forEach(k => {
        ext.settings.bindProperty(Settings.BindingDirection.IN, k, k, () => {
            if (k === "set_gtk_use_portal") applyEnv();
            else writeBackendConfig();
        }, null);
    });
    writeBackendConfig();
    applyEnv();
    importEnvironment();
    ensurePortal(activatePortalConfig());
}

// GLib.setenv so alcanca filhos do processo do Cinnamon. Apps lancados
// pelo systemd do usuario ou por ativacao D-Bus herdam o ambiente dessas
// sessoes, entao o GTK_USE_PORTAL precisa ser exportado pra la tambem,
// senao um GtkFileChooserNative aberto por essa via ignora o portal.
function syncPortalEnv(value) {
    // value null = nao havia GTK_USE_PORTAL antes: o systemd sabe
    // remover (unset-environment); o ambiente de ativacao D-Bus nao
    // tem unset, entao la o mais perto e =0 (desligado).
    if (value === null) {
        Util.spawnCommandLine("sh -c 'systemctl --user unset-environment GTK_USE_PORTAL 2>/dev/null; " +
            "dbus-update-activation-environment GTK_USE_PORTAL=0 2>/dev/null'");
        return;
    }
    Util.spawnCommandLine("sh -c 'dbus-update-activation-environment --systemd GTK_USE_PORTAL=" + value +
        " 2>/dev/null || systemctl --user set-environment GTK_USE_PORTAL=" + value + " 2>/dev/null'");
}

// Valor de GTK_USE_PORTAL de antes de a extensao mexer, guardado na
// primeira vez. Num reinicio do Cinnamon (disable+enable com a
// extensao ainda ativa) o valor guardado e mantido: recapturar ali
// pegaria o "1" que a propria extensao pos.
function capturePrevEnv() {
    if (!ext.prevCaptured) {
        ext.prevGtkUsePortal = GLib.getenv("GTK_USE_PORTAL"); // null se nao existia
        ext.prevCaptured = true;
    }
}

function restorePrevEnv(sync) {
    let prev = ext.prevGtkUsePortal;
    if (prev === null || prev === undefined)
        GLib.unsetenv("GTK_USE_PORTAL");
    else
        GLib.setenv("GTK_USE_PORTAL", prev, true);
    ext.setEnv = false;
    if (sync) {
        // O valor vai para uma linha de shell: so aceita o formato
        // esperado (0/1 e afins); qualquer outra coisa vira "0" no
        // ambiente externo (no processo do Cinnamon o valor exato
        // ja foi restaurado acima via GLib).
        let safe = (prev === null || prev === undefined) ? null
            : (/^[A-Za-z0-9._-]+$/.test(prev) ? prev : "0");
        syncPortalEnv(safe);
    }
}

function applyEnv() {
    if (ext.set_gtk_use_portal) {
        capturePrevEnv();
        GLib.setenv("GTK_USE_PORTAL", "1", true);
        ext.setEnv = true;
        syncPortalEnv("1");
    } else if (ext.setEnv) {
        restorePrevEnv(true);
    }
}

function disable() {
    if (ext.settings) { ext.settings.finalize(); ext.settings = null; }
    // O Cinnamon também chama disable() ao reiniciar/encerrar a sessão. Nesse caso a extensão continua
    // na lista de ativas e a configuração do portal deve ser mantida: só reverte se o usuário desativou.
    let stillEnabled = false;
    try { stillEnabled = global.settings.get_strv("enabled-extensions").indexOf(ext.meta.uuid) >= 0; } catch (e) {}
    if (ext.setEnv) {
        // num reinicio do Cinnamon o ambiente do systemd/D-Bus fica como esta:
        // a extensao continua ativa e o enable() seguinte reaplica tudo
        // (e o valor anterior guardado continua valendo)
        restorePrevEnv(!stillEnabled);
    }
    if (stillEnabled) return;
    ext.prevCaptured = false;
    ext.prevGtkUsePortal = null;
    if (deactivatePortalConfig()) restartPortal();
}
