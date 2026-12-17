import json
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from flask import Flask, Response, jsonify, render_template, request

from analytics_data import build_historical_analytics
from data_provider import fetch_latest_candles
from fyers_auth import fyers_auth_bp, get_fyers_config, save_or_authorize_fyers, test_fyers_connection
from db_store import enqueue_alert_insert, enqueue_signal_upsert
from signal_engine import COMMON_RULES, INDEX_CONFIGS, evaluate_index_signal, is_15m_bar_closed
from strike_ladder import build_strike_ladder, build_target_ladder
from trade_monitor import (
    close_monitored_trade,
    evaluate_monitored_trades_against_market,
    get_active_trades,
    start_monitored_trade,
    get_recent_events,
    record_event,
)

IST = ZoneInfo("Asia/Kolkata")

app = Flask(__name__)
app.register_blueprint(fyers_auth_bp)

_FEED_LOCK = threading.Lock()
ACTIVE_FEED_FILE = Path(__file__).resolve().parent / ".active_feed_index.json"
_ACTIVE_FEED_KEY = "NIFTY50"


def get_active_feed_index() -> str:
    global _ACTIVE_FEED_KEY
    with _FEED_LOCK:
        if _ACTIVE_FEED_KEY in INDEX_CONFIGS:
            return _ACTIVE_FEED_KEY
        if ACTIVE_FEED_FILE.exists():
            try:
                saved = str((json.loads(ACTIVE_FEED_FILE.read_text(encoding="utf-8")) or {}).get("active_index") or "").strip().upper()
                if saved in INDEX_CONFIGS:
                    _ACTIVE_FEED_KEY = saved
                    return _ACTIVE_FEED_KEY
            except Exception:
                pass
        _ACTIVE_FEED_KEY = "NIFTY50"
        return _ACTIVE_FEED_KEY


def set_active_feed_index(index_key: str) -> str:
    global _ACTIVE_FEED_KEY
    k = str(index_key or "").strip().upper()
    if k not in INDEX_CONFIGS:
        k = "NIFTY50"
    with _FEED_LOCK:
        _ACTIVE_FEED_KEY = k
        try:
            ACTIVE_FEED_FILE.write_text(json.dumps({"active_index": k}), encoding="utf-8")
        except Exception:
            pass
    return _ACTIVE_FEED_KEY


_LAST_ENQUEUED_SIGNAL_SIG: dict[str, str] = {}



def _extract_signal_time_from_state(st: dict) -> str:
    import re
    reason = str(st.get("status_reason") or "")
    m = re.search(r"\bat\s+(\d{1,2}:\d{2})(?:\s*IST)?\b", reason, re.IGNORECASE)
    if m:
        hh, mm = m.group(1).split(":")
        return f"{int(hh):02d}:{mm}"
    return str(st.get("entry_time") or st.get("last_bar_time") or "").strip()


def _maybe_enqueue_signal_and_alert(st: dict, event_type: str | None = None, message: str | None = None) -> None:
    idx_key = str(st.get("index_key") or "").strip()
    sess_date = str(st.get("session_date") or "").strip()
    bar_time = str(st.get("last_bar_time") or "").strip()
    status = str(st.get("status") or "").strip()
    sig_key = f"{idx_key}|{sess_date}|{bar_time}|{status}"
    if idx_key and sess_date and bar_time and _LAST_ENQUEUED_SIGNAL_SIG.get(idx_key) != sig_key:
        _LAST_ENQUEUED_SIGNAL_SIG[idx_key] = sig_key
        enqueue_signal_upsert(st)

    if event_type and message and idx_key and sess_date:
        if status.endswith("_PUT"):
            sig_dir = "PUT"
        elif status.endswith("_CALL"):
            sig_dir = "CALL"
        else:
            sig_dir = st.get("confirmed_dir") or st.get("armed_dir") or st.get("direction")
        if sig_dir not in ("CALL", "PUT"):
            sig_dir = None
        enqueue_alert_insert(
            index_name=idx_key,
            session_date=sess_date,
            alert_time=bar_time or datetime.now(IST).strftime("%H:%M"),
            alert_type=event_type,
            message=message,
            direction=sig_dir,
            trigger_price=st.get("entry_price") or st.get("last_close"),
            delivered=False,
            metadata={"status": status, "data_source": st.get("data_source")},
        )




def _set_state_field(obj, key, val):
    if isinstance(obj, dict):
        obj[key] = val
    else:
        try:
            setattr(obj, key, val)
        except Exception:
            pass


def get_latest_excel_rows():
    out = {}
    try:
        cache = globals().get("_EXCEL_LIVE_CACHE") or {}
        items = cache.get("EXCEL") or []
        for row in items:
            if not isinstance(row, dict):
                continue
            raw_sym = str(row.get("symbol") or "").strip().upper()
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
            else:
                norm = raw_sym
            try:
                ltp_val = float(row.get("ltp"))
            except Exception:
                ltp_val = None
            if norm and ltp_val is not None and ltp_val > 0:
                out[norm] = dict(row, normalized_symbol=norm, ltp=ltp_val)
    except Exception:
        pass
    return out

def _apply_excel_live_override(states, sources=None):
    if get_feed_source_mode() != "EXCEL_FEED":
        return states, sources
    rows = get_latest_excel_rows()
    if not rows:
        return states, sources
    alias_map = {
        "NIFTY50": ("NIFTY50", "NIFTY 50", "NIFTY", "NSE:NIFTY50-INDEX"),
        "BANKNIFTY": ("BANKNIFTY", "BANK NIFTY", "NSE:NIFTYBANK-INDEX"),
        "FINNIFTY": ("FINNIFTY", "FIN NIFTY", "NSE:FINNIFTY-INDEX"),
        "SENSEX": ("SENSEX", "BSE:SENSEX-INDEX"),
        "GOLDPETAL": ("GOLDPETAL", "GOLD PETAL", "MCX:GOLDPETAL"),
    }
    if isinstance(states, dict):
        for sym_key, row in rows.items():
            px = row["ltp"]
            alts = alias_map.get(sym_key, (sym_key,))
            for sk, st in states.items():
                sk_up = str(sk).strip().upper()
                if sk_up in alts or any(a in sk_up for a in alts):
                    _set_state_field(st, "spot", px)
                    _set_state_field(st, "ltp", px)
                    _set_state_field(st, "last_price", px)
                    _set_state_field(st, "live_price", px)
                    _now_xl = datetime.now(IST)
                    _sess_d = _now_xl.strftime("%Y-%m-%d")
                    _wk_d = _now_xl.strftime("%A")
                    _mins_now = _now_xl.hour * 60 + _now_xl.minute
                    _last_closed_m = max(9 * 60 + 15, ((_mins_now - 15) // 15) * 15)
                    _bar_hm = f"{_last_closed_m // 60:02d}:{_last_closed_m % 60:02d}"
                    _set_state_field(st, "session_date", _sess_d)
                    _set_state_field(st, "weekday", _wk_d)
                    _set_state_field(st, "last_bar_time", _bar_hm)
                    _set_state_field(st, "source", "EXCEL_LIVE_15M")
                    _set_state_field(st, "feed_source", "EXCEL_FEED")
                    if isinstance(sources, dict):
                        sources[sk] = "EXCEL_LIVE_15M"
    return states, sources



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

def _build_all_states() -> tuple[list[dict], dict[str, str], dict]:
    states = []
    sources = {}
    price_snaps = {}
    intraday_candles = {}

    active_feed_key = get_active_feed_index()
    _recent_events_40 = get_recent_events(40)
    for key in INDEX_CONFIGS:
        feed_mode = get_feed_source_mode()
        feed_on = True if feed_mode == "EXCEL_FEED" else (key == active_feed_key)
        df, src = fetch_latest_candles(key, allow_fyers=feed_on)
        st = evaluate_index_signal(df, key).to_dict()
        live_q = (df.attrs or {}).get("live_quote") if (feed_on and hasattr(df, "attrs")) else {}
        raw_ltp = live_q.get("ltp") if isinstance(live_q, dict) else None
        try:
            parsed_ltp = float(raw_ltp) if raw_ltp is not None else None
        except (TypeError, ValueError):
            parsed_ltp = None
        has_live_ltp = bool(feed_on and parsed_ltp is not None and parsed_ltp > 0.0)
        st["live_quote"] = live_q or {}
        st["live_ltp"] = parsed_ltp if has_live_ltp else float(st.get("last_close") or 0.0)
        st["data_source"] = src
        st["feed_enabled"] = feed_on
        st["feed_state_label"] = "FEED RECEIVING" if feed_on else "FEED BLOCKED TEMPORARILY"

        last_row = df.iloc[-1] if not df.empty else {}
        raw_spot_cand = (
            st["live_ltp"]
            if has_live_ltp
            else float(last_row.get("close", st["last_close"]))
        )
        _min_idx_spot = {"NIFTY50": 5000.0, "BANKNIFTY": 10000.0, "FINNIFTY": 5000.0, "SENSEX": 15000.0}.get(str(key).upper(), 0.0)
        _prev_spot = float(st.get("spot_price") or st.get("last_close") or 0.0)
        if _min_idx_spot > 0 and (raw_spot_cand is None or float(raw_spot_cand) < _min_idx_spot):
            spot_now = _prev_spot if _prev_spot >= _min_idx_spot else float(st.get("last_close") or raw_spot_cand or 0.0)
            st["live_ltp"] = spot_now
        else:
            spot_now = float(raw_spot_cand)
        st["spot_price"] = spot_now
        price_snaps[key] = {
            "high": max(float(last_row.get("high", spot_now)), spot_now),
            "low": min(float(last_row.get("low", spot_now)), spot_now),
            "close": spot_now,
            "time_str": st.get("last_bar_time") or (
                live_q.get("updated_ist")
                if isinstance(live_q, dict) and live_q.get("updated_ist")
                else ""
            ),
        }

        _ev_type = None
        _ev_msg = None
        if st["avoid_today"]:
            _ev_type = "AVOID_WEEKDAY"
            _ev_msg = f"{st['weekday']} is avoidable for {key}"
            record_event(key, _ev_type, _ev_msg, "warn", event_time=st.get("last_bar_time") or st.get("entry_time"), session_date=st.get("session_date"))
        elif st["gap_excluded"]:
            _ev_type = "GAP_EXCLUDED"
            _ev_msg = f"Session gap <= -0.75% on {key}"
            record_event(key, _ev_type, _ev_msg, "bad", event_time=st.get("last_bar_time") or st.get("entry_time"), session_date=st.get("session_date"))
        elif st["status"].startswith("CONFIRMED_"):
            _ev_type = st["status"]
            _ev_msg = f"{key} confirmed {st['status']} @ {st['entry_price']}"
            st["entry_time"] = _extract_signal_time_from_state(st)
            already_logged = any(
                ev.get("index") == key
                and ev.get("type") == _ev_type
                and ev.get("message") == _ev_msg
                and str(ev.get("time", "")).startswith(str(st.get("session_date") or ""))
                for ev in _recent_events_40
            )
            if not already_logged:
                record_event(key, _ev_type, _ev_msg, "good", event_time=st.get("entry_time") or st.get("last_bar_time"), session_date=st.get("session_date"))
            conf_dir = st.get("armed_dir") or ("PUT" if st["status"].endswith("PUT") else "CALL")
            entry_p = st.get("entry_price")
            sl_p = st.get("stop_price")
            already_started = any(
                ev.get("index") == key
                and ev.get("type") == "TRADE_MONITOR_STARTED"
                and f"entry={float(entry_p)}" in str(ev.get("message", ""))
                and str(ev.get("time", "")).startswith(str(st.get("session_date") or ""))
                for ev in _recent_events_40
            )
            if entry_p is not None and sl_p is not None and key not in get_active_trades() and not already_started:
                start_monitored_trade(
                    index_key=key,
                    direction=conf_dir,
                    entry_price=float(entry_p),
                    sl_price=float(sl_p),
                    session_date=st.get("session_date"),
                    weekday=st.get("weekday"),
                    entry_time=st["entry_time"],
                )
        _maybe_enqueue_signal_and_alert(st, _ev_type, _ev_msg)
        if hasattr(df, "empty") and not df.empty:
            intraday_candles[key] = df
        sources[key] = src
        if str(key).upper() == "NIFTY50":
            _sp_now = float(st.get("spot_price") or 0.0)
            if _sp_now < 5000.0:
                _cands = []
                if not df.empty and "close" in df.columns:
                    for _v in reversed(df["close"].tolist()):
                        try:
                            _fv = float(_v)
                            if _fv >= 5000.0:
                                _cands.append(_fv)
                                break
                        except (TypeError, ValueError):
                            pass
                for _k in ("last_close", "prev_close", "entry_price"):
                    try:
                        _fv = float(st.get(_k) or 0.0)
                        if _fv >= 5000.0:
                            _cands.append(_fv)
                    except (TypeError, ValueError):
                        pass
                if _cands:
                    _fixed_sp = _cands[0]
                    st["spot_price"] = _fixed_sp
                    st["live_ltp"] = _fixed_sp
                    price_snaps[key]["close"] = _fixed_sp
        states.append(st)

    evaluate_monitored_trades_against_market(price_snaps, intraday_candles=intraday_candles)
    active_map = get_active_trades()

    for st in states:
        k = st["index_key"]
        mon = active_map.get(k)
        st["monitored_trade"] = mon
        ref_entry = mon["entry_price"] if mon else st["entry_price"]
        ref_sl = mon["sl_price"] if mon else st["stop_price"]
        _st_status = str(st.get("status") or "").upper()
        _st_dir = str(st.get("direction") or "").upper()
        if _st_status.endswith("_CALL") or _st_dir == "CALL":
            ref_dir = "CALL"
        elif _st_status.endswith("_PUT") or _st_dir == "PUT":
            ref_dir = "PUT"
        else:
            ref_dir = mon["direction"] if mon else (st["armed_dir"] or "CALL")

        st["target_ladder"] = build_target_ladder(
            direction=ref_dir,
            entry_price=ref_entry,
            sl_price=ref_sl,
            current_price=st.get("spot_price", st["last_close"]),
        )
        st["strike_ladder"] = build_strike_ladder(
            index_key=k,
            spot_price=st.get("spot_price", st["last_close"]),
            direction=ref_dir,
        )

    import time as _time
    _now_f = _time.monotonic()
    if not hasattr(_build_all_states, "_fyers_cache"):
        _build_all_states._fyers_cache = {"ts": 0.0, "val": None}
    if _build_all_states._fyers_cache["val"] is not None and (_now_f - _build_all_states._fyers_cache["ts"]) < 15.0:
        fyers_status = _build_all_states._fyers_cache["val"]
    else:
        try:
            fyers_status = test_fyers_connection()
            _build_all_states._fyers_cache = {"ts": _time.monotonic(), "val": fyers_status}
        except Exception as _f_exc:
            fyers_status = _build_all_states._fyers_cache["val"] or {"connected": False, "message": str(_f_exc)}
    states, sources = _apply_excel_live_override(states, sources)
    return states, sources, fyers_status


@app.route("/manifest.json")
def pwa_manifest():
    manifest = {
        "name": "SMA2/SMA10 Index Decision Support",
        "short_name": "IndexSignals",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#0f172a",
        "description": "Multi-index SMA2/SMA10 signal monitoring and decision-support dashboard.",
        "icons": [],
    }
    return jsonify(manifest)


@app.route("/sw.js")
def service_worker():
    sw_code = """
const CACHE_NAME = "sma2-sma10-pwa-v1";
self.addEventListener("install", (event) => {
  self.skipWaiting();
});
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});
self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.pathname.startsWith("/api/") || url.pathname.startsWith("/fyers/")) {
    return;
  }
  event.respondWith(
    fetch(req)
      .then((res) => {
        if (res && res.status === 200 && url.origin === self.location.origin) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, clone)).catch(() => {});
        }
        return res;
      })
      .catch(() => caches.match(req))
  );
});
""".strip()
    return Response(sw_code, mimetype="application/javascript")


@app.route("/", methods=["GET", "HEAD"])
def combined_dashboard():
    if request.method == "HEAD":
        return ("", 200)
    states, sources, fyers_status = _build_all_states()
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    return render_template(
        "combined.html",
        page_title="Combined Signal Command Center",
        active_nav="combined",
        states=states,
        sources=sources,
        fyers_status=fyers_status,
        events=get_recent_events(15),
        rules=COMMON_RULES,
        now_str=now_str,
        active_feed_index=get_active_feed_index(),
    )


@app.route("/auth", methods=["GET", "POST"])
def auth_page():
    auth_result = None
    if request.args.get("fyers_auth") == "ok":
        auth_result = {"ok": True, "message": "Fresh Fyers access token exchanged and saved."}
    if request.method == "POST":
        auth_result = save_or_authorize_fyers(
            client_id=request.form.get("client_id", ""),
            secret_key=request.form.get("secret_key", ""),
            redirect_uri=request.form.get("redirect_uri", ""),
            auth_code=request.form.get("auth_code", ""),
            direct_token=request.form.get("direct_token", ""),
        )
    cfg = get_fyers_config()
    fyers_status = test_fyers_connection()
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    return render_template(
        "auth.html",
        page_title="Fyers Authorization & Token Setup",
        active_nav="auth",
        cfg=cfg,
        fyers_status=fyers_status,
        auth_result=auth_result,
        now_str=now_str,
        active_feed_index=get_active_feed_index(),
    )


@app.route("/manual-odometer")
def manual_odometer_page():
    return render_template("manual_odometer.html")

@app.route("/odometer-charts")
def odometer_charts_page():
    return render_template("odometer_charts.html")

@app.route("/<index_slug>")
def single_index_page(index_slug: str):
    key = index_slug.upper()
    active_feed = get_active_feed_index()
    if key not in INDEX_CONFIGS:
        states, sources, fyers_status = _build_all_states()
        return render_template(
            "combined.html",
            page_title="Combined Signal Command Center",
            active_nav="combined",
            states=states,
            sources=sources,
            fyers_status=fyers_status,
            events=get_recent_events(15),
            rules=COMMON_RULES,
            now_str=datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            active_feed_index=active_feed,
        ), 404

    if key == "SENSEX":
        try:
            _df_sx, _src_sx = fetch_latest_candles("SENSEX", allow_fyers=True)
        except Exception:
            pass
    states, sources, fyers_status = _build_all_states()
    state = next(item for item in states if item["index_key"] == key)
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    return render_template(
        "index_page.html",
        page_title=f"{state['index_name']} Live Signal & Rules",
        active_nav=key.lower(),
        state=state,
        source=sources[key],
        fyers_status=fyers_status,
        events=[ev for ev in get_recent_events(25) if ev["index"] == key][:10],
        rules=COMMON_RULES,
        now_str=now_str,
        all_index_keys=list(INDEX_CONFIGS.keys()),
        active_feed_index=active_feed,
    )


@app.route("/api/fyers/connect", methods=["POST"])
def api_fyers_connect():
    payload = request.get_json(silent=True) or {}
    if payload.get("auth_code") or payload.get("direct_token") or payload.get("client_id"):
        res = save_or_authorize_fyers(
            client_id=payload.get("client_id", ""),
            secret_key=payload.get("secret_key", ""),
            redirect_uri=payload.get("redirect_uri", ""),
            auth_code=payload.get("auth_code", ""),
            direct_token=payload.get("direct_token", ""),
        )
        return jsonify(res)
    status = test_fyers_connection()
    return jsonify({"ok": status["connected"], "message": status["message"], "status": status})


@app.route("/api/monitor/<index_slug>/start", methods=["POST"])
def api_monitor_start(index_slug: str):
    key = index_slug.upper()
    if key not in INDEX_CONFIGS:
        return jsonify({"error": "Unknown index"}), 404
    body = request.get_json(silent=True) or {}
    rec = start_monitored_trade(
        index_key=key,
        direction=body.get("direction", "CALL"),
        entry_price=float(body["entry_price"]),
        sl_price=float(body["sl_price"]),
        target_price=float(body["target_price"]) if body.get("target_price") is not None else None,
        session_date=body.get("session_date"),
        weekday=body.get("weekday"),
        entry_time=body.get("entry_time"),
    )
    return jsonify({"ok": True, "monitored_trade": rec})


@app.route("/api/monitor/<index_slug>/close", methods=["POST"])
def api_monitor_close(index_slug: str):
    key = index_slug.upper()
    if key not in INDEX_CONFIGS:
        return jsonify({"error": "Unknown index"}), 404
    body = request.get_json(silent=True) or {}
    closed = close_monitored_trade(
        index_key=key,
        exit_price=float(body["exit_price"]),
        exit_reason=body.get("exit_reason", "MANUAL_EXIT"),
        exit_time=body.get("exit_time"),
    )
    if not closed:
        return jsonify({"ok": False, "message": "No active monitored trade for index"}), 404
    return jsonify({"ok": True, "closed_trade": closed})


@app.route("/api/events")
def api_events():
    idx = (request.args.get("index") or "").upper()
    evs = get_recent_events(40)
    if idx in INDEX_CONFIGS:
        evs = [e for e in evs if e["index"] == idx]
    return jsonify({"events": evs[:20]})


@app.route("/api/chart/<index_slug>")
def api_chart(index_slug: str):
    key = index_slug.upper()
    if key not in INDEX_CONFIGS:
        return jsonify({"error": "Unknown index"}), 404

    df, src = fetch_latest_candles(key, allow_fyers=(key == get_active_feed_index()))
    work = df.copy()
    ts = pd.to_datetime(work["timestamp_ist"], errors="coerce")
    if ts.isna().all() and "epoch" in work.columns:
        ts = pd.to_datetime(work["epoch"], unit="s", utc=True).dt.tz_convert(IST)
    work["ts"] = ts
    work = work.dropna(subset=["ts"]).sort_values("ts").tail(50).reset_index(drop=True)
    work["sma2"] = work["close"].rolling(2).mean()
    work["sma10"] = work["close"].rolling(10).mean()

    bars = [
        {
            "time": r["ts"].strftime("%d %b %H:%M"),
            "open": round(float(r["open"]), 2),
            "high": round(float(r["high"]), 2),
            "low": round(float(r["low"]), 2),
            "close": round(float(r["close"]), 2),
            "sma2": round(float(r["sma2"]), 2) if pd.notna(r["sma2"]) else None,
            "sma10": round(float(r["sma10"]), 2) if pd.notna(r["sma10"]) else None,
        }
        for _, r in work.iterrows()
    ]
    return jsonify({"index": key, "source": src, "bars": bars})


@app.route("/api/analytics/<scope>")
def api_analytics(scope: str):
    mode = request.args.get("mode", "refined")
    page = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 15))
    weekday = request.args.get("weekday", "")
    direction = request.args.get("direction", "")
    exit_reason = request.args.get("exit_reason", "")
    sort_by = request.args.get("sort_by", "session_date")
    sort_dir = request.args.get("sort_dir", "desc")
    from_date = request.args.get("from_date", "")
    to_date = request.args.get("to_date", "")
    from_time = request.args.get("from_time", "")
    to_time = request.args.get("to_time", "")
    preset = request.args.get("preset", "")
    target_bucket = request.args.get("target_bucket", "")
    source = request.args.get("source", "both")
    min_target_raw = request.args.get("min_target_pct", "").strip()
    min_target_pct = float(min_target_raw) if min_target_raw else None
    def _opt_flt(name: str) -> float | None:
        raw = request.args.get(name, "").strip()
        return float(raw) if raw else None
    min_points = _opt_flt("min_points")
    max_points = _opt_flt("max_points")
    min_r_pct = _opt_flt("min_r_pct")
    max_r_pct = _opt_flt("max_r_pct")
    data = build_historical_analytics(
        scope=scope,
        mode=mode,
        page=page,
        per_page=per_page,
        weekday_filter=weekday,
        direction_filter=direction,
        exit_filter=exit_reason,
        sort_by=sort_by,
        sort_dir=sort_dir,
        from_date=from_date,
        to_date=to_date,
        from_time=from_time,
        to_time=to_time,
        preset=preset,
        min_target_pct=min_target_pct,
        target_bucket=target_bucket,
        source=source,
        min_points=min_points,
        max_points=max_points,
        min_r_pct=min_r_pct,
        max_r_pct=max_r_pct,
    )
    return jsonify(data)


