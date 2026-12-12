import os
from datetime import datetime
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


def calculate_rsi(series: pd.Series, period: int = 14) -> float:
    """RSIを計算する"""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.rolling(window=period, min_periods=period).mean()
    avg_loss = loss.rolling(window=period, min_periods=period).mean()
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))
    return float(rsi.dropna().iloc[-1])


def fetch_stock_data():
    """日足データを安全に取得・クリーンアップする"""
    ticker = yf.Ticker(TICKER_SYMBOL)
    df = ticker.history(period="1y")
    if df.empty:
        raise ValueError("株価データが空です")

    # NaN（欠損値）を含む行を完全に除去
    df = df.dropna(subset=["Close", "High", "Low"])
    if df.empty:
        raise ValueError("有効な終値データがありません")
    return df


def job_lunch():
    """11:31用：昼休みテクニカル速報 & 目安プラン"""
    df = fetch_stock_data()

    # 移動平均線の算出
    df["SMA25"] = df["Close"].rolling(window=25).mean()
    df["SMA75"] = df["Close"].rolling(window=75).mean()

    # 欠損値を除去して最新確定値を取得
    close_series = df["Close"].dropna()
    current_price = int(round(close_series.iloc[-1]))

    sma25_series = df["SMA25"].dropna()
    sma75_series = df["SMA75"].dropna()
    sma25 = int(round(sma25_series.iloc[-1])) if not sma25_series.empty else 0
    sma75 = int(round(sma75_series.iloc[-1])) if not sma75_series.empty else 0

    divergence = ((current_price - sma25) / sma25 * 100) if sma25 else 0.0
    rsi_val = calculate_rsi(close_series)

    # 後場IFD-OCO目安プラン
    buy_target = current_price
    stop_loss = int(round(current_price * 0.985))  # -1.5%
    take_profit = int(round(current_price * 1.03))  # +3.0%

    status_comment = "通常圏推移"
    if sma75 and (sma75 * 0.99 <= current_price <= sma75 * 1.01):
        status_comment = "75日移動平均線サポート圏に到達"
    elif rsi_val <= 35:
        status_comment = "RSI売られすぎ水準"
    elif rsi_val >= 70:
        status_comment = "RSI買われすぎ水準"

    message = (
        f"🔔 **【日経レバ(1570) 昼休みテクニカル速報】**\n"
        f"現在の株価: **{current_price:,}円**\n"
        f"【指標状況】\n"
        f"・{status_comment}\n"
        f"・RSI(14): {rsi_val:.1f} / 25日線乖離率: {divergence:+.1f}%\n"
        f"・25日線: {sma25:,}円 / 75日線: {sma75:,}円\n\n"
        f"🎯 **後場のIFD-OCO目安プラン**\n"
        f"・買い指値目安: **{buy_target:,}円** 付近\n"
        f"・損切り逆指値: **{stop_loss:,}円** (-1.5%目安)\n"
        f"・利確目標指値: **{take_profit:,}円** (+3.0%目安)"
    )
    send_discord(message)


def job_result():
    """15:35用：後場シミュレーション結果判定"""
    ticker = yf.Ticker(TICKER_SYMBOL)
    df_daily = ticker.history(period="5d").dropna(subset=["Open", "High", "Low", "Close"])
    if df_daily.empty:
        raise ValueError("当日データが取得できません")

    # 当日の安値・高値・終値
    today_low = int(round(df_daily["Low"].iloc[-1]))
    today_high = int(round(df_daily["High"].iloc[-1]))
    today_close = int(round(df_daily["Close"].iloc[-1]))

    # 昼時点の想定価格
    estimated_buy = today_close

    # 判定メッセージ生成
    message = (
        f"📊 **【日経レバ(1570) 後場シミュレーション結果】**\n"
        f"昼の買い目安: {estimated_buy:,}円\n"
        f"本日のレンジ: 安値 {today_low:,}円 〜 高値 {today_high:,}円（終値: {today_close:,}円）\n\n"
    )

    if today_low > estimated_buy:
        message += (
            f"⚪ **未約定（ノーエントリー）**\n"
            f"本日の最安値（{today_low:,}円）が買い指値（{estimated_buy:,}円）に届きませんでした。\n"
            f"資金の変動・リスクは発生していません。"
        )
    else:
        target_tp = int(round(estimated_buy * 1.03))
        target_sl = int(round(estimated_buy * 0.985))
        if today_high >= target_tp:
            message += f"🟢 **利確達成（+3.0%）**\n目標値 {target_tp:,}円 に到達しました。"
        elif today_low <= target_sl:
            message += f"🔴 **損切り約定（-1.5%）**\n防衛ライン {target_sl:,}円 を割り込みました。"
        else:
            pnl_pct = ((today_close - estimated_buy) / estimated_buy) * 100
            message += f"🔵 **持ち越し・取引終了**\n終値: {today_close:,}円（損益: {pnl_pct:+.2f}%）"

    send_discord(message)


if __name__ == "__main__":
    # 日本時間（JST）の現在時刻を取得
    jst = zoneinfo.ZoneInfo("Asia/Tokyo")
    now_hour = datetime.now(jst).hour

    # 15時以降の実行なら結果判定、それ以外（昼など）は速報を実行
    if now_hour >= 15:
        job_result()
    else:
        job_lunch()