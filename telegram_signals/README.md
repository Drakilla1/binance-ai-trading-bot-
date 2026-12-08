# Teko AI Signals (Telegram)

Signals-only Telegram bot for Deriv market data. It never submits orders and does not need a Deriv account token for public market data.

## Markets
- XAU/USD (if listed in the account-independent Deriv active-symbol catalogue)
- Volatility 10, 25, 50, 75, 100
- Volatility 10, 25, 50, 75, 100 (1s)

The bot resolves market symbols dynamically using Deriv's active-symbol list. Availability and display names can vary. A missing market is logged and skipped.

## Strategy
Uses 5-minute candles, EMA(20)/EMA(50), RSI(14), and ATR(14). A BUY alert requires EMA20 > EMA50 and RSI 52–68; SELL requires EMA20 < EMA50 and RSI 32–48. SL is 1.5 ATR and TP is 2 ATR from the reference entry. This is a simple rule-based filter, not machine-learning AI and not a validated profitable strategy. Signals are informational and should be demo-tested.

## Telegram setup
1. Create a bot with Telegram's official @BotFather and copy its token.
2. Set environment variables on your hosting provider:
   - TELEGRAM_BOT_TOKEN (secret)
   - TELEGRAM_CHAT_ID (your numeric private chat ID; restricts control and alerts)
   - Optional SCAN_SECONDS (default 300)
   - Optional CANDLE_SECONDS (default 300)
3. Start the worker with: `python bot.py`.
4. Open your Telegram bot and send /start.

Never commit tokens to GitHub or send them in chat. If a token is exposed, revoke it with @BotFather.

## Commands
/start, /help, /status, /markets, /pause, /resume.

## Deployment
Run as a continuously running background worker on a hosting provider. GitHub Actions is suitable for syntax checks, not as a permanent 24/7 bot host. Add the secrets only in the hosting provider's environment settings.

## Safety
Signals only. No order placement, account login, deposits, or withdrawals. Verify each signal against your own broker's live quote and spread. No signal guarantees a profit.