_LAST_SWITCH_FETCH: dict[str, float] = {}
_SWITCH_COOLDOWN_SEC = 10.0



@app.route("/api/feed/source", methods=["GET", "POST"])
def api_feed_source():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        chosen = set_feed_source_mode(data.get("mode") or data.get("source") or "EXCEL_FEED")
        return jsonify({"ok": True, "feed_source": chosen, "modes": list(FEED_SOURCE_MODES)})
    return jsonify({"ok": True, "feed_source": get_feed_source_mode(), "modes": list(FEED_SOURCE_MODES)})

@app.route("/api/feed/active", methods=["GET", "POST"])
def api_feed_active():
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        target = str(
            body.get("index_key") or body.get("index") or request.args.get("index_key") or ""
        ).strip().upper()
        if target not in INDEX_CONFIGS:
            return jsonify({"ok": False, "error": f"Unknown index: {target}"}), 400

        prev_active = get_active_feed_index()
        active = set_active_feed_index(target)

        now_mono = time.monotonic()
        last_ts = _LAST_SWITCH_FETCH.get(active, 0.0)
        hydrated = False
        source = None
        if (now_mono - last_ts) >= _SWITCH_COOLDOWN_SEC:
            _LAST_SWITCH_FETCH[active] = now_mono
            try:
                _, source = fetch_latest_candles(
                    active,
                    allow_fyers=True,
                    force_refresh=True,
                )
                hydrated = True
            except Exception as exc:
                print(f"[Feed switch catch-up warning] {active} (from {prev_active}): {exc}")

        return jsonify({
            "ok": True,
            "previous_index": prev_active,
            "active_index": active,
            "hydrated": hydrated,
            "source": source,
        })
    return jsonify({"ok": True, "active_index": get_active_feed_index()})


