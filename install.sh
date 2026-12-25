#!/usr/bin/env bash
# Instala o backend (precisa de sudo) e a extensão do Cinnamon (no usuário atual).
set -euo pipefail
cd "$(dirname "$0")"
PREFIX="${PREFIX:-/usr}"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
# temporarios seguros (nada de nomes fixos em /tmp)
TMPWORK="$(mktemp -d)"
trap 'rm -rf "$TMPWORK"' EXIT

echo ">> Backend em $PREFIX"
$SUDO install -Dm755 portal/xdg-desktop-portal-filechooserplus "$PREFIX/libexec/xdg-desktop-portal-filechooserplus"
$SUDO install -Dm644 portal/xdg_desktop_portal_filechooserplus_ui.py "$PREFIX/libexec/xdg_desktop_portal_filechooserplus_ui.py"
sed "s|@LIBEXECDIR@|$PREFIX/libexec|" portal/xdg-desktop-portal-filechooserplus.service.in \
  > "$TMPWORK/xdg-desktop-portal-filechooserplus.service"
$SUDO install -Dm644 "$TMPWORK/xdg-desktop-portal-filechooserplus.service" "$PREFIX/lib/systemd/user/xdg-desktop-portal-filechooserplus.service"
# o xdg-desktop-portal só lê os .portal de /usr/share/xdg-desktop-portal/portals (independe do PREFIX)
$SUDO install -Dm644 portal/filechooserplus.portal /usr/share/xdg-desktop-portal/portals/filechooserplus.portal
# install -D cria o diretorio pai (ex.: share/dbus-1/services num
# PREFIX novo) e fixa o modo 644
sed "s|@LIBEXECDIR@|$PREFIX/libexec|" portal/org.freedesktop.impl.portal.desktop.filechooserplus.service.in \
  > "$TMPWORK/org.freedesktop.impl.portal.desktop.filechooserplus.service"
$SUDO install -Dm644 "$TMPWORK/org.freedesktop.impl.portal.desktop.filechooserplus.service" \
  "$PREFIX/share/dbus-1/services/org.freedesktop.impl.portal.desktop.filechooserplus.service"

sed "s|@LIBEXECDIR@|$PREFIX/libexec|" portal/xdg-desktop-portal-filechooserplus.desktop.in \
  > "$TMPWORK/xdg-desktop-portal-filechooserplus.desktop"
$SUDO install -Dm644 "$TMPWORK/xdg-desktop-portal-filechooserplus.desktop" \
  "$PREFIX/share/applications/xdg-desktop-portal-filechooserplus.desktop"

for f in "$PREFIX/libexec/xdg-desktop-portal-filechooserplus" \
         "$PREFIX/libexec/xdg_desktop_portal_filechooserplus_ui.py" \
         "$PREFIX/lib/systemd/user/xdg-desktop-portal-filechooserplus.service" \
         /usr/share/xdg-desktop-portal/portals/filechooserplus.portal \
         "$PREFIX/share/dbus-1/services/org.freedesktop.impl.portal.desktop.filechooserplus.service" \
         "$PREFIX/share/applications/xdg-desktop-portal-filechooserplus.desktop"; do
  [ -e "$f" ] && echo "   ok  $f" || { echo "   FALTA $f"; exit 1; }
done

echo ">> Traduções"
if command -v msgfmt >/dev/null; then
  for po in po/*.po; do
    lang="$(basename "$po" .po)"
    $SUDO install -d "$PREFIX/share/locale/$lang/LC_MESSAGES"
    msgfmt -o "$TMPWORK/backend.mo" "$po" && $SUDO install -m644 "$TMPWORK/backend.mo" "$PREFIX/share/locale/$lang/LC_MESSAGES/xdg-desktop-portal-filechooserplus.mo"
  done
else
  echo "   (msgfmt ausente: instale o pacote 'gettext' para ter as traduções)"
fi

# recarrega o systemd do usuário e derruba um backend antigo ainda em execução
systemctl --user daemon-reload 2>/dev/null || true
systemctl --user stop xdg-desktop-portal-filechooserplus.service 2>/dev/null || true
pkill -f "$PREFIX/libexec/xdg-desktop-portal-filechooserplus" 2>/dev/null || true

echo ">> Extensão do Cinnamon"
EXTDIR="${XDG_DATA_HOME:-$HOME/.local/share}/cinnamon/extensions"
mkdir -p "$EXTDIR"
rm -rf "$EXTDIR/filechooserplus@VictorVolt"
cp -r extension/filechooserplus@VictorVolt "$EXTDIR/"
chmod -R a+rX "$EXTDIR/filechooserplus@VictorVolt"
# migração do nome antigo (filechooserplus@victor -> filechooserplus@VictorVolt)
rm -rf "$EXTDIR/filechooserplus@victor"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}"/locale/*/LC_MESSAGES/filechooserplus@victor.mo
OLDCFG="${XDG_CONFIG_HOME:-$HOME/.config}/cinnamon/spices/filechooserplus@victor"
NEWCFG="${XDG_CONFIG_HOME:-$HOME/.config}/cinnamon/spices/filechooserplus@VictorVolt"
if [ -d "$OLDCFG" ] && [ ! -d "$NEWCFG" ]; then
  cp -r "$OLDCFG" "$NEWCFG"
  [ -f "$NEWCFG/filechooserplus@victor.json" ] && mv "$NEWCFG/filechooserplus@victor.json" "$NEWCFG/filechooserplus@VictorVolt.json"
fi
if command -v msgfmt >/dev/null; then
  for po in extension/filechooserplus@VictorVolt/po/*.po; do
    lang="$(basename "$po" .po)"
    d="${XDG_DATA_HOME:-$HOME/.local/share}/locale/$lang/LC_MESSAGES"
    mkdir -p "$d" && msgfmt -o "$d/filechooserplus@VictorVolt.mo" "$po"
  done
fi

echo ">> Componente Xfce"
if [ -d xfce ]; then
  $SUDO install -Dm755 xfce/filechooserplus-xfce.sh "$PREFIX/bin/filechooserplus-xfce"
  $SUDO install -Dm755 xfce/filechooserplus-settings.py "$PREFIX/bin/filechooserplus-settings"
  $SUDO install -Dm644 xfce/filechooserplus-settings.desktop \
    "$PREFIX/share/applications/filechooserplus-settings.desktop"
  # autostart do usuario: reaplica a integracao ao logar no Xfce
  AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
  mkdir -p "$AUTOSTART_DIR"
  install -m644 xfce/filechooserplus-xfce-autostart.desktop \
    "$AUTOSTART_DIR/filechooserplus-xfce.desktop"
  echo "   ok  $PREFIX/bin/filechooserplus-xfce"
  echo "   ok  $PREFIX/bin/filechooserplus-settings"
  echo "   ok  $AUTOSTART_DIR/filechooserplus-xfce.desktop"
fi

cat <<MSG

Pronto. Dependências (Debian/PikaOS):
  sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 gir1.2-gnomedesktop-3.0

Agora (Cinnamon): Configurações do sistema > Extensões > "File Chooser Plus" > ativar.
No Xfce: rode "filechooserplus-xfce enable" ou abra "File Chooser Plus Settings"
nas configurações e ligue a integração.
Se a extensão já estava ativa, reinicie o Cinnamon (Ctrl+Alt+Esc) ou desative e
reative a extensão — sem isso o código novo dela não carrega. O mesmo vale se
ela não aparecer na lista.
Para desfazer: desative a extensão (ou rode ./uninstall.sh).
MSG
