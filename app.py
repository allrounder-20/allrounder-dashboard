import os
import urllib.parse
from typing import Optional

import httpx
import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

app = FastAPI(title="AllRounder Dashboard")
templates = Jinja2Templates(directory="templates")

DATABASE_URL = os.getenv("DATABASE_URL", "")
BOT_TOKEN = os.getenv("DISCORD_TOKEN", "")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI", "http://localhost:8000/auth/callback")
OWNER_ID = int(os.getenv("BOT_OWNER_ID", "1499433080409161769"))

SESSIONS: dict[str, dict] = {}


def build_invite_url() -> str:
    if not CLIENT_ID:
        return "#"
    params = {
        "client_id": CLIENT_ID,
        "scope": "bot applications.commands",
        "permissions": "8",
    }
    return "https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(params)


def read_bot_state() -> dict:
    if not DATABASE_URL:
        return {}
    with psycopg.connect(DATABASE_URL, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT data FROM bot_state WHERE id = 1")
            row = cur.fetchone()
            return row[0] if row and isinstance(row[0], dict) else {}


def write_bot_state(data: dict) -> None:
    if not DATABASE_URL:
        raise HTTPException(status_code=500, detail="DATABASE_URL missing")
    with psycopg.connect(DATABASE_URL, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO bot_state (id, data) VALUES (1, %s) "
                "ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data",
                (psycopg.types.json.Jsonb(data),),
            )


async def fetch_bot_guilds() -> list[dict]:
    if not BOT_TOKEN:
        return []
    headers = {"Authorization": f"Bot {BOT_TOKEN}"}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get("https://discord.com/api/v10/users/@me/guilds", headers=headers)
        if r.status_code != 200:
            return []
        return r.json()


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    token = request.cookies.get("ar_session", "")
    user = SESSIONS.get(token)
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "brand_name": "AllRounder",
            "invite_url": build_invite_url(),
            "user": user,
            "owner_id": OWNER_ID,
        },
    )


@app.get("/auth/login")
async def auth_login():
    if not CLIENT_ID:
        raise HTTPException(status_code=400, detail="Set DISCORD_CLIENT_ID")
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": "identify guilds",
    }
    return RedirectResponse("https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(params))


@app.get("/auth/callback")
async def auth_callback(code: str):
    data = {
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }
    async with httpx.AsyncClient(timeout=15) as client:
        tok_res = await client.post("https://discord.com/api/v10/oauth2/token", data=data)
        if tok_res.status_code != 200:
            raise HTTPException(status_code=400, detail="OAuth token exchange failed")
        access_token = tok_res.json()["access_token"]
        u_res = await client.get(
            "https://discord.com/api/v10/users/@me",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        user_data = u_res.json()

    session_key = f"sess_{user_data['id']}_{os.urandom(8).hex()}"
    SESSIONS[session_key] = {
        "id": int(user_data["id"]),
        "username": user_data.get("username", "User"),
        "avatar": user_data.get("avatar"),
    }
    resp = RedirectResponse("/")
    resp.set_cookie("ar_session", session_key, httponly=True, samesite="lax")
    return resp


@app.get("/api/guilds")
async def api_guilds(request: Request):
    bot_guilds = await fetch_bot_guilds()
    state = read_bot_state()
    tickets_map = state.get("tickets", {})
    result = []
    for g in bot_guilds:
        gid = str(g["id"])
        t_cfg = tickets_map.get(gid, {})
        result.append(
            {
                "id": gid,
                "name": g["name"],
                "icon": g.get("icon"),
                "active_tickets": len(t_cfg.get("active", {})),
                "ticket_counter": t_cfg.get("counter", 0),
                "log_channel_id": t_cfg.get("log_channel_id"),
                "support_role_id": t_cfg.get("support_role_id"),
                "category_id": t_cfg.get("category_id"),
            }
        )
    return {"guilds": result, "invite_url": build_invite_url()}


@app.post("/api/guilds/{guild_id}/tickets")
async def api_save_tickets(guild_id: str, request: Request):
    body = await request.json()
    state = read_bot_state()
    tickets = state.setdefault("tickets", {})
    cfg = tickets.setdefault(guild_id, {"counter": 0, "active": {}})

    def _opt_int(val) -> Optional[int]:
        if val is None or str(val).strip() == "":
            return None
        s = str(val).strip()
        return int(s) if s.isdigit() else None

    cfg["log_channel_id"] = _opt_int(body.get("log_channel_id"))
    cfg["support_role_id"] = _opt_int(body.get("support_role_id"))
    cfg["category_id"] = _opt_int(body.get("category_id"))
    write_bot_state(state)
    return JSONResponse({"ok": True, "guild_id": guild_id, "tickets": cfg})
