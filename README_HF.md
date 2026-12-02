---
title: Jesus Self Bot
emoji: 🤖
colorFrom: indigo
colorTo: purple
sdk: docker
app_port: 8080
pinned: false
---

# Jesus Self Bot — Hugging Face Space

This Space runs the management bot and selfbots via Docker.

## ⚠️ Important Notes
- **All secrets must be set in the Space settings**, under *Variables and secrets*.
- **DO NOT** commit `.env` or `.session` files to this repository.
- Hugging Face terms of service prohibit running automated spam or scrapers. Use responsibly.

## Environment Variables required
- API_ID, API_HASH
- SESSION_NAME
- DATABASE_URL (Neon)
- ENCRYPTION_KEY
- BOT_TOKEN, ADMIN_ID
- SESSION_STRING
- ROLE=all
- TG_PROXY (optional, if using SOCKS5)
