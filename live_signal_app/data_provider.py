import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from dotenv import load_dotenv

from fyers_auth import load_access_token
from signal_engine import INDEX_CONFIGS

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
load_dotenv(BASE_DIR / ".env")

IST = ZoneInfo("Asia/Kolkata")

_CACHE_LOCK = threading.Lock()
_HISTORY_CACHE: dict[str, tuple[float, pd.DataFrame, str]] = {}
_QUOTE_CACHE: dict[str, tuple[float, dict]] = {}
_SESSION_CANDLES: dict[str, pd.DataFrame] = {}

_RATE_LIMIT_UNTIL = 0.0
_LAST_RATE_LOG = 0.0
_LAST_FYERS_CALL_MONO = 0.0

HISTORY_TTL_SEC = 180.0
QUOTE_TTL_SEC = 4.0
RATE_BACKOFF_SEC = 120.0
MIN_FYERS_INTERVAL_SEC = 2.0

HISTORY_DISK_CACHE_FILE = DATA_DIR / "fyers_history_cache.json"


def _is_rate_limited(resp: object) -> bool:
    if not isinstance(resp, dict):
        return False
    code = resp.get("code")
    msg = str(resp.get("message") or "").lower()
    return (
        code in (-360, 1015, "1015", "-360")
        or "50 requests/minute" in msg
        or "5 requests/second" in msg
        or "too many requests" in msg
    )


def _note_rate_limit(context_label: str, resp: object) -> None:
    global _RATE_LIMIT_UNTIL, _LAST_RATE_LOG
    now = time.monotonic()
    _RATE_LIMIT_UNTIL = max(_RATE_LIMIT_UNTIL, now + RATE_BACKOFF_SEC)
    if now - _LAST_RATE_LOG >= 15.0:
        _LAST_RATE_LOG = now
        print(f"[Fyers rate-limit backoff {int(RATE_BACKOFF_SEC)}s] {context_label}: {resp}")


def _acquire_fyers_slot() -> bool:
    global _LAST_FYERS_CALL_MONO
    now = time.monotonic()
    if now < _RATE_LIMIT_UNTIL:
        return False
    if (now - _LAST_FYERS_CALL_MONO) < MIN_FYERS_INTERVAL_SEC:
        return False
    _LAST_FYERS_CALL_MONO = now
    return True


# Optional extra windows for special exchange sessions: ("YYYY-MM-DD", "HH:MM", "HH:MM")
SPECIAL_SESSION_WINDOWS: list[tuple[str, str, str]] = []


def _is_equity_session_open(now_ist: datetime) -> bool:
    mins = now_ist.hour * 60 + now_ist.minute
    if now_ist.weekday() < 5 and (9 * 60 + 15) <= mins <= (15 * 60 + 30):
        return True
    day_str = now_ist.strftime("%Y-%m-%d")
    hm_str = now_ist.strftime("%H:%M")
    for sess_date, start_hm, end_hm in SPECIAL_SESSION_WINDOWS:
        if day_str == sess_date and start_hm <= hm_str <= end_hm:
            return True
    return False


def _merge_live_quote_into_df(df: pd.DataFrame, live_quote: dict, now_ist: datetime) -> pd.DataFrame:
    if df is None or df.empty or not isinstance(live_quote, dict) or live_quote.get("ltp") is None:
        return df
    if not _is_equity_session_open(now_ist):
        return df
    try:
        ltp = float(live_quote["ltp"])
        if ltp <= 0:
            return df
        out = df.copy()
        idx_last = out.index[-1]
        cur_high = float(out.loc[idx_last, "high"])
        cur_low = float(out.loc[idx_last, "low"])
        out.loc[idx_last, "close"] = ltp
        out.loc[idx_last, "high"] = max(cur_high, ltp)
        out.loc[idx_last, "low"] = min(cur_low, ltp)
        if "timestamp_ist" in out.columns and live_quote.get("updated_ist"):
            out.loc[idx_last, "timestamp_ist"] = now_ist.strftime("%Y-%m-%d %H:%M:%S%z")
        return out
    except Exception:
        return df


