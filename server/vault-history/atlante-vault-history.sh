#!/bin/sh
# Atlante — storico del vault con git.
# Salva una «fotografia» del vault (note, wiki, agenda) ogni volta che lo lancia il timer di systemd.
# Il repository git sta FUORI dal vault (di default sul disco di sistema), così:
#   - il motore non lo indicizza e la copia offline sul Mac non lo scarica
#   - se il disco del vault si guasta, lo storico resta
#
# Variabili (facoltative):
#   ATLANTE_VAULT     cartella del vault           (default /mnt/storage/vault)
#   ATLANTE_HISTORY   dove tenere il repository    (default /var/lib/atlante/vault-history)
#   ATLANTE_MAX_GONE  percentuale massima di file spariti in una volta prima di fermarsi (default 30)
set -eu

VAULT="${ATLANTE_VAULT:-/mnt/storage/vault}"
HIST="${ATLANTE_HISTORY:-/var/lib/atlante/vault-history}"
MAX_GONE="${ATLANTE_MAX_GONE:-30}"

# safe.directory: il vault può appartenere a un altro utente (il container), lo script gira come root
g() { git -c safe.directory="*" --git-dir="$HIST" --work-tree="$VAULT" "$@"; }
say() { echo "atlante-vault-history: $*"; }

# disco scollegato o vault vuoto: non salvo niente (sembrerebbe tutto cancellato)
if [ ! -d "$VAULT" ] || [ -z "$(ls -A "$VAULT" 2>/dev/null)" ]; then
  say "vault assente o vuoto ($VAULT): non salvo niente"
  exit 0
fi

if [ ! -d "$HIST" ]; then
  mkdir -p "$(dirname "$HIST")"
  git init -q --bare "$HIST"
  git -c safe.directory="*" --git-dir="$HIST" config core.bare false
  git -c safe.directory="*" --git-dir="$HIST" config user.name "Atlante"
  git -c safe.directory="*" --git-dir="$HIST" config user.email "atlante@localhost"
  git -c safe.directory="*" --git-dir="$HIST" config core.quotepath false
  say "creato lo storico in $HIST"
fi
mkdir -p "$HIST/info"
# cestino, file temporanei e cartelle di servizio non vanno nello storico
cat > "$HIST/info/exclude" <<'X'
.trash/
.atlante/
*.atlante-tmp
.DS_Store
._*
X

g add -A
if g diff --cached --quiet 2>/dev/null; then
  exit 0  # niente di nuovo
fi

# troppi file spariti tutti insieme (disco montato a metà, cartella spostata…): mi fermo
if g rev-parse -q --verify HEAD >/dev/null; then
  before=$(g ls-tree -r --name-only HEAD | wc -l)
  gone=$(g diff --cached --name-only --diff-filter=D | wc -l)
  if [ "$before" -gt 20 ] && [ $((gone * 100)) -gt $((before * MAX_GONE)) ]; then
    g reset -q
    say "spariti $gone file su $before: non salvo, controlla il disco (o alza ATLANTE_MAX_GONE)"
    exit 1
  fi
fi

g commit -q -m "vault $(date '+%Y-%m-%d %H:%M')"
say "salvato: $(g show --stat --format= HEAD | tail -1)"
