import os
from datetime import datetime
import numpy as np
import pandas as pd
import requests
import yfinance as yf
import zoneinfo

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL")
TICKER_SYMBOL = "1570.T"  # 日経レバ


def send_discord(content: str):
    """Discordにメッセージを送信する"""
    if not WEBHOOK_URL:
        print("Webhook URLが設定されていません")
        return
    res = requests.post(WEBHOOK_URL, json={"content": content}, timeout=10)
    res.raise_for_status()


def round_tse_tick(price: float) -> int:
    """東証の標準呼値単位（ETF向け）に丸める"""
    if price <= 3000:
        tick = 1
    elif price <= 5000:
        tick = 5
    elif price <= 30000:
        tick = 10
    elif price <= 50000:
        tick = 5
    elif price <= 300000:
        tick = 10
    else:
        tick = 50
    return int(round(price / tick) * tick)


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """移動平均線・RSI(14)・ATR(14)・ADX(14)を算出する"""
    df = df.copy()
    close = df["Close"]
    high = df["High"]
    low = df["Low"]

    # 移動平均線
    df["SMA25"] = close.rolling(window=25).mean()
    df["SMA75"] = close.rolling(window=75).mean()

    # RSI (14)
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    df["RSI"] = 100 - (100 / (1 + rs))

    # ATR (14)
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    df["ATR"] = tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()

    # ADX (14)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    atr_smooth = tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean() / atr_smooth
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean() / atr_smooth
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    df["ADX"] = dx.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    df["PLUS_DI"] = plus_di
    df["MINUS_DI"] = minus_di

    return df


def evaluate_swing_signal(price: float, sma25: float, sma75: float, rsi: float, adx: float, plus_di: float, minus_di: float, atr: float):
    """スイングエントリー条件とIFD-OCO価格を判定する"""
    reasons = []
    is_buy = False

    # 条件1: 上昇トレンドの押し目（25日線より上、または75日線サポート圏で売られすぎ反転）
    uptrend = price > sma25 and plus_di > minus_di
    support_bounce = (sma75 > 0) and (sma75 * 0.985 <= price <= sma75 * 1.02) and (rsi <= 45)

    if uptrend and adx >= 18 and 40 <= rsi <= 68:
        is_buy = True
        reasons.append(f"上昇トレンド継続（ADX:{adx:.1f} / +DI優位）")
    elif support_bounce:
        is_buy = True
        reasons.append(f"75日線サポート圏の押し目（RSI:{rsi:.1f}）")
    else:
        if price < sma25:
            reasons.append("25日移動平均線の下で推移（下降・調整局面）")
        if plus_di <= minus_di:
            reasons.append("売り圧力優勢（-DI >= +DI）")
        if adx < 18:
            reasons.append(f"トレンド弱め・レンジ相場（ADX:{adx:.1f} < 18）")
        if rsi > 68:
            reasons.append(f"高値警戒圏のため飛びつき回避（RSI:{rsi:.1f}）")

    # ATRベースのスイングIFD-OCO設計（リスクリワード 1 : 1.7以上）
    # 買い指値：現在値から 0.25 ATR だけ引きつけた押し目指値
    buy_limit = round_tse_tick(price - atr * 0.25)
    stop_loss = round_tse_tick(buy_limit - atr * 1.5)
    take_profit = round_tse_tick(buy_limit + atr * 2.6)

    sl_pct = (stop_loss - buy_limit) / buy_limit * 100
    tp_pct = (take_profit - buy_limit) / buy_limit * 100

    return {
        "is_buy": is_buy,
        "reasons": reasons,
        "buy_limit": buy_limit,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "sl_pct": sl_pct,
        "tp_pct": tp_pct,
    }


def fetch_daily_with_indicators() -> pd.DataFrame:
    """日足データを取得しインジケーターを付与"""
    ticker = yf.Ticker(TICKER_SYMBOL)
    df = ticker.history(period="1y").dropna(subset=["Open", "High", "Low", "Close"])
    if len(df) < 30:
        raise ValueError("日足データが不足しています")
    return add_indicators(df)


