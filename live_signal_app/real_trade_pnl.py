import csv
import hashlib
import io
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib import error, request

IST = timezone(timedelta(hours=5, minutes=30))

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_FILE = DATA_DIR / "real_trade_daily_pnl.json"


def _load_dotenv_if_needed() -> None:
    for env_path in (DATA_DIR.parent / ".env", Path(__file__).resolve().parent / ".env"):
        if not env_path.exists():
            continue
        try:
            for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
        except Exception:
            continue


def _now_ist_iso() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def today_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")



def _db_url() -> str:
    _load_dotenv_if_needed()
    return (
        os.environ.get("DATABASE_URL")
        or os.environ.get("SUPABASE_DB_URL")
        or ""
    ).strip()


def _derive_supabase_url_from_db() -> str:
    db_u = _db_url()
    m = re.search(r"@db\.([a-z0-9-]+)\.supabase\.co", db_u, re.IGNORECASE)
    if m:
        return f"https://{m.group(1)}.supabase.co"
    m_pool = re.search(r"postgres(?:ql)?://postgres\.([a-z0-9-]+):", db_u, re.IGNORECASE)
    if m_pool:
        return f"https://{m_pool.group(1)}.supabase.co"
    return ""


def _pg_connect():
    db_u = _db_url()
    if not db_u:
        return None, "DATABASE_URL not set"
    for mod_name in ("psycopg", "psycopg2"):
        try:
            mod = __import__(mod_name)
            conn = mod.connect(db_u, connect_timeout=8)
            return conn, None
        except Exception as exc:
            last_err = str(exc)
    return None, last_err if "last_err" in locals() else "No postgres driver installed"


def _ensure_pg_table(conn) -> None:
    sql = """
    create table if not exists public.real_trade_daily_pnl (
      id bigint primary key,
      trade_date text not null,
      index_monitored text not null default 'NIFTY50',
      instrument_detail text not null default '',
      lots_purchased numeric not null default 1,
      exit_pct numeric null,
      target_100_hit boolean not null default false,
      mtm_pnl numeric not null default 0,
      net_pnl numeric null,
      charges numeric null,
      balaji_offering_20 numeric not null default 0,
      dedup_key text null,
      notes text not null default '',
      updated_at text null
    );
    alter table public.real_trade_daily_pnl add column if not exists dedup_key text null;
    alter table public.real_trade_daily_pnl add column if not exists updated_at text null;
    """
    with conn.cursor() as cur:
        cur.execute(sql)
    cur.execute("""
    create table if not exists public.real_trade_fund_flows (
      id bigint primary key,
      entry_date text not null,
      flow_type text not null,
      amount double precision not null default 0,
      mode text not null default '',
      notes text not null default '',
      updated_at text not null default ''
    )
    """)
    conn.commit()


