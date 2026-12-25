#!/usr/bin/env bash
# Remove o backend e a extensão e desfaz o estado que a extensão
# criou: a linha do FileChooser no *-portals.conf do usuário, o
# GTK_USE_PORTAL no ambiente do systemd/D-Bus e os .mo instalados.
# Best-effort nas partes de sessão: sem systemd/D-Bus (ex.: rodando
# de um TTY) ele continua mesmo assim.
set -euo pipefail
PREFIX="${PREFIX:-/usr}"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"

# 1) *-portals.conf: espelha o deactivatePortalConfig() da extensão.
#    Com o estado salvo (extension-state.json): arquivo criado pela
#    extensão é apagado; arquivo que já existia tem o valor anterior
#    restaurado (ou a chave removida, se não havia). Sem estado
#    salvo: tira só a linha FileChooser=filechooserplus dos
#    *-portals.conf do usuário, preservando o resto; se sobrar só o
#    [preferred] com o default=* que a extensão acrescenta, apaga.
python3 - "$CONFIG_HOME" <<'PYEOF' || echo "   aviso: não consegui limpar o *-portals.conf"
# Edicao por linha, nao por parser: preserva comentarios e todo o
# resto do arquivo, como o GLib.KeyFile (KEEP_COMMENTS) da extensao.
import glob
import json
import os
import re
import sys

config_home = sys.argv[1]
iface = "org.freedesktop.impl.portal.FileChooser"
state_file = os.path.join(
    config_home, "xdg-desktop-portal-filechooserplus", "extension-state.json")
portal_dir = os.path.join(config_home, "xdg-desktop-portal")
key_re = re.compile(r"^\s*" + re.escape(iface) + r"\s*=\s*(.*?)\s*$")
section_re = re.compile(r"^\s*\[(.*?)\]\s*$")


def edit(path, action, previous=None):
    """action 'restore': poe o valor anterior de volta na linha.
    'remove': tira a linha (estado salvo diz que nao havia valor).
    'remove-ours': tira so se apontar para filechooserplus."""
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    section = None
    out = []
    changed = False
    for line in lines:
        m = section_re.match(line)
        if m:
            section = m.group(1).strip()
            out.append(line)
            continue
        km = key_re.match(line)
        if km and section == "preferred":
            if action == "restore":
                out.append("%s=%s\n" % (iface, previous))
                changed = True
                continue
            if action == "remove" or km.group(1) == "filechooserplus":
                changed = True
                continue  # linha fora
        out.append(line)
    if not changed:
        return False
    # Sobrou so o que a extensao acrescenta ([preferred], default=*)?
    meaningful = []
    for line in out:
        text = line.strip()
        if not text or text.startswith(("#", ";")):
            continue
        if text == "[preferred]" or re.match(r"default\s*=\s*\*$", text):
            continue
        meaningful.append(text)
    if action != "restore" and not meaningful:
        os.remove(path)
    else:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(out)
        os.replace(tmp, path)
    return True


handled = False
if os.path.isfile(state_file):
    try:
        with open(state_file, encoding="utf-8") as f:
            state = json.load(f)
        target = state.get("file")
        if target and os.path.isfile(target):
            if state.get("created"):
                os.remove(target)
            elif state.get("previous"):
                edit(target, "restore", state["previous"])
            else:
                edit(target, "remove")
            handled = True
        os.remove(state_file)
    except Exception as e:
        print("   aviso: estado da extensão ilegível (%s); tentando pela linha" % e)

if not handled:
    for path in sorted(glob.glob(os.path.join(portal_dir, "*-portals.conf"))
                       + glob.glob(os.path.join(portal_dir, "portals.conf"))):
        try:
            edit(path, "remove-ours")
        except Exception:
            continue
PYEOF

# 2) GTK_USE_PORTAL fora do ambiente do systemd/D-Bus. O systemd sabe
#    remover; o ambiente de ativação D-Bus não tem unset, então lá
#    fica =0 (desligado), como ao desativar a extensão.
systemctl --user unset-environment GTK_USE_PORTAL 2>/dev/null || true
dbus-update-activation-environment GTK_USE_PORTAL=0 2>/dev/null || true

# 2b) Integracao Xfce: desliga (restaura xfce-portals.conf e o
#     environment.d) e remove autostart/componentes instalados.
if command -v filechooserplus-xfce >/dev/null; then
  filechooserplus-xfce disable 2>/dev/null || true
elif [ -x "$PREFIX/bin/filechooserplus-xfce" ]; then
  "$PREFIX/bin/filechooserplus-xfce" disable 2>/dev/null || true
fi
rm -f "$CONFIG_HOME/autostart/filechooserplus-xfce.desktop" \
      "$CONFIG_HOME/environment.d/filechooserplus.conf"
$SUDO rm -f "$PREFIX/bin/filechooserplus-xfce" \
  "$PREFIX/bin/filechooserplus-settings" \
  "$PREFIX/share/applications/filechooserplus-settings.desktop"

# 3) Para o backend e remove os arquivos instalados.
systemctl --user stop xdg-desktop-portal-filechooserplus.service 2>/dev/null || true
pkill -f "$PREFIX/libexec/xdg-desktop-portal-filechooserplus" 2>/dev/null || true
$SUDO rm -f "$PREFIX/libexec/xdg-desktop-portal-filechooserplus" \
  "$PREFIX/libexec/xdg_desktop_portal_filechooserplus_ui.py" \
  "$PREFIX/lib/systemd/user/xdg-desktop-portal-filechooserplus.service" \
  "$PREFIX/share/applications/xdg-desktop-portal-filechooserplus.desktop" \
  /usr/share/xdg-desktop-portal/portals/filechooserplus.portal \
  "$PREFIX/share/dbus-1/services/org.freedesktop.impl.portal.desktop.filechooserplus.service"
# traduções do backend (sistema) e da extensão (usuário, nome novo e antigo)
for mo in "$PREFIX"/share/locale/*/LC_MESSAGES/xdg-desktop-portal-filechooserplus.mo; do
  [ -e "$mo" ] && $SUDO rm -f "$mo"
done
rm -f "$DATA_HOME"/locale/*/LC_MESSAGES/filechooserplus@VictorVolt.mo \
      "$DATA_HOME"/locale/*/LC_MESSAGES/filechooserplus@victor.mo
rm -rf "$DATA_HOME/cinnamon/extensions/filechooserplus@VictorVolt" \
       "$DATA_HOME/cinnamon/extensions/filechooserplus@victor"

# 4) Recarrega o systemd do usuário e reinicia o portal para ele
#    voltar ao backend padrão sem precisar relogar.
systemctl --user daemon-reload 2>/dev/null || true
systemctl --user restart xdg-desktop-portal 2>/dev/null \
  || pkill -x xdg-desktop-portal 2>/dev/null || true

echo "Removido. (Config do usuário em ~/.config/xdg-desktop-portal-filechooserplus foi mantida.)"
echo "Se a extensão ainda aparecer como ativa, reinicie o Cinnamon (Ctrl+Alt+Esc)."
