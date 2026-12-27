#!/usr/bin/env python3
"""
Delta Exchange India — ETH Quant v8.3 Pro Bot + Free Telegram Phone Alerts
==========================================================================
1-to-1 Python replica of the champion TradingView `ETH Quant v8.3 Pro` strategy:
  • 4-Hour (4H) 50-EMA Macro Filter (non-repainting closed 4H bar)
  • Dual Champion Engines: Short v8 (Cross/Pullback) + Long BRK (20-bar/Swing/W-R1 Breakout); Long v8 OFF
  • 30m Engine: EMA 9, DEMA 30, MA 50 + RSI-10/EMA-50 Pullback (ADX >= 25)
  • Regime Guards: ADX(14) >= 22 + ATR Volatility Regime (>= 0.85x 50-ATR avg)
  • Over-Extension Guard (blocks chasing stretched candles)
  • Weekly Traditional Pivots (P, R1, R2, S1, S2) + Optional Swing S&R Guard
  • 1% Fixed-Risk ATR Position Sizing (capped at 3x leverage)
  • 50% Partial TP1 (2.5x ATR) + Auto Breakeven Shift + Trailing ATR SL (2.8x)
  • Post-Loss Cooldown (4 bars = 2 hours on 30m)
  • FREE Real-Time Telegram Alerts (works in DRY_RUN=true WITHOUT Delta API keys!)

Quick Start (Windows 8.1 / Mac / Linux):
  1. Create a Telegram bot via @BotFather -> get TELEGRAM_BOT_TOKEN
     Get your Chat ID via @userinfobot -> get TELEGRAM_CHAT_ID
  2. Create a `.env` file in the same folder:
       DELTA_ENV=live
       DRY_RUN=true
       TELEGRAM_BOT_TOKEN=123456:ABC-your-bot-token
       TELEGRAM_CHAT_ID=123456789
       ACCOUNT_EQUITY_USD=10000
       # Optional (only needed when DRY_RUN=false for auto-trading):
       DELTA_API_KEY=
       DELTA_API_SECRET=
  3. Test Telegram right now:
       python delta_eth_quant_v8_bot.py --test-telegram
  4. Run one live 30m check:
       python delta_eth_quant_v8_bot.py --once
  5. Run 24/7 (or double-click run_eth_v8_bot.bat):
       python delta_eth_quant_v8_bot.py
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv

load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30))

BASE_URLS = {
    "testnet": "https://cdn-ind.testnet.deltaex.org",
    "live": "https://api.india.delta.exchange",
}


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Config:
    # Mode & Exchange
    # Note: In DRY_RUN=true (Alert-Only Mode), DELTA_ENV=live uses Delta India's
    # PUBLIC candle feed (zero API keys needed!) so alerts match your live chart.
    env: str = os.getenv("DELTA_ENV", "live").strip().lower()
    dry_run: bool = _env_bool("DRY_RUN", True)
    api_key: str = os.getenv("DELTA_API_KEY", "").strip()
    api_secret: str = os.getenv("DELTA_API_SECRET", "").strip()
    symbol: str = os.getenv("SYMBOL", "ETHUSD").strip().upper()
    account_equity_usd: float = float(os.getenv("ACCOUNT_EQUITY_USD", "10000"))
    contract_value_eth: float = float(os.getenv("CONTRACT_VALUE_ETH", "0.01"))  # Delta India ETHUSD lot

    # Free Telegram Alerts
    tg_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    # 1. Macro Trend & 30m Entry Engine (v8.3 Pro Champion Defaults)
    use_macro: bool = _env_bool("USE_MACRO", True)
    macro_tf: str = os.getenv("MACRO_TF", "4h").strip().lower() # 4H 50-EMA Macro (v8.3 Pro)
    macro_len: int = int(os.getenv("MACRO_LEN", "50"))          # 4H 50-EMA
    ema9_len: int = int(os.getenv("EMA9_LEN", "9"))
    dema30_len: int = int(os.getenv("DEMA30_LEN", "30"))
    sma50_len: int = int(os.getenv("SMA50_LEN", "50"))
    use_pullback: bool = _env_bool("USE_PULLBACK", True)
    rsi10_len: int = int(os.getenv("RSI10_LEN", "10"))
    rsi_ma_len: int = int(os.getenv("RSI_MA_LEN", "50"))
    pb_adx_min: float = float(os.getenv("PB_ADX_MIN", "25.0"))
    use_long_v8: bool = _env_bool("USE_LONG_V8", False)         # OFF in v8.3 Pro (cuts -$438 drag)
    use_long_brk: bool = _env_bool("USE_LONG_BRK", True)        # ON in v8.3 Pro (+$576 edge)
    brk_len: int = int(os.getenv("BRK_LEN", "20"))

    # 2. Regime & Anti-Chase Guards
    use_adx: bool = _env_bool("USE_ADX", True)
    adx_len: int = int(os.getenv("ADX_LEN", "14"))
    adx_min: float = float(os.getenv("ADX_MIN", "22.0"))
    use_vol_reg: bool = _env_bool("USE_VOL_REG", True)
    vol_reg_mul: float = float(os.getenv("VOL_REG_MUL", "0.85"))
    use_anti_chase: bool = _env_bool("USE_ANTI_CHASE", True)
    max_dist_atr: float = float(os.getenv("MAX_DIST_ATR", "1.8"))
    max_bar_atr: float = float(os.getenv("MAX_BAR_ATR", "2.2"))

    # 3. Support & Resistance (Weekly Traditional Pivots + Optional Swing)
    sr_mode: str = os.getenv("SR_MODE", "Both").strip()
    use_sr_filter: bool = _env_bool("USE_SR_FILTER", True)
    sr_buf_atr: float = float(os.getenv("SR_BUF_ATR", "0.5"))
    piv_left: int = int(os.getenv("PIV_LEFT", "10"))
    piv_right: int = int(os.getenv("PIV_RIGHT", "10"))

    # 4. Risk, 50% TP1 + Breakeven & Trailing Stop
    enable_shorts: bool = _env_bool("ENABLE_SHORTS", True)
    exit_on_cross: bool = _env_bool("EXIT_ON_CROSS", False)
    risk_pct: float = float(os.getenv("RISK_PCT", "1.0"))
    max_lev: float = float(os.getenv("MAX_LEV", "3.0"))
    atr_len: int = int(os.getenv("ATR_LEN", "14"))
    sl_mult: float = float(os.getenv("SL_MULT", "2.8"))
    use_trail: bool = _env_bool("USE_TRAIL", True)
    use_tp1: bool = _env_bool("USE_TP1", True)
    tp1_mult: float = float(os.getenv("TP1_MULT", "2.5"))
    tp1_pct: float = float(os.getenv("TP1_PCT", "50.0"))
    be_buf_pct: float = float(os.getenv("BE_BUF_PCT", "0.15"))
    use_tp2: bool = _env_bool("USE_TP2", False)
    tp2_mult: float = float(os.getenv("TP2_MULT", "6.0"))
    use_cooldown: bool = _env_bool("USE_COOLDOWN", True)
    cooldown_bars: int = int(os.getenv("COOLDOWN_BARS", "4"))

    # Mode 3 Single-Sided S&R Alerts + Firestore Sync
    enable_sr_alerts: bool = _env_bool("ENABLE_SR_ALERTS", True)
    sr_zone_atr: float = float(os.getenv("SR_ZONE_ATR", "0.35"))
    sr_reset_atr: float = float(os.getenv("SR_RESET_ATR", "0.8"))
    firebase_project_id: str = os.getenv("FIREBASE_PROJECT_ID", "eth-quant-v8").strip()

    # Files (Mode 3 Clean Focus: 30m pulse OFF by default so only S&R + Entry alerts buzz!)
    state_file: Path = Path(os.getenv("STATE_FILE", "eth_quant_v8_state.json"))
    send_30m_pulse: bool = os.getenv("SEND_30M_PULSE", "false").lower() == "true"
    send_4h_pulse: bool = os.getenv("SEND_4H_PULSE", "true").lower() == "true"
    log_file: Path = Path(os.getenv("LOG_FILE", "eth_quant_v8.log"))

    @property
    def base_url(self) -> str:
        if self.env not in BASE_URLS:
            raise ValueError(f"DELTA_ENV must be 'testnet' or 'live', got: {self.env}")
        return BASE_URLS[self.env]


def setup_logging(log_file: Path) -> logging.Logger:
    logger = logging.getLogger("eth_quant_v8")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s")
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(sh)
        logger.addHandler(fh)
    return logger


# =============================================================================
# FREE TELEGRAM NOTIFIER
# =============================================================================

class TelegramNotifier:
    def __init__(self, token: str, chat_id: str, logger: logging.Logger) -> None:
        self.token = token
        self.chat_id = chat_id
        self.logger = logger

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, text: str) -> bool:
        if not self.enabled:
            self.logger.warning("Telegram not configured (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env).")
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        try:
            resp = requests.post(
                url,
                json={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"},
                timeout=12,
            )
            if not resp.ok:
                self.logger.error("Telegram API error [%s]: %s", resp.status_code, resp.text)
                return False
            return True
        except Exception as exc:
            self.logger.error("Telegram send failed: %s", exc)
            return False


# =============================================================================
# INDICATOR ENGINE (EXACT MATCH WITH ETH QUANT v8 PINE SCRIPT)
# =============================================================================

def ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False).mean()


def rma(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(alpha=1.0 / length, adjust=False).mean()


def dema(series: pd.Series, length: int) -> pd.Series:
    e1 = ema(series, length)
    e2 = ema(e1, length)
    return 2.0 * e1 - e2


def compute_rsi(close: pd.Series, length: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = rma(gain, length)
    avg_loss = rma(loss, length).replace(0, np.nan)
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def compute_atr(df: pd.DataFrame, length: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return rma(tr, length)


def compute_adx(df: pd.DataFrame, length: int = 14) -> pd.Series:
    up_move = df["high"].diff()
    down_move = -df["low"].diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index)
    tr_rma = compute_atr(df, length).replace(0, np.nan)
    plus_di = 100.0 * rma(plus_dm, length) / tr_rma
    minus_di = 100.0 * rma(minus_dm, length) / tr_rma
    di_sum = (plus_di + minus_di).replace(0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / di_sum
    return rma(dx, length)


def last_confirmed_pivots(df: pd.DataFrame, left: int, right: int) -> tuple[Optional[float], Optional[float]]:
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    last_res: Optional[float] = None
    last_sup: Optional[float] = None
    n = len(df)
    for i in range(left, n - right):
        win_h = highs[i - left : i + right + 1]
        win_l = lows[i - left : i + right + 1]
        if highs[i] == np.max(win_h):
            last_res = float(highs[i])
        if lows[i] == np.min(win_l):
            last_sup = float(lows[i])
    return last_res, last_sup


def evaluate_v8_signals(
    df_30m: pd.DataFrame,
    df_4h: pd.DataFrame,
    df_1d: pd.DataFrame,
    df_1w: pd.DataFrame,
    cfg: Config,
) -> dict[str, Any]:
    df = df_30m.copy()
    df["ema9"] = ema(df["close"], cfg.ema9_len)
    df["dema30"] = dema(df["close"], cfg.dema30_len)
    df["sma50"] = df["close"].rolling(cfg.sma50_len).mean()
    df["rsi10"] = compute_rsi(df["close"], cfg.rsi10_len)
    df["rsi10_ema"] = ema(df["rsi10"], cfg.rsi_ma_len)
    df["atr"] = compute_atr(df, cfg.atr_len)
    df["atr_avg50"] = df["atr"].rolling(50).mean()
    df["adx"] = compute_adx(df, cfg.adx_len)

    d1 = df_1d.copy()
    mac_df = df_4h.copy() if (cfg.macro_tf == "4h" and len(df_4h) >= cfg.macro_len) else d1.copy()
    mac_df["macro_ema"] = ema(mac_df["close"], cfg.macro_len)
    mac_close = float(mac_df.iloc[-1]["close"])
    mac_ema = float(mac_df.iloc[-1]["macro_ema"])

    # Weekly Traditional Pivots from last confirmed closed weekly bar
    w_last = df_1w.iloc[-1]
    p_h, p_l, p_c = float(w_last["high"]), float(w_last["low"]), float(w_last["close"])
    piv_p = (p_h + p_l + p_c) / 3.0
    piv_r1 = 2.0 * piv_p - p_l
    piv_s1 = 2.0 * piv_p - p_h
    piv_r2 = piv_p + (p_h - p_l)
    piv_s2 = piv_p - (p_h - p_l)

    last_res, last_sup = last_confirmed_pivots(df, cfg.piv_left, cfg.piv_right)

    curr = df.iloc[-1]
    prev = df.iloc[-2]
    close = float(curr["close"])
    high = float(curr["high"])
    low = float(curr["low"])
    atr_val = float(curr["atr"])
    adx_val = float(curr["adx"])
    atr_avg50 = float(curr["atr_avg50"]) if pd.notna(curr["atr_avg50"]) else atr_val

    show_piv = cfg.sr_mode in {"Traditional Pivots", "Both"}
    show_swg = cfg.sr_mode in {"Swing S&R Zones", "Both"}

    near_r1 = piv_r1 >= close and (piv_r1 - close) < atr_val * cfg.sr_buf_atr
    near_r2 = piv_r2 >= close and (piv_r2 - close) < atr_val * cfg.sr_buf_atr
    near_s1 = piv_s1 <= close and (close - piv_s1) < atr_val * cfg.sr_buf_atr
    near_s2 = piv_s2 <= close and (close - piv_s2) < atr_val * cfg.sr_buf_atr

    piv_long_ok = (not cfg.use_sr_filter) or (not show_piv) or (not near_r1 and not near_r2)
    piv_short_ok = (not cfg.use_sr_filter) or (not show_piv) or (not near_s1 and not near_s2)
    swg_long_ok = (
        (not cfg.use_sr_filter)
        or (not show_swg)
        or (last_res is None)
        or (close > last_res)
        or ((last_res - close) >= atr_val * cfg.sr_buf_atr)
    )
    swg_short_ok = (
        (not cfg.use_sr_filter)
        or (not show_swg)
        or (last_sup is None)
        or (close < last_sup)
        or ((close - last_sup) >= atr_val * cfg.sr_buf_atr)
    )

    pd_high = float(d1.iloc[-1]["high"])
    pd_low = float(d1.iloc[-1]["low"])

    mac_bull = (not cfg.use_macro) or (mac_close > mac_ema)
    mac_bear = (not cfg.use_macro) or (mac_close < mac_ema)
    adx_ok = (not cfg.use_adx) or (adx_val >= cfg.adx_min)
    vol_ok = (not cfg.use_vol_reg) or (atr_val >= atr_avg50 * cfg.vol_reg_mul)
    chase_ok = (not cfg.use_anti_chase) or (
        abs(close - float(curr["dema30"])) <= atr_val * cfg.max_dist_atr
        and (high - low) <= atr_val * cfg.max_bar_atr
    )
    brk_chase_ok = (not cfg.use_anti_chase) or (
        abs(close - float(curr["dema30"])) <= atr_val * (cfg.max_dist_atr * 1.45)
        and (high - low) <= atr_val * (cfg.max_bar_atr * 1.4)
    )

    x_up = bool(prev["ema9"] <= prev["dema30"] and curr["ema9"] > curr["dema30"])
    x_dn = bool(prev["ema9"] >= prev["dema30"] and curr["ema9"] < curr["dema30"])
    r_up = bool(prev["rsi10"] <= prev["rsi10_ema"] and curr["rsi10"] > curr["rsi10_ema"])
    r_dn = bool(prev["rsi10"] >= prev["rsi10_ema"] and curr["rsi10"] < curr["rsi10_ema"])

    # v8.3 Pro Long Breakout Engine (20-bar Donchian High / Swing Res / Weekly R1)
    prev_close = float(prev["close"])
    donch_hi = float(df["high"].iloc[-cfg.brk_len - 1 : -1].max()) if len(df) > cfg.brk_len + 2 else high
    prev_donch_hi = float(df["high"].iloc[-cfg.brk_len - 2 : -2].max()) if len(df) > cfg.brk_len + 3 else donch_hi
    x_donch_up = bool(prev_close <= prev_donch_hi and close > donch_hi)
    x_res_up = bool(last_res is not None and prev_close <= last_res and close > last_res)
    x_r1_up = bool(prev_close <= piv_r1 and close > piv_r1)
    long_brk = bool(
        cfg.use_long_brk
        and float(curr["ema9"]) > float(curr["dema30"])
        and close > float(curr["sma50"])
        and (x_donch_up or x_res_up or x_r1_up)
    )

    # Nearest Major Resistance above & Support below (for 30m Telegram HUD)
    res_candidates = [("W-R2", piv_r2), ("W-R1", piv_r1), ("W-P", piv_p), ("PDH", pd_high)]
    sup_candidates = [("W-S2", piv_s2), ("W-S1", piv_s1), ("W-P", piv_p), ("PDL", pd_low)]
    if last_res is not None:
        res_candidates.append(("Swing", float(last_res)))
    if last_sup is not None:
        sup_candidates.append(("Swing", float(last_sup)))
    above = [(tag, val) for tag, val in res_candidates if val > close]
    below = [(tag, val) for tag, val in sup_candidates if val < close]
    near_res_tag, near_res = min(above, key=lambda x: x[1]) if above else ("—", 0.0)
    near_sup_tag, near_sup = max(below, key=lambda x: x[1]) if below else ("—", 0.0)

    # Single-Sided S&R Touch Detection (strictly Resistance OR Support, never both)
    sr_tol = atr_val * cfg.sr_zone_atr
    res_hits = []
    for tag, lvl in [("W-R2", piv_r2), ("W-R1", piv_r1), ("PDH", pd_high)] + ([("Swing Res", float(last_res))] if last_res is not None else []) + ([("W-P", piv_p)] if piv_p > prev_close else []):
        if lvl >= prev_close - sr_tol and high >= lvl - sr_tol:
            res_hits.append((abs(close - lvl), tag, lvl))
    sup_hits = []
    for tag, lvl in [("W-S2", piv_s2), ("W-S1", piv_s1), ("PDL", pd_low)] + ([("Swing Sup", float(last_sup))] if last_sup is not None else []) + ([("W-P", piv_p)] if piv_p < prev_close else []):
        if lvl <= prev_close + sr_tol and low <= lvl + sr_tol:
            sup_hits.append((abs(close - lvl), tag, lvl))
    best_res = min(res_hits, key=lambda x: x[0]) if res_hits else None
    best_sup = min(sup_hits, key=lambda x: x[0]) if sup_hits else None
    sr_alert: Optional[dict[str, Any]] = None
    if best_res is not None and (best_sup is None or best_res[0] <= best_sup[0]):
        _, r_tag, r_lvl = best_res
        reaction = "Breakout Above" if close > r_lvl else ("Rejection" if high >= r_lvl else "Zone Touch")
        sr_alert = {"side": "RESISTANCE", "tag": r_tag, "level": round(r_lvl, 2), "reaction": reaction}
    elif best_sup is not None:
        _, s_tag, s_lvl = best_sup
        reaction = "Breakdown Below" if close < s_lvl else ("Bounce" if low <= s_lvl else "Zone Touch")
        sr_alert = {"side": "SUPPORT", "tag": s_tag, "level": round(s_lvl, 2), "reaction": reaction}

    l_trig = x_up or (cfg.use_pullback and adx_val >= cfg.pb_adx_min and curr["ema9"] > curr["dema30"] and r_up)
    s_trig = x_dn or (cfg.use_pullback and adx_val >= cfg.pb_adx_min and curr["ema9"] < curr["dema30"] and r_dn)

    # 1% Fixed-Risk Position Sizing
    stop_dist = atr_val * cfg.sl_mult
    risk_cash = cfg.account_equity_usd * (cfg.risk_pct / 100.0)
    raw_eth = (risk_cash / stop_dist) if stop_dist > 0 else 0.0
    max_eth = (cfg.account_equity_usd * cfg.max_lev) / close if close > 0 else 0.0
    qty_eth = min(raw_eth, max_eth)
    contracts = max(1, int(round(qty_eth / cfg.contract_value_eth))) if qty_eth > 0 else 0

    return {
        "candle_time": int(curr["time"]),
        "close": close,
        "high": high,
        "low": low,
        "ema9": float(curr["ema9"]),
        "dema30": float(curr["dema30"]),
        "sma50": float(curr["sma50"]),
        "atr": atr_val,
        "adx": adx_val,
        "mac_bull": mac_bull,
        "mac_bear": mac_bear,
        "mac_ema": mac_ema,
        "piv_p": piv_p,
        "piv_r1": piv_r1,
        "piv_s1": piv_s1,
        "adx_ok": adx_ok,
        "vol_ok": vol_ok,
        "chase_ok": chase_ok,
        "brk_chase_ok": brk_chase_ok,
        "long_brk": long_brk,
        "near_res_tag": near_res_tag,
        "near_res": near_res,
        "near_sup_tag": near_sup_tag,
        "near_sup": near_sup,
        "sr_alert": sr_alert,
        "x_up": x_up,
        "x_dn": x_dn,
        "l_trig": bool(l_trig),
        "s_trig": bool(s_trig),
        "sr_long_ok": bool(piv_long_ok and swg_long_ok),
        "sr_short_ok": bool(piv_short_ok and swg_short_ok),
        "qty_eth": round(qty_eth, 3),
        "contracts": contracts,
    }


# =============================================================================
# DELTA EXCHANGE INDIA REST CLIENT
# =============================================================================

class DeltaClient:
    def __init__(self, cfg: Config, logger: logging.Logger) -> None:
        self.cfg = cfg
        self.logger = logger
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "delta-eth-quant-v8/1.0"})

    def _sign(self, method: str, path: str, query_string: str = "", payload: str = "") -> dict[str, str]:
        if not self.cfg.api_key or not self.cfg.api_secret:
            raise RuntimeError("DELTA_API_KEY and DELTA_API_SECRET are required when DRY_RUN=false.")
        ts = str(int(time.time()))
        sig_data = method.upper() + ts + path + query_string + payload
        sig = hmac.new(self.cfg.api_secret.encode("utf-8"), sig_data.encode("utf-8"), hashlib.sha256).hexdigest()
        return {
            "api-key": self.cfg.api_key,
            "timestamp": ts,
            "signature": sig,
            "Content-Type": "application/json",
        }

    def _req(
        self,
        method: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
        auth: bool = False,
    ) -> dict[str, Any]:
        qs = f"?{urlencode(params)}" if params else ""
        payload = json.dumps(body, separators=(",", ":")) if body is not None else ""
        url = f"{self.cfg.base_url}{path}{qs}"
        headers = self._sign(method, path, qs, payload) if auth else {"Content-Type": "application/json"}
        resp = self.session.request(method.upper(), url, headers=headers, data=payload or None, timeout=15)
        data = resp.json()
        if not resp.ok or not data.get("success", True):
            raise RuntimeError(f"Delta API error [{resp.status_code}] {path}: {data}")
        return data

    def get_product_id(self, symbol: str) -> int:
        data = self._req("GET", f"/v2/products/{symbol}", auth=False)
        return int(data["result"]["id"])

    def fetch_closed_candles(self, symbol: str, resolution: str, limit: int) -> pd.DataFrame:
        step = {"30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}[resolution]
        now_sec = int(time.time())
        last_closed_end = (now_sec // step) * step
        start_sec = last_closed_end - (limit + 2) * step
        data = self._req(
            "GET",
            "/v2/history/candles",
            params={"resolution": resolution, "symbol": symbol, "start": start_sec, "end": last_closed_end},
            auth=False,
        )
        rows = data.get("result", [])
        if not rows:
            raise RuntimeError(f"No candles returned for {symbol} ({resolution})")
        df = pd.DataFrame(rows)
        for col in ("open", "high", "low", "close", "volume"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["time"] = pd.to_numeric(df["time"], errors="coerce").astype("int64")
        df = df.sort_values("time").drop_duplicates(subset=["time"]).reset_index(drop=True)
        return df[df["time"] < last_closed_end].reset_index(drop=True)

    def cancel_all_orders(self, product_id: int) -> None:
        self._req("DELETE", "/v2/orders/all", body={"product_id": product_id}, auth=True)

    def place_market_order(self, product_id: int, side: str, size: int, reduce_only: bool = False) -> dict[str, Any]:
        return self._req(
            "POST",
            "/v2/orders",
            body={
                "product_id": product_id,
                "size": size,
                "side": side,
                "order_type": "market_order",
                "reduce_only": reduce_only,
            },
            auth=True,
        )

    def place_trigger_order(
        self, product_id: int, side: str, size: int, stop_price: float, stop_order_type: str
    ) -> dict[str, Any]:
        return self._req(
            "POST",
            "/v2/orders",
            body={
                "product_id": product_id,
                "size": size,
                "side": side,
                "order_type": "market_order",
                "stop_order_type": stop_order_type,
                "stop_price": f"{stop_price:.2f}",
                "reduce_only": True,
            },
            auth=True,
        )


# =============================================================================
# BOT ENGINE + TELEGRAM ALERTS
# =============================================================================

def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "last_processed_candle": 0,
        "position_side": "flat",
        "contracts": 0,
        "entry_price": None,
        "active_sl": None,
        "active_tp1": None,
        "active_tp2": None,
        "tp1_hit": False,
        "last_loss_candle": None,
        "last_sr_key": "",
        "last_sr_level": None,
        "sr_rearmed": True,
        "last_sr_candle": 0,
    }


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


class EthQuantV8Bot:
    def __init__(self, cfg: Config, logger: logging.Logger) -> None:
        self.cfg = cfg
        self.logger = logger
        self.client = DeltaClient(cfg, logger)
        self.tg = TelegramNotifier(cfg.tg_token, cfg.tg_chat_id, logger)
        self.state = load_state(cfg.state_file)
        self.product_id = self.client.get_product_id(cfg.symbol)
        self.logger.info(
            "ETH Quant v8.3 Pro Ready | ENV=%s | DRY_RUN=%s | Symbol=%s (id=%s) | Telegram=%s",
            cfg.env,
            cfg.dry_run,
            cfg.symbol,
            self.product_id,
            "ON" if self.tg.enabled else "OFF",
        )

    def _mode_tag(self) -> str:
        return "ALERT-ONLY (DRY_RUN)" if self.cfg.dry_run else f"LIVE ({self.cfg.env.upper()})"

    def _push_alert_to_firestore(self, doc_id: str, payload: dict[str, Any]) -> None:
        if not self.cfg.firebase_project_id:
            return
        url = f"https://firestore.googleapis.com/v1/projects/{self.cfg.firebase_project_id}/databases/(default)/documents/eth_quant_v8_alerts/{doc_id}"
        fields: dict[str, Any] = {}
        for k, v in payload.items():
            if isinstance(v, bool):
                fields[k] = {"booleanValue": v}
            elif isinstance(v, int):
                fields[k] = {"integerValue": str(v)}
            elif isinstance(v, float):
                fields[k] = {"doubleValue": v}
            elif v is not None:
                fields[k] = {"stringValue": str(v)}
        try:
            requests.patch(url, json={"fields": fields}, timeout=8)
        except Exception as exc:
            self.logger.debug("Firestore alert sync skipped: %s", exc)

    def _sync_orders(self, side: str, total_qty: int, sl: float, tp1: Optional[float], tp1_hit: bool) -> None:
        if self.cfg.dry_run or total_qty <= 0:
            return
        self.client.cancel_all_orders(self.product_id)
        exit_side = "sell" if side == "long" else "buy"
        self.client.place_trigger_order(self.product_id, exit_side, total_qty, sl, "stop_loss_order")
        if tp1 is not None and not tp1_hit:
            tp1_qty = max(1, int(round(total_qty * (self.cfg.tp1_pct / 100.0))))
            self.client.place_trigger_order(self.product_id, exit_side, tp1_qty, tp1, "take_profit_order")

    def _open_position(self, side: str, sig: dict[str, Any]) -> None:
        close = sig["close"]
        atr_val = sig["atr"]
        sl = round(close - atr_val * self.cfg.sl_mult, 2) if side == "long" else round(close + atr_val * self.cfg.sl_mult, 2)
        tp1 = None
        tp2 = None
        if self.cfg.use_tp1:
            tp1 = round(close + atr_val * self.cfg.tp1_mult, 2) if side == "long" else round(close - atr_val * self.cfg.tp1_mult, 2)
        if self.cfg.use_tp2:
            tp2 = round(close + atr_val * self.cfg.tp2_mult, 2) if side == "long" else round(close - atr_val * self.cfg.tp2_mult, 2)

        contracts = sig["contracts"]
        if not self.cfg.dry_run and contracts > 0:
            order_side = "buy" if side == "long" else "sell"
            self.client.place_market_order(self.product_id, order_side, contracts, reduce_only=False)
            self._sync_orders(side, contracts, sl, tp1, False)

        self.state.update(
            {
                "position_side": side,
                "contracts": contracts,
                "entry_price": close,
                "active_sl": sl,
                "active_tp1": tp1,
                "active_tp2": tp2,
                "tp1_hit": False,
            }
        )

        icon = "🟢" if side == "long" else "🔴"
        now_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
        msg = (
            f"{icon} <b>ETH Quant v8.3 Pro — {side.upper()} SIGNAL</b>\n"
            f"Engine: <b>{sig.get('entry_tag', 'v8.3 Pro')}</b> | Mode: <code>{self._mode_tag()}</code>\n"
            f"Time: {now_ist}\n"
            f"Symbol: <b>{self.cfg.symbol} (30m)</b>\n"
            f"Entry Price: <b>${close:,.2f}</b>\n"
            f"1% Risk Size: <b>{sig['qty_eth']} ETH</b> ({contracts} contracts)\n"
            f"Stop Loss (2.8x ATR): <b>${sl:,.2f}</b>\n"
            f"TP1 50% (2.5x ATR): <b>{'$' + f'{tp1:,.2f}' if tp1 else 'OFF'}</b>\n"
            f"Macro 4H EMA50: {'BULL' if sig['mac_bull'] else 'BEAR'} (${sig['mac_ema']:,.2f}) | ADX: {sig['adx']:.1f}"
        )
        self.logger.info("%s OPEN @ %.2f | SL=%.2f | TP1=%s | Qty=%s ETH", side.upper(), close, sl, tp1, sig["qty_eth"])
        self.tg.send(msg)

    def _close_position(self, side: str, close_price: float, candle_time: int, reason: str) -> None:
        entry = self.state.get("entry_price")
        contracts = int(self.state.get("contracts", 0))
        was_loss = False
        pnl_pct = 0.0
        if entry:
            pnl_pct = ((close_price - entry) / entry * 100.0) if side == "long" else ((entry - close_price) / entry * 100.0)
            was_loss = pnl_pct < 0

        if not self.cfg.dry_run and contracts > 0:
            exit_side = "sell" if side == "long" else "buy"
            self.client.cancel_all_orders(self.product_id)
            self.client.place_market_order(self.product_id, exit_side, contracts, reduce_only=True)

        if was_loss:
            self.state["last_loss_candle"] = candle_time

        self.state.update(
            {
                "position_side": "flat",
                "contracts": 0,
                "entry_price": None,
                "active_sl": None,
                "active_tp1": None,
                "active_tp2": None,
                "tp1_hit": False,
            }
        )

        icon = "✅" if pnl_pct >= 0 else "🛑"
        msg = (
            f"{icon} <b>ETH Quant v8.3 Pro — CLOSED {side.upper()}</b>\n"
            f"Reason: {reason}\n"
            f"Exit Price: <b>${close_price:,.2f}</b> (Entry: ${entry:,.2f})\n"
            f"Move: <b>{pnl_pct:+.2f}%</b>"
        )
        self.logger.info("CLOSE %s @ %.2f | reason=%s | move=%+.2f%%", side.upper(), close_price, reason, pnl_pct)
        self.tg.send(msg)

    def run_once(self) -> None:
        df_30m = self.client.fetch_closed_candles(self.cfg.symbol, "30m", 320)
        df_4h = self.client.fetch_closed_candles(self.cfg.symbol, "4h", 120)
        df_1d = self.client.fetch_closed_candles(self.cfg.symbol, "1d", 30)
        df_1w = self.client.fetch_closed_candles(self.cfg.symbol, "1w", 20)
        sig = evaluate_v8_signals(df_30m, df_4h, df_1d, df_1w, self.cfg)

        candle_time = sig["candle_time"]
        if candle_time <= self.state["last_processed_candle"]:
            self.logger.info("30m candle %d already processed; waiting for next close.", candle_time)
            return

        pos_side = self.state["position_side"]
        last_loss = self.state.get("last_loss_candle")
        bars_since_loss = ((candle_time - last_loss) // 1800) if last_loss else 9999
        cool_ok = (not self.cfg.use_cooldown) or (bars_since_loss > self.cfg.cooldown_bars)

        guards = sig["adx_ok"] and sig["vol_ok"] and sig["chase_ok"] and cool_ok
        brk_guards = sig["adx_ok"] and sig["vol_ok"] and sig["brk_chase_ok"] and cool_ok
        enter_long_normal = self.cfg.use_long_v8 and sig["l_trig"] and sig["mac_bull"] and sig["close"] > sig["sma50"] and sig["sr_long_ok"] and guards
        enter_long_brk = sig["long_brk"] and sig["mac_bull"] and brk_guards
        enter_long = enter_long_normal or enter_long_brk
        sig["entry_tag"] = "LONG BREAKOUT (v8.3 BRK)" if (enter_long_brk and not enter_long_normal) else ("SHORT v8 (v8.3 Pro)" if sig["mac_bear"] else "v8.3 Pro")
        enter_short = (
            self.cfg.enable_shorts
            and sig["s_trig"]
            and sig["mac_bear"]
            and sig["close"] < sig["sma50"]
            and sig["sr_short_ok"]
            and guards
        )

        self.logger.info(
            "30m Close=%.2f | EMA9=%.2f DEMA30=%.2f MA50=%.2f | 4H_EMA50=%.2f (%s) | ADX=%.1f ATR=%.2f | Pos=%s",
            sig["close"],
            sig["ema9"],
            sig["dema30"],
            sig["sma50"],
            sig["mac_ema"],
            "BULL" if sig["mac_bull"] else "BEAR",
            sig["adx"],
            sig["atr"],
            pos_side,
        )

        # Manage open position: check TP1 (50% + Breakeven), SL hit, and Trailing SL
        if pos_side != "flat":
            sl = self.state["active_sl"]
            tp1 = self.state["active_tp1"]
            entry = self.state["entry_price"]
            tp1_hit = bool(self.state["tp1_hit"])

            if pos_side == "long":
                if sl is not None and sig["low"] <= sl:
                    self._close_position("long", sl, candle_time, "Trailing/BE Stop Loss Hit")
                    pos_side = "flat"
                else:
                    if self.cfg.use_tp1 and not tp1_hit and tp1 is not None and sig["high"] >= tp1:
                        tp1_hit = True
                        self.state["tp1_hit"] = True
                        be_price = round(entry * (1.0 + self.cfg.be_buf_pct / 100.0), 2)
                        sl = max(sl, be_price) if sl is not None else be_price
                        self.state["active_sl"] = sl
                        rem_contracts = max(1, int(self.state["contracts"] - round(self.state["contracts"] * self.cfg.tp1_pct / 100.0)))
                        self.state["contracts"] = rem_contracts
                        self._sync_orders("long", rem_contracts, sl, None, True)
                        self.tg.send(
                            f"🎯 <b>ETH Quant v8 — LONG TP1 (50%) HIT!</b>\n"
                            f"TP1 Price: <b>${tp1:,.2f}</b>\n"
                            f"Remaining 50% Stop shifted to <b>Breakeven (${sl:,.2f})</b>"
                        )
                    if self.cfg.use_trail and sl is not None:
                        new_sl = round(max(sl, sig["close"] - sig["atr"] * self.cfg.sl_mult), 2)
                        if new_sl > sl:
                            self.state["active_sl"] = new_sl
                            self._sync_orders("long", self.state["contracts"], new_sl, tp1, tp1_hit)
                            self.logger.info("Ratcheted LONG Trailing SL: %.2f -> %.2f", sl, new_sl)
            elif pos_side == "short":
                if sl is not None and sig["high"] >= sl:
                    self._close_position("short", sl, candle_time, "Trailing/BE Stop Loss Hit")
                    pos_side = "flat"
                else:
                    if self.cfg.use_tp1 and not tp1_hit and tp1 is not None and sig["low"] <= tp1:
                        tp1_hit = True
                        self.state["tp1_hit"] = True
                        be_price = round(entry * (1.0 - self.cfg.be_buf_pct / 100.0), 2)
                        sl = min(sl, be_price) if sl is not None else be_price
                        self.state["active_sl"] = sl
                        rem_contracts = max(1, int(self.state["contracts"] - round(self.state["contracts"] * self.cfg.tp1_pct / 100.0)))
                        self.state["contracts"] = rem_contracts
                        self._sync_orders("short", rem_contracts, sl, None, True)
                        self.tg.send(
                            f"🎯 <b>ETH Quant v8 — SHORT TP1 (50%) HIT!</b>\n"
                            f"TP1 Price: <b>${tp1:,.2f}</b>\n"
                            f"Remaining 50% Stop shifted to <b>Breakeven (${sl:,.2f})</b>"
                        )
                    if self.cfg.use_trail and sl is not None:
                        new_sl = round(min(sl, sig["close"] + sig["atr"] * self.cfg.sl_mult), 2)
                        if new_sl < sl:
                            self.state["active_sl"] = new_sl
                            self._sync_orders("short", self.state["contracts"], new_sl, tp1, tp1_hit)
                            self.logger.info("Ratcheted SHORT Trailing SL: %.2f -> %.2f", sl, new_sl)

        # Optional early cross exit (OFF by default in v8)
        if self.cfg.exit_on_cross and pos_side == "long" and sig["x_dn"]:
            self._close_position("long", sig["close"], candle_time, "EMA9/DEMA30 Crossunder")
            pos_side = "flat"
        elif self.cfg.exit_on_cross and pos_side == "short" and sig["x_up"]:
            self._close_position("short", sig["close"], candle_time, "EMA9/DEMA30 Crossover")
            pos_side = "flat"

        # New entries when flat
        if pos_side == "flat":
            if enter_long and sig["contracts"] > 0:
                self._open_position("long", sig)
            elif enter_short and sig["contracts"] > 0:
                self._open_position("short", sig)

        # Mode 3 Single-Sided S&R Touch Alert with Smart Zone-Exit Reset (0.8x ATR re-arm)
        last_sr_level = self.state.get("last_sr_level")
        if last_sr_level is not None and abs(sig["close"] - float(last_sr_level)) >= sig["atr"] * self.cfg.sr_reset_atr:
            self.state["sr_rearmed"] = True
        sr_alert = sig.get("sr_alert")
        if self.cfg.enable_sr_alerts and sr_alert:
            sr_key = f"{sr_alert['side']}:{sr_alert['tag']}"
            if sr_key != self.state.get("last_sr_key", "") or bool(self.state.get("sr_rearmed", True)):
                ist_sr = datetime.fromtimestamp(candle_time + 1800, tz=IST).strftime("%d %b %I:%M %p IST")
                is_res = sr_alert["side"] == "RESISTANCE"
                icon = "🔴" if is_res else "🟢"
                bias_str = "BULL 🟢" if sig["mac_bull"] else "BEAR 🔴"
                title_txt = f"ETH Quant v8.3 Pro — {sr_alert['side']} ALERT ({sr_alert['tag']})"
                self.tg.send(
                    f"{icon} <b>{sr_alert['side']} ALERT — {self.cfg.symbol}</b> ({ist_sr})\n"
                    f"Level: <b>{sr_alert['tag']} (${sr_alert['level']:,.2f})</b>\n"
                    f"Price: <b>${sig['close']:,.2f}</b> (H: ${sig['high']:,.2f} | L: ${sig['low']:,.2f})\n"
                    f"Status: <b>{sr_alert['reaction']}</b> | 4H Macro: <b>{bias_str}</b>"
                )
                self._push_alert_to_firestore(
                    f"sr_{candle_time}",
                    {
                        "type": "SR",
                        "ts": int(candle_time + 1800),
                        "timeLabel": ist_sr,
                        "title": title_txt,
                        "side": sr_alert["side"],
                        "price": float(sig["close"]),
                        "high": float(sig["high"]),
                        "low": float(sig["low"]),
                        "macro": "BULL" if sig["mac_bull"] else "BEAR",
                        "macroVal": float(sig["mac_ema"]),
                        "adx": float(sig["adx"]),
                        "atr": float(sig["atr"]),
                        "srTag": sr_alert["tag"],
                        "srLevel": float(sr_alert["level"]),
                        "srReaction": sr_alert["reaction"],
                    },
                )
                self.state["last_sr_key"] = sr_key
                self.state["last_sr_level"] = float(sr_alert["level"])
                self.state["sr_rearmed"] = False
                self.state["last_sr_candle"] = candle_time

        # 30m Candle-Close Live Price Pulse
        if self.cfg.send_30m_pulse:
            bias_str = "BULL 🟢" if sig["mac_bull"] else "BEAR 🔴"
            fast_ok = (sig["ema9"] > sig["dema30"]) if sig["mac_bull"] else (sig["ema9"] < sig["dema30"])
            struct_ok = (sig["close"] > sig["sma50"]) if sig["mac_bull"] else (sig["close"] < sig["sma50"])
            gates_passed = sum([True, fast_ok, struct_ok, bool(sig["adx_ok"]), bool(sig["vol_ok"]), bool(sig["chase_ok"])])
            ist_str = datetime.fromtimestamp(candle_time + 1800, tz=timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %I:%M %p IST")
            res_line = f"{sig['near_res_tag']} ${sig['near_res']:,.2f}" if sig.get("near_res", 0) > 0 else "—"
            sup_line = f"{sig['near_sup_tag']} ${sig['near_sup']:,.2f}" if sig.get("near_sup", 0) > 0 else "—"
            self.tg.send(
                f"⏱ <b>30m Close — {self.cfg.symbol} (v8.3 Pro)</b> ({ist_str})\n"
                f"Price: <b>${sig['close']:,.2f}</b> (H: ${sig['high']:,.2f} | L: ${sig['low']:,.2f})\n"
                f"4H Macro: <b>{bias_str}</b> (4H EMA50: ${sig['mac_ema']:,.2f})\n"
                f"ADX: <b>{sig['adx']:.1f}</b> | ATR: <b>${sig['atr']:.2f}</b> | Gates: <b>{gates_passed}/6</b>\n"
                f"Major Res: <b>{res_line}</b> | Sup: <b>{sup_line}</b>\n"
                f"Position: <code>{self.state['position_side'].upper()}</code>"
            )

        # 4H Candle-Close Live Price & Structure Summary (once per closed 4H candle)
        if self.cfg.send_4h_pulse:
            try:
                if len(df_4h) >= 50:
                    last_4h = df_4h.iloc[-1]
                    t4h = int(last_4h["time"])
                    if t4h > int(self.state.get("last_4h_candle", 0)):
                        c4h = float(last_4h["close"])
                        h4h = float(last_4h["high"])
                        l4h = float(last_4h["low"])
                        ema13_4h = float(df_4h["close"].ewm(span=13, adjust=False).mean().iloc[-1])
                        ema50_4h = float(df_4h["close"].ewm(span=50, adjust=False).mean().iloc[-1])
                        bias_4h = "BULL 🟢" if c4h > ema50_4h else "BEAR 🔴"
                        ist_4h = datetime.fromtimestamp(t4h + 14400, tz=timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %I:%M %p IST")
                        self.tg.send(
                            f"🕯 <b>4H Candle Close — {self.cfg.symbol} (v8.3 Pro)</b> ({ist_4h})\n"
                            f"4H Close: <b>${c4h:,.2f}</b> (H: ${h4h:,.2f} | L: ${l4h:,.2f})\n"
                            f"4H EMA 13: <b>${ema13_4h:,.2f}</b> | 4H EMA 50: <b>${ema50_4h:,.2f}</b>\n"
                            f"4H Macro Bias: <b>{bias_4h}</b>"
                        )
                        self.state["last_4h_candle"] = t4h
            except Exception as exc:
                self.logger.warning("4H pulse skipped: %s", exc)

        self.state["last_processed_candle"] = candle_time
        save_state(self.cfg.state_file, self.state)


def seconds_until_next_30m_close(buffer_sec: int = 5) -> int:
    now = int(time.time())
    return (1800 - (now % 1800)) + buffer_sec


def main() -> None:
    parser = argparse.ArgumentParser(description="Delta Exchange India ETH Quant v8 Bot + Telegram Alerts")
    parser.add_argument("--once", action="store_true", help="Run a single 30m check and exit.")
    parser.add_argument("--test-telegram", action="store_true", help="Send a test Telegram message and exit.")
    args = parser.parse_args()

    cfg = Config()
    logger = setup_logging(cfg.log_file)

    if args.test_telegram:
        tg = TelegramNotifier(cfg.tg_token, cfg.tg_chat_id, logger)
        ok = tg.send("✅ <b>ETH Quant v8.3 Pro Bot Connected!</b>\nYour free 30m Delta Exchange India alerts (4H Macro + Short v8 + Long BRK) are ready.")
        print("Telegram test:", "SUCCESS" if ok else "FAILED (check TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID in .env)")
        return

    bot = EthQuantV8Bot(cfg, logger)
    if args.once:
        bot.run_once()
        return

    bot.tg.send(f"🚀 <b>ETH Quant v8.3 Pro Started</b>\nMode: <code>{bot._mode_tag()}</code> | Symbol: <b>{cfg.symbol} (30m)</b>")
    logger.info("Running continuously on every 30m candle close (Ctrl+C to stop)...")
    while True:
        try:
            bot.run_once()
        except Exception as exc:
            logger.exception("Cycle error: %s", exc)
        sleep_for = seconds_until_next_30m_close(buffer_sec=5)
        logger.info("Sleeping %ds until next 30m candle close...", sleep_for)
        time.sleep(sleep_for)


if __name__ == "__main__":
    main()
