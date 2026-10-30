#!/usr/bin/env bash
# Procesa AHORA con Claude las transcripciones pendientes del vault, sin esperar
# al cron de las */6 h. Uso manual: scripts/procesa_pendientes.sh
# Muestra el resultado en pantalla y deja constancia en data/cowork.log.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
# Instalador nativo de Claude Code (~/.local/bin/claude es un symlink que se
# actualiza solo). Fallback al PATH por si cambia la instalación otra vez.
CLAUDE_BIN="$HOME/.local/bin/claude"
[[ -x "$CLAUDE_BIN" ]] || CLAUDE_BIN="$(command -v claude || true)"
LOG="$REPO/data/cowork.log"
LOCK="$REPO/data/process-pending.lock"

# Extrae VIDEOINBOX_DIR de .env sin dejar que un grep sin coincidencia
# (set -e) mate el script antes de poder loguear el error.
VAULT_DIR="$(grep '^VIDEOINBOX_DIR=' "$REPO/.env" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
# Quita CR final (ficheros .env con CRLF) y comillas envolventes, simples o dobles.
VAULT_DIR="${VAULT_DIR%$'\r'}"
VAULT_DIR="${VAULT_DIR%\"}"
VAULT_DIR="${VAULT_DIR#\"}"
VAULT_DIR="${VAULT_DIR%\'}"
VAULT_DIR="${VAULT_DIR#\'}"

mkdir -p "$REPO/data"

if [[ -z "$VAULT_DIR" || ! -d "$VAULT_DIR" ]]; then
    echo "ERROR: VIDEOINBOX_DIR inválido: '$VAULT_DIR'" >&2
    exit 1
fi

# Solo cuentan las notas con transcripción; las error_descarga las reprocesa
# el bot con --retry-failed.
mapfile -t pendientes < <(grep -lE '^estado: (pendiente|error_llm)$' "$VAULT_DIR/Pendientes/"*.md 2>/dev/null || true)

if (( ${#pendientes[@]} == 0 )); then
    echo "No hay transcripciones pendientes en $VAULT_DIR/Pendientes/"
    exit 0
fi

echo "Pendientes (${#pendientes[@]}):"
printf '  - %s\n' "${pendientes[@]##*/}"
echo

# Mismo lock que el cron: si ya hay una ejecución en marcha, no nos solapamos.
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "Ya hay una ejecución en curso (cron u otra instancia manual). Prueba en unos minutos." >&2
    exit 1
fi

PROMPT="$(cat "$REPO/docs/cowork-task.md")

La carpeta del vault (VIDEOINBOX_DIR) es: $VAULT_DIR"

echo "=== $(date -Is) manual (procesa_pendientes.sh) ===" >> "$LOG"

cd "$REPO"
"$CLAUDE_BIN" \
    -p "$PROMPT" \
    --add-dir "$VAULT_DIR" \
    --permission-mode acceptEdits \
    --model sonnet < /dev/null | tee -a "$LOG"
