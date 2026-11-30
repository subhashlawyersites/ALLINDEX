import json
import threading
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


def _build_all_states() -> tuple[list[dict], dict[str, str], dict]:
    states = []
    sources = {}
    price_snaps = {}
    intraday_candles = {}

    active_feed_key = get_active_feed_index()
    _recent_events_40 = get_recent_events(40)
    for key in INDEX_CONFIGS:
        feed_on = (key == active_feed_key)
        df, src = fetch_latest_candles(key, allow_fyers=feed_on)
        st = evaluate_index_signal(df, key).to_dict()
        live_q = (df.attrs or {}).get("live_quote") if (feed_on and hasattr(df, "attrs")) else {}
        live_ltp = live_q.get("ltp") if isinstance(live_q, dict) else None
        st["live_quote"] = live_q or {}
        st["live_ltp"] = float(live_ltp) if live_ltp is not None else float(st.get("last_close") or 0.0)
        st["data_source"] = src
        st["feed_enabled"] = feed_on
        st["feed_state_label"] = "FEED RECEIVING" if feed_on else "FEED BLOCKED TEMPORARILY"

        last_row = df.iloc[-1] if not df.empty else {}
        spot_now = (
            st["live_ltp"]
            if (feed_on and src == "FYERS_LIVE_15M" and live_ltp is not None)
            else float(last_row.get("close", st["last_close"]))
        )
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
        states.append(st)

    evaluate_monitored_trades_against_market(price_snaps, intraday_candles=intraday_candles)
    active_map = get_active_trades()

    for st in states:
        k = st["index_key"]
        mon = active_map.get(k)
        st["monitored_trade"] = mon
        ref_entry = mon["entry_price"] if mon else st["entry_price"]
        ref_sl = mon["sl_price"] if mon else st["stop_price"]
        ref_dir = mon["direction"] if mon else (st["armed_dir"] or ("PUT" if st["status"].endswith("PUT") else "CALL"))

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
_API_STATUS_TTL_SEC = 3.5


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


@app.route("/api/status")
def api_status():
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
        return jsonify(resp)

    try:
        _refresh_api_status_cache()
        fresh = _API_STATUS_CACHE.get("payload")
        if fresh is not None:
            resp = dict(fresh)
            resp["cached"] = False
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
def api_status():
    import time
    now_ts = time.monotonic()
    cached = _API_STATUS_CACHE.get("payload")
    if cached is not None and (now_ts - float(_API_STATUS_CACHE.get("ts") or 0.0)) < _API_STATUS_TTL_SEC:
        resp = dict(cached)
        resp["updated_ist"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        resp["cached"] = True
        return jsonify(resp)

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
        return jsonify(payload)
    except Exception as exc:
        if cached is not None:
            fallback = dict(cached)
            fallback["updated_ist"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
            fallback["cached"] = True
            fallback["stale_warning"] = str(exc)
            return jsonify(fallback)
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


@app.route("/api/real-pnl/upload", methods=["POST"])
def api_real_pnl_upload():
    try:
        from real_trade_pnl import import_fyers_pnl_csv
        file = request.files.get("file")
        if not file or not getattr(file, "filename", ""):
            return jsonify({"ok": False, "error": "Please choose a .csv file first."}), 400
        raw_bytes = file.read()
        if not raw_bytes:
            return jsonify({"ok": False, "error": "Uploaded file is empty."}), 400
        csv_text = raw_bytes.decode("utf-8-sig", errors="replace")
        fallback_date = request.form.get("trade_date") or datetime.now(IST).strftime("%Y-%m-%d")
        result = import_fyers_pnl_csv(csv_text, trade_date_fallback=fallback_date)
        status_code = 200 if result.get("ok") else 400
        return jsonify(result), status_code
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Upload error: {exc}"}), 500


@app.route("/telemetry", methods=["GET"])
def telemetry_gauge_page():
    return render_template("telemetry_gauge.html")

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5055, debug=False)