def get_1130_and_afternoon_stats():
    """15分足から本日の11:30確定価格と後場(12:30以降)のレンジを取得"""
    ticker = yf.Ticker(TICKER_SYMBOL)
    df_15m = ticker.history(period="5d", interval="15m").dropna(subset=["Open", "High", "Low", "Close"])
    if df_15m.empty:
        return None

    jst = zoneinfo.ZoneInfo("Asia/Tokyo")
    if df_15m.index.tz is None:
        df_15m.index = df_15m.index.tz_localize(jst)
    else:
        df_15m.index = df_15m.index.tz_convert(jst)

    latest_date = df_15m.index[-1].date()
    today_15m = df_15m[df_15m.index.date == latest_date]

    morning = today_15m[today_15m.index.hour < 12]
    afternoon = today_15m[today_15m.index.hour >= 12]

    lunch_price = float(morning["Close"].iloc[-1]) if not morning.empty else float(today_15m["Open"].iloc[0])
    pm_high = float(afternoon["High"].max()) if not afternoon.empty else float(today_15m["High"].max())
    pm_low = float(afternoon["Low"].min()) if not afternoon.empty else float(today_15m["Low"].min())
    pm_close = float(afternoon["Close"].iloc[-1]) if not afternoon.empty else float(today_15m["Close"].iloc[-1])

    return {
        "date": latest_date.strftime("%Y/%m/%d"),
        "lunch_price": lunch_price,
        "pm_high": pm_high,
        "pm_low": pm_low,
        "pm_close": pm_close,
        "has_afternoon": not afternoon.empty,
    }


def job_lunch():
    """11:31用：昼休みスイング判定＆IFD-OCOプラン"""
    df = fetch_daily_with_indicators()
    latest = df.iloc[-1]

    # 15分足が取れれば11:30の最新値を優先
    intraday = get_1130_and_afternoon_stats()
    current_price = intraday["lunch_price"] if intraday else float(latest["Close"])

    sma25 = float(latest["SMA25"])
    sma75 = float(latest["SMA75"]) if not pd.isna(latest["SMA75"]) else 0.0
    rsi = float(latest["RSI"])
    adx = float(latest["ADX"])
    plus_di = float(latest["PLUS_DI"])
    minus_di = float(latest["MINUS_DI"])
    atr = float(latest["ATR"])
    divergence = (current_price - sma25) / sma25 * 100

    plan = evaluate_swing_signal(current_price, sma25, sma75, rsi, adx, plus_di, minus_di, atr)

    header = (
        f"🔔 **【日経レバ(1570) 昼休みスイング戦略速報】**\n"
        f"前場引け株価: **{int(round(current_price)):,}円**\n"
        f"【テクニカル環境】\n"
        f"・RSI(14): {rsi:.1f} / ADX(14): {adx:.1f} / ATR(14): {int(round(atr)):,}円\n"
        f"・25日線: {int(round(sma25)):,}円（乖離 {divergence:+.1f}%） / 75日線: {int(round(sma75)):,}円\n\n"
    )

    if plan["is_buy"]:
        reason_text = "\n".join([f"・{r}" for r in plan["reasons"]])
        body = (
            f"🟢 **【買いエントリー検討（スイング）】**\n"
            f"{reason_text}\n\n"
            f"🎯 **後場からのIFD-OCO注文プラン（数日保有前提）**\n"
            f"・買い指値（押し目待ち）: **{plan['buy_limit']:,}円**\n"
            f"・損切り逆指値: **{plan['stop_loss']:,}円** ({plan['sl_pct']:+.1f}%)\n"
            f"・利確目標指値: **{plan['take_profit']:,}円** ({plan['tp_pct']:+.1f}%)"
        )
    else:
        reason_text = "\n".join([f"・{r}" for r in plan["reasons"]])
        body = (
            f"⏸️ **【本日は見送り（ノートレード推奨）】**\n"
            f"エントリー条件を満たしていないため新規買いは見送ります。\n"
            f"【見送り根拠】\n"
            f"{reason_text}"
        )

    send_discord(header + body)


