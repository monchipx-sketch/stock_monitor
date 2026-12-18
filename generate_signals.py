import json
from datetime import datetime, timezone, timedelta
import yfinance as yf
import pandas as pd
import numpy as np

# 監視対象プール（1570以外は現在値 MAX_PRICE 以下のみランキング対象）
CANDIDATE_POOL = [
    {"code": "1570", "symbol": "1570.T", "name": "日経レバ"},
    {"code": "5803", "symbol": "5803.T", "name": "フジクラ"},
    {"code": "7014", "symbol": "7014.T", "name": "名村造船所"},
    {"code": "7011", "symbol": "7011.T", "name": "三菱重工業"},
    {"code": "7012", "symbol": "7012.T", "name": "川崎重工業"},
    {"code": "7013", "symbol": "7013.T", "name": "IHI"},
    {"code": "9107", "symbol": "9107.T", "name": "川崎汽船"},
    {"code": "8306", "symbol": "8306.T", "name": "三菱UFJ"},
    {"code": "8411", "symbol": "8411.T", "name": "みずほFG"},
    {"code": "8308", "symbol": "8308.T", "name": "りそなHD"},
    {"code": "7203", "symbol": "7203.T", "name": "トヨタ自動車"},
    {"code": "7201", "symbol": "7201.T", "name": "日産自動車"},
    {"code": "6501", "symbol": "6501.T", "name": "日立製作所"},
    {"code": "6503", "symbol": "6503.T", "name": "三菱電機"},
    {"code": "6701", "symbol": "6701.T", "name": "NEC"},
    {"code": "6702", "symbol": "6702.T", "name": "富士通"},
    {"code": "6526", "symbol": "6526.T", "name": "ソシオネクスト"},
    {"code": "5801", "symbol": "5801.T", "name": "古河電工"},
    {"code": "9501", "symbol": "9501.T", "name": "東京電力HD"},
    {"code": "9503", "symbol": "9503.T", "name": "関西電力"},
    {"code": "5020", "symbol": "5020.T", "name": "ENEOS"},
]

TOP_N = 5
INTERVAL = "15m"
PERIOD = "5d"
MAX_PRICE = 3500  # 1570以外はこの価格以下のみランキング対象にする

