import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from flask import Blueprint, redirect, request
from fyers_apiv3 import fyersModel

IST = ZoneInfo("Asia/Kolkata")
fyers_auth_bp = Blueprint("fyers_auth", __name__)


def _candidate_token_paths() -> list[Path]:
    paths: list[Path] = []
    for env_key in ("RENDER_DISK_PATH", "PERSISTENT_STORAGE_PATH", "DATA_DIR"):
        mount = (os.getenv(env_key) or "").strip()
        if mount:
            paths.append(Path(mount) / "fyers_token.json")
    if Path("/var/data").exists():
        paths.append(Path("/var/data") / "fyers_token.json")
    paths.append(Path(__file__).resolve().parent / ".fyers_token.json")
    deduped: list[Path] = []
    for p in paths:
        if p not in deduped:
            deduped.append(p)
    return deduped


def _token_file_path() -> Path:
    return _candidate_token_paths()[0]


def get_fyers_credentials() -> dict:
    client_id = (os.getenv("FYERS_APP_ID") or os.getenv("FYERS_CLIENT_ID") or "").strip()
    secret_key = (os.getenv("FYERS_SECRET_KEY") or "").strip()
    redirect_uri = (
        os.getenv("FYERS_REDIRECT_URI")
        or os.getenv("REDIRECTED_URI")
        or "https://allindex.onrender.com/fyers/callback"
    ).strip()
    return {
        "client_id": client_id,
        "secret_key": secret_key,
        "redirect_uri": redirect_uri,
    }


def save_access_token(access_token: str) -> None:
    token = (access_token or "").strip()
    if not token:
        return
    os.environ["FYERS_ACCESS_TOKEN"] = token
    payload = {
        "access_token": token,
        "saved_at_ist": datetime.now(IST).isoformat(),
        "session_date": datetime.now(IST).strftime("%Y-%m-%d"),
    }
    path = _token_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _cid = (os.getenv("FYERS_APP_ID") or os.getenv("FYERS_CLIENT_ID") or "").strip()
    if _cid:
        _save_token_to_db(_cid, token, payload["session_date"], payload["saved_at_ist"])
    cid = (os.getenv("FYERS_APP_ID") or os.getenv("FYERS_CLIENT_ID") or "").strip()
    if cid:
        _save_token_to_db(cid, token, payload["session_date"], payload["saved_at_ist"])


def _get_db_url() -> str:
    for k in ("DATABASE_URL", "SUPABASE_DB_URL", "POSTGRES_URL", "PG_URL", "DB_URL"):
        v = (os.getenv(k) or "").strip()
        if v:
            return v
    return ""


def _save_token_to_db(client_id: str, token: str, session_date: str, updated_at_ist: str) -> None:
    url = _get_db_url()
    if not url or not client_id or not token:
        return
    try:
        import psycopg
        with psycopg.connect(url, autocommit=True, connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS fyers_tokens ("
                    "client_id TEXT PRIMARY KEY, "
                    "access_token TEXT NOT NULL, "
                    "session_date TEXT, "
                    "updated_at_ist TEXT)"
                )
                cur.execute(
                    "INSERT INTO fyers_tokens (client_id, access_token, session_date, updated_at_ist) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (client_id) DO UPDATE SET "
                    "access_token = EXCLUDED.access_token, "
                    "session_date = EXCLUDED.session_date, "
                    "updated_at_ist = EXCLUDED.updated_at_ist",
                    (client_id, token, session_date, updated_at_ist),
                )
    except Exception as exc:
        print(f"[Fyers DB token error] {exc}")


def _is_fyers_token_current(saved_at_str: str | None, session_date_str: str | None) -> bool:
    from datetime import timedelta
    now_ist = datetime.now(IST)
    six_thirty = datetime.combine(now_ist.date(), datetime.min.time(), tzinfo=IST).replace(hour=6, minute=30)
    cutoff = six_thirty if now_ist >= six_thirty else (six_thirty - timedelta(days=1))
    if saved_at_str:
        try:
            dt = datetime.fromisoformat(str(saved_at_str).strip())
            dt = dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)
            return dt >= cutoff
        except Exception:
            pass
    if session_date_str:
        return str(session_date_str).strip() == cutoff.strftime("%Y-%m-%d")
    return False


