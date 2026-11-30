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


import csv
import hashlib
import io
import re


def _make_dedup_key(row: dict[str, Any]) -> str:
    parts = [
        str(row.get("trade_date") or "").strip(),
        str(row.get("index_monitored") or "").strip().upper(),
        str(row.get("instrument_detail") or "").strip().upper(),
        f"{float(row.get('lots_purchased') or 0):.4f}",
        f"{float(row.get('mtm_pnl') or 0):.2f}",
        f"{float(row.get('net_pnl')):.2f}" if row.get("net_pnl") is not None else "PENDING",
        str(row.get("notes") or "").strip().upper(),
    ]
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _extract_date_from_text(text: str, fallback: str | None = None) -> str:
    # Look for Download Timestamp like 30/11/2026 20:28:41 IST or YYYY-MM-DD
    m_dmy = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", text)
    if m_dmy:
        dd, mm, yyyy = m_dmy.group(1), m_dmy.group(2), m_dmy.group(3)
        return f"{yyyy}-{mm}-{dd}"
    m_ymd = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if m_ymd:
        return m_ymd.group(1)
    return fallback or datetime.now(IST).strftime("%Y-%m-%d")


def import_fyers_pnl_csv(csv_text: str, trade_date_fallback: str | None = None) -> dict[str, Any]:
    lines = (csv_text or "").splitlines()
    if not lines:
        return {"ok": False, "error": "Uploaded CSV is empty.", "imported": 0, "skipped_duplicates": 0}

    summary_kv: dict[str, str] = {}
    header_idx: int | None = None

    for idx, line in enumerate(lines):
        row_cells = next(csv.reader([line])) if line.strip() else []
        if len(row_cells) >= 2 and row_cells[0].strip() and not row_cells[0].strip().startswith("Symbol name"):
            summary_kv[row_cells[0].strip().lower()] = row_cells[1].strip()
        if any(c.strip().lower() == "symbol name" for c in row_cells) and any(
            c.strip().lower() == "gross p&l" for c in row_cells
        ):
            header_idx = idx
            break

    if header_idx is None:
        return {
            "ok": False,
            "error": "Could not find FYERS trade table header (Symbol name, Gross P&L).",
            "imported": 0,
            "skipped_duplicates": 0,
        }

    meta_blob = "\n".join(lines[:header_idx])
    default_date = _extract_date_from_text(meta_blob, trade_date_fallback)

    report_net_pnl: float | None = None
    report_gross_pnl: float | None = None
    for k in ("net p&l", "net pnl"):
        if k in summary_kv and summary_kv[k] not in ("", "-"):
            try:
                report_net_pnl = float(summary_kv[k].replace(",", ""))
            except ValueError:
                pass
    for k in ("gross p&l", "gross pnl"):
        if k in summary_kv and summary_kv[k] not in ("", "-"):
            try:
                report_gross_pnl = float(summary_kv[k].replace(",", ""))
            except ValueError:
                pass

    table_io = io.StringIO("\n".join(lines[header_idx:]))
    reader = csv.DictReader(table_io)
    parsed_rows: list[dict[str, Any]] = []

    for r in reader:
        sym = (r.get("Symbol name") or r.get("Symbol code") or "").strip()
        if not sym or sym.lower().startswith("total"):
            continue
        gross_raw = (r.get("Gross P&L") or "0").replace(",", "").strip()
        try:
            gross_val = float(gross_raw)
        except ValueError:
            continue

        segment = (r.get("Segment") or "STOCK").strip().upper()
        sym_code = (r.get("Symbol code") or "").strip()
        buy_qty = (r.get("Buy qty") or "").strip()
        sell_qty = (r.get("Sell qty") or "").strip()
        buy_px = (r.get("Buy price") or "").strip()
        sell_px = (r.get("Sell price") or "").strip()

        index_monitored = "STOCK"
        for idx_name in ("NIFTY50", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"):
            if idx_name in sym.upper():
                index_monitored = idx_name
                break

        detail = f"{sym} ({sym_code})" if sym_code and sym_code not in sym else sym
        note_parts = [f"Seg:{segment}"]
        if buy_qty or sell_qty:
            note_parts.append(f"Qty:{buy_qty}/{sell_qty}")
        if buy_px or sell_px:
            note_parts.append(f"Px:{buy_px}->{sell_px}")

        parsed_rows.append({
            "trade_date": default_date,
            "index_monitored": index_monitored,
            "instrument_detail": detail,
            "lots_purchased": float(buy_qty or sell_qty or 1),
            "exit_pct": None,
            "target_100_hit": False,
            "mtm_pnl": gross_val,
            "net_pnl": None,
            "notes": " | ".join(note_parts),
        })

    # If a single trade row matches the report-level Gross P&L and Net P&L is present, attach Net P&L directly
    if len(parsed_rows) == 1 and report_net_pnl is not None:
        if report_gross_pnl is None or abs(parsed_rows[0]["mtm_pnl"] - report_gross_pnl) < 0.05:
            parsed_rows[0]["net_pnl"] = report_net_pnl

    existing_rows = _load_local_rows()
    existing_keys = {
        str(r.get("dedup_key") or _make_dedup_key(r))
        for r in existing_rows
    }

    imported_count = 0
    skipped_count = 0

    for item in parsed_rows:
        dkey = _make_dedup_key(item)
        if dkey in existing_keys:
            skipped_count += 1
            continue
        saved = add_or_update_trade(item)
        saved["dedup_key"] = dkey
        # Persist dedup_key on the saved local row
        rows_now = _load_local_rows()
        for idx, er in enumerate(rows_now):
            if int(er.get("id", -1)) == int(saved.get("id", -2)):
                rows_now[idx]["dedup_key"] = dkey
                break
        _save_local_rows(rows_now)
        existing_keys.add(dkey)
        imported_count += 1

    return {
        "ok": True,
        "parsed_total": len(parsed_rows),
        "imported": imported_count,
        "skipped_duplicates": skipped_count,
        "rows": list_trades(),
        "summary": build_pnl_summary(),
    }
