#!/usr/bin/env bash
# ============================================================
# push_to_hf.sh — یک دستور برای آپلود پروژه به Hugging Face Space
#
# نحوه استفاده (در Git Bash روی ویندوز):
#   cd "/c/Self project"
#   bash push_to_hf.sh <hf-username> <space-name>
#
# مثال:
#   bash push_to_hf.sh myusername jesus-bot
# ============================================================
set -euo pipefail

HF_USER="${1:-}"
HF_SPACE="${2:-}"

if [ -z "$HF_USER" ] || [ -z "$HF_SPACE" ]; then
  echo "❌ خطا: نام کاربری و نام Space را وارد کن."
  echo "مثال: bash push_to_hf.sh myusername jesus-bot"
  exit 1
fi

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
TMP_DIR="/tmp/hf_deploy_${HF_SPACE}_$$"

mkdir -p "$TMP_DIR"
cd "$TMP_DIR"

echo "========================================================"
echo " 🚀 در حال آماده‌سازی Hugging Face Space"
echo " 👤 User: $HF_USER"
echo " 📦 Space: $HF_SPACE"
echo "========================================================"

echo "[1/5] کلون کردن Space خالی..."
git clone "https://huggingface.co/spaces/${HF_USER}/${HF_SPACE}" . 2>/dev/null || true

# اگر ریپو خالی است، یک .git جدید بساز
if [ ! -d ".git" ]; then
  echo "   ریپو خالی است، git init می‌کنم..."
  git init
  git remote add origin "https://huggingface.co/spaces/${HF_USER}/${HF_SPACE}"
  git checkout -b main || true
fi

echo "[2/5] کپی کردن فایل‌های پروژه (بدون سکرت‌ها)..."
# لیست سفید فایل‌ها (فقط چیزهای لازم)
for item in \
  "bot" \
  "selfbot" \
  "main.py" \
  "start_all.py" \
  "requirements.txt" \
  "runtime.txt" \
  ".python-version" \
  "Dockerfile" \
  ".dockerignore" \
  "README_HF.md" \
  "bootstrap.sh"
 do
  if [ -e "$PROJECT_DIR/$item" ]; then
    cp -r "$PROJECT_DIR/$item" ./ 2>/dev/null || true
  fi
done

echo "[3/5] تنظیم README برای Hugging Face..."
if [ -f README_HF.md ]; then
  mv -f README_HF.md README.md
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

echo "[4/5] حذف سکرت‌های احتمالی..."
# حذف هر فایل حساس که ممکن است وارد شده باشد
rm -f .env *.session *.session-journal bot_out.log bot_err.log 2>/dev/null || true
rm -rf downloads/ __pycache__/ .venv/ venv/ 2>/dev/null || true

# پاک‌سازی مقادیر حساس در صورت وجود
grep -rl "b18441a1ff607e10a989891a5462e627" . 2>/dev/null | xargs -r sed -i 's/b18441a1ff607e10a989891a5462e627/REDACTED/g' || true
grep -rl "npg_z7OwLKs6phkY" . 2>/dev/null | xargs -r sed -i 's/npg_z7OwLKs6phkY/REDACTED/g' || true
grep -rl "AAGoVAuI2_uQzLPO9MJC5fpy6XPG57e5Smw" . 2>/dev/null | xargs -r sed -i 's/AAGoVAuI2_uQzLPO9MJC5fpy6XPG57e5Smw/REDACTED/g' || true
grep -rl "1BJWap1sBuxCiWk" . 2>/dev/null | xargs -r sed -i 's/1BJWap1sBuxCiWk[^ ]*/REDACTED/g' || true

echo "[5/5] پوش به Hugging Face..."
git add -A
git -c user.email="deploy@local" -c user.name="deploy" commit -m "Deploy Jesus Self to Hugging Face" || echo "   (چیزی برای کامیت نبود)"

echo ""
echo "========================================================"
echo " ✅ آپلود شد!"
echo ""
echo " ➡️  حالا این ۳ کار را انجام بده:"
echo ""
echo " 1) برو به: https://huggingface.co/spaces/${HF_USER}/${HF_SPACE}/settings"
echo "    در بخش Variables and secrets این‌ها را اضافه کن:"
echo "    API_ID, API_HASH, SESSION_NAME, DATABASE_URL, ENCRYPTION_KEY,"
echo "    BOT_TOKEN, ADMIN_ID, SESSION_STRING, ROLE=all, PORT=8080"
echo ""
echo " 2) منتظر بمان تا Space خودش Build شود (چند دقیقه)"
echo ""
echo " 3) UptimeRobot → HTTP monitor روی:"
echo "    https://${HF_USER}-${HF_SPACE}.hf.space  (هر ۵ دقیقه)"
echo "========================================================"