def _load_disk_history_cache() -> dict:
    if HISTORY_DISK_CACHE_FILE.exists():
        try:
            data = json.loads(HISTORY_DISK_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_disk_history_cache(cache_obj: dict) -> None:
    try:
        HISTORY_DISK_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_DISK_CACHE_FILE.write_text(json.dumps(cache_obj), encoding="utf-8")
    except Exception:
        pass


CSV_BAR_COLUMNS = [
    "epoch", "open", "high", "low", "close", "volume", "timestamp_ist", "weekday"
]


def _normalize_bar_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=CSV_BAR_COLUMNS)
    out = df.copy()
    for col in ["epoch", "open", "high", "low", "close", "volume"]:
        if col not in out.columns:
            out[col] = 0
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["epoch"]).copy()
    out["epoch"] = out["epoch"].astype("int64")
    out = out.drop_duplicates(subset=["epoch"], keep="last").sort_values("epoch").reset_index(drop=True)
    dt_ist = pd.to_datetime(out["epoch"], unit="s", utc=True).dt.tz_convert(IST)
    out["timestamp_ist"] = dt_ist.dt.strftime("%Y-%m-%d %H:%M:%S%z")
    out["weekday"] = dt_ist.dt.day_name()
    return out[CSV_BAR_COLUMNS]


def _load_supabase_candles(index_key: str) -> pd.DataFrame:
    try:
        from db_store import load_candles_15m
        rows = load_candles_15m(index_key, limit=8000)
        if not rows:
            return pd.DataFrame()
        return _normalize_bar_df(pd.DataFrame(rows))
    except Exception as exc:
        print(f"[Supabase candle load warning] {index_key}: {exc}")
        return pd.DataFrame()


def _sync_candles_to_supabase(index_key: str, norm_df: pd.DataFrame) -> None:
    if norm_df is None or norm_df.empty:
        return
    try:
        from db_store import upsert_candles_15m
        records = norm_df.tail(500).to_dict(orient="records")
        upsert_candles_15m(index_key, records)
    except Exception as exc:
        print(f"[Supabase candle sync warning] {index_key}: {exc}")


def _load_csv_fallback(index_key: str) -> pd.DataFrame:
    csv_path = DATA_DIR / INDEX_CONFIGS[index_key]["csv_file"]
    csv_df = pd.DataFrame()
    if csv_path.exists():
        csv_df = _normalize_bar_df(pd.read_csv(csv_path))
    db_df = _load_supabase_candles(index_key)
    if not csv_df.empty and not db_df.empty:
        return _normalize_bar_df(pd.concat([csv_df, db_df], ignore_index=True))
    if not db_df.empty:
        return db_df
    if not csv_df.empty:
        return csv_df
    raise FileNotFoundError(f"Missing fallback CSV and Supabase candles for: {index_key}")


def _persist_bars_to_csv(index_key: str, merged_df: pd.DataFrame) -> pd.DataFrame:
    norm = _normalize_bar_df(merged_df)
    if norm.empty:
        return norm
    csv_path = DATA_DIR / INDEX_CONFIGS[index_key]["csv_file"]
    try:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        norm.to_csv(csv_path, index=False)
    except Exception as exc:
        print(f"[CSV persist warning] {index_key} ({csv_path}): {exc}")
    _sync_candles_to_supabase(index_key, norm)
    return norm


def _candles_to_df(candles: list) -> pd.DataFrame:
    cols = ["epoch", "open", "high", "low", "close", "volume"]
    raw = [c[:6] for c in candles]
    df = pd.DataFrame(raw, columns=cols)
    return _normalize_bar_df(df)



FEED_SOURCE_MODES = ("LOCAL_CACHED", "FYERS_API", "EXCEL_FEED")
_FEED_SOURCE_FILE = DATA_DIR / ".active_feed_source.json"
_ACTIVE_FEED_SOURCE = "FYERS_API"



_FYERS_API_CUT = False

def is_fyers_api_cut() -> bool:
    return bool(_FYERS_API_CUT)

def set_fyers_api_cut(cut: bool) -> bool:
    global _FYERS_API_CUT
    _FYERS_API_CUT = bool(cut)
    return _FYERS_API_CUT

def get_feed_source_mode() -> str:
    global _ACTIVE_FEED_SOURCE
    with _CACHE_LOCK:
        if _ACTIVE_FEED_SOURCE in FEED_SOURCE_MODES:
            return _ACTIVE_FEED_SOURCE
        if _FEED_SOURCE_FILE.exists():
            try:
                raw = str((json.loads(_FEED_SOURCE_FILE.read_text(encoding="utf-8")) or {}).get("mode") or "").strip().upper()
                if raw in FEED_SOURCE_MODES:
                    _ACTIVE_FEED_SOURCE = raw
                    return _ACTIVE_FEED_SOURCE
            except Exception:
                pass
        _ACTIVE_FEED_SOURCE = "FYERS_API"
        return _ACTIVE_FEED_SOURCE


def set_feed_source_mode(mode: str) -> str:
    global _ACTIVE_FEED_SOURCE
    m = str(mode or "").strip().upper()
    if m not in FEED_SOURCE_MODES:
        m = "FYERS_API"
    with _CACHE_LOCK:
        _ACTIVE_FEED_SOURCE = m
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            _FEED_SOURCE_FILE.write_text(json.dumps({"mode": m}), encoding="utf-8")
        except Exception:
            pass
    return _ACTIVE_FEED_SOURCE


def build_excel_feed_candles(index_key: str, excel_items: list[dict]) -> tuple[pd.DataFrame | None, str]:
    key = str(index_key or "").upper()
    match = None
    for it in (excel_items or []):
        sym = str(it.get("symbol") or "").upper()
        if sym == key or (key == "NIFTY50" and sym in ("NIFTY", "NIFTY50")):
            match = it
            break

    ltp = float((match or {}).get("ltp") or 0.0)
    if not match or ltp <= 0:
        return None, ""

    with _CACHE_LOCK:
        base_entry = _HISTORY_CACHE.get(key)
        base_df = base_entry[1].copy() if (base_entry is not None and base_entry[1] is not None and not base_entry[1].empty) else None
    if base_df is None or base_df.empty:
        base_df = _load_csv_fallback(key)
    if base_df is None or base_df.empty:
        return None, ""

    now_ist = datetime.now(IST)
    live_quote = {
        "ltp": ltp,
        "open_price": float(match.get("open") or ltp),
        "high_price": float(match.get("high") or ltp),
        "low_price": float(match.get("low") or ltp),
        "prev_close_price": float(match.get("prev_close") or ltp),
        "updated_ist": now_ist.strftime("%H:%M:%S"),
        "source": "EXCEL_LIVE",
        "cell_ref": match.get("cell_ref") or "",
    }
    xl_15m_df = _record_excel_intraday_15m_bar(key, live_quote, now_ist)
    merged_frames = [base_df, xl_15m_df] if (xl_15m_df is not None and not xl_15m_df.empty) else [base_df]
    df_out = _merge_dedup_frames(merged_frames)
    if df_out is None or df_out.empty:
        df_out = _merge_live_quote_into_df(base_df, live_quote, now_ist)
    df_out.attrs["live_quote"] = live_quote
    return df_out, "EXCEL_LIVE_15M"


_EXCEL_INTRADAY_15M: dict[str, dict[str, dict]] = {}