def job_result():
    """15:35用：後場約定結果＆直近スイング追跡レポート"""
    df = fetch_daily_with_indicators()
    latest = df.iloc[-1]
    intraday = get_1130_and_afternoon_stats()

    if intraday and intraday["has_afternoon"]:
        lunch_price = intraday["lunch_price"]
        pm_low = intraday["pm_low"]
        pm_high = intraday["pm_high"]
        pm_close = intraday["pm_close"]
        date_str = intraday["date"]
    else:
        lunch_price = float(latest["Open"])
        pm_low = float(latest["Low"])
        pm_high = float(latest["High"])
        pm_close = float(latest["Close"])
        date_str = df.index[-1].strftime("%Y/%m/%d")

    sma25 = float(latest["SMA25"])
    sma75 = float(latest["SMA75"]) if not pd.isna(latest["SMA75"]) else 0.0
    rsi = float(latest["RSI"])
    adx = float(latest["ADX"])
    plus_di = float(latest["PLUS_DI"])
    minus_di = float(latest["MINUS_DI"])
    atr = float(latest["ATR"])

    plan = evaluate_swing_signal(lunch_price, sma25, sma75, rsi, adx, plus_di, minus_di, atr)

    msg = (
        f"📊 **【日経レバ(1570) 大引けスイング結果 ({date_str})】**\n"
        f"11:30基準値: {int(round(lunch_price)):,}円 → 大引け終値: **{int(round(pm_close)):,}円**\n"
        f"後場レンジ: 安値 {int(round(pm_low)):,}円 〜 高値 {int(round(pm_high)):,}円\n\n"
    )

    if not plan["is_buy"]:
        msg += (
            f"⏸️ **本日判定：見送り（ノートレード）**\n"
            f"環境条件を満たさなかったため、新規エントリーは行っていません。"
        )
    else:
        buy_limit = plan["buy_limit"]
        if pm_low <= buy_limit:
            pnl_pct = (pm_close - buy_limit) / buy_limit * 100
            if pm_low <= plan["stop_loss"]:
                msg += (
                    f"🔴 **新規約定 ➔ 即日損切り（{plan['sl_pct']:+.1f}%）**\n"
                    f"指値 {buy_limit:,}円 で約定後、後場中に損切りライン（{plan['stop_loss']:,}円）へ到達しました。"
                )
            elif pm_high >= plan["take_profit"]:
                msg += (
                    f"🟢 **新規約定 ➔ 即日利確達成（{plan['tp_pct']:+.1f}%）**\n"
                    f"指値 {buy_limit:,}円 で約定後、利確目標（{plan['take_profit']:,}円）へ到達しました。"
                )
            else:
                msg += (
                    f"🔵 **新規約定 ➔ スイング持ち越し中**\n"
                    f"・約定価格: **{buy_limit:,}円**（現在含み損益: **{pnl_pct:+.2f}%**）\n"
                    f"・継続中OCO: 利確 {plan['take_profit']:,}円 / 損切 {plan['stop_loss']:,}円"
                )
        else:
            msg += (
                f"⚪ **見送り・未約定（押し目待ち不成立）**\n"
                f"買い指値（{buy_limit:,}円）まで下がらず、後場最安値は {int(round(pm_low)):,}円 でした。"
            )

    # 直近5営業日以内の過去シグナル追跡（スイング検証）
    tracking_lines = []
    lookback = min(6, len(df) - 1)
    for i in range(lookback, 1, -1):
        row = df.iloc[-i]
        if pd.isna(row["SMA25"]) or pd.isna(row["ADX"]) or pd.isna(row["ATR"]):
            continue
        p_plan = evaluate_swing_signal(
            float(row["Open"]),
            float(row["SMA25"]),
            float(row["SMA75"]) if not pd.isna(row["SMA75"]) else 0.0,
            float(row["RSI"]),
            float(row["ADX"]),
            float(row["PLUS_DI"]),
            float(row["MINUS_DI"]),
            float(row["ATR"]),
        )
        if not p_plan["is_buy"]:
            continue
        # 翌日以降の日足で利確/損切り到達を判定
        future_df = df.iloc[-i + 1 :]
        if future_df.empty or float(row["Low"]) > p_plan["buy_limit"]:
            continue
        entry_date = df.index[-i].strftime("%m/%d")
        status = f"保有中（{((pm_close - p_plan['buy_limit']) / p_plan['buy_limit'] * 100):+.1f}%）"
        for _, f_row in future_df.iterrows():
            if float(f_row["Low"]) <= p_plan["stop_loss"]:
                status = f"損切り済（{p_plan['sl_pct']:+.1f}%）"
                break
            if float(f_row["High"]) >= p_plan["take_profit"]:
                status = f"利確済（{p_plan['tp_pct']:+.1f}%）"
                break
        tracking_lines.append(f"・{entry_date}約定({p_plan['buy_limit']:,}円): {status}")

    if tracking_lines:
        msg += "\n\n📈 **直近スイングポジション追跡**\n" + "\n".join(tracking_lines[-3:])

    send_discord(msg)


if __name__ == "__main__":
    jst = zoneinfo.ZoneInfo("Asia/Tokyo")
    now_hour = datetime.now(jst).hour

    if now_hour >= 15:
        job_result()
    else:
        job_lunch()