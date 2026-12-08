import json
import logging
import os
import re
import time
from datetime import datetime, timezone

import requests
import websocket

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("teko-signals")

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
ALLOWED_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DERIV_WS = "wss://api.derivws.com/trading/v1/options/ws/public"
SCAN_SECONDS = int(os.getenv("SCAN_SECONDS", "300"))
GRANULARITY = int(os.getenv("CANDLE_SECONDS", "300"))
CANDLE_COUNT = 120

# Names are resolved against Deriv's current active-symbol catalogue at runtime.
TARGETS = [
    ("XAU/USD", ["xau", "gold"]),
    ("Volatility 10", ["volatility 10 index"]),
    ("Volatility 25", ["volatility 25 index"]),
    ("Volatility 50", ["volatility 50 index"]),
    ("Volatility 75", ["volatility 75 index"]),
    ("Volatility 100", ["volatility 100 index"]),
    ("Volatility 10 (1s)", ["volatility 10 (1s)", "volatility 10 1s"]),
    ("Volatility 25 (1s)", ["volatility 25 (1s)", "volatility 25 1s"]),
    ("Volatility 50 (1s)", ["volatility 50 (1s)", "volatility 50 1s"]),
    ("Volatility 75 (1s)", ["volatility 75 (1s)", "volatility 75 1s"]),
    ("Volatility 100 (1s)", ["volatility 100 (1s)", "volatility 100 1s"]),
]

session = requests.Session()
session.headers.update({"User-Agent": "TekoAISignals/1.0"})
paused = False
last_signal = {}
last_scan = 0
last_update_id = 0


def telegram(method, payload=None):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    response = session.post(url, json=payload or {}, timeout=25)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return data["result"]


def send_message(text):
    if not ALLOWED_CHAT_ID:
        log.warning("TELEGRAM_CHAT_ID is not configured; message not sent.")
        return
    telegram("sendMessage", {"chat_id": ALLOWED_CHAT_ID, "text": text})


def deriv_request(ws, request, expected, timeout=20):
    ws.send(json.dumps(request))
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = json.loads(ws.recv())
        if data.get("msg_type") == "error":
            raise RuntimeError(data["error"].get("message", "Deriv API error"))
        if data.get("msg_type") == expected:
            return data
    raise TimeoutError(f"Timed out waiting for Deriv {expected}")


def get_active_symbols(ws):
    data = deriv_request(ws, {"active_symbols": "full", "product_type": "basic", "req_id": 1}, "active_symbols")
    return data.get("active_symbols", [])


def resolve_symbols(symbols):
    resolved = []
    for label, patterns in TARGETS:
        found = None
        for item in symbols:
            name = re.sub(r"\s+", " ", item.get("display_name", "").lower()).strip()
            symbol = item.get("symbol", "")
            if label == "XAU/USD":
                if ("xau" in name or "gold" in name or symbol.lower() == "frxauusd") and "synthetic" not in name:
                    found = item
                    break
            elif any(p in name for p in patterns):
                is_one_second_target = "(1s)" in label
                item_is_one_second = "(1s)" in name or "1s" in name
                if is_one_second_target == item_is_one_second:
                    found = item
                    break
        if found:
            resolved.append((label, found["symbol"], found.get("display_name", label)))
        else:
            log.warning("Requested market not found in Deriv active symbols: %s", label)
    return resolved


def ema(values, period):
    alpha = 2 / (period + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1 - alpha) * result
    return result


def rsi(values, period=14):
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    recent = changes[-period:]
    gains = sum(max(x, 0) for x in recent) / period
    losses = sum(max(-x, 0) for x in recent) / period
    if losses == 0:
        return 100.0
    rs = gains / losses
    return 100 - (100 / (1 + rs))


def atr(candles, period=14):
    trs = []
    for i in range(1, len(candles)):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_close = float(candles[i - 1]["close"])
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return sum(trs[-period:]) / period


def analyse(ws, label, symbol, display_name):
    response = deriv_request(
        ws,
        {
            "ticks_history": symbol,
            "count": CANDLE_COUNT,
            "end": "latest",
            "style": "candles",
            "granularity": GRANULARITY,
            "req_id": 2,
        },
        "candles",
    )
    candles = response.get("candles", [])
    if len(candles) < 60:
        return None
    closes = [float(c["close"]) for c in candles]
    fast = ema(closes[-60:], 20)
    slow = ema(closes[-100:], 50)
    momentum = rsi(closes)
    volatility = atr(candles)
    price = closes[-1]
    if volatility <= 0:
        return None

    direction = None
    if fast > slow and 52 <= momentum <= 68:
        direction = "BUY"
    elif fast < slow and 32 <= momentum <= 48:
        direction = "SELL"
    if not direction:
        return None

    stop_distance = 1.5 * volatility
    target_distance = 2.0 * volatility
    if direction == "BUY":
        stop, target = price - stop_distance, price + target_distance
    else:
        stop, target = price + stop_distance, price - target_distance

    epoch = int(candles[-1].get("epoch", 0))
    digits = max(2, int(response.get("pip_size", 2)))
    fmt = lambda x: f"{x:.{digits}f}"
    return {
        "label": label, "symbol": symbol, "display": display_name,
        "direction": direction, "entry": price, "sl": stop, "tp": target,
        "rsi": momentum, "epoch": epoch, "fmt": fmt,
    }


def format_signal(s):
    stamp = datetime.fromtimestamp(s["epoch"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    fmt = s["fmt"]
    return (
        f"📊 TEKO AI SIGNAL\n"
        f"Market: {s['label']} ({s['display']})\n"
        f"Signal: {s['direction']}\n"
        f"Timeframe: {GRANULARITY // 60}m\n"
        f"Entry reference: {fmt(s['entry'])}\n"
        f"Stop Loss: {fmt(s['sl'])}\n"
        f"Take Profit: {fmt(s['tp'])}\n"
        f"RSI: {s['rsi']:.1f}\n"
        f"Candle: {stamp}\n\n"
        "Educational technical-analysis alert, not a guarantee. Confirm the quote, spread and risk with your broker before trading."
    )


def scan():
    ws = websocket.create_connection(DERIV_WS, timeout=25)
    try:
        symbols = resolve_symbols(get_active_symbols(ws))
        if not symbols:
            send_message("Teko AI: Deriv did not return any of the configured markets. Check market availability.")
            return
        for label, symbol, display in symbols:
            try:
                signal = analyse(ws, label, symbol, display)
                if not signal:
                    continue
                key = (symbol, signal["direction"], signal["epoch"])
                if last_signal.get(symbol) != key:
                    send_message(format_signal(signal))
                    last_signal[symbol] = key
            except Exception:
                log.exception("Analysis failed for %s", label)
    finally:
        ws.close()


def handle_command(text, chat_id):
    global paused
    if ALLOWED_CHAT_ID and str(chat_id) != ALLOWED_CHAT_ID:
        return
    command = text.split()[0].split("@")[0].lower() if text else ""
    if command in ("/start", "/help"):
        send_message(
            "Welcome to Teko AI Signals.\n"
            "Markets: XAU/USD and Deriv Volatility Indices (including 1s variants).\n"
            "Commands: /status /markets /pause /resume.\n"
            "Signals only: this bot never places trades."
        )
    elif command == "/status":
        send_message(f"Teko AI is {'PAUSED' if paused else 'RUNNING'} in signals-only mode.")
    elif command == "/markets":
        send_message("Configured: XAU/USD; Volatility 10, 25, 50, 75, 100; and their 1-second variants.")
    elif command == "/pause":
        paused = True
        send_message("Signal scanning paused. Use /resume to restart.")
    elif command == "/resume":
        paused = False
        send_message("Signal scanning resumed.")
    else:
        send_message("Unknown command. Try /start, /status, /markets, /pause or /resume.")


def poll_telegram():
    global last_update_id
    updates = telegram("getUpdates", {"offset": last_update_id + 1, "timeout": 1})
    for update in updates:
        last_update_id = max(last_update_id, update["update_id"])
        message = update.get("message", {})
        if message.get("text"):
            handle_command(message["text"], message.get("chat", {}).get("id"))


def main():
    send_message("Teko AI Signals is online. Checking Deriv market availability. Signals only; no orders will be placed.")
    next_scan = 0
    while True:
        try:
            poll_telegram()
            now = time.time()
            if not paused and now >= next_scan:
                scan()
                next_scan = now + SCAN_SECONDS
        except requests.RequestException:
            log.exception("Telegram connection error")
            time.sleep(5)
        except Exception:
            log.exception("Main loop error")
            time.sleep(5)


if __name__ == "__main__":
    main()