def _load_token_from_db(client_id: str) -> str:
    url = _get_db_url()
    if not url or not client_id:
        return ""
    try:
        import psycopg
        with psycopg.connect(url, autocommit=True, connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS fyers_tokens ("
                    "client_id TEXT PRIMARY KEY, "
                    "access_token TEXT NOT NULL, "
                    "session_date TEXT, "
                    "updated_at_ist TEXT)"
                )
                cur.execute(
                    "SELECT access_token, session_date, updated_at_ist FROM fyers_tokens WHERE client_id = %s",
                    (client_id,),
                )
                row = cur.fetchone()
                if row and row[0]:
                    tok = str(row[0]).strip()
                    if _is_fyers_token_current(row[2], row[1]):
                        return tok
                    print(f"[Fyers DB token] Token for {client_id} predates 06:30 AM IST session cutoff; re-auth required.")
    except Exception as exc:
        print(f"[Fyers DB token error] {exc}")
    return ""


def load_access_token() -> str:
    cid = (os.getenv("FYERS_APP_ID") or os.getenv("FYERS_CLIENT_ID") or "").strip()
    if cid:
        db_tok = _load_token_from_db(cid)
        if db_tok:
            os.environ["FYERS_ACCESS_TOKEN"] = db_tok
            return db_tok
    for path in _candidate_token_paths():
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                token = (data.get("access_token") or "").strip()
                if token and _is_fyers_token_current(data.get("saved_at_ist"), data.get("session_date")):
                    os.environ["FYERS_ACCESS_TOKEN"] = token
                    return token
            except Exception:
                continue
    env_tok = (os.getenv("FYERS_ACCESS_TOKEN") or os.getenv("FYERS_TOKEN") or "").strip()
    return env_tok


def _build_session() -> fyersModel.SessionModel:
    creds = get_fyers_credentials()
    if not creds["client_id"] or not creds["secret_key"]:
        raise RuntimeError("Missing FYERS_APP_ID or FYERS_SECRET_KEY in environment.")
    return fyersModel.SessionModel(
        client_id=creds["client_id"],
        secret_key=creds["secret_key"],
        redirect_uri=creds["redirect_uri"],
        response_type="code",
        grant_type="authorization_code",
        state="allindex",
    )


@fyers_auth_bp.get("/fyers/login")
def fyers_login():
    try:
        creds = get_fyers_credentials()
        if not creds.get("client_id") or not creds.get("secret_key"):
            return (
                "<h3>Fyers API Credentials Missing</h3>"
                "<p>Set <b>FYERS_APP_ID</b> and <b>FYERS_SECRET_KEY</b> (or configure them on <a href='/auth'>/auth</a>) before logging in.</p>"
                "<p><a href='/'>Back to Dashboard</a></p>",
                400,
            )
        if not creds.get("redirect_uri"):
            return (
                "<h3>Fyers Redirect URI Missing</h3>"
                "<p>Configure <b>FYERS_REDIRECT_URI</b> to match your Fyers API app settings.</p>"
                "<p><a href='/auth'>Open Auth Settings</a> | <a href='/'>Back to Dashboard</a></p>",
                400,
            )
        session = _build_session()
        auth_url = str(session.generate_authcode() or "").strip()
        if not (auth_url.startswith("https://") or auth_url.startswith("http://")):
            return (
                f"<h3>Invalid Fyers Auth URL</h3><p>Received: <code>{auth_url or 'empty'}</code></p>"
                "<p><a href='/auth'>Open Auth Settings</a> | <a href='/'>Back to Dashboard</a></p>",
                502,
            )
        return redirect(auth_url, code=302)
    except Exception as exc:
        return (
            f"<h3>Fyers Login Error</h3><p>{exc}</p>"
            "<p><a href='/auth'>Open Auth Settings</a> | <a href='/'>Back to Dashboard</a></p>",
            500,
        )


@fyers_auth_bp.get("/fyers/callback")
def fyers_callback():
    auth_code = (request.args.get("auth_code") or "").strip()
    if not auth_code:
        return {"ok": False, "error": f"No auth_code returned: {dict(request.args)}"}, 400

    try:
        session = _build_session()
        session.set_token(auth_code)
        try:
            resp = _run_with_timeout(session.generate_token, timeout_sec=8.0)
        except Exception as exc:
            return {"ok": False, "error": f"Token exchange timed out or failed: {exc}"}
    except Exception as exc:
        return {"ok": False, "error": f"Token exchange exception: {exc}"}, 400

    access_token = (resp.get("access_token") or "").strip() if isinstance(resp, dict) else ""
    if not access_token:
        return {"ok": False, "error": f"Token exchange failed: {resp}"}, 400

    save_access_token(access_token)
    return redirect("/auth?fyers_auth=ok")


def get_fyers_config() -> dict:
    creds = get_fyers_credentials()
    token = load_access_token()
    return {
        "client_id": creds["client_id"],
        "secret_key": creds["secret_key"],
        "redirect_uri": creds["redirect_uri"],
        "access_token": token,
        "has_credentials": bool(creds["client_id"] and creds["secret_key"]),
        "has_token": bool(token),
    }



import concurrent.futures as _cf

def _run_with_timeout(fn, timeout_sec: float = 8.0):
    with _cf.ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(fn)
        return fut.result(timeout=timeout_sec)


def save_or_authorize_fyers(
    client_id: str = "",
    secret_key: str = "",
    redirect_uri: str = "",
    auth_code: str = "",
    access_token: str = "",
    direct_token: str = "",
) -> dict:
    creds = get_fyers_credentials()
    cid = (client_id or creds["client_id"] or "").strip()
    sec = (secret_key or creds["secret_key"] or "").strip()
    ruri = (redirect_uri or creds["redirect_uri"] or "").strip()

    if cid:
        os.environ["FYERS_APP_ID"] = cid
        os.environ["FYERS_CLIENT_ID"] = cid
    if sec:
        os.environ["FYERS_SECRET_KEY"] = sec
    if ruri:
        os.environ["FYERS_REDIRECT_URI"] = ruri

    tok = (direct_token or access_token or "").strip()
    code = (auth_code or "").strip()

    if code and not tok:
        if not cid or not sec:
            return {"ok": False, "error": "Missing FYERS_APP_ID or FYERS_SECRET_KEY"}
        session = fyersModel.SessionModel(
            client_id=cid,
            secret_key=sec,
            redirect_uri=ruri,
            response_type="code",
            grant_type="authorization_code",
        )
        session.set_token(code)
        try:
            resp = _run_with_timeout(session.generate_token, timeout_sec=8.0)
        except Exception as exc:
            return {"ok": False, "error": f"Token exchange timed out or failed: {exc}"}
        if isinstance(resp, dict):
            tok = (resp.get("access_token") or "").strip()
        if not tok:
            return {"ok": False, "error": f"Token exchange failed: {resp}"}

    if tok:
        save_access_token(tok)
        return {"ok": True, "access_token": tok}

    return {"ok": False, "error": "No auth_code or access_token provided"}


def test_fyers_connection() -> dict:
    creds = get_fyers_credentials()
    token = load_access_token()
    if not creds["client_id"] or not token:
        return {"ok": False, "connected": False, "message": "Missing FYERS_APP_ID or FYERS_ACCESS_TOKEN"}
    raw_tok = token.strip()
    clean_tok = raw_tok.split(":", 1)[-1].strip()
    meta = f"[len={len(clean_tok)}, dots={clean_tok.count('.')}, sec_len={len(creds['secret_key'])}]"
    try:
        client = fyersModel.FyersModel(
            client_id=creds["client_id"],
            is_async=False,
            token=clean_tok,
            log_path="",
        )
        profile = _run_with_timeout(client.get_profile, timeout_sec=8.0)
        if isinstance(profile, dict) and profile.get("s") == "ok":
            return {"ok": True, "connected": True, "message": f"Fyers connection active {meta}", "profile": profile.get("data", {})}
        return {"ok": False, "connected": False, "message": f"Fyers check failed {meta}: {profile}"}
    except Exception as exc:
        return {"ok": False, "connected": False, "message": f"Fyers check error {meta}: {exc}"}


def get_fyers_client(log_path: str = ""):
    creds = get_fyers_credentials()
    token = load_access_token()
    if not creds["client_id"] or not token:
        return None
    auth_token = token.split(":", 1)[-1].strip()
    try:
        return fyersModel.FyersModel(
            client_id=creds["client_id"],
            is_async=False,
            token=auth_token,
            log_path=log_path,
        )
    except Exception:
        return None