def calc_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    close = df["Close"]
    df["SMA5"] = close.rolling(5).mean()
    df["SMA25"] = close.rolling(25).mean()

    delta = close.diff()
    gain = (delta.where(delta > 0, 0)).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["RSI"] = 100 - (100 / (1 + rs))

    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - close.shift()).abs()
    low_close = (df["Low"] - close.shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["ATR"] = tr.rolling(14).mean()

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["MACD"] = ema12 - ema26
    df["MACD_SIG"] = df["MACD"].ewm(span=9, adjust=False).mean()
    df["MACD_HIST"] = df["MACD"] - df["MACD_SIG"]

    df["VOL_MA20"] = df["Volume"].rolling(20).mean()
    return df

def predict_next_moves(df: pd.DataFrame, price: float, atr: float) -> dict:
    recent = df["Close"].tail(12).values.astype(float)
    x = np.arange(len(recent))
    slope = np.polyfit(x, recent, 1)[0]

    latest = df.iloc[-1]
    prev = df.iloc[-2]

    raw = 0.0
    raw += 0.35 if slope > 0 else -0.35
    if pd.notna(latest["MACD_HIST"]) and pd.notna(prev["MACD_HIST"]):
        raw += 0.30 if latest["MACD_HIST"] > prev["MACD_HIST"] else -0.30
    if pd.notna(latest["SMA5"]) and pd.notna(latest["SMA25"]):
        raw += 0.20 if latest["SMA5"] > latest["SMA25"] else -0.20

    vol_boost = 1.0
    if pd.notna(latest["VOL_MA20"]) and latest["VOL_MA20"] > 0:
        if latest["Volume"] / latest["VOL_MA20"] >= 1.3:
            vol_boost = 1.15
    raw = max(-1.0, min(1.0, raw * vol_boost))

    up_prob = int(round(50 + raw * 30))
    if up_prob >= 60:
        direction = "上昇優勢"
    elif up_prob <= 40:
        direction = "下落優勢"
    else:
        direction = "レンジ・様子見"

    horizon = 4
    forecast_points = []
    for step in range(1, horizon + 1):
        center = round(price + slope * step, 1)
        band = atr * np.sqrt(step) * 0.8
        forecast_points.append({
            "step": step,
            "price": center,
            "upper": round(center + band, 1),
            "lower": round(center - band, 1),
        })

    return {
        "direction": direction,
        "upProb": up_prob,
        "horizonLabel": f"{INTERVAL}×{horizon}本先",
        "rangeHigh": forecast_points[-1]["upper"],
        "rangeLow": forecast_points[-1]["lower"],
        "path": forecast_points,
    }

def analyze_ticker(item: dict) -> dict | None:
    df = yf.download(item["symbol"], period=PERIOD, interval=INTERVAL, progress=False)
    if df.empty or len(df) < 30:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = calc_indicators(df)
    latest = df.iloc[-1]
    prev = df.iloc[-2]

    price = float(latest["Close"])
    if item["code"] != "1570" and price > MAX_PRICE:
        return None

    change_pct = ((price - float(prev["Close"])) / float(prev["Close"])) * 100
    rsi = float(latest["RSI"]) if pd.notna(latest["RSI"]) else 50.0
    atr = float(latest["ATR"]) if pd.notna(latest["ATR"]) else price * 0.01
    vol_ratio = float(latest["Volume"] / latest["VOL_MA20"]) if pd.notna(latest["VOL_MA20"]) and latest["VOL_MA20"] > 0 else 1.0

    trend_score = 80 if latest["SMA5"] > latest["SMA25"] else 40
    osc_score = 85 if 30 <= rsi <= 55 else (60 if rsi < 70 else 30)
    vol_score = 90 if vol_ratio >= 1.5 else (70 if vol_ratio >= 1.0 else 45)
    risk_score = 80 if (atr / price) <= 0.02 else 50

    total_score = int(round((trend_score + osc_score + vol_score + risk_score) / 4))
    signal = "BUY" if total_score >= 70 else ("WATCH" if total_score >= 55 else "AVOID")

    entry = round(price, 0)
    stop_loss = round(entry - atr * 1.5, 0)
    take_profit = round(entry + atr * 3.0, 0)

    candles = []
    for idx, row in df.tail(36).iterrows():
        dt_jst = idx.tz_convert("Asia/Tokyo") if idx.tzinfo is not None else idx
        candles.append({
            "date": dt_jst.strftime("%m/%d %H:%M"),
            "open": round(float(row["Open"]), 1),
            "high": round(float(row["High"]), 1),
            "low": round(float(row["Low"]), 1),
            "close": round(float(row["Close"]), 1),
        })

    forecast = predict_next_moves(df, price, atr)

    return {
        "code": item["code"],
        "name": item["name"],
        "price": entry,
        "changePct": round(change_pct, 2),
        "signal": signal,
        "score": total_score,
        "modules": {
            "trend": trend_score,
            "oscillator": osc_score,
            "volume": vol_score,
            "risk": risk_score,
        },
        "order": {
            "entry": entry,
            "takeProfit": take_profit,
            "stopLoss": stop_loss,
            "riskReward": "1:2.0",
        },
        "forecast": forecast,
        "candles": candles,
    }

def main():
    candidates = []
    for item in CANDIDATE_POOL:
        res = analyze_ticker(item)
        if res:
            candidates.append(res)

    candidates.sort(key=lambda x: (x["score"], abs(x["changePct"])), reverse=True)
    top_items = candidates[:TOP_N]

    jst = timezone(timedelta(hours=9))
    payload = {
        "updatedAt": datetime.now(jst).strftime("%Y-%m-%d %H:%M:%S"),
        "interval": INTERVAL,
        "items": top_items,
    }
    with open("latest_signals.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Saved top {len(top_items)} items ({INTERVAL})")

if __name__ == "__main__":
    main()