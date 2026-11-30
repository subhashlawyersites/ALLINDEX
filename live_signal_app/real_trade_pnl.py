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


def add_or_update_trade(entry: dict[str, Any], row_id: int | None = None) -> dict[str, Any]:
    rows = _load_local_rows()
    metrics = compute_pnl_metrics(entry["mtm_pnl"], entry.get("net_pnl"))
    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    record = {
        "id": row_id if row_id is not None else (max([r.get("id", 0) for r in rows], default=0) + 1),
        "trade_date": str(entry["trade_date"]),
        "index_monitored": str(entry["index_monitored"]).strip(),
        "instrument_detail": str(entry["instrument_detail"]).strip(),
        "lots_purchased": float(entry.get("lots_purchased", 1)),
        "exit_pct": float(entry["exit_pct"]) if entry.get("exit_pct") not in (None, "") else None,
        "target_100_hit": bool(entry.get("target_100_hit", False)),
        **metrics,
        "notes": str(entry.get("notes") or "").strip(),
        "updated_at_ist": now_ist,
    }

    updated = False
    for idx, existing in enumerate(rows):
        if existing.get("id") == record["id"]:
            rows[idx] = record
            updated = True
            break
    if not updated:
        rows.append(record)

    rows.sort(key=lambda r: (r.get("trade_date", ""), r.get("id", 0)), reverse=True)
    _save_local_rows(rows)
    _sync_supabase(record)
    return record
