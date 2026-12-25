#!/usr/bin/env python3
"""Mic Drop — LAN karaoke: phones are mics, one screen plays music + synced lyrics."""
import asyncio
import io
import json
import os
import time
import urllib.parse
import uuid
from pathlib import Path

import qrcode
import qrcode.image.svg
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).resolve().parent
MEDIA = BASE / "media"
STATIC = BASE / "static"
CONFIG = BASE / "config.json"
PORT = int(os.environ.get("KARAOKE_PORT", "8700"))

app = FastAPI()
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.mount("/media", StaticFiles(directory=MEDIA), name="media")


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def public_config():
    cfg = load_json(CONFIG, {})
    join = cfg.get("join_url") or f"http://192.168.68.129:{PORT}/mic"
    return {"join_url": join, "port": PORT}


@app.get("/api/config")
def api_config():
    return public_config()


@app.get("/api/songs")
def api_songs():
    songs = load_json(BASE / "songs.json", [])
    out = []
    for s in songs:
        if not s.get("ok"):
            continue
        out.append({k: s.get(k) for k in ("id", "title", "artist", "duration", "hasWordSync", "lrc", "yt")})
    out.sort(key=lambda s: s["title"].lower())
    return out


@app.get("/api/qr.svg")
def api_qr(u: str = ""):
    url = u or public_config()["join_url"]
    qr = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathFillImage,
                     box_size=14, border=2)
    buf = io.BytesIO()
    qr.save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "max-age=3600"})


@app.get("/")
def page_index():
    return FileResponse(STATIC / "index.html")


@app.get("/screen")
def page_screen():
    return FileResponse(STATIC / "screen.html")


@app.get("/mic")
def page_mic():
    return FileResponse(STATIC / "mic.html")


@app.get("/favicon.ico")
def favicon():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
           '<rect width="64" height="64" rx="16" fill="#1a1028"/>'
           '<rect x="25" y="10" width="14" height="26" rx="7" fill="#ff5f8f"/>'
           '<path d="M16 30a16 16 0 0 0 32 0" fill="none" stroke="#fff3e2" stroke-width="4" stroke-linecap="round"/>'
           '<path d="M32 46v8M24 54h16" stroke="#fff3e2" stroke-width="4" stroke-linecap="round"/></svg>')
    return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


@app.get("/healthz")
def healthz():
    return {"ok": True, "mics": len(room.mics), "screens": len(room.screens)}


class Room:
    def __init__(self):
        self.mics = {}      # cid -> {name, slot, rate, muted, ws}
        self.screens = {}   # cid -> ws
        self.free_slots = list(range(1, 250))
        self.player = {
            "songId": None, "title": "", "artist": "", "playing": False,
            "t": 0.0, "ts": int(time.time() * 1000), "line": "", "offset": 0.0,
        }


room = Room()


def now_ms():
    return int(time.time() * 1000)


def alloc_slot(cid):
    slot = room.free_slots.pop(0) if room.free_slots else None
    return slot


def release_slot(slot):
    if slot is not None and slot not in room.free_slots:
        bisect_insort(room.free_slots, slot)


def bisect_insort(lst, x):
    import bisect
    bisect.insort(lst, x)


def mic_list():
    out = []
    for cid, m in room.mics.items():
        out.append({"id": cid, "name": m["name"], "slot": m["slot"],
                    "muted": m["muted"], "rate": m["rate"]})
    out.sort(key=lambda m: m["slot"])
    return out


async def send_json(ws, msg):
    try:
        await ws.send_text(json.dumps(msg))
        return True
    except Exception:
        return False


async def broadcast_json(msg, exclude=None, roles=("mic", "screen")):
    data = json.dumps(msg)
    targets = []
    if "mic" in roles:
        targets += [m["ws"] for m in list(room.mics.values())]
    if "screen" in roles:
        targets += list(room.screens.values())
    for ws in targets:
        if ws is exclude:
            continue
        try:
            await ws.send_text(data)
        except Exception:
            pass


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    q = ws.query_params
    role = q.get("role", "mic")
    cid = q.get("cid") or uuid.uuid4().hex[:12]
    name = (q.get("name") or "Singer").strip()[:24] or "Singer"
    rate = 16000
    try:
        rate = int(q.get("rate") or 16000)
    except Exception:
        rate = 16000
    rate = max(8000, min(48000, rate))
    await ws.accept()

    if role == "screen":
        room.screens[cid] = ws
        await send_json(ws, {"type": "hello", "role": "screen", "mics": mic_list(),
                             "player": room.player, "now": now_ms()})
        await broadcast_json({"type": "mics", "mics": mic_list()}, exclude=ws)
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    d = json.loads(raw)
                except Exception:
                    continue
                if d.get("type") == "player" and isinstance(d.get("player"), dict):
                    p = d["player"]
                    room.player = {
                        "songId": p.get("songId"),
                        "title": str(p.get("title") or "")[:120],
                        "artist": str(p.get("artist") or "")[:120],
                        "playing": bool(p.get("playing")),
                        "t": float(p.get("t") or 0),
                        "ts": now_ms(),
                        "line": str(p.get("line") or "")[:200],
                        "offset": float(p.get("offset") or 0),
                        "hm": bool(p.get("hm")),
                    }
                    await broadcast_json({"type": "player", "player": room.player}, exclude=ws, roles=("mic",))
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            room.screens.pop(cid, None)
        return

    # ---- microphone client ----
    slot = alloc_slot(cid)
    if slot is None:
        await send_json(ws, {"type": "error", "error": "room full"})
        await ws.close()
        return
    room.mics[cid] = {"name": name, "slot": slot, "rate": rate, "muted": False, "ws": ws}
    await send_json(ws, {"type": "hello", "role": "mic", "slot": slot, "cid": cid,
                         "mics": mic_list(), "player": room.player, "now": now_ms()})
    await broadcast_json({"type": "mics", "mics": mic_list()}, exclude=ws, roles=("screen",))
    try:
        while True:
            frame = await ws.receive()
            ftype = frame.get("type")
            if ftype == "websocket.disconnect":
                break
            data = frame.get("bytes")
            if data is not None:
                me = room.mics.get(cid)
                if me is None:
                    break
                if me["muted"] or not room.screens:
                    continue
                try:
                    out = bytes([slot]) + data
                except Exception:
                    continue
                dead = []
                for scid, sws in list(room.screens.items()):
                    try:
                        await sws.send_bytes(out)
                    except Exception:
                        dead.append(scid)
                for scid in dead:
                    room.screens.pop(scid, None)
            else:
                raw = frame.get("text")
                if not raw:
                    continue
                try:
                    d = json.loads(raw)
                except Exception:
                    continue
                me = room.mics.get(cid)
                if me is None:
                    continue
                if d.get("type") == "mic_state":
                    me["muted"] = bool(d.get("muted"))
                    await broadcast_json({"type": "mics", "mics": mic_list()}, roles=("screen",))
                elif d.get("type") == "rename":
                    nm = str(d.get("name") or "").strip()[:24]
                    if nm:
                        me["name"] = nm
                        await broadcast_json({"type": "mics", "mics": mic_list()}, roles=("screen",))
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        me = room.mics.pop(cid, None)
        if me:
            release_slot(me["slot"])
        await broadcast_json({"type": "mics", "mics": mic_list()}, roles=("screen",))


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info", ws_max_size=1 << 20)