def _pg_fetch_rows() -> tuple[list[dict], str | None]:
    conn, err = _pg_connect()
    if err or conn is None:
        return [], err
    try:
        _ensure_pg_table(conn)
        with conn.cursor() as cur:
            cur.execute("""
                select id, trade_date, index_monitored, instrument_detail, lots_purchased,
                       exit_pct, target_100_hit, mtm_pnl, net_pnl, charges,
                       balaji_offering_20, dedup_key, notes, updated_at
                from public.real_trade_daily_pnl
                order by trade_date desc, id desc
            """)
            cols = [d[0] for d in cur.description]
            out = []
            for idx, rec in enumerate(cur.fetchall() or []):
                raw = dict(zip(cols, rec))
                out.append(_normalize_row(raw, fallback_id=idx + 1))
            return out, None
    except Exception as exc:
        return [], str(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _pg_upsert_row(row: dict) -> tuple[bool, str | None]:
    conn, err = _pg_connect()
    if err or conn is None:
        return False, err
    try:
        _ensure_pg_table(conn)
        sql = """
        insert into public.real_trade_daily_pnl (
          id, trade_date, index_monitored, instrument_detail, lots_purchased,
          exit_pct, target_100_hit, mtm_pnl, net_pnl, charges,
          balaji_offering_20, dedup_key, notes, updated_at
        ) values (
          %s, %s, %s, %s, %s,
          %s, %s, %s, %s, %s,
          %s, %s, %s, %s
        )
        on conflict (id) do update set
          trade_date = excluded.trade_date,
          index_monitored = excluded.index_monitored,
          instrument_detail = excluded.instrument_detail,
          lots_purchased = excluded.lots_purchased,
          exit_pct = excluded.exit_pct,
          target_100_hit = excluded.target_100_hit,
          mtm_pnl = excluded.mtm_pnl,
          net_pnl = excluded.net_pnl,
          charges = excluded.charges,
          balaji_offering_20 = excluded.balaji_offering_20,
          dedup_key = coalesce(excluded.dedup_key, public.real_trade_daily_pnl.dedup_key),
          notes = excluded.notes,
          updated_at = excluded.updated_at
        """
        params = (
            row["id"], row["trade_date"], row["index_monitored"], row["instrument_detail"], row["lots_purchased"],
            row["exit_pct"], row["target_100_hit"], row["mtm_pnl"], row["net_pnl"], row["charges"],
            row["balaji_offering_20"], row.get("dedup_key"), row["notes"], row["updated_at"],
        )
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()
        return True, None
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _pg_delete_row(trade_id: int) -> tuple[bool, str | None]:
    conn, err = _pg_connect()
    if err or conn is None:
        return False, err
    try:
        _ensure_pg_table(conn)
        with conn.cursor() as cur:
            cur.execute("delete from public.real_trade_daily_pnl where id = %s", (int(trade_id),))
        conn.commit()
        return True, None
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _supabase_config() -> tuple[str, str]:
    url = (
        os.environ.get("SUPABASE_URL")
        or os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
        or _derive_supabase_url_from_db()
        or ""
    ).strip().rstrip("/")
    key = (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_KEY")
        or os.environ.get("SUPABASE_ANON_KEY")
        or os.environ.get("NEXT_PUBLIC_SUPABASE_ANON_KEY")
        or ""
    ).strip()
    return url, key


def _sb_headers(key: str, prefer: str = "return=representation") -> dict:
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


def _sb_request(method: str, path: str, payload=None, prefer: str = "return=representation"):
    url, key = _supabase_config()
    if not url or not key:
        return None, "Supabase URL or API key not set in environment"
    full_url = f"{url}/rest/v1/{path.lstrip('/')}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = request.Request(full_url, data=body, method=method.upper(), headers=_sb_headers(key, prefer=prefer))
    try:
        with request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return (json.loads(raw) if raw.strip() else []), None
    except error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return None, f"HTTP {exc.code}: {err_body[:300]}"
    except Exception as exc:
        return None, str(exc)


def _compute_offering(net_pnl, mtm_pnl) -> tuple[float, bool]:
    mtm_val = float(mtm_pnl or 0.0)
    if net_pnl is not None:
        net_val = float(net_pnl)
        return (round(net_val * 0.20, 2) if net_val > 0 else 0.0), False
    return (round(mtm_val * 0.20, 2) if mtm_val > 0 else 0.0), True


def _normalize_row(raw: dict, fallback_id: int = 1) -> dict:
    mtm_pnl = round(float(raw.get("mtm_pnl") or 0.0), 2)
    net_raw = raw.get("net_pnl")
    net_pnl = round(float(net_raw), 2) if net_raw not in (None, "", "None") else None
    charges = round(mtm_pnl - net_pnl, 2) if net_pnl is not None else None
    offering, is_prov = _compute_offering(net_pnl, mtm_pnl)
    exit_raw = raw.get("exit_pct")
    exit_pct = round(float(exit_raw), 2) if exit_raw not in (None, "", "None") else None
    lots_raw = raw.get("lots_purchased")
    lots_val = float(lots_raw) if lots_raw not in (None, "", "None") else 1.0
    if lots_val.is_integer():
        lots_val = int(lots_val)
    return {
        "id": int(raw.get("id") or fallback_id),
        "trade_date": str(raw.get("trade_date") or today_ist_str())[:10],
        "index_monitored": str(raw.get("index_monitored") or "NIFTY50").upper(),
        "instrument_detail": str(raw.get("instrument_detail") or "").strip(),
        "lots_purchased": lots_val,
        "exit_pct": exit_pct,
        "target_100_hit": bool(raw.get("target_100_hit")),
        "mtm_pnl": mtm_pnl,
        "net_pnl": net_pnl,
        "charges": charges,
        "balaji_offering_20": offering,
        "offering_is_provisional": is_prov,
        "dedup_key": raw.get("dedup_key"),
        "notes": str(raw.get("notes") or "").strip(),
        "updated_at": str(raw.get("updated_at") or _now_ist_iso()),
    }


def _read_local_store() -> dict:
    empty = {"trades": [], "deleted_ids": [], "fund_flows": [], "deleted_fund_ids": []}
    if not DATA_FILE.exists():
        return dict(empty)
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            out = dict(empty)
            out["trades"] = data
            return out
        if isinstance(data, dict):
            return {
                "trades": list(data.get("trades") or []),
                "deleted_ids": list(data.get("deleted_ids") or []),
                "fund_flows": list(data.get("fund_flows") or []),
                "deleted_fund_ids": list(data.get("deleted_fund_ids") or []),
            }
    except Exception:
        pass
    return dict(empty)


def _write_local_store(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DATA_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(DATA_FILE)


def _fetch_supabase_rows() -> tuple[list[dict], str | None]:
    pg_rows, pg_err = _pg_fetch_rows()
    if not pg_err:
        return pg_rows, None
    data, err = _sb_request("GET", "real_trade_daily_pnl?select=*&order=id.desc")
    if err or not isinstance(data, list):
        return [], err
    rows = [_normalize_row(r, fallback_id=idx + 1) for idx, r in enumerate(data)]
    return rows, None


def _upsert_supabase_row(row: dict) -> tuple[bool, str | None]:
    pg_ok, pg_err = _pg_upsert_row(row)
    if pg_ok:
        return True, None
    payload = {
        "id": row["id"],
        "trade_date": row["trade_date"],
        "index_monitored": row["index_monitored"],
        "instrument_detail": row["instrument_detail"],
        "lots_purchased": row["lots_purchased"],
        "exit_pct": row["exit_pct"],
        "target_100_hit": row["target_100_hit"],
        "mtm_pnl": row["mtm_pnl"],
        "net_pnl": row["net_pnl"],
        "charges": row["charges"],
        "balaji_offering_20": row["balaji_offering_20"],
        "notes": row["notes"],
        "updated_at": row["updated_at"],
    }
    if row.get("dedup_key"):
        payload["dedup_key"] = row["dedup_key"]

    _, err = _sb_request("POST", "real_trade_daily_pnl?on_conflict=id", payload=payload, prefer="resolution=merge-duplicates,return=representation")
    if not err:
        return True, None

    minimal = {k: v for k, v in payload.items() if k not in ("charges", "balaji_offering_20", "dedup_key")}
    _, err2 = _sb_request("POST", "real_trade_daily_pnl?on_conflict=id", payload=minimal, prefer="resolution=merge-duplicates,return=representation")
    if not err2:
        return True, None
    return False, f"{err} | {err2}"


def _delete_supabase_row(trade_id: int) -> tuple[bool, str | None]:
    pg_ok, pg_err = _pg_delete_row(trade_id)
    if pg_ok:
        return True, None
    _, err = _sb_request("DELETE", f"real_trade_daily_pnl?id=eq.{int(trade_id)}", prefer="return=minimal")
    return (err is None), err


def _trade_fingerprint(row: dict) -> str:
    dk = str(row.get("dedup_key") or "").strip()
    if dk:
        return f"DK:{dk}"
    parts = [
        str(row.get("trade_date") or "")[:10].strip(),
        str(row.get("index_monitored") or "").strip().upper(),
        " ".join(str(row.get("instrument_detail") or "").strip().upper().split()),
        str(row.get("lots_purchased") if row.get("lots_purchased") is not None else ""),
        f"{float(row.get('mtm_pnl') or 0.0):.2f}",
        f"{float(row.get('net_pnl')):.2f}" if row.get("net_pnl") not in (None, "", "None") else "NONE",
    ]
    return "SIG:" + "|".join(parts)


def _dedupe_rows(rows: list[dict]) -> tuple[list[dict], list[int]]:
    ordered = sorted(rows, key=lambda r: int(r.get("id") or 0), reverse=True)
    seen_fps: set[str] = set()
    kept: list[dict] = []
    removed_ids: list[int] = []
    for r in ordered:
        fp = _trade_fingerprint(r)
        if fp in seen_fps:
            rid = int(r.get("id") or 0)
            if rid > 0:
                removed_ids.append(rid)
            continue
        seen_fps.add(fp)
        kept.append(r)
    kept.sort(key=lambda r: (str(r.get("trade_date") or ""), int(r.get("id") or 0)), reverse=True)
    return kept, removed_ids


def list_trades(force_supabase: bool = True) -> list[dict]:
    store = _read_local_store()
    local_rows = [_normalize_row(r, fallback_id=i + 1) for i, r in enumerate(store["trades"])]
    deleted_set = {int(x) for x in store.get("deleted_ids") or [] if str(x).isdigit()}

    merged_map: dict[str, dict] = {}
    if force_supabase:
        sb_rows, sb_err = _fetch_supabase_rows()
        if not sb_err and sb_rows is not None:
            for r in sb_rows:
                rid = int(r.get("id") or 0)
                if rid and rid in deleted_set:
                    continue
                fp = _trade_fingerprint(r)
                merged_map[fp] = r

    for r in local_rows:
        rid = int(r.get("id") or 0)
        if rid and rid in deleted_set:
            continue
        fp = _trade_fingerprint(r)
        if fp not in merged_map:
            merged_map[fp] = r

    combined = list(merged_map.values()) if (force_supabase or not local_rows) else local_rows
    deduped, _ = _dedupe_rows(combined)
    store["trades"] = deduped
    _write_local_store(store)
    return deduped


def add_or_update_trade(payload: dict, row_id: int | None = None) -> dict:
    if row_id is not None and payload.get("id") is None:
        payload = dict(payload)
        payload["id"] = row_id
    store = _read_local_store()
    trades = [_normalize_row(r, fallback_id=i + 1) for i, r in enumerate(store["trades"])]
    deleted_set = {int(x) for x in store.get("deleted_ids") or [] if str(x).isdigit()}

    if not trades:
        sb_rows, _ = _fetch_supabase_rows()
        trades = [r for r in sb_rows if int(r["id"]) not in deleted_set]

    raw_id = payload.get("id")
    trade_id = int(raw_id) if raw_id not in (None, "", "null") and str(raw_id).isdigit() else None
    if trade_id is None:
        max_id = max([int(r["id"]) for r in trades], default=0)
        trade_id = max_id + 1

    existing = next((r for r in trades if int(r["id"]) == trade_id), None)
    merged_src = dict(existing or {})
    merged_src.update({k: v for k, v in payload.items() if v is not None})
    merged_src["id"] = trade_id
    merged_src["updated_at"] = _now_ist_iso()

    row = _normalize_row(merged_src, fallback_id=trade_id)
    deleted_set.discard(trade_id)

    trades = [r for r in trades if int(r["id"]) != trade_id]
    trades.append(row)
    trades.sort(key=lambda r: (r["trade_date"], r["id"]), reverse=True)

    store["trades"] = trades
    store["deleted_ids"] = sorted(deleted_set)
    _write_local_store(store)

    synced, sb_err = _upsert_supabase_row(row)
    return {"row": row, "synced_supabase": synced, "supabase_error": sb_err}


def delete_trade(trade_id: int) -> bool:
    tid = int(trade_id)
    store = _read_local_store()
    before = len(store["trades"])
    store["trades"] = [r for r in store["trades"] if int(r.get("id") or 0) != tid]
    deleted_set = {int(x) for x in store.get("deleted_ids") or [] if str(x).isdigit()}
    deleted_set.add(tid)
    store["deleted_ids"] = sorted(deleted_set)
    _write_local_store(store)
    _delete_supabase_row(tid)
    return len(store["trades"]) < before or tid in deleted_set


def _parse_date_token(tok: str) -> str | None:
    tok = (tok or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(tok, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _extract_report_date(lines: list[str], fallback_date: str) -> str:
    joined = "\n".join(lines[:18])
    for m in re.finditer(r"(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{4}-\d{2}-\d{2})", joined):
        parsed = _parse_date_token(m.group(1))
        if parsed:
            return parsed
    return fallback_date or today_ist_str()


def _detect_index(symbol_code: str, symbol_name: str, segment: str) -> str:
    blob = f"{symbol_code} {symbol_name} {segment}".upper()
    if "BANKNIFTY" in blob or "NIFTYBANK" in blob:
        return "BANKNIFTY"
    if "FINNIFTY" in blob:
        return "FINNIFTY"
    if "MIDCPNIFTY" in blob or "MIDCAP" in blob:
        return "MIDCPNIFTY"
    if "SENSEX" in blob or "BSX" in blob:
        return "SENSEX"
    if "NIFTY" in blob:
        return "NIFTY50"
    return "STOCK"


def _to_float(val, default=None):
    if val is None:
        return default
    s = str(val).replace(",", "").replace("?", "").strip()
    if not s or s in ("-", "--", "NA", "N/A", "None"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def import_fyers_pnl_csv(csv_text: str, trade_date_fallback: str | None = None) -> dict:
    if not csv_text or not csv_text.strip():
        return {"ok": False, "error": "CSV file is empty."}

    lines = csv_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    header_idx = None
    for idx, line in enumerate(lines):
        cleaned = line.replace('"', "").replace("'", "").strip().lower()
        tokens = [t.strip() for t in cleaned.split(",")]
        has_sym = any("symbol" in t or "scrip" in t or "instrument" in t for t in tokens)
        has_trade_col = any("gross" in t or "p&l" in t or "pnl" in t or "buy qty" in t or "qty" in t for t in tokens)
        if has_sym and has_trade_col:
            header_idx = idx
            break

    if header_idx is None:
        low_all = csv_text.lower()
        if "transaction type" in low_all and "running balance" in low_all:
            return {"ok": False, "error": "Detected FYERS Ledger CSV ? import via Capital Cash Flows / Ledger importer."}
        if "realised p&l summary" in low_all or "expenses summary" in low_all:
            return {"ok": False, "error": "Detected FYERS Tax P&L summary CSV (no individual trade rows to import)."}
        return {"ok": False, "error": "Could not locate trade table header in FYERS CSV."}

    report_date = _extract_report_date(lines[:header_idx], trade_date_fallback or today_ist_str())
    table_text = "\n".join(lines[header_idx:])
    reader = csv.DictReader(io.StringIO(table_text))

    existing_rows = list_trades(force_supabase=True)
    seen_keys = {
        str(r.get("dedup_key") or "").strip()
        for r in existing_rows
        if r.get("dedup_key")
    }
    for r in existing_rows:
        fallback_fp = hashlib.sha256(
            f"{r.get('trade_date')}|{r.get('index_monitored')}|{r.get('instrument_detail')}|{r.get('mtm_pnl')}|{r.get('net_pnl')}".encode("utf-8")
        ).hexdigest()
        seen_keys.add(fallback_fp)

    imported_count = 0
    synced_count = 0
    supabase_errors = []
    skipped_dups = 0

    for row in reader:
        if not row:
            continue
        sym_name = (row.get("Symbol name") or row.get("Symbol Name") or row.get("Scrip Name") or "").strip()
        sym_code = (row.get("Symbol code") or row.get("Symbol Code") or row.get("Symbol") or "").strip()
        segment = (row.get("Segment") or "").strip()
        if not sym_name and not sym_code:
            continue
        if sym_name.lower() in ("total", "grand total", "summary"):
            continue

        gross_pnl = _to_float(row.get("Gross P&L") or row.get("Gross PnL") or row.get("Realised P&L") or row.get("P&L"), 0.0)
        net_pnl = _to_float(row.get("Net P&L") or row.get("Net PnL"), None)
        buy_qty = _to_float(row.get("Buy qty") or row.get("Buy Qty") or row.get("Qty"), 1.0)
        sell_qty = _to_float(row.get("Sell qty") or row.get("Sell Qty"), buy_qty)
        buy_price = _to_float(row.get("Buy price") or row.get("Buy Price"), None)
        sell_price = _to_float(row.get("Sell price") or row.get("Sell Price"), None)

        exit_pct = None
        if buy_price and buy_price > 0 and sell_price is not None:
            exit_pct = round(((sell_price - buy_price) / buy_price) * 100.0, 2)

        idx_mon = _detect_index(sym_code, sym_name, segment)
        inst_detail = sym_code or sym_name
        if sym_name and sym_code and sym_name.upper() not in sym_code.upper():
            inst_detail = f"{sym_code} ({sym_name})"

        lots_val = buy_qty or sell_qty or 1.0
        dedup_key = hashlib.sha256(
            f"FYERS|{report_date}|{sym_code}|{sym_name}|{segment}|{gross_pnl}|{net_pnl}|{buy_qty}|{sell_qty}|{buy_price}|{sell_price}".encode("utf-8")
        ).hexdigest()

        if dedup_key in seen_keys:
            skipped_dups += 1
            continue

        seen_keys.add(dedup_key)
        note_parts = ["Source: FYERS Realised P&L CSV"]
        if segment:
            note_parts.append(f"Seg:{segment}")
        if buy_price is not None and sell_price is not None:
            note_parts.append(f"Buy:{buy_price} -> Sell:{sell_price}")

        _save_res = add_or_update_trade({
            "trade_date": report_date,
            "index_monitored": idx_mon,
            "instrument_detail": inst_detail,
            "lots_purchased": lots_val,
            "exit_pct": exit_pct,
            "target_100_hit": False,
            "mtm_pnl": gross_pnl,
            "net_pnl": net_pnl,
            "dedup_key": dedup_key,
            "notes": " | ".join(note_parts),
        })
        imported_count += 1
        if isinstance(_save_res, dict) and _save_res.get("synced_supabase"):
            synced_count += 1
        elif isinstance(_save_res, dict) and _save_res.get("supabase_error"):
            supabase_errors.append(str(_save_res["supabase_error"]))

    rows = list_trades(force_supabase=True)
    summary = build_pnl_summary(rows)
    return {
        "ok": True,
        "imported": imported_count,
        "synced_supabase": synced_count,
        "supabase_errors": supabase_errors[:5],
        "skipped_duplicates": skipped_dups,
        "rows": rows,
        "summary": summary,
    }




def sync_with_supabase() -> dict:
    store = _read_local_store()
    local_rows = [_normalize_row(r, fallback_id=i + 1) for i, r in enumerate(store.get("trades") or [])]
    deleted_set = {int(x) for x in (store.get("deleted_ids") or []) if str(x).isdigit()}

    for tid in list(deleted_set):
        _delete_supabase_row(tid)

    sb_rows, sb_err = _fetch_supabase_rows()
    if sb_err:
        return {"ok": False, "error": sb_err, "count": len(local_rows)}

    merged_by_id: dict[int, dict] = {}
    for r in sb_rows:
        rid = int(r["id"])
        if rid not in deleted_set:
            merged_by_id[rid] = r

    for r in local_rows:
        rid = int(r["id"])
        if rid in deleted_set:
            continue
        existing = merged_by_id.get(rid)
        if not existing or str(r.get("updated_at") or "") >= str(existing.get("updated_at") or ""):
            merged_by_id[rid] = r
            _upsert_supabase_row(r)

    final_rows, dup_ids = _dedupe_rows(list(merged_by_id.values()))
    for dup_id in dup_ids:
        _delete_supabase_row(dup_id)
    store["trades"] = final_rows
    store["deleted_ids"] = sorted(deleted_set)
    _write_local_store(store)
    return {"ok": True, "error": None, "count": len(final_rows)}



def _normalize_fund_flow(raw: dict, fallback_id: int = 1) -> dict:
    raw = raw or {}
    try:
        fid = int(raw.get("id") or fallback_id)
    except Exception:
        fid = fallback_id
    if fid <= 0:
        fid = fallback_id
    ftype = str(raw.get("flow_type") or "INFUSION").strip().upper()
    if ftype not in ("INFUSION", "WITHDRAWAL"):
        ftype = "INFUSION"
    try:
        amt = abs(float(raw.get("amount") or 0.0))
    except Exception:
        amt = 0.0
    edate = str(raw.get("entry_date") or datetime.now(IST).strftime("%Y-%m-%d")).strip()[:10]
    return {
        "id": fid,
        "entry_date": edate,
        "flow_type": ftype,
        "amount": round(amt, 2),
        "mode": str(raw.get("mode") or "").strip(),
        "notes": str(raw.get("notes") or "").strip(),
        "updated_at": str(raw.get("updated_at") or _now_ist_iso()),
    }


def _pg_fetch_fund_flows() -> tuple[list[dict], str | None]:
    conn, err = _pg_connect()
    if err or conn is None:
        return [], err
    try:
        _ensure_pg_table(conn)
        with conn.cursor() as cur:
            cur.execute(
                "select id, entry_date, flow_type, amount, mode, notes, updated_at "
                "from public.real_trade_fund_flows order by entry_date desc, id desc"
            )
            cols = [d[0] for d in cur.description]
            rows = [_normalize_fund_flow(dict(zip(cols, r)), fallback_id=i + 1) for i, r in enumerate(cur.fetchall())]
        return rows, None
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        return [], str(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _pg_upsert_fund_flow(flow: dict) -> tuple[bool, str | None]:
    conn, err = _pg_connect()
    if err or conn is None:
        return False, err
    try:
        _ensure_pg_table(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into public.real_trade_fund_flows (id, entry_date, flow_type, amount, mode, notes, updated_at)
                values (%s, %s, %s, %s, %s, %s, %s)
                on conflict (id) do update set
                  entry_date = excluded.entry_date,
                  flow_type = excluded.flow_type,
                  amount = excluded.amount,
                  mode = excluded.mode,
                  notes = excluded.notes,
                  updated_at = excluded.updated_at
                """,
                (
                    flow["id"],
                    flow["entry_date"],
                    flow["flow_type"],
                    flow["amount"],
                    flow["mode"],
                    flow["notes"],
                    flow["updated_at"],
                ),
            )
        conn.commit()
        return True, None
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        return False, str(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _pg_delete_fund_flow(flow_id: int) -> tuple[bool, str | None]:
    conn, err = _pg_connect()
    if err or conn is None:
        return False, err
    try:
        _ensure_pg_table(conn)
        with conn.cursor() as cur:
            cur.execute("delete from public.real_trade_fund_flows where id = %s", (int(flow_id),))
        conn.commit()
        return True, None
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        return False, str(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def list_fund_flows(force_supabase: bool = True) -> list[dict]:
    store = _read_local_store()
    raw_flows = store.get("fund_flows") if isinstance(store.get("fund_flows"), list) else []
    local_flows = [_normalize_fund_flow(r, fallback_id=i + 1) for i, r in enumerate(raw_flows)]
    deleted_ids = {int(x) for x in (store.get("deleted_fund_ids") or []) if str(x).isdigit()}

    if force_supabase:
        sb_flows, sb_err = _pg_fetch_fund_flows()
        if not sb_err:
            merged: dict[int, dict] = {}
            for f in sb_flows:
                if int(f["id"]) not in deleted_ids:
                    merged[int(f["id"])] = f
            for f in local_flows:
                fid = int(f["id"])
                if fid not in deleted_ids and fid not in merged:
                    merged[fid] = f
            out = sorted(merged.values(), key=lambda x: (x["entry_date"], x["id"]), reverse=True)
            store["fund_flows"] = out
            _write_local_store(store)
            return out

    out = [f for f in local_flows if int(f["id"]) not in deleted_ids]
    out.sort(key=lambda x: (x["entry_date"], x["id"]), reverse=True)
    return out


def add_or_update_fund_flow(payload: dict, flow_id: int | None = None) -> dict:
    flows = list_fund_flows(force_supabase=True)
    store = _read_local_store()
    deleted_ids = {int(x) for x in (store.get("deleted_fund_ids") or []) if str(x).isdigit()}

    raw_id = flow_id if flow_id is not None else payload.get("id")
    fid = int(raw_id) if raw_id not in (None, "", "null") and str(raw_id).isdigit() else None
    if fid is None:
        fid = max([int(f["id"]) for f in flows], default=0) + 1

    existing = next((f for f in flows if int(f["id"]) == fid), None)
    merged_src = dict(existing or {})
    merged_src.update({k: v for k, v in (payload or {}).items() if v is not None})
    merged_src["id"] = fid
    merged_src["updated_at"] = _now_ist_iso()

    item = _normalize_fund_flow(merged_src, fallback_id=fid)
    deleted_ids.discard(fid)

    next_flows = [f for f in flows if int(f["id"]) != fid]
    next_flows.append(item)
    next_flows.sort(key=lambda x: (x["entry_date"], x["id"]), reverse=True)

    store["fund_flows"] = next_flows
    store["deleted_fund_ids"] = sorted(deleted_ids)
    _write_local_store(store)

    synced, sb_err = _pg_upsert_fund_flow(item)
    return {"flow": item, "synced_supabase": synced, "supabase_error": sb_err}


def delete_fund_flow(flow_id: int) -> bool:
    fid = int(flow_id)
    flows = list_fund_flows(force_supabase=True)
    store = _read_local_store()
    deleted_ids = {int(x) for x in (store.get("deleted_fund_ids") or []) if str(x).isdigit()}
    deleted_ids.add(fid)

    remaining = [f for f in flows if int(f["id"]) != fid]
    store["fund_flows"] = remaining
    store["deleted_fund_ids"] = sorted(deleted_ids)
    _write_local_store(store)

    _pg_delete_fund_flow(fid)
    return True



def _parse_fyers_ledger_date(raw_date: str) -> str:
    s = str(raw_date or "").strip()
    for fmt in ("%d %b %Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except Exception:
            continue
    return today_ist_str()


def import_fyers_ledger_funds_csv(csv_text: str) -> dict:
    lines = [ln.strip() for ln in str(csv_text or "").splitlines()]
    header_idx = None
    for idx, ln in enumerate(lines):
        if ln.lower().startswith("date,transaction type,description"):
            header_idx = idx
            break
    if header_idx is None:
        return {"added": 0, "skipped": 0, "error": "Ledger table header not found"}

    body_text = "\n".join(lines[header_idx:])
    reader = csv.DictReader(io.StringIO(body_text))
    existing = list_fund_flows(force_supabase=False)
    existing_keys = {
        (
            str(f.get("entry_date") or "")[:10],
            str(f.get("flow_type") or "").upper(),
            round(float(f.get("amount") or 0.0), 2),
            str(f.get("notes") or "").strip(),
        )
        for f in existing
    }

    added_count = 0
    skipped_count = 0
    for row in reader:
        if not row:
            continue
        ttype = str(row.get("Transaction type") or "").strip().lower()
        if ttype not in ("funds added", "funds withdrawn"):
            continue
        flow_type = "INFUSION" if ttype == "funds added" else "WITHDRAWAL"
        amt_raw = row.get("Credit amount") if flow_type == "INFUSION" else row.get("Debit amount")
        amt_val = _to_float(amt_raw, 0.0) or 0.0
        if amt_val <= 0:
            continue
        edate = _parse_fyers_ledger_date(row.get("Date") or "")
        desc = str(row.get("Description") or "").strip()
        note = f"FYERS Ledger: {desc}" if desc else "FYERS Ledger"
        key = (edate, flow_type, round(float(amt_val), 2), note)
        if key in existing_keys:
            skipped_count += 1
            continue
        add_or_update_fund_flow({
            "entry_date": edate,
            "flow_type": flow_type,
            "amount": round(float(amt_val), 2),
            "mode": "FYERS Ledger",
            "notes": note,
        })
        existing_keys.add(key)
        added_count += 1

    flows = list_fund_flows(force_supabase=False)
    return {"added": added_count, "skipped": skipped_count, "funds": flows, "fund_summary": build_fund_summary(flows)}


def build_fund_summary(flows: list[dict] | None = None) -> dict:
    items = flows if flows is not None else list_fund_flows(force_supabase=False)
    infused = sum(float(f.get("amount") or 0.0) for f in items if str(f.get("flow_type")).upper() == "INFUSION")
    withdrawn = sum(float(f.get("amount") or 0.0) for f in items if str(f.get("flow_type")).upper() == "WITHDRAWAL")
    net_capital = infused - withdrawn
    return {
        "count": len(items),
        "total_infused": round(infused, 2),
        "total_withdrawn": round(withdrawn, 2),
        "net_capital": round(net_capital, 2),
    }


def build_pnl_summary(rows: list[dict] | None = None) -> dict:
    items = list(rows if rows is not None else list_trades())
    chron = sorted(items, key=lambda r: (str(r.get("trade_date") or ""), int(r.get("id") or 0)))

    total_mtm = 0.0
    total_net_settled = 0.0
    total_charges = 0.0
    pending_net_count = 0
    offering_total = 0.0
    offering_settled_total = 0.0
    offering_provisional_total = 0.0

    daily_map: dict[str, dict] = {}
    for r in chron:
        d = str(r.get("trade_date") or today_ist_str())[:10]
        mtm = float(r.get("mtm_pnl") or 0.0)
        net_raw = r.get("net_pnl")
        has_net = net_raw is not None and net_raw != ""
        net_val = float(net_raw) if has_net else None
        chg_val = (mtm - net_val) if has_net else 0.0
        off_val = float(r.get("balaji_offering_20") or 0.0)

        total_mtm += mtm
        if has_net:
            total_net_settled += net_val
            total_charges += chg_val
        else:
            pending_net_count += 1
        offering_total += off_val
        if has_net:
            offering_settled_total += off_val
        else:
            offering_provisional_total += off_val

        bucket = daily_map.setdefault(d, {"date": d, "mtm": 0.0, "net": 0.0, "charges": 0.0, "offering": 0.0})
        bucket["mtm"] += mtm
        if has_net:
            bucket["net"] += net_val
            bucket["charges"] += chg_val
        bucket["offering"] += off_val

    cum_mtm = 0.0
    cum_net = 0.0
    cum_offering = 0.0
    series = []
    for d in sorted(daily_map.keys()):
        b = daily_map[d]
        cum_mtm = round(cum_mtm + b["mtm"], 2)
        cum_net = round(cum_net + b["net"], 2)
        cum_offering = round(cum_offering + b["offering"], 2)
        series.append({
            "date": d,
            "daily_mtm": round(b["mtm"], 2),
            "daily_net": round(b["net"], 2),
            "daily_charges": round(b["charges"], 2),
            "daily_offering": round(b["offering"], 2),
            "cum_mtm": cum_mtm,
            "cum_net": cum_net,
            "cum_offering": cum_offering,
        })

    _fs = build_fund_summary()
    _rec_eq = round(float(_fs.get("net_capital") or 0.0) + round(total_net_settled, 2), 2)
    _fs = build_fund_summary()
    _net_cap = float(_fs.get("net_capital") or 0.0)
    _rec_eq = round(_net_cap + round(total_net_settled, 2), 2)
    _mtm_eq = round(_net_cap + round(total_mtm, 2), 2)
    return {
        "total_mtm": round(total_mtm, 2),
        "total_net_settled": round(total_net_settled, 2),
        "total_charges": round(total_charges, 2),
        "pending_net_count": int(pending_net_count),
        "offering_total": round(offering_total, 2),
        "offering_settled_total": round(offering_settled_total, 2),
        "offering_provisional_total": round(offering_provisional_total, 2),
        "series": series,
        "funds": _fs,
        "reconciled_equity": _rec_eq,
        "indicative_mtm_equity": _mtm_eq,
    }
