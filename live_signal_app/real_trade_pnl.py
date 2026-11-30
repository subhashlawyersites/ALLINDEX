from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
LOCAL_STORE_PATH = Path(__file__).resolve().parent.parent / "data" / "real_trade_daily_pnl.json"


def compute_pnl_metrics(mtm_pnl: float, net_pnl: float | None) -> dict[str, Any]:
    mtm = round(float(mtm_pnl or 0.0), 2)
    net = round(float(net_pnl), 2) if net_pnl is not None else None
    charges = round(mtm - net, 2) if net is not None else None
    basis_profit = net if net is not None else mtm
    offering_20 = round(max(0.0, basis_profit) * 0.20, 2)
    return {
        "mtm_pnl": mtm,
        "net_pnl": net,
        "charges": charges,
        "charges_pending": net is None,
        "balaji_offering_20": offering_20,
        "offering_is_provisional": net is None and mtm > 0,
    }


def _load_local_rows() -> list[dict[str, Any]]:
    if not LOCAL_STORE_PATH.exists():
        return []
    try:
        data = json.loads(LOCAL_STORE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_local_rows(rows: list[dict[str, Any]]) -> None:
    LOCAL_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOCAL_STORE_PATH.write_text(json.dumps(rows, indent=2), encoding="utf-8")


def _sync_supabase(row: dict[str, Any]) -> None:
    db_url = (os.getenv("DATABASE_URL") or "").strip()
    if not db_url:
        return
    try:
        import psycopg  # type: ignore
        with psycopg.connect(db_url, connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.real_trade_daily_pnl (
                        trade_date, index_monitored, instrument_detail, lots_purchased,
                        exit_pct, target_100_hit, mtm_pnl, net_pnl, notes, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    """,
                    (
                        row["trade_date"],
                        row["index_monitored"],
                        row["instrument_detail"],
                        row["lots_purchased"],
                        row["exit_pct"],
                        row["target_100_hit"],
                        row["mtm_pnl"],
                        row["net_pnl"],
                        row.get("notes", ""),
                    ),
                )
            conn.commit()
    except Exception as exc:
        print(f"[RealTradePnL DB sync note] {exc}")


def list_trades() -> list[dict[str, Any]]:
    rows = _load_local_rows()
    rows.sort(key=lambda r: (str(r.get("trade_date", "")), int(r.get("id", 0))), reverse=True)
    return rows


def get_trade(row_id: int) -> dict[str, Any] | None:
    for r in _load_local_rows():
        try:
            if int(r.get("id", -1)) == int(row_id):
                return r
        except (TypeError, ValueError):
            continue
    return None


def delete_trade(row_id: int) -> bool:
    rows = _load_local_rows()
    kept = []
    removed = False
    for r in rows:
        try:
            if int(r.get("id", -1)) == int(row_id):
                removed = True
                continue
        except (TypeError, ValueError):
            pass
        kept.append(r)
    if removed:
        _save_local_rows(kept)
    return removed


def add_or_update_trade(entry: dict[str, Any], row_id: int | None = None) -> dict[str, Any]:
    rows = _load_local_rows()
    metrics = compute_pnl_metrics(entry["mtm_pnl"], entry.get("net_pnl"))
    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    max_id = 0
    for r in rows:
        try:
            max_id = max(max_id, int(r.get("id", 0)))
        except (TypeError, ValueError):
            continue

    exit_raw = entry.get("exit_pct")
    exit_val = None if exit_raw in (None, "", "null") else round(float(exit_raw), 2)

    record = {
        "id": int(row_id) if row_id is not None else (max_id + 1),
        "trade_date": str(entry["trade_date"]),
        "index_monitored": str(entry["index_monitored"]).strip(),
        "instrument_detail": str(entry["instrument_detail"]).strip(),
        "lots_purchased": round(float(entry.get("lots_purchased", 1)), 2),
        "exit_pct": exit_val,
        "target_100_hit": bool(entry.get("target_100_hit", False)),
        **metrics,
        "notes": str(entry.get("notes") or "").strip(),
        "updated_at_ist": now_ist,
    }

    updated = False
    for idx, existing in enumerate(rows):
        try:
            if int(existing.get("id", -1)) == int(record["id"]):
                rows[idx] = record
                updated = True
                break
        except (TypeError, ValueError):
            continue
    if not updated:
        rows.append(record)

    rows.sort(key=lambda r: (str(r.get("trade_date", "")), int(r.get("id", 0))), reverse=True)
    _save_local_rows(rows)
    _sync_supabase(record)
    return record


def build_pnl_summary() -> dict[str, Any]:
    rows = list_trades()
    chronological = list(reversed(rows))

    total_mtm = 0.0
    total_net_settled = 0.0
    total_charges = 0.0
    offering_settled = 0.0
    offering_provisional = 0.0
    pending_net_count = 0
    target_100_count = 0

    by_date: dict[str, dict[str, Any]] = {}
    cum_mtm = 0.0
    cum_net = 0.0
    cum_offering = 0.0

    for r in chronological:
        d = str(r.get("trade_date") or "")
        mtm = float(r.get("mtm_pnl") or 0.0)
        net_raw = r.get("net_pnl")
        net = float(net_raw) if net_raw is not None else None
        charges = float(r.get("charges") or 0.0) if net is not None else 0.0
        offering = float(r.get("balaji_offering_20") or 0.0)
        is_prov = bool(r.get("offering_is_provisional", False))

        total_mtm += mtm
        if net is not None:
            total_net_settled += net
            total_charges += charges
        else:
            pending_net_count += 1

        if is_prov:
            offering_provisional += offering
        else:
            offering_settled += offering

        if r.get("target_100_hit"):
            target_100_count += 1

        cum_mtm += mtm
        if net is not None:
            cum_net += net
        cum_offering += offering

        bucket = by_date.setdefault(
            d,
            {
                "date": d,
                "daily_mtm": 0.0,
                "daily_net": 0.0,
                "daily_charges": 0.0,
                "daily_offering": 0.0,
                "cum_mtm": 0.0,
                "cum_net": 0.0,
                "cum_offering": 0.0,
            },
        )
        bucket["daily_mtm"] = round(bucket["daily_mtm"] + mtm, 2)
        if net is not None:
            bucket["daily_net"] = round(bucket["daily_net"] + net, 2)
            bucket["daily_charges"] = round(bucket["daily_charges"] + charges, 2)
        bucket["daily_offering"] = round(bucket["daily_offering"] + offering, 2)
        bucket["cum_mtm"] = round(cum_mtm, 2)
        bucket["cum_net"] = round(cum_net, 2)
        bucket["cum_offering"] = round(cum_offering, 2)

    return {
        "trade_count": len(rows),
        "pending_net_count": pending_net_count,
        "target_100_count": target_100_count,
        "total_mtm": round(total_mtm, 2),
        "total_net_settled": round(total_net_settled, 2),
        "total_charges": round(total_charges, 2),
        "offering_settled": round(offering_settled, 2),
        "offering_provisional": round(offering_provisional, 2),
        "offering_total": round(offering_settled + offering_provisional, 2),
        "series": list(by_date.values()),
    }
