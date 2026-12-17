from typing import Optional
from fyers_auth import get_fyers_client

STRIKE_STEPS = {
    "NIFTY50": 50,
    "SENSEX": 100,
    "BANKNIFTY": 100,
    "FINNIFTY": 50,
}

OPTION_PREFIXES = {
    "NIFTY50": "NSE:NIFTY",
    "SENSEX": "BSE:SENSEX",
    "BANKNIFTY": "NSE:BANKNIFTY",
    "FINNIFTY": "NSE:FINNIFTY",
}

TARGET_PCTS = [50, 60, 70, 80, 90, 100]


def build_target_ladder(
    direction: Optional[str],
    entry_price: Optional[float],
    sl_price: Optional[float],
    current_price: Optional[float],
    lot_size: int = 65,
) -> dict:
    """
    Computes 50%, 60% (primary strategy target), 70%, 80%, 90%, and 100% R target levels
    plus realtime progress from SL (-1.0R / 0% bar) toward 1.0R (100% bar).
    """
    if not direction or entry_price is None or sl_price is None:
        return {
            "active": False,
            "direction": direction,
            "entry": entry_price,
            "sl": sl_price,
            "risk_pts": None,
            "progress_pct": 0.0,
            "milestone_label": "Waiting for signal",
            "levels": [],
        }

    is_call = direction.upper() == "CALL"
    risk_pts = (entry_price - sl_price) if is_call else (sl_price - entry_price)
    if risk_pts <= 0:
        risk_pts = abs(entry_price - sl_price) or 1.0

    levels = []
    for pct in TARGET_PCTS:
        mult = pct / 100.0
        lvl_price = (entry_price + mult * risk_pts) if is_call else (entry_price - mult * risk_pts)
        levels.append({
            "pct": pct,
            "r_mult": round(mult, 2),
            "price": round(lvl_price, 2),
            "is_primary": pct == 60,
        })

    primary_target_price = (entry_price + 0.60 * risk_pts) if is_call else (entry_price - 0.60 * risk_pts)
    primary_leg_pts = max(0.01, abs(primary_target_price - entry_price))

    # Map current_price relative to SL (-1.0R -> 0%) and +1.0R (100%)
    progress_pct = 0.0
    entry_to_target_pct = 0.0
    pts_from_entry = 0.0
    milestone_label = "No live price"
    if current_price is not None and risk_pts > 0:
        if is_call:
            r_progress = (current_price - sl_price) / (2.0 * risk_pts)
            pts_from_entry = round(float(current_price - entry_price), 2)
            raw_tgt_pct = (pts_from_entry / primary_leg_pts) * 100.0
        else:
            r_progress = (sl_price - current_price) / (2.0 * risk_pts)
            pts_from_entry = round(float(entry_price - current_price), 2)
            raw_tgt_pct = (pts_from_entry / primary_leg_pts) * 100.0
        progress_pct = round(max(0.0, min(100.0, r_progress * 100.0)), 1)
        entry_to_target_pct = round(max(0.0, min(100.0, raw_tgt_pct)), 1)

        if (current_price <= sl_price) if is_call else (current_price >= sl_price):
            milestone_label = "At / Invalidated SL (-1.0R)"
        elif pts_from_entry <= 0:
            milestone_label = "Below Entry (0% to Target)"
        elif entry_to_target_pct >= 100.0:
            milestone_label = "Primary Target (0.60R) Reached"
        elif entry_to_target_pct >= 80.0:
            milestone_label = f"{entry_to_target_pct}% to 0.60R Target"
        elif entry_to_target_pct >= 50.0:
            milestone_label = f"{entry_to_target_pct}% to 0.60R Target (Mid-Zone)"
        else:
            milestone_label = f"{entry_to_target_pct}% to 0.60R Target"

    return {
        "active": True,
        "direction": direction.upper(),
        "entry": round(float(entry_price), 2),
        "sl": round(float(sl_price), 2),
        "risk_pts": round(float(risk_pts), 2),
        "reward_60_pts": round(float(primary_leg_pts), 2),
        "sl_to_60_pts": round(float(risk_pts + primary_leg_pts), 2),
        "diff_pts": round(float(primary_leg_pts - risk_pts), 2),
        "lot_size": int(lot_size or 65),
        "risk_lot_val": round(float(risk_pts) * int(lot_size or 65), 2),
        "reward_60_lot_val": round(float(primary_leg_pts) * int(lot_size or 65), 2),
        "diff_lot_val": round(float(primary_leg_pts - risk_pts) * int(lot_size or 65), 2),
        "pts_from_entry": pts_from_entry,
        "entry_to_target_pct": entry_to_target_pct,
        "progress_pct": progress_pct,
        "milestone_label": milestone_label,
        "levels": levels,
    }


def build_strike_ladder(index_key: str, spot_price: float, direction: Optional[str] = None) -> dict:
    """
    Builds ITM1, ATM, and OTM1..OTM10 strike levels for the given index and spot price.
    Attempts live Fyers quote lookup if connected, while remaining usable offline.
    """
    key = index_key.upper()
    step = STRIKE_STEPS.get(key, 50)
    if not spot_price or spot_price <= 0:
        return {"index": key, "step": step, "atm": None, "rows": [], "quote_source": "CALCULATED_ONLY"}

    atm = int(round(float(spot_price) / step) * step)
    opt_dir = (direction or "CALL").upper()
    is_put = opt_dir == "PUT"

    # For CALL: ITM1 is below ATM (-1*step), OTM1..OTM10 are above ATM (+1..+10*step)
    # For PUT:  ITM1 is above ATM (+1*step), OTM1..OTM10 are below ATM (-1..-10*step)
    specs = [("ITM1", -1 if not is_put else 1), ("ATM", 0)]
    for i in range(1, 11):
        offset_step = i if not is_put else -i
        specs.append((f"OTM{i}", offset_step))

    rows = []
    symbol_map = {}
    prefix = OPTION_PREFIXES.get(key)
    opt_suffix = "PE" if is_put else "CE"

    for label, mult in specs:
        strike = atm + (mult * step)
        fyers_sym = f"{prefix}{strike}{opt_suffix}" if prefix else None
        if fyers_sym:
            symbol_map[fyers_sym] = label
        rows.append({
            "label": label,
            "strike": strike,
            "option_type": opt_suffix,
            "symbol": fyers_sym,
            "ltp": None,
        })

    quote_source = "CALCULATED_ONLY"
    client = get_fyers_client()
    if client is not None and symbol_map:
        try:
            q_resp = client.quotes({"symbols": ",".join(symbol_map.keys())})
            if isinstance(q_resp, dict) and q_resp.get("s") == "ok" and q_resp.get("d"):
                ltp_by_sym = {}
                for item in q_resp["d"]:
                    sym = item.get("n") or item.get("symbol")
                    v = item.get("v") or {}
                    if sym and "lp" in v:
                        ltp_by_sym[sym] = v["lp"]
                if ltp_by_sym:
                    quote_source = "FYERS_QUOTES"
                    for r in rows:
                        if r["symbol"] in ltp_by_sym:
                            r["ltp"] = ltp_by_sym[r["symbol"]]
        except Exception:
            pass

    return {
        "index": key,
        "direction": opt_dir,
        "spot": round(float(spot_price), 2),
        "step": step,
        "atm": atm,
        "quote_source": quote_source,
        "rows": rows,
    }