def _floor_15m_ist(dt_obj: datetime) -> datetime:
    ist_dt = dt_obj.astimezone(IST) if dt_obj.tzinfo else dt_obj.replace(tzinfo=IST)
    floored_min = (ist_dt.minute // 15) * 15
    return ist_dt.replace(minute=floored_min, second=0, microsecond=0)

def _record_excel_intraday_15m_bar(index_key: str, live_quote: dict, now_ist: datetime) -> pd.DataFrame:
    key = str(index_key or "").upper()
    ltp = float(live_quote.get("ltp") or 0.0)
    if ltp <= 0:
        return pd.DataFrame()
    bucket_dt = _floor_15m_ist(now_ist)
    slot_key = bucket_dt.strftime("%Y-%m-%d %H:%M:%S")
    day_str = bucket_dt.strftime("%Y-%m-%d")
    with _CACHE_LOCK:
        sym_map = _EXCEL_INTRADAY_15M.setdefault(key, {})
        # Clear buckets from prior trading days so only current session buckets stay active
        stale_keys = [k for k in sym_map if not k.startswith(day_str)]
        for sk in stale_keys:
            del sym_map[sk]
        prev_bar = sym_map.get(slot_key)
        if prev_bar is None:
            open_px = float(live_quote.get("open_price") or ltp) if not sym_map else float(list(sym_map.values())[-1]["close"])
            bar = {
                "datetime": bucket_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "epoch": int(bucket_dt.timestamp()),
                "open": open_px,
                "high": max(open_px, ltp),
                "low": min(open_px, ltp),
                "close": ltp,
                "volume": 0,
            }
        else:
            bar = dict(prev_bar)
            bar["high"] = max(float(bar["high"]), ltp)
            bar["low"] = min(float(bar["low"]), ltp)
            bar["close"] = ltp
        sym_map[slot_key] = bar
        rows = [dict(sym_map[k]) for k in sorted(sym_map.keys())]
    return pd.DataFrame(rows)

def _merge_dedup_frames(frames: list[pd.DataFrame | None]) -> pd.DataFrame:
    """Normalize and merge candle DataFrames from multiple feeds without duplicate bars."""
    cleaned: list[pd.DataFrame] = []
    for frame in frames:
        if frame is None or frame.empty:
            continue
        norm = _normalize_bar_df(frame)
        if not norm.empty:
            cleaned.append(norm)
    if not cleaned:
        return pd.DataFrame()
    combined = pd.concat(cleaned, ignore_index=True)
    if "epoch" in combined.columns:
        combined = combined.sort_values("epoch").drop_duplicates(subset=["epoch"], keep="last").reset_index(drop=True)
    elif "datetime" in combined.columns:
        combined = combined.sort_values("datetime").drop_duplicates(subset=["datetime"], keep="last").reset_index(drop=True)
    return combined


import threading as _threading

_FYERS_PACER_LOCK = _threading.Lock()
_FYERS_LAST_REQ_MONO = 0.0
_FYERS_IN_FLIGHT = False
_FYERS_MIN_INTERVAL_SEC = 4.0

def _try_acquire_fyers_4s_slot(now_mono: float) -> bool:
    global _LAST_FYERS_CALL_MONO
    if now_mono < _RATE_LIMIT_UNTIL:
        return False
    min_gap = max(1.0, float(QUOTE_TTL_SEC) - 0.35)
    if (now_mono - _LAST_FYERS_CALL_MONO) < min_gap:
        return False
    _LAST_FYERS_CALL_MONO = now_mono
    return True

def _release_fyers_4s_slot() -> None:
    global _FYERS_IN_FLIGHT
    with _FYERS_PACER_LOCK:
        _FYERS_IN_FLIGHT = False

def fetch_latest_candles(index_key: str, lookback_days: int = 10, allow_fyers: bool = True, force_refresh: bool = False) -> tuple[pd.DataFrame, str]:
    """
    Fetches recent 15m candles and live quotes from Fyers API v3 when allow_fyers=True
    and credentials are available, falling back to cached session bars or local CSVs.
    """
    cfg = INDEX_CONFIGS[index_key]
    client_id = (os.getenv("FYERS_APP_ID") or os.getenv("FYERS_CLIENT_ID") or "").strip()
    access_token = (load_access_token() or os.getenv("FYERS_ACCESS_TOKEN") or "").strip()

    mode = get_feed_source_mode()
    if mode == "LOCAL_CACHED":
        with _CACHE_LOCK:
            sess_df = _SESSION_CANDLES.get(index_key)
        if sess_df is not None and not sess_df.empty:
            return sess_df.copy(), "SESSION_CACHED_15M"
        df_csv = _load_csv_fallback(index_key)
        with _CACHE_LOCK:
            if index_key not in _SESSION_CANDLES and df_csv is not None and not df_csv.empty:
                _SESSION_CANDLES[index_key] = df_csv.copy()
        return df_csv, "LOCAL_CSV_1Y"

    fyers_live_quote: dict = {}
    df_xl = None
    xl_src = ""
    excel_quote: dict = {}
    try:
        from app import _EXCEL_LIVE_CACHE
        df_xl, xl_src = build_excel_feed_candles(index_key, _EXCEL_LIVE_CACHE.get("EXCEL") or [])
        if df_xl is not None and hasattr(df_xl, "attrs") and isinstance(df_xl.attrs.get("live_quote"), dict):
            excel_quote = dict(df_xl.attrs["live_quote"])
    except Exception:
        df_xl = None


    if mode == "EXCEL_ONLY":
        allow_fyers = False
    elif mode == "EXCEL_FEED" and client_id and access_token:
        allow_fyers = True

    is_nifty50 = str(index_key or '').strip().upper() == 'NIFTY50'
    if allow_fyers and is_fyers_api_cut():
        allow_fyers = False
    if allow_fyers and client_id and access_token:
        now_mono = time.monotonic()
        with _CACHE_LOCK:
            cached_hist = _HISTORY_CACHE.get(index_key)
            cached_quote = _QUOTE_CACHE.get(cfg["symbol"])
            rate_limited = now_mono < _RATE_LIMIT_UNTIL

        if rate_limited and cached_hist is not None:
            _, df_cached, src_cached = cached_hist
            df_out = _merge_live_quote_into_df(df_cached, cached_quote[1] if cached_quote else {}, datetime.now(IST))
            if cached_quote is not None and cached_quote[1]:
                df_out.attrs["live_quote"] = dict(cached_quote[1])
            return df_out, src_cached

        if not rate_limited:
            try:
                from fyers_apiv3 import fyersModel

                auth_token = access_token.split(":", 1)[-1].strip()
                fyers = fyersModel.FyersModel(
                    client_id=client_id,
                    is_async=False,
                    token=auth_token,
                    log_path=str(DATA_DIR),
                )
                now_ist = datetime.now(IST)

                session_open = _is_equity_session_open(now_ist)
                eff_quote_ttl = QUOTE_TTL_SEC if session_open else max(QUOTE_TTL_SEC, 180.0)
                live_quote = {}
                if cached_quote is not None and (now_mono - cached_quote[0]) < eff_quote_ttl:
                    live_quote = dict(cached_quote[1])
                elif _try_acquire_fyers_4s_slot(now_mono):
                    try:
                        q_resp = fyers.quotes(data={"symbols": cfg["symbol"]})
                        if _is_rate_limited(q_resp):
                            _note_rate_limit(f"quotes {index_key}", q_resp)
                            if cached_quote is not None:
                                live_quote = dict(cached_quote[1])
                        elif isinstance(q_resp, dict) and q_resp.get("s") == "ok" and isinstance(q_resp.get("d"), list):
                            upd_str = now_ist.strftime("%Y-%m-%d %H:%M:%S IST")
                            mono_now = time.monotonic()
                            parsed_map: dict[str, dict] = {}
                            for item in q_resp["d"]:
                                if not isinstance(item, dict):
                                    continue
                                sym_name = str(item.get("n") or (item.get("v") or {}).get("symbol") or "").strip()
                                v = item.get("v") or {}
                                if sym_name:
                                    parsed_map[sym_name] = {
                                        "symbol": sym_name,
                                        "ltp": v.get("lp"),
                                        "change": v.get("ch"),
                                        "change_pct": v.get("chp"),
                                        "high": v.get("high_price"),
                                        "low": v.get("low_price"),
                                        "prev_close": v.get("prev_close_price"),
                                        "updated_ist": upd_str,
                                    }
                            with _CACHE_LOCK:
                                for s_key, q_val in parsed_map.items():
                                    _QUOTE_CACHE[s_key] = (mono_now, dict(q_val))
                            if cfg["symbol"] in parsed_map:
                                live_quote = dict(parsed_map[cfg["symbol"]])
                            elif cached_quote is not None:
                                live_quote = dict(cached_quote[1])
                    except Exception as q_exc:
                        print(f"[Fyers quotes error] {index_key} ({cfg['symbol']}): {q_exc}")
                if not live_quote and cached_quote is not None and isinstance(cached_quote[1], dict):
                    live_quote = dict(cached_quote[1])

                if live_quote:
                    fyers_live_quote = dict(live_quote)
                eff_hist_ttl = HISTORY_TTL_SEC if _is_equity_session_open(datetime.now(IST)) else max(HISTORY_TTL_SEC, 900.0)
                if not force_refresh and cached_hist is not None and (now_mono - cached_hist[0]) < eff_hist_ttl:
                    df_out = _merge_live_quote_into_df(cached_hist[1], live_quote, now_ist)
                    if live_quote:
                        df_out.attrs["live_quote"] = live_quote
                    return df_out, cached_hist[2]

                base_csv_df = _load_csv_fallback(index_key)
                last_epoch = int(base_csv_df["epoch"].max()) if not base_csv_df.empty else None
                to_dt = now_ist - timedelta(minutes=1)
                stale_history = (not is_nifty50) and (
                    last_epoch is None or (now_ist.timestamp() - float(last_epoch)) > 18000
                )
                if last_epoch is not None:
                    anchor_dt = datetime.fromtimestamp(last_epoch, tz=IST) - timedelta(days=1)
                    from_dt = min(anchor_dt, to_dt)
                else:
                    from_dt = to_dt - timedelta(days=max(1, int(lookback_days)))

                today_str = now_ist.strftime("%Y-%m-%d")
                disk_cache = _load_disk_history_cache()
                disk_dirty = False
                collected_chunks: list[pd.DataFrame] = []
                hit_limit = False

                cur_start = from_dt.replace(hour=0, minute=0, second=0, microsecond=0)
                end_day = to_dt.replace(hour=0, minute=0, second=0, microsecond=0)
                chunk_span = timedelta(days=30)

                while cur_start <= end_day:
                    cur_end = min(cur_start + chunk_span, end_day)
                    payload = {
                        "symbol": cfg["symbol"],
                        "resolution": "15",
                        "date_format": "1",
                        "range_from": cur_start.strftime("%Y-%m-%d"),
                        "range_to": cur_end.strftime("%Y-%m-%d"),
                        "cont_flag": "1",
                    }
                    is_historical_only = payload["range_to"] < today_str
                    hist_cache_key = f"{cfg['symbol']}_15_{payload['range_from']}_{payload['range_to']}"

                    if is_historical_only and hist_cache_key in disk_cache:
                        resp = disk_cache[hist_cache_key]
                    elif (session_open or force_refresh or stale_history) and _acquire_fyers_slot():
                        resp = fyers.history(data=payload)
                        if is_historical_only and isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("candles"):
                            disk_cache[hist_cache_key] = resp
                            disk_dirty = True
                    else:
                        resp = None

                    if _is_rate_limited(resp):
                        _note_rate_limit(f"history {index_key}", resp)
                        hit_limit = True
                        break
                    if isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("candles"):
                        collected_chunks.append(_candles_to_df(resp["candles"]))
                    elif resp is not None:
                        print(f"[Fyers history non-ok] {index_key} ({cfg['symbol']}): {resp}")

                    cur_start = cur_end + timedelta(days=1)

                if disk_dirty:
                    _save_disk_history_cache(disk_cache)

                if collected_chunks or (df_xl is not None and not df_xl.empty):
                    combined_frames = [base_csv_df] + (
                        [cached_hist[1]] if cached_hist is not None and not cached_hist[1].empty else []
                    ) + collected_chunks + ([df_xl] if df_xl is not None and not df_xl.empty else [])
                    merged_all = _merge_dedup_frames(combined_frames)
                    df_base = _persist_bars_to_csv(index_key, merged_all) if collected_chunks else merged_all
                    merged_src = "FYERS+EXCEL_LIVE_15M" if (collected_chunks and df_xl is not None and not df_xl.empty) else ("FYERS_LIVE_15M" if collected_chunks else (xl_src or "EXCEL_LIVE_15M"))
                    eff_quote = live_quote or excel_quote
                    with _CACHE_LOCK:
                        _HISTORY_CACHE[index_key] = (time.monotonic(), df_base.copy(), merged_src)
                        _SESSION_CANDLES[index_key] = df_base.copy()
                    df_out = _merge_live_quote_into_df(df_base, eff_quote, now_ist)
                    if eff_quote:
                        df_out.attrs["live_quote"] = eff_quote
                    return df_out, merged_src

                if hit_limit and cached_hist is not None:
                    df_out = _merge_live_quote_into_df(cached_hist[1], live_quote, now_ist)
                    if live_quote:
                        df_out.attrs["live_quote"] = live_quote
                    return df_out, cached_hist[2]
            except Exception as exc:
                print(f"[Fyers history error] {index_key} ({cfg['symbol']}): {exc}")

    if df_xl is not None and not df_xl.empty:
        df_dedup = _merge_dedup_frames([_load_csv_fallback(index_key), df_xl])
        if not df_dedup.empty:
            df_out = _merge_live_quote_into_df(df_dedup, excel_quote, datetime.now(IST))
            if excel_quote:
                df_out.attrs["live_quote"] = excel_quote
            return df_out, (xl_src or "EXCEL_LIVE_15M")

    with _CACHE_LOCK:
        sess_df = _SESSION_CANDLES.get(index_key)
    if sess_df is not None and not sess_df.empty:
        out_sess = sess_df.copy()
        if fyers_live_quote:
            out_sess.attrs["live_quote"] = dict(fyers_live_quote)
        return out_sess, "SESSION_CACHED_15M"

    df_csv = _load_csv_fallback(index_key)
    with _CACHE_LOCK:
        if index_key not in _SESSION_CANDLES and df_csv is not None and not df_csv.empty:
            _SESSION_CANDLES[index_key] = df_csv.copy()
    if fyers_live_quote and df_csv is not None:
        df_csv.attrs["live_quote"] = dict(fyers_live_quote)
    return df_csv, "LOCAL_CSV_1Y"

FEED_SOURCE_MODES = ("EXCEL_FEED", "FYERS_API", "LOCAL_CACHED")
_ACTIVE_FEED_SOURCE = "EXCEL_FEED"
_FYERS_API_CUT = False

def get_feed_source_mode() -> str:
    global _ACTIVE_FEED_SOURCE
    if _ACTIVE_FEED_SOURCE not in FEED_SOURCE_MODES:
        _ACTIVE_FEED_SOURCE = "EXCEL_FEED"
    return _ACTIVE_FEED_SOURCE

def set_feed_source_mode(mode: str) -> str:
    global _ACTIVE_FEED_SOURCE
    m = str(mode or "").strip().upper()
    if "EXCEL" in m:
        _ACTIVE_FEED_SOURCE = "EXCEL_FEED"
    elif "FYER" in m:
        _ACTIVE_FEED_SOURCE = "FYERS_API"
    elif "LOCAL" in m or "CACH" in m:
        _ACTIVE_FEED_SOURCE = "LOCAL_CACHED"
    return _ACTIVE_FEED_SOURCE

def is_fyers_api_cut() -> bool:
    return bool(_FYERS_API_CUT)

def set_fyers_api_cut(cut: bool) -> bool:
    global _FYERS_API_CUT
    _FYERS_API_CUT = bool(cut)
    return _FYERS_API_CUT

def get_latest_excel_ticks() -> dict:
    try:
        import sys
        for mod_name in ("app", "live_signal_app.app"):
            mod = sys.modules.get(mod_name)
            if mod is not None and hasattr(mod, "_EXCEL_LIVE_CACHE"):
                cache = getattr(mod, "_EXCEL_LIVE_CACHE") or {}
                items = cache.get("EXCEL") or []
                out = {}
                for row in items:
                    if isinstance(row, dict):
                        sym = str(row.get("index_key") or row.get("symbol") or row.get("mapped_index") or "").strip().upper()
                        if sym in ("NIFTY", "NIFTY50", "NIFTY 50", "NSE:NIFTY50-INDEX"):
                            sym = "NIFTY50"
                        elif sym in ("BANKNIFTY", "NIFTY BANK", "NSE:NIFTYBANK-INDEX"):
                            sym = "BANKNIFTY"
                        elif sym in ("FINNIFTY", "FIN SERVICE", "NSE:FINNIFTY-INDEX"):
                            sym = "FINNIFTY"
                        elif sym in ("SENSEX", "BSE:SENSEX-INDEX"):
                            sym = "SENSEX"
                        elif sym in ("GOLDPETAL", "GOLD PETAL", "MCX:GOLDPETAL"):
                            sym = "GOLDPETAL"
                        ltp = row.get("ltp") if row.get("ltp") is not None else row.get("price")
                        try:
                            val = float(ltp)
                            if sym and val > 0:
                                out[sym] = val
                        except Exception:
                            pass
                return out
    except Exception:
        pass
    return {}


def get_latest_excel_rows() -> dict:
    try:
        import sys
        for mod_name in ("app", "live_signal_app.app"):
            mod = sys.modules.get(mod_name)
            if mod is not None and hasattr(mod, "_EXCEL_LIVE_CACHE"):
                cache = getattr(mod, "_EXCEL_LIVE_CACHE") or {}
                items = cache.get("EXCEL") or []
                out = {}
                for row in items:
                    if isinstance(row, dict):
                        raw_sym = str(row.get("symbol") or "").strip().upper()
                        norm = raw_sym
                        if raw_sym in ("NIFTY", "NIFTY50", "NIFTY 50", "NSE:NIFTY50-INDEX"):
                            norm = "NIFTY50"
                        elif raw_sym in ("BANKNIFTY", "BANK NIFTY", "NIFTY BANK", "NSE:NIFTYBANK-INDEX"):
                            norm = "BANKNIFTY"
                        elif raw_sym in ("FINNIFTY", "FIN NIFTY", "NSE:FINNIFTY-INDEX"):
                            norm = "FINNIFTY"
                        elif raw_sym in ("SENSEX", "BSE:SENSEX-INDEX"):
                            norm = "SENSEX"
                        elif raw_sym in ("GOLDPETAL", "GOLD PETAL", "MCX:GOLDPETAL"):
                            norm = "GOLDPETAL"
                        try:
                            ltp_val = float(row.get("ltp"))
                        except Exception:
                            ltp_val = None
                        if norm and ltp_val is not None and ltp_val > 0:
                            out[norm] = dict(row, normalized_symbol=norm, ltp=ltp_val)
                return out
    except Exception:
        pass
    return {}

def get_latest_excel_ticks() -> dict:
    rows = get_latest_excel_rows()
    return {k: v["ltp"] for k, v in rows.items() if isinstance(v, dict) and "ltp" in v}
