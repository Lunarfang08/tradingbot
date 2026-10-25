# Access & Credentials Checklist

**Status:** Credentials received 2026-10-24 — stored in local `.env` only (never commit)  
**Date updated:** 2026-10-24

Copy `.env.example` → `.env` and fill values. Platform YAML configs under `config/` hold non-secret trading parameters.

## Required before each platform can run

### Shared

| Item | Where to put | Status |
|------|----------------|--------|
| Telegram bot token | `.env` → `TELEGRAM_BOT_TOKEN` | ✅ Received |
| Telegram chat ID | `.env` → `TELEGRAM_CHAT_ID` | ✅ Received |
| Emergency stop flag | `config/shared.yaml` → `trading_enabled` | Ready (default false) |

### Quotex (P0)

| Item | Where to put | Status |
|------|----------------|--------|
| Demo email / phone | `.env` → `QUOTEX_EMAIL` | ✅ Received |
| Demo password | `.env` → `QUOTEX_PASSWORD` | ✅ Received |
| Account mode | `config/quotex.yaml` → `account_mode: demo` | Ready |
| Preferred integration | `config/quotex.yaml` → `integration: playwright` | Ready (default) |

### Exness (P1)

| Item | Where to put | Status |
|------|----------------|--------|
| MT5 demo login | `.env` → `EXNESS_MT5_LOGIN` | ✅ Received (`474791783`) |
| MT5 demo password | `.env` → `EXNESS_MT5_PASSWORD` | ✅ Received |
| MT5 server name | `.env` → `EXNESS_MT5_SERVER` | ⚠️ **Still needed** (e.g. `Exness-MT5Trial…`) |
| VPS (optional for 24/7) | Owner decision | ☐ Pending |

### Binance Spot (P1)

| Item | Where to put | Status |
|------|----------------|--------|
| Testnet API key | `.env` → `BINANCE_API_KEY` | ✅ Received |
| Testnet API secret | `.env` → `BINANCE_API_SECRET` | ✅ Received |
| Label | `Sainkhan123` | Noted |
| Permissions | TRADE, USER_DATA, USER_STREAM | ✅ Confirmed (FIX_API off) |
| Base URL | `config/binance.yaml` → testnet | Ready |

## Still needed from team

1. **Exness MT5 server name** (exact string from Personal Area → Demo account card).
2. Sara’s written acceptance of `docs/ACCURACY_PROTOCOL.md` (for contractual gate).

## Security rules

1. Never commit `.env`, passwords, or API secrets.  
2. Never enable Binance withdrawals on bot keys.  
3. Live Quotex / Exness / Binance requires written Owner authorization.  
4. Credentials were shared in chat once — prefer password-manager / in-person for future updates; rotate if the chat is not private.