_API_STATUS_CACHE = {"ts": 0.0, "payload": None, "refreshing": False}
_API_STATUS_TTL_SEC = 2.0


def _refresh_api_status_cache():
    import time
    try:
        states, sources, fyers_status = _build_all_states()
        payload = {
            "updated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "fyers": fyers_status,
            "active_feed_index": get_active_feed_index(),
            "rules": COMMON_RULES,
            "sources": sources,
            "events": get_recent_events(15),
            "indices": states,
            "cached": False,
        }
        _API_STATUS_CACHE["ts"] = time.monotonic()
        _API_STATUS_CACHE["payload"] = payload
    finally:
        _API_STATUS_CACHE["refreshing"] = False


def _is_excel_feed_active():
    try:
        for fn_name in ("get_feed_source_mode", "_get_feed_source_mode", "current_feed_source"):
            fn = globals().get(fn_name)
            if callable(fn):
                val = str(fn() or "").strip().upper()
                if val:
                    return val == "EXCEL_FEED"
        for var_name in ("_FEED_SOURCE_MODE", "FEED_SOURCE_MODE", "ACTIVE_FEED_SOURCE"):
            v = globals().get(var_name)
            if isinstance(v, str) and v.strip():
                return v.strip().upper() == "EXCEL_FEED"
    except Exception:
        pass
    return True

def _read_excel_ltp_map():
    out = {}
    try:
        cache = globals().get("_EXCEL_LIVE_CACHE") or {}
        rows = cache.get("EXCEL")
        has_live_ltp = any(
            isinstance(r, dict) and r.get("ltp") is not None and float(r.get("ltp") or 0) > 0
            for r in (rows or [])
        )
        if not has_live_ltp:
            snap_rows = _load_excel_snapshot()
            if snap_rows:
                rows = snap_rows
        if not rows and isinstance(cache, dict):
            for v in cache.values():
                if isinstance(v, list) and v and isinstance(v[0], dict) and ("ltp" in v[0] or "symbol" in v[0]):
                    rows = v
                    break
        for row in (rows or []):
            if not isinstance(row, dict):
                continue
            sym = str(row.get("symbol") or row.get("index_key") or row.get("mapped_index") or "").strip().upper()
            if "BANK" in sym:
                key = "BANKNIFTY"
            elif "FIN" in sym:
                key = "FINNIFTY"
            elif "NIFTY" in sym:
                key = "NIFTY50"
            elif "SENSEX" in sym:
                key = "SENSEX"
            elif "GOLD" in sym:
                key = "GOLDPETAL"
            else:
                key = sym
            raw_ltp = row.get("ltp")
            if raw_ltp is None:
                raw_ltp = row.get("price")
            try:
                val = float(raw_ltp)
            except Exception:
                val = None
            _min_spot_floor = {
                "NIFTY50": 5000.0,
                "BANKNIFTY": 10000.0,
                "FINNIFTY": 5000.0,
                "SENSEX": 15000.0,
            }.get(key, 0.0)
            if key and val is not None and val > 0:
                if _min_spot_floor > 0 and val < _min_spot_floor:
                    continue
                out[key] = val
    except Exception as exc:
        print("[EXCEL_HOOK_ERR read]:", exc, flush=True)
    return out

