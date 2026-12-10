#!/usr/bin/env bash
# ============================================================
# deploy_to_hf.sh
# Pushes a SAFE version of this project to a Hugging Face Space.
# Secrets (.env, sessions, downloads) are automatically excluded.
#
# PREREQUISITES:
#   1) Create a Space at https://huggingface.co/new-space
#      SDK: Docker (Blank), Hardware: CPU Basic (Free)
#   2) Set env vars (API_ID, BOT_TOKEN, etc.) in Space → Settings → Variables and secrets
#   3) Run this script from the project root:
#        bash deploy_to_hf.sh <your-hf-username> <your-space-name>
# ============================================================
set -euo pipefail

HF_USER="${1:-}"
HF_SPACE="${2:-}"

if [ -z "$HF_USER" ] || [ -z "$HF_SPACE" ]; then
  echo "Usage: bash deploy_to_hf.sh <hf-username> <space-name>"
  exit 1
fi

HF_URL="https://huggingface.co/spaces/${HF_USER}/${HF_SPACE}"
TMP_DIR="/tmp/hf-${HF_SPACE}-$$"

echo "[1/6] Cloning empty Space repo: $HF_URL"
git clone "$HF_URL" "$TMP_DIR"

cd "$TMP_DIR"

# The HF repo has a tiny README with sdk: docker; preserve it.
mv README.md README.md.hf || true

echo "[2/6] Copying project files (excluding secrets) ..."
rsync -av \
  --exclude='.git' \
  --exclude='.env' \
  --exclude='*.session' \
  --exclude='*.session-journal' \
  --exclude='downloads/' \
  --exclude='__pycache__/' \
  --exclude='*.pyc' \
  --exclude='bot_out.log' \
  --exclude='bot_err.log' \
  --exclude='.venv/' \
  --exclude='venv/' \
  --exclude='*.zip' \
  --exclude='*.exe' \
  "$(pwd -P | sed 's|/tmp/hf-.*||')/" "$TMP_DIR/" || true

# If we're already inside a project root when script is run, use $ORIG.
ORIG="${ORIG:-$PWD}"
if [ -d "$ORIG" ] && [ -f "$ORIG/start_all.py" ]; then
  rsync -av \
    --exclude='.git' --exclude='.env' --exclude='*.session' \
    --exclude='*.session-journal' --exclude='downloads/' \
    --exclude='__pycache__/' --exclude='*.pyc' --exclude='bot_out.log' \
    --exclude='bot_err.log' --exclude='.venv/' --exclude='venv/' \
    "$ORIG/" "$TMP_DIR/"
fi

# Use the HF-specific README with YAML metadata
if [ -f README_HF.md ]; then
  mv README_HF.md README.md
elif [ -f README.md.hf ]; then
  mv README.md.hf README.md
else
  cat > README.md <<'EOF'
---
title: Jesus Self Bot
emoji: 🤖
sdk: docker
app_port: 8080
---
# Jesus Self Bot
EOF
fi

echo "[3/6] Removing any accidental leaks ..."
# Hard guard: remove anything sensitive that slipped through
grep -rl "b18441a1ff607e10a989891a5462e627" . 2>/dev/null | xargs -r sed -i 's/b18441a1ff607e10a989891a5462e627/REDACTED/g' || true
grep -rl "npg_z7OwLKs6phkY" . 2>/dev/null | xargs -r sed -i 's/npg_z7OwLKs6phkY/REDACTED/g' || true
grep -rl "AAGoVAuI2_uQzLPO9MJC5fpy6XPG57e5Smw" . 2>/dev/null | xargs -r sed -i 's/AAGoVAuI2_uQzLPO9MJC5fpy6XPG57e5Smw/REDACTED/g' || true
grep -rl "1BJWap1sBuxCiWk" . 2>/dev/null | xargs -r sed -i 's/1BJWap1sBuxCiWk[^ ]*/REDACTED/g' || true

# Double-check .env was NOT copied
if [ -f .env ]; then
  echo "ERROR: .env found inside HF repo. Aborting."
  exit 2
fi

echo "[4/6] Git commit ..."
git add -A
git -c user.email="deploy@local" -c user.name="deploy" commit -m "Deploy Jesus Self to Hugging Face Space" || echo "nothing to commit"

echo "[5/6] Pushing to Hugging Face ..."
git push

echo "[6/6] Done."
echo ""
echo "Next:"
echo "  1) Open $HF_URL/settings → Variables and secrets"
echo "  2) Add each secret: API_ID, API_HASH, SESSION_NAME, DATABASE_URL,"
echo "     ENCRYPTION_KEY, BOT_TOKEN, ADMIN_ID, SESSION_STRING,"
echo "     GEMINI_API_KEY, GROQ_API_KEY, ROLE=all, PORT=8080"
echo "     (DO NOT set PYTHON_VERSION; Dockerfile pins 3.10)"
echo "  3) Space will rebuild automatically. Check Logs tab."
echo "  4) Copy public URL: https://${HF_USER}-${HF_SPACE}.hf.space"
echo "  5) Add UptimeRobot HTTP monitor every 5 minutes to that URL."
