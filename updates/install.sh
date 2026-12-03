#!/usr/bin/env bash
# Install (or remove, with --uninstall) the LaunchAgents of the weekly updates.
# The agents run the scripts of the checkout this file lives in.
set -euo pipefail

UPDATES_DIR="$(cd "$(dirname "$0")" && pwd)"
AGENTS_DIR="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"
LABELS=(com.dotfiles.updates.weekly com.dotfiles.updates.login)

unload() {
    for label in "${LABELS[@]}"; do
        launchctl bootout "$DOMAIN/$label" 2>/dev/null || true
    done
}

case "${1:-}" in
    --uninstall)
        unload
        for label in "${LABELS[@]}"; do
            rm -f "$AGENTS_DIR/$label.plist"
        done
        echo "Actualizaciones semanales desactivadas."
        exit 0
        ;;
    "") ;;
    *)
        echo "Uso: $0 [--uninstall]" >&2
        exit 2
        ;;
esac

if [ -f "$UPDATES_DIR/../.git" ]; then
    echo "AVISO: esto es un worktree de git. Si lo borras, las actualizaciones dejan de"
    echo "       funcionar. Instala mejor desde la copia principal."
fi
for script in env_batch.py dev_batch.py run.py schedule.py window.py; do
    if [ ! -f "$UPDATES_DIR/$script" ]; then
        echo "Falta $UPDATES_DIR/$script" >&2
        exit 1
    fi
done

mkdir -p "$AGENTS_DIR"
unload
/usr/bin/python3 "$UPDATES_DIR/schedule.py" plists "$AGENTS_DIR"
for label in "${LABELS[@]}"; do
    launchctl bootstrap "$DOMAIN" "$AGENTS_DIR/$label.plist"
done

echo "Activado: domingos 03:00. Si queda pendiente, reintenta cada día a las 03:00"
echo "y 5 minutos después de iniciar sesión."
echo "Las ejecuciones programadas SÍ aplican cambios (--apply)."
echo "Para desactivar: $UPDATES_DIR/install.sh --uninstall"