def _detect_symbol_from_text(s):
    up = str(s or "").upper()
    if "BANKNIFTY" in up or "BANK NIFTY" in up or "NIFTYBANK" in up:
        return "BANKNIFTY"
    if "FINNIFTY" in up or "FIN NIFTY" in up:
        return "FINNIFTY"
    if "NIFTY" in up:
        return "NIFTY50"
    if "SENSEX" in up:
        return "SENSEX"
    if "GOLD" in up:
        return "GOLDPETAL"
    return ""

def _inject_excel_into_obj(obj, ltp_map, current_sym=""):
    price_keys = {
        "spot", "spot_price", "live_ltp", "last_close", "ltp",
        "last_price", "live_price", "current_price", "index_spot",
        "spot_ltp", "tick_ltp", "last"
    }
    source_keys = {"source", "data_source", "feed_source", "provider", "price_source"}

    if isinstance(obj, dict):
        sym_here = (
            _detect_symbol_from_text(obj.get("index_key"))
            or _detect_symbol_from_text(obj.get("symbol"))
            or _detect_symbol_from_text(obj.get("index"))
            or _detect_symbol_from_text(obj.get("index_name"))
            or _detect_symbol_from_text(obj.get("name"))
            or current_sym
        )
        px = ltp_map.get(sym_here) if sym_here else None
        _min_inj_floor = {
            "NIFTY50": 5000.0,
            "BANKNIFTY": 10000.0,
            "FINNIFTY": 5000.0,
            "SENSEX": 15000.0,
        }.get(sym_here, 0.0)
        if px is not None and (_min_inj_floor <= 0 or float(px) >= _min_inj_floor):
            _now_xl = datetime.now(IST)
            _mins_now = _now_xl.hour * 60 + _now_xl.minute
            _last_closed_m = max(9 * 60 + 15, ((_mins_now - 15) // 15) * 15)
            _bar_hm = f"{_last_closed_m // 60:02d}:{_last_closed_m % 60:02d}"
            for k, v in list(obj.items()):
                kl = str(k).lower()
                if kl in price_keys:
                    if isinstance(v, (int, float)) or v is None or (isinstance(v, str) and v.replace(".", "", 1).isdigit()):
                        obj[k] = px
                elif kl in source_keys:
                    obj[k] = "EXCEL_FEED" if kl == "feed_source" else "EXCEL_LIVE_15M"
            if "session_date" in obj:
                obj["session_date"] = _now_xl.strftime("%Y-%m-%d")
            if "weekday" in obj:
                obj["weekday"] = _now_xl.strftime("%A")
            if "last_bar_time" in obj:
                obj["last_bar_time"] = _bar_hm
        for k, v in list(obj.items()):
            next_sym = _detect_symbol_from_text(k) or sym_here
            _inject_excel_into_obj(v, ltp_map, next_sym)
    elif isinstance(obj, list):
        for item in obj:
            _inject_excel_into_obj(item, ltp_map, current_sym)

@app.route("/api/status")
def api_status():
    import traceback
    try:
        return _api_status_inner()
    except Exception:
        return jsonify({"error": traceback.format_exc()}), 500

def _api_status_inner():
    import threading, time
    now_ts = time.monotonic()
    cached = _API_STATUS_CACHE.get("payload")
    age = now_ts - float(_API_STATUS_CACHE.get("ts") or 0.0)

    if cached is not None:
        if age >= _API_STATUS_TTL_SEC and not _API_STATUS_CACHE.get("refreshing"):
            _API_STATUS_CACHE["refreshing"] = True
            threading.Thread(target=_refresh_api_status_cache, daemon=True).start()
        resp = dict(cached)
        resp["updated_ist"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        resp["cached"] = age < _API_STATUS_TTL_SEC
        resp["stale_refreshing"] = bool(_API_STATUS_CACHE.get("refreshing"))
        if _is_excel_feed_active():
            try:
                _m = _read_excel_ltp_map()
                if _m:
                    _inject_excel_into_obj(resp, _m)
            except Exception as _inj_exc:
                resp["_excel_inject_err"] = repr(_inj_exc)
        return jsonify(resp)

    try:
        _refresh_api_status_cache()
        fresh = _API_STATUS_CACHE.get("payload")
        if fresh is not None:
            resp = dict(fresh)
            resp["cached"] = False
            if _is_excel_feed_active():
                try:
                    _m = _read_excel_ltp_map()
                    if _m:
                        _inject_excel_into_obj(resp, _m)
                except Exception as _inj_exc:
                    resp["_excel_inject_err"] = repr(_inj_exc)
            return jsonify(resp)
        return jsonify({
            "updated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "indices": [],
            "cached": False,
        })
    except Exception as exc:
        return jsonify({
            "error": str(exc),
            "updated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "indices": [],
        }), 500
@app.route("/watchlist")
def watchlist_page():
    return render_template("watchlist.html")


@app.route("/api/watchlist", methods=["GET", "POST"])
def api_watchlist():
    from watchlist_manager import MAX_WATCHLIST_ITEMS, fetch_watchlist_quotes
    selected = None
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        raw_ids = payload.get("selected_ids")
        if isinstance(raw_ids, list) and len(raw_ids) > MAX_WATCHLIST_ITEMS:
            return jsonify({"error": f"Maximum {MAX_WATCHLIST_ITEMS} instruments allowed."}), 400
        selected = raw_ids if isinstance(raw_ids, list) else []
    return jsonify(fetch_watchlist_quotes(selected))



@app.route("/api/lifecycle-events")
def api_lifecycle_events():
    from flask import jsonify, request
    from session_lifecycle_tracker import get_session_lifecycle_events

    sess_date = (request.args.get("session_date") or "").strip() or None
    idx_key = (request.args.get("index") or "").strip() or None
    events = get_session_lifecycle_events(session_date=sess_date, index_key=idx_key)
    return jsonify({"events": events, "count": len(events)})



@app.route("/api/signal-diagnostics")
def api_signal_diagnostics():
    from fyers_auth import load_access_token
    from data_provider import fetch_latest_candles
    from signal_engine import INDEX_CONFIGS, evaluate_index_signal

    token_data = None
    auth_ok = False
    auth_detail = "Token missing or unreadable"
    try:
        token_data = load_access_token()
        if isinstance(token_data, dict) and (token_data.get("access_token") or token_data.get("token")):
            auth_ok = True
            auth_detail = "Access token loaded"
        elif token_data:
            auth_ok = True
            auth_detail = "Token object loaded"
    except Exception as exc:
        auth_detail = f"Auth check error: {exc}"

    active_key = "NIFTY50"
    try:
        from data_provider import get_active_feed_index
        active_key = get_active_feed_index() or "NIFTY50"
    except Exception:
        pass
    if active_key not in INDEX_CONFIGS:
        active_key = "NIFTY50"

    feed_ok = False
    feed_detail = "No candles returned"
    signal_ok = False
    signal_detail = "Signal engine did not evaluate"
    sig_summary = {}
    try:
        df, src = fetch_latest_candles(active_key, lookback_days=10, allow_fyers=True, force_refresh=False)
        row_cnt = len(df) if df is not None else 0
        feed_ok = row_cnt > 0
        feed_detail = f"Source: {src} ({row_cnt} bars on {active_key})"
        if row_cnt > 0:
            st = evaluate_index_signal(df, active_key).to_dict()
            signal_ok = True
            signal_detail = f"{st.get('status')} ? {st.get('status_reason')}"
            sig_summary = {
                "index": active_key,
                "bar_time": st.get("last_bar_time"),
                "last_close": st.get("last_close"),
                "armed_dir": st.get("armed_dir"),
                "entry_price": st.get("entry_price"),
                "stop_price": st.get("stop_price"),
                "target_price": st.get("target_price"),
            }
    except Exception as exc:
        feed_detail = f"Feed error: {exc}"

    db_ok = False
    db_detail = "Supabase check skipped"
    try:
        import os
        from urllib.parse import urlparse
        import socket

        db_url = (os.getenv("DATABASE_URL") or "").strip()
        sb_url = (os.getenv("SUPABASE_URL") or "").strip()
        sb_key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_ANON_KEY") or os.getenv("SUPABASE_KEY") or "").strip()

        if db_url:
            if "[YOUR-DATABASE-PASSWORD]" in db_url:
                db_detail = "DATABASE_URL contains placeholder password"
            else:
                parsed = urlparse(db_url)
                host = parsed.hostname or ""
                port = parsed.port or 5432
                connected = False
                for mod_name in ("psycopg", "psycopg2"):
                    try:
                        drv = __import__(mod_name)
                        with drv.connect(db_url, connect_timeout=4) as conn:
                            with conn.cursor() as cur:
                                cur.execute("SELECT 1")
                                cur.fetchone()
                        db_ok = True
                        db_detail = f"Connected via DATABASE_URL ({host}:{port})"
                        connected = True
                        break
                    except Exception as drv_exc:
                        if mod_name == "psycopg2":
                            db_detail = f"DATABASE_URL query failed: {drv_exc}"
                if not connected and host:
                    try:
                        with socket.create_connection((host, port), timeout=4):
                            db_ok = True
                            db_detail = f"Reachable via DATABASE_URL ({host}:{port})"
                    except Exception as sock_exc:
                        db_ok = False
                        db_detail = f"DATABASE_URL unreachable ({host}:{port}): {sock_exc}"
        elif sb_url and sb_key:
            import urllib.request
            req = urllib.request.Request(
                sb_url.rstrip("/") + "/rest/v1/signals?select=id&limit=1",
                headers={"apikey": sb_key, "Authorization": f"Bearer {sb_key}"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                db_ok = 200 <= resp.status < 300
                db_detail = f"Connected (HTTP {resp.status})"
        else:
            db_detail = "DATABASE_URL and Supabase REST env vars missing"
    except Exception as exc:
        db_detail = f"Supabase unreachable: {exc}"

    return jsonify({
        "auth": {"ok": auth_ok, "detail": auth_detail},
        "feed": {"ok": feed_ok, "detail": feed_detail},
        "supabase": {"ok": db_ok, "detail": db_detail},
        "signal": {"ok": signal_ok, "detail": signal_detail, "summary": sig_summary},
    })



@app.route("/real-pnl", methods=["GET"])
def real_pnl_page():
    from real_trade_pnl import build_pnl_summary, list_trades
    return render_template(
        "real_trade_pnl.html",
        rows=list_trades(),
        summary=build_pnl_summary(),
        today_ist=datetime.now(IST).strftime("%Y-%m-%d"),
    )


@app.route("/api/real-pnl", methods=["GET", "POST"])
def api_real_pnl():
    from real_trade_pnl import add_or_update_trade, build_pnl_summary, list_trades
    if request.method == "GET":
        return jsonify({
            "ok": True,
            "rows": list_trades(),
            "summary": build_pnl_summary(),
        })

    data = request.get_json(silent=True) or request.form.to_dict() or {}
    row_id_raw = data.get("id")
    row_id = int(row_id_raw) if row_id_raw not in (None, "", "null") else None

    net_raw = data.get("net_pnl")
    net_val = None if net_raw in (None, "", "null") else float(net_raw)

    target_raw = data.get("target_100_hit", False)
    if isinstance(target_raw, str):
        target_hit = target_raw.strip().lower() in ("1", "true", "yes", "on")
    else:
        target_hit = bool(target_raw)

    entry = {
        "trade_date": data.get("trade_date") or datetime.now(IST).strftime("%Y-%m-%d"),
        "index_monitored": data.get("index_monitored") or "NIFTY50",
        "instrument_detail": data.get("instrument_detail") or "",
        "lots_purchased": float(data.get("lots_purchased") or 1),
        "exit_pct": data.get("exit_pct"),
        "target_100_hit": target_hit,
        "mtm_pnl": float(data.get("mtm_pnl") or 0.0),
        "net_pnl": net_val,
        "notes": data.get("notes") or "",
    }
    saved = add_or_update_trade(entry, row_id=row_id)
    return jsonify({
        "ok": True,
        "row": saved,
        "rows": list_trades(),
        "summary": build_pnl_summary(),
    })


@app.route("/api/real-pnl/<int:row_id>", methods=["DELETE"])
def api_real_pnl_delete(row_id: int):
    from real_trade_pnl import build_pnl_summary, delete_trade, list_trades
    ok = delete_trade(row_id)
    return jsonify({
        "ok": ok,
        "rows": list_trades(),
        "summary": build_pnl_summary(),
    }), (200 if ok else 404)


@app.route("/api/real-pnl/funds", methods=["GET", "POST"])
def api_real_pnl_funds():
    from real_trade_pnl import (
        add_or_update_fund_flow,
        build_fund_summary,
        build_pnl_summary,
        list_fund_flows,
        list_trades,
    )
    if request.method == "GET":
        flows = list_fund_flows(force_supabase=True)
        rows = list_trades(force_supabase=True)
        fs = build_fund_summary(flows)
        ps = build_pnl_summary(rows)
        ps["funds"] = fs
        ps["reconciled_equity"] = round(float(fs.get("net_capital") or 0.0) + float(ps.get("net_pnl") or 0.0), 2)
        return jsonify({
            "ok": True,
            "funds": flows,
            "fund_summary": fs,
            "summary": ps,
        })

    data = request.get_json(silent=True) or request.form.to_dict() or {}
    fid_raw = data.get("id")
    fid = int(fid_raw) if fid_raw not in (None, "", "null") and str(fid_raw).isdigit() else None
    entry = {
        "entry_date": data.get("entry_date") or datetime.now(IST).strftime("%Y-%m-%d"),
        "flow_type": data.get("flow_type") or "INFUSION",
        "amount": data.get("amount") or 0.0,
        "mode": data.get("mode") or "",
        "notes": data.get("notes") or "",
    }
    res = add_or_update_fund_flow(entry, flow_id=fid)
    flows = list_fund_flows(force_supabase=True)
    rows = list_trades(force_supabase=True)
    fs = build_fund_summary(flows)
    ps = build_pnl_summary(rows)
    ps["funds"] = fs
    ps["reconciled_equity"] = round(float(fs.get("net_capital") or 0.0) + float(ps.get("net_pnl") or 0.0), 2)
    return jsonify({
        "ok": True,
        "flow": res.get("flow"),
        "synced_supabase": res.get("synced_supabase"),
        "supabase_error": res.get("supabase_error"),
        "funds": flows,
        "fund_summary": fs,
        "summary": ps,
    })


@app.route("/api/real-pnl/funds/<int:flow_id>", methods=["DELETE"])
def api_real_pnl_funds_delete(flow_id: int):
    from real_trade_pnl import (
        build_fund_summary,
        build_pnl_summary,
        delete_fund_flow,
        list_fund_flows,
        list_trades,
    )
    delete_fund_flow(flow_id)
    flows = list_fund_flows(force_supabase=True)
    rows = list_trades(force_supabase=True)
    fs = build_fund_summary(flows)
    ps = build_pnl_summary(rows)
    ps["funds"] = fs
    ps["reconciled_equity"] = round(float(fs.get("net_capital") or 0.0) + float(ps.get("net_pnl") or 0.0), 2)
    return jsonify({
        "ok": True,
        "deleted_id": flow_id,
        "funds": flows,
        "fund_summary": fs,
        "summary": ps,
    })


@app.route("/api/real-pnl/upload", methods=["POST"])
def api_real_pnl_upload():
    try:
        payload = request.get_json(silent=True) or {}
        csv_text = payload.get("csv_text") or ""
        if not csv_text and "file" in request.files:
            raw_bytes = request.files["file"].read()
            csv_text = raw_bytes.decode("utf-8-sig", errors="replace")
        fallback_date = (payload.get("trade_date_fallback") or request.form.get("trade_date_fallback") or "").strip() or None

        if not str(csv_text).strip():
            return jsonify({"ok": False, "error": "CSV file is empty."}), 400

        from real_trade_pnl import import_fyers_pnl_csv, import_fyers_ledger_funds_csv

        low = csv_text.lower()
        if "transaction type" in low and "running balance" in low:
            f_res = import_fyers_ledger_funds_csv(csv_text)
            if f_res.get("error"):
                return jsonify({"ok": False, "file_kind": "ledger", "error": f_res["error"]}), 400
            return jsonify({
                "ok": True,
                "file_kind": "ledger",
                "funds_added": int(f_res.get("added", 0)),
                "funds_skipped": int(f_res.get("skipped", 0)),
                "fund_summary": f_res.get("fund_summary"),
            })

        if ("realised p&l summary" in low or "expenses summary" in low) and "symbol name" not in low and "buy qty" not in low:
            return jsonify({
                "ok": True,
                "file_kind": "tax_pnl",
                "imported_count": 0,
                "skipped_dups": 0,
                "note": "Tax P&L summary report recognized (summary-only; no trade rows to import).",
            })

        result = import_fyers_pnl_csv(csv_text, trade_date_fallback=fallback_date)
        status_code = 200 if result.get("ok", True) else 400
        result.setdefault("file_kind", "realised_pnl")
        return jsonify(result), status_code
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/odometer")
def odometer_page():
    return render_template("odometer.html")


@app.route("/custom-odometer")
def custom_odometer_page():
    return render_template("custom_odometer.html")



# --- Hybrid Live Pipeline (Excel COM + FYERS API + Persistent Cache) ---
_PIPELINE_CACHE_FILE = Path(__file__).resolve().parent / "data" / "excel_live_cache.json"
_PIPELINE_STATE = {
    "workbook": r"D:\Fyers one book.xlsm",
    "sheet": "Sheet1",
    "heartbeat": "",
    "live_status": "WAITING",
    "updated_at": "",
    "updated_epoch": 0.0,
    "items": [],
}


def _load_pipeline_cache() -> dict:
    try:
        if _PIPELINE_CACHE_FILE.exists():
            return json.loads(_PIPELINE_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _save_pipeline_cache(payload: dict) -> None:
    try:
        _PIPELINE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PIPELINE_CACHE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


@app.route("/live-pipeline")
def page_live_pipeline():
    return render_template("live_pipeline.html", page_title="Hybrid Live Market Pipeline")


@app.route("/api/live-pipeline")
def api_live_pipeline():
    now_ep = time.time()
    cached = _load_pipeline_cache()

    # Check FYERS auth status safely
    fyers_connected = False
    fyers_detail = "Token not loaded"
    try:
        from fyers_auth import load_access_token
        td = load_access_token()
        if isinstance(td, dict) and (td.get("access_token") or td.get("token")):
            fyers_connected = True
            fyers_detail = "FYERS access token active"
        elif td:
            fyers_connected = True
            fyers_detail = "FYERS token object loaded"
    except Exception as exc:
        fyers_detail = f"FYERS auth check: {exc}"

    live_items = _PIPELINE_STATE.get("items") or []
    cached_items = cached.get("items") or []
    is_fresh = (now_ep - float(_PIPELINE_STATE.get("updated_epoch") or 0.0)) <= 5.0 and len(live_items) > 0

    active_items = live_items if is_fresh else cached_items
    layer_tag = "EXCEL LIVE" if is_fresh else ("CACHED" if cached_items else "WAITING")

    enriched = []
    for it in active_items:
        row = dict(it)
        row["active_layer"] = layer_tag
        enriched.append(row)

    # Ensure GOLDPETAL and NIFTY50 cards always exist even before first Excel push
    existing_syms = {str(x.get("symbol") or "").upper() for x in enriched}
    if "GOLDPETAL" not in existing_syms:
        enriched.insert(0, {
            "symbol": "GOLDPETAL",
            "category": "NEAR_FUTURE",
            "segment": "MCX NEAR FUTURE (Active till 11:30 PM IST)",
            "cell_ref": "Sheet1!A3",
            "ltp": 0.0,
            "prev_ltp": 0.0,
            "tick_delta": 0.0,
            "tick_count": 0,
            "active_layer": "WAITING",
        })
    if "NIFTY50" not in existing_syms:
        enriched.append({
            "symbol": "NIFTY50",
            "category": "INDEX",
            "segment": "NSE SPOT (Session Closed - Opens 9:15 AM IST)",
            "cell_ref": "Sheet1!A2",
            "ltp": 25893.25,
            "prev_ltp": 25893.25,
            "tick_delta": 0.0,
            "tick_count": 0,
            "active_layer": "CACHED",
        })

    return jsonify({
        "ok": True,
        "excel": {
            "connected": is_fresh,
            "workbook": _PIPELINE_STATE.get("workbook") or cached.get("workbook") or r"D:\Fyers one book.xlsm",
            "sheet": _PIPELINE_STATE.get("sheet") or cached.get("sheet") or "Sheet1",
            "heartbeat": _PIPELINE_STATE.get("heartbeat") or cached.get("heartbeat") or "",
            "live_status": (_PIPELINE_STATE.get("live_status") if is_fresh else "CACHED"),
            "updated_at": _PIPELINE_STATE.get("updated_at") or cached.get("saved_at") or "",
        },
        "fyers": {
            "connected": fyers_connected,
            "detail": fyers_detail,
        },
        "cache": {
            "file": str(_PIPELINE_CACHE_FILE),
            "saved_at": cached.get("saved_at") or "",
        },
        "items": enriched,
    })


EXCEL_LIVE_DEFAULT_ITEMS = [
    {"category": "INDEX", "symbol": "NIFTY50", "segment": "NSE:NIFTY50-INDEX (Sheet1!A2)", "ltp": 0.0, "prev_close": 0.0, "vwap": 0.0, "cell_ref": "Sheet1!A2"},
    {"category": "NEAR_FUTURE", "symbol": "GOLDPETAL", "segment": "MCX:GOLDPETAL26DECFUT (Sheet1!A3)", "ltp": 0.0, "prev_close": 0.0, "vwap": 0.0, "cell_ref": "Sheet1!A3"},
]
_EXCEL_LIVE_CACHE = {
    "EXCEL": [dict(x) for x in EXCEL_LIVE_DEFAULT_ITEMS],
}
_EXCEL_LIVE_META = {
    "workbook": r"D:\Fyers one book.xlsm",
    "sheet": "Sheet1",
    "heartbeat": "",
    "live_status": "WAITING",
}


@app.route("/excel-live", methods=["GET"])
def excel_live_page():
    return render_template("excel_live.html", initial_items=_EXCEL_LIVE_CACHE["EXCEL"])


@app.route("/api/excel-live/state", methods=["GET"])
def api_excel_live_state():
    src = (request.args.get("source") or "EXCEL").upper()
    if src not in _EXCEL_LIVE_CACHE:
        src = "EXCEL"
    items_out = [dict(x) if isinstance(x, dict) else x for x in (_EXCEL_LIVE_CACHE.get(src) or [])]
    try:
        has_xl_nifty = any(
            isinstance(it, dict)
            and str(it.get("symbol") or "").strip().upper() in ("NIFTY50", "NIFTY 50", "NIFTY")
            and float(it.get("ltp") or 0.0) > 5000.0
            for it in items_out
        )
        if not has_xl_nifty and not is_fyers_api_cut():
            from data_provider import fetch_latest_candles
            df_n, n_src = fetch_latest_candles("NIFTY50", allow_fyers=True)
            lq = (df_n.attrs or {}).get("live_quote") if hasattr(df_n, "attrs") else {}
            px = float(lq.get("ltp") or 0.0) if isinstance(lq, dict) else 0.0
            if px <= 5000.0 and df_n is not None and not df_n.empty:
                px = float(df_n.iloc[-1].get("close") or 0.0)
            if px > 5000.0:
                updated = False
                for it in items_out:
                    if isinstance(it, dict) and str(it.get("symbol") or "").strip().upper() in ("NIFTY50", "NIFTY 50", "NIFTY"):
                        it["ltp"] = px
                        it["source"] = n_src or "FYERS_LIVE"
                        updated = True
                if not updated:
                    items_out.insert(0, {"category": "INDEX", "symbol": "NIFTY50", "segment": "NSE:NIFTY50-INDEX", "ltp": px, "source": n_src or "FYERS_LIVE"})
    except Exception:
        pass
    return jsonify({
        "ok": True,
        "source": src,
        "meta": _EXCEL_LIVE_META,
        "items": items_out,
    })


def _save_excel_snapshot(items):
    try:
        import json as _js
        from pathlib import Path as _P
        snap_file = _P(__file__).resolve().parent / ".excel_live_latest.json"
        snap_file.write_text(_js.dumps({"items": items or []}), encoding="utf-8")
    except Exception:
        pass

def _load_excel_snapshot():
    try:
        import json as _js
        from pathlib import Path as _P
        snap_file = _P(__file__).resolve().parent / ".excel_live_latest.json"
        if snap_file.exists():
            data = _js.loads(snap_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                return data["items"]
    except Exception:
        pass
    return []

@app.route("/api/excel-live/push", methods=["POST"])
def api_excel_live_push():
    body = request.get_json(silent=True) or {}
    src = str(body.get("source") or "EXCEL").upper()
    if src not in _EXCEL_LIVE_CACHE:
        src = "EXCEL"
    incoming = body.get("items") or []
    if isinstance(incoming, list):
        current = {str(x.get("symbol") or "").upper(): dict(x) for x in _EXCEL_LIVE_CACHE[src]}
        for row in incoming:
            if isinstance(row, dict) and row.get("symbol"):
                sym = str(row["symbol"]).strip().upper()
                merged = current.get(sym, {
                    "category": "INDEX",
                    "symbol": sym,
                    "segment": "LIVE",
                    "ltp": 0.0,
                    "prev_close": 0.0,
                    "vwap": 0.0,
                    "cell_ref": "",
                })
                incoming_cat = str(row.get("category") or "").strip().upper()
                incoming_seg = str(row.get("segment") or "").strip().upper()
                is_opt_row = (incoming_cat == "OPTION") or ("NFO:" in incoming_seg) or (" CE" in incoming_seg) or (" PE" in incoming_seg)
                existing_ltp = float(current.get(sym, {}).get("ltp") or 0.0)
                existing_cat = str(current.get(sym, {}).get("category") or "").strip().upper()
                if sym == "NIFTY50" and is_opt_row and existing_cat == "INDEX" and existing_ltp > 1000:
                    opt_strike = str(row.get("strikeprice") or row.get("strike") or "").strip()
                    opt_cp = str(row.get("optype") or row.get("option_type") or "").strip().upper()
                    opt_key = "_".join(p for p in ("NIFTY_OPT", opt_strike, opt_cp) if p) or "NIFTY_OPT"
                    opt_merged = dict(row)
                    opt_merged["symbol"] = opt_key
                    opt_merged["category"] = "OPTION"
                    current[opt_key] = opt_merged
                else:
                    merged.update(row)
                    merged["symbol"] = sym
                    current[sym] = merged
        ordered_syms = [x["symbol"] for x in EXCEL_LIVE_DEFAULT_ITEMS if x["symbol"] in current] + [
            k for k in current.keys() if k not in {x["symbol"] for x in EXCEL_LIVE_DEFAULT_ITEMS}
        ]
        _EXCEL_LIVE_CACHE[src] = [current[k] for k in ordered_syms]
        _save_excel_snapshot(_EXCEL_LIVE_CACHE[src])
    for k in ("workbook", "sheet", "heartbeat", "live_status"):
        if k in body and body[k] is not None:
            _EXCEL_LIVE_META[k] = str(body[k])
    if src == "EXCEL":
        import time as _py_time
        ts_str = _py_time.strftime("%Y-%m-%d %H:%M:%S")
        _PIPELINE_STATE["workbook"] = str(body.get("workbook") or _PIPELINE_STATE["workbook"])
        _PIPELINE_STATE["sheet"] = str(body.get("sheet") or _PIPELINE_STATE["sheet"])
        _PIPELINE_STATE["heartbeat"] = str(body.get("heartbeat") or "")
        _PIPELINE_STATE["live_status"] = str(body.get("live_status") or "LIVE")
        _PIPELINE_STATE["updated_at"] = ts_str
        _PIPELINE_STATE["updated_epoch"] = _py_time.time()
        _PIPELINE_STATE["items"] = list(body.get("items") or _EXCEL_LIVE_CACHE[src])
        _save_pipeline_cache({
            "workbook": _PIPELINE_STATE["workbook"],
            "sheet": _PIPELINE_STATE["sheet"],
            "heartbeat": _PIPELINE_STATE["heartbeat"],
            "saved_at": ts_str,
            "items": _PIPELINE_STATE["items"],
        })

    return jsonify({
        "ok": True,
        "source": src,
        "meta": _EXCEL_LIVE_META,
        "count": len(_EXCEL_LIVE_CACHE[src]),
        "items": _EXCEL_LIVE_CACHE[src],
    })



@app.route("/api/feed/fyers-cut", methods=["GET", "POST"])
def api_feed_fyers_cut():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        if "cut" in data:
            val = bool(data.get("cut"))
        else:
            val = not is_fyers_api_cut()
        state = set_fyers_api_cut(val)
        return jsonify({"ok": True, "fyers_cut": state})
    return jsonify({"ok": True, "fyers_cut": is_fyers_api_cut()})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5055, debug=False, threaded=True)








# === DIRECT EXCEL SPOT OVERRIDE IN /api/status ===
