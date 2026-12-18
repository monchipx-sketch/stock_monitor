import json
from datetime import datetime
import yfinance as yf
import pandas as pd
import numpy as np

# 監視候補プール（流動性が高くデイトレ向きの主力・人気銘柄）
CANDIDATE_POOL = [
    {"code": "1570", "symbol": "1570.T", "name": "日経レバ"},
    {"code": "7014", "symbol": "7014.T", "name": "名村造船所"},
    {"code": "7011", "symbol": "7011.T", "name": "三菱重工業"},
    {"code": "7012", "symbol": "7012.T", "name": "川崎重工業"},
    {"code": "7013", "symbol": "7013.T", "name": "IHI"},
    {"code": "6920", "symbol": "6920.T", "name": "レーザーテック"},
    {"code": "6857", "symbol": "6857.T", "name": "アドバンテスト"},
    {"code": "8035", "symbol": "8035.T", "name": "東京エレクトロン"},
    {"code": "6146", "symbol": "6146.T", "name": "ディスコ"},
    {"code": "8306", "symbol": "8306.T", "name": "三菱UFJ"},
    {"code": "8316", "symbol": "8316.T", "name": "三井住友FG"},
    {"code": "9101", "symbol": "9101.T", "name": "日本郵船"},
    {"code": "9104", "symbol": "9104.T", "name": "商船三井"},
    {"code": "9107", "symbol": "9107.T", "name": "川崎汽船"},
    {"code": "9984", "symbol": "9984.T", "name": "ソフトバンクG"},
    {"code": "6758", "symbol": "6758.T", "name": "ソニーG"},
    {"code": "7203", "symbol": "7203.T", "name": "トヨタ自動車"},
    {"code": "5803", "symbol": "5803.T", "name": "フジクラ"},
    {"code": "5801", "symbol": "5801.T", "name": "古河電工"},
    {"code": "6526", "symbol": "6526.T", "name": "ソシオネクスト"},
]

TOP_N = 5  # ダッシュボードに表示する上位銘柄数

def calc_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    close = df["Close"]
    # 移動平均線
    df["SMA5"] = close.rolling(5).mean()
    df["SMA25"] = close.rolling(25).mean()
    # RSI (14)
    delta = close.diff()
    gain = (delta.where(delta > 0, 0)).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["RSI"] = 100 - (100 / (1 + rs))
    # ATR (14)
    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - close.shift()).abs()
    low_close = (df["Low"] - close.shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["ATR"] = tr.rolling(14).mean()
    # 出来高移動平均
    df["VOL_MA20"] = df["Volume"].rolling(20).mean()
    return df

def analyze_ticker(item: dict) -> dict | None:
    df = yf.download(item["symbol"], period="3mo", interval="1d", progress=False)
    if df.empty or len(df) < 30:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = calc_indicators(df)
    latest = df.iloc[-1]
    prev = df.iloc[-2]

    price = float(latest["Close"])
    change_pct = ((price - float(prev["Close"])) / float(prev["Close"])) * 100
    rsi = float(latest["RSI"]) if pd.notna(latest["RSI"]) else 50.0
    atr = float(latest["ATR"]) if pd.notna(latest["ATR"]) else price * 0.02
    vol_ratio = float(latest["Volume"] / latest["VOL_MA20"]) if pd.notna(latest["VOL_MA20"]) and latest["VOL_MA20"] > 0 else 1.0

    # スコアリング (0〜100)
    trend_score = 80 if latest["SMA5"] > latest["SMA25"] else 40
    osc_score = 85 if 30 <= rsi <= 55 else (60 if rsi < 70 else 30)
    vol_score = 90 if vol_ratio >= 1.5 else (70 if vol_ratio >= 1.0 else 45)
    risk_score = 80 if (atr / price) <= 0.04 else 50

    total_score = int(round((trend_score + osc_score + vol_score + risk_score) / 4))
    signal = "BUY" if total_score >= 70 else ("WATCH" if total_score >= 55 else "AVOID")

    # ATRベース 1:2 IFD-OCO 算出
    entry = round(price, 0)
    stop_loss = round(entry - atr * 1.5, 0)
    take_profit = round(entry + atr * 3.0, 0)

    # チャート描画用の直近30本
    candles = []
    for idx, row in df.tail(30).iterrows():
        candles.append({
            "date": idx.strftime("%m/%d"),
            "open": round(float(row["Open"]), 1),
            "high": round(float(row["High"]), 1),
            "low": round(float(row["Low"]), 1),
            "close": round(float(row["Close"]), 1),
        })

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
        "candles": candles,
    }

def main():
    candidates = []
    for item in CANDIDATE_POOL:
        res = analyze_ticker(item)
        if res:
            candidates.append(res)

    # 総合スコアが高い順（同点なら値動き率の絶対値が大きい順）に並び替え
    candidates.sort(key=lambda x: (x["score"], abs(x["changePct"])), reverse=True)
    top_items = candidates[:TOP_N]

    payload = {
        "updatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "items": top_items,
    }
    with open("latest_signals.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Saved top {len(top_items)} items from {len(candidates)} candidates")

if __name__ == "__main__":
    main()