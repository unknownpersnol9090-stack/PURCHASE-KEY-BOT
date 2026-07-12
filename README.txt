Purchase Key Bot — Railway Ready
=================================

▶ Run locally:
  pip install -r requirements.txt
  python telegram_key_shop_bot.py

▶ Deploy on Railway (step-by-step):
  1. Go to https://railway.app and create a new project
  2. Click "Deploy from GitHub repo" OR upload files manually
  3. Set the following Environment Variables in Railway dashboard:

     Variable       Value
     ─────────────────────────────────────────────
     BOT_TOKEN      
     ADMIN_ID       
     UPI_ID         
     ─────────────────────────────────────────────

  4. Railway auto-detects Procfile and runs:
       python telegram_key_shop_bot.py

▶ Optional env vars:
     QR_PHOTO      → Telegram file_id or public image URL for your UPI QR code
     BOT_USERNAME  → Your bot's @username (e.g. MyShopBot)
     DB_PATH       → Custom path for SQLite DB (default: bot/bot_shop.db)

▶ Notes:
  - SQLite DB is stored at bot/bot_shop.db inside the Railway container.
  - Data persists as long as the Railway service is running.
  - For permanent storage across redeploys, use Railway's Volume feature
    and set DB_PATH to point inside the mounted volume (e.g. /data/bot_shop.db).
  - The bot runs in polling mode — no webhook setup needed.
