#!/usr/bin/env python3
"""Mic Drop — LAN karaoke: phones are mics, one screen plays music + synced lyrics."""
import asyncio
import io
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import qrcode
import qrcode.image.svg
import uvicorn
from fastapi import Body, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from fetch_songs import BAD_WORDS, GOOD_WORDS, UA, probe_dur, slug

BASE = Path(__file__).resolve().parent
MEDIA = BASE / "media"
STATIC = BASE / "static"
CONFIG = BASE / "config.json"
SONGS_PATH = BASE / "songs.json"
PORT = int(os.environ.get("KARAOKE_PORT", "8700"))

SONGS_LOCK = threading.Lock()
IMPORT_LOCK = threading.Lock()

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


YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YT_URL_RE = re.compile(r"(?:youtube\.com/(?:watch\?|shorts/)|youtu\.be/)", re.I)
BRACKET_RE = re.compile(r"[\(\[\{][^\)\]\}]*[\)\]\}]")
NOISE_TOKEN_RE = re.compile(
    r"\b(?:hd|4k|8k|1080p|720p|480p|hq|remaster(?:ed)?(?:\s+\d{4})?|"
    r"official\s+(?:music\s+)?(?:video|audio)|official\s+lyric(?:s|(?:\s+video)?)|"
    r"music\s+video|lyric\s+video|with\s+lyrics)\b", re.I)
SEP_RE = re.compile(r"\s*(?:\||–|—| - )\s*")
BAD_WORDS_EXTRA = list(dict.fromkeys(BAD_WORDS + ["live-at", "sped-up", "concert"]))


class ImportFailure(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.message = message
        self.status = status


def extract_video_id(text):
    s = str(text or "").strip()
    if not s:
        return None
    if YT_ID_RE.match(s):
        return s
    if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", s):
        if YT_URL_RE.search(s) or "youtube.com" in s.lower() or "youtu.be" in s.lower():
            s = "https://" + s
        else:
            return None
    try:
        u = urllib.parse.urlparse(s)
    except Exception:
        return None
    host = (u.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "youtu.be":
        part = u.path.strip("/").split("/")[0] if u.path.strip("/") else ""
        return part if YT_ID_RE.match(part) else None
    if host == "youtube.com" or host.endswith(".youtube.com") or host.endswith("youtube-nocookie.com"):
        if u.path == "/watch":
            v = urllib.parse.parse_qs(u.query).get("v")
            if v and YT_ID_RE.match(v[0]):
                return v[0]
        parts = [p for p in u.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v") and YT_ID_RE.match(parts[1]):
            return parts[1]
    return None


def classify_kind(title):
    t = str(title or "").lower()
    if "karaoke" in t or "karoke" in t:
        return "karaoke"
    if any(w in t for w in GOOD_WORDS if w not in ("karaoke", "karoke")):
        return "instrumental"
    if any(w in t for w in ("official video", "official audio", "official music video", "lyrics", "lyric video")):
        return "original"
    return "other"


def _num_or_none(v):
    try:
        f = float(v)
        return f if f > 0 else None
    except Exception:
        return None


def _cmd_err(p):
    lines = (p.stderr or p.stdout or "").strip().splitlines()
    return (lines[-1] if lines else "yt-dlp failed")[:240]


def _run_cmd(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def yt_search_results(raw_q, limit=12):
    q = str(raw_q or "").strip()
    if not q:
        return []
    vid = extract_video_id(q)
    if vid:
        cmd = ["yt-dlp", "--no-update", "--no-warnings", "--skip-download", "--no-playlist",
               "--print", "%(id)s\t%(title)s\t%(duration)s\t%(channel)s",
               f"https://www.youtube.com/watch?v={vid}"]
    else:
        cmd = ["yt-dlp", "--flat-playlist", "--no-update", "--no-warnings",
               "--print", "%(id)s\t%(title)s\t%(duration)s\t%(channel)s",
               f"ytsearch{limit}:{q}"]
    p = _run_cmd(cmd, 75)
    if p.returncode != 0 and not (p.stdout or "").strip():
        raise RuntimeError(_cmd_err(p))
    out = []
    for line in (p.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        vid_out, title, dur, channel = parts[0].strip(), parts[1].strip(), parts[2], "\t".join(parts[3:]).strip()
        if not vid_out or not YT_ID_RE.match(vid_out):
            continue
        if channel in ("NA", "None"):
            channel = ""
        title = title or "Untitled"
        out.append({
            "id": vid_out,
            "title": title,
            "duration": _num_or_none(dur),
            "channel": channel,
            "kind": classify_kind(title),
        })
        if len(out) >= limit:
            break
    if not out and p.returncode != 0:
        raise RuntimeError(_cmd_err(p))
    return out


def yt_video_meta(video_id):
    url = f"https://www.youtube.com/watch?v={video_id}"
    cmd = ["yt-dlp", "--no-update", "--no-warnings", "--skip-download", "--no-playlist",
           "--print", "%(title)s\t%(duration)s\t%(id)s", url]
    p = _run_cmd(cmd, 75)
    if p.returncode != 0 and not (p.stdout or "").strip():
        raise RuntimeError(_cmd_err(p))
    lines = [ln for ln in (p.stdout or "").splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError(_cmd_err(p))
    parts = lines[-1].split("\t")
    if len(parts) < 3:
        raise RuntimeError("Couldn't read video metadata")
    title = parts[0].strip() or "Untitled"
    dur = _num_or_none(parts[1])
    vid_out = parts[2].strip() or video_id
    return {"id": vid_out, "title": title, "duration": dur}


def clean_title(title):
    t = BRACKET_RE.sub(" ", str(title or ""))
    t = NOISE_TOKEN_RE.sub(" ", t)
    t = re.sub(r"\s*/\s*(?=\||$)", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -–—|·")
    t = re.sub(r"\s+[|–—-]\s*$", "", t).strip()
    return t or str(title or "").strip()


def derive_lyric_candidates(title, hint=""):
    seen = set()
    cands = []

    def add(track, artist=""):
        track = re.sub(r"\s+", " ", str(track or "")).strip(" -–—|")
        artist = re.sub(r"\s+", " ", str(artist or "")).strip(" -–—|")
        if not track and artist:
            track, artist = artist, ""
        if not track:
            return
        key = (track.lower(), artist.lower())
        if key in seen:
            return
        seen.add(key)
        cands.append((track, artist))

    def add_split(text):
        base = clean_title(text)
        if not base:
            return
        parts = [p.strip() for p in SEP_RE.split(base) if p.strip()]
        if len(parts) >= 2:
            add(parts[0], parts[1])
            add(parts[1], parts[0])
            add(parts[0], "")
            add(parts[1], "")
            if len(parts) > 2:
                add(parts[0], parts[-1])
                add(parts[-1], parts[0])
        add(base, "")

    add_split(title)
    if hint:
        add_split(hint)
    return cands


def lrclib_query(params):
    u = "https://lrclib.net/api/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(u, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def find_lyric_candidates(title, hint):
    entries = []
    for track, artist in derive_lyric_candidates(title, hint):
        entries.extend(lrclib_query({"track_name": track, "artist_name": artist}))
    q = str(hint or "").strip() or clean_title(title)
    if q:
        entries.extend(lrclib_query({"q": q}))
    seen = set()
    uniq = []
    for r in entries:
        if not isinstance(r, dict):
            continue
        lrc = r.get("syncedLyrics")
        if not isinstance(lrc, str) or not lrc.strip():
            continue
        key = r.get("id")
        if key is None:
            key = (r.get("trackName"), r.get("artistName"), r.get("duration"))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    return uniq


def is_word_sync(r):
    lrc = r.get("syncedLyrics") or ""
    return bool(r.get("hasWordSync")) or bool(re.search(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>", lrc))


def pick_lyric(cands, ref_duration, texts=None):
    if not cands:
        return None
    ref = float(ref_duration) if ref_duration else 0.0
    if isinstance(texts, str):
        texts = [texts]
    texts = [t for t in (texts or []) if str(t or "").strip()]

    best = None
    best_key = None
    for r in cands:
        if not isinstance(r, dict):
            continue
        lrc = r.get("syncedLyrics")
        if not isinstance(lrc, str) or not lrc.strip():
            continue
        if ref:
            d = r.get("duration")
            if not isinstance(d, (int, float)) or d <= 0:
                continue
            if abs(float(d) - ref) > 12:
                continue
        if texts:
            hit, artist_agrees = lyric_title_hit(r, texts)
            if hit == 0:
                continue
        else:
            hit, artist_agrees = 1, False
        d = r.get("duration")
        diff = abs(float(d) - ref) if (ref and isinstance(d, (int, float))) else 0.0
        ws = is_word_sync(r)
        key = (-hit, 0 if artist_agrees else 1,
               diff - (4.0 if ws else 0.0), 0 if ws else 1)
        if best_key is None or key < best_key:
            best_key = key
            best = r
    return best


def find_lyrics(title, hint, ref_duration):
    texts = [t for t in (hint, title, clean_title(title)) if str(t or "").strip()]
    return pick_lyric(find_lyric_candidates(title, hint), ref_duration, texts)


def karaoke_candidates(cands):
    good = []
    for c in cands:
        tl = str(c.get("title") or "").lower()
        if not any(g in tl for g in GOOD_WORDS):
            continue
        if any(b in tl for b in BAD_WORDS_EXTRA):
            continue
        if not c.get("id"):
            continue
        good.append(c)
    return good


STOP_TOKENS = {"the", "a", "of", "feat", "ft", "with"}
TRUST_CHANNEL_WORDS = ("karaoke", "instrumental", "sing", "backing", "minus", "aroke")
SUSPECT_TITLE_WORDS = ("video version", "official video", "official audio")


def norm_tokens(text):
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return {w for w in words if w not in STOP_TOKENS}


def title_parts(text):
    base = clean_title(text)
    parts = [p.strip() for p in SEP_RE.split(base) if p.strip()]
    part_tokens = [norm_tokens(p) for p in parts]
    part_tokens = [t for t in part_tokens if t]
    return part_tokens, norm_tokens(base)


def _sig_tokens(tokens):
    return {t for t in tokens if len(t) >= 2}


def lyric_title_hit(lyric, texts):
    track_tokens = _sig_tokens(norm_tokens((lyric or {}).get("trackName") or ""))
    artist_tokens = norm_tokens((lyric or {}).get("artistName") or "")
    part_sets = []
    artist_agrees = False
    for text in texts or []:
        if not str(text or "").strip():
            continue
        if artist_tokens & norm_tokens(text):
            artist_agrees = True
        parts, _full = title_parts(text)
        for part in parts:
            pt = _sig_tokens(part)
            if pt:
                part_sets.append(pt)
    if not part_sets or not track_tokens:
        return 0, artist_agrees
    full_best = 0
    for pt in part_sets:
        if pt <= track_tokens:
            full_best = max(full_best, len(pt))
    if full_best:
        return full_best, artist_agrees
    partial_best = 0
    for pt in part_sets:
        inter = track_tokens & pt
        if inter and len(inter) * 5 >= len(pt) * 3:
            partial_best = max(partial_best, len(inter))
    return partial_best, artist_agrees


def best_title_hit(cands, texts, ref_duration=None, max_gap=12):
    best = 0
    for r in cands or []:
        d = (r or {}).get("duration")
        if isinstance(ref_duration, (int, float)) and ref_duration > 0:
            if not (isinstance(d, (int, float)) and d > 0
                    and abs(float(d) - float(ref_duration)) <= max_gap):
                continue
        hit, _ = lyric_title_hit(r, texts)
        if hit > best:
            best = hit
    return best


def tokens_share(a, b):
    return bool(norm_tokens(a) & norm_tokens(b))


def lyric_matches_song(lyric, *texts, ref_duration=None, candidates=None):
    hit, _ = lyric_title_hit(lyric, texts)
    if hit <= 0:
        return False
    if (candidates is not None and isinstance(ref_duration, (int, float))
            and ref_duration > 0):
        if hit < best_title_hit(candidates, texts, ref_duration, 12):
            return False
    return True


def filter_lyric_matches(cands, texts, ref_duration=None, max_gap=12):
    matched = [r for r in cands or [] if lyric_matches_song(r, *texts)]
    if not matched:
        return []
    best = best_title_hit(matched, texts, ref_duration, max_gap)
    if best:
        matched = [r for r in matched
                   if lyric_title_hit(r, texts)[0] >= best]
    return matched


def karaoke_score(c, lyric):
    cd = c.get("duration")
    ld = lyric.get("duration")
    if not isinstance(cd, (int, float)) or cd <= 0:
        return None
    if not isinstance(ld, (int, float)) or ld <= 0:
        return None
    gap = abs(float(cd) - float(ld))
    if gap > 12:
        return None
    title_l = str(c.get("title") or "").lower()
    channel_l = str(c.get("channel") or "").lower()
    score = gap
    if any(w in channel_l for w in TRUST_CHANNEL_WORDS):
        score -= 4
    if "instrumental" in title_l and "melody" not in title_l and "backing vocal" not in title_l:
        score -= 3
    if "karaoke version" in title_l:
        score -= 2
    if any(w in title_l for w in SUSPECT_TITLE_WORDS):
        score += 4
    return gap, score


def rank_karaoke(cands, lyric):
    good = karaoke_candidates(cands)
    ranked = []
    for pos, c in enumerate(good):
        sc = karaoke_score(c, lyric)
        if sc is None:
            continue
        gap, score = sc
        ranked.append((score, gap, pos, c))
    ranked.sort(key=lambda x: (x[0], x[1], x[2]))
    return ranked


def pick_lyric_for(cands, ref_duration, max_gap=12, texts=None):
    if not isinstance(ref_duration, (int, float)) or ref_duration <= 0:
        return None
    timed = [r for r in cands
             if isinstance(r.get("duration"), (int, float)) and r["duration"] > 0]
    near = [r for r in timed if abs(float(r["duration"]) - float(ref_duration)) <= max_gap]
    return pick_lyric(near, ref_duration, texts) if near else None


def pick_karaoke(cands, ref_duration):
    if not isinstance(ref_duration, (int, float)) or ref_duration <= 0:
        return None
    ranked = rank_karaoke(cands, {"duration": ref_duration})
    return ranked[0][3] if ranked else None


def clean_artist(name):
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not name:
        return ""
    parts = [p.strip() for p in re.split(r"\s*/\s*", name) if p.strip()]
    seen = set()
    out = []
    for p in parts:
        k = p.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(p)
    return ", ".join(out) if out else name


def download_audio(video_id, sid):
    dest = MEDIA / f"{sid}.mp3"
    backup = MEDIA / f"{sid}.mp3.bak"
    if dest.exists():
        try:
            if backup.exists():
                backup.unlink()
            os.replace(dest, backup)
        except Exception:
            pass
    ok = False
    err = ""
    try:
        cmd = ["yt-dlp", "--no-update", "--no-warnings", "--no-playlist", "-x",
               "--audio-format", "mp3", "--audio-quality", "5",
               "-o", str(MEDIA / f"{sid}.%(ext)s"),
               f"https://www.youtube.com/watch?v={video_id}"]
        p = _run_cmd(cmd, 240)
        ok = p.returncode == 0 and dest.exists()
        if not ok:
            err = _cmd_err(p)
    except subprocess.TimeoutExpired:
        err = "Download timed out"
    except Exception as e:
        err = str(e)[:200]
    if not ok:
        for f in MEDIA.glob(f"{sid}.*"):
            if f == backup:
                continue
            try:
                f.unlink()
            except Exception:
                pass
        if backup.exists():
            try:
                os.replace(backup, dest)
            except Exception:
                pass
        raise ImportFailure(err and f"Couldn't download that video — {err}" or "Couldn't download that video.")
    if backup.exists():
        try:
            backup.unlink()
        except Exception:
            pass
    return dest


def save_song(song):
    with SONGS_LOCK:
        songs = load_json(SONGS_PATH, [])
        if not isinstance(songs, list):
            songs = []
        idx = next((i for i, s in enumerate(songs)
                    if isinstance(s, dict) and s.get("id") == song["id"]), -1)
        if idx >= 0:
            songs[idx] = song
        else:
            songs.append(song)
        tmp = SONGS_PATH.with_name(f".songs.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(songs, indent=1))
            os.replace(tmp, SONGS_PATH)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass


def title_case_if_flat(name):
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    if s and not re.search(r"[A-Z]", s):
        s = " ".join(w[:1].upper() + w[1:] for w in s.split(" "))
    return s


def karaoke_query(title, hint):
    cleaned = clean_title(title)
    parts = [cleaned]
    hl = str(hint or "").strip()
    if hl and hl.lower() not in cleaned.lower():
        parts.append(hl)
    parts.append("karaoke")
    return " ".join(p for p in parts if p)


def find_karaoke_pair(title, hint, lyric_cands):
    if not lyric_cands:
        return None
    texts = [t for t in (hint, clean_title(title), title) if str(t or "").strip()]
    matched_lyrics = [r for r in lyric_cands if lyric_matches_song(r, *texts)]
    if not matched_lyrics:
        return None
    try:
        search = yt_search_results(karaoke_query(title, hint), 10)
    except Exception:
        search = []
    good = karaoke_candidates(search)
    best = None
    for pos, c in enumerate(good):
        cd = c.get("duration")
        if not isinstance(cd, (int, float)) or cd <= 0:
            continue
        lyric = pick_lyric_for(filter_lyric_matches(matched_lyrics, texts, cd, 12),
                               cd, 12, texts)
        if not lyric:
            continue
        sc = karaoke_score(c, lyric)
        if sc is None:
            continue
        gap, score = sc
        key = (score, gap, pos)
        if best is None or key < best[0]:
            best = (key, c, lyric)
    if best is None:
        return None
    return best[1], best[2]


def import_song(video_id, mode, hint):
    try:
        meta = yt_video_meta(video_id)
    except Exception:
        raise ImportFailure("Couldn't load that YouTube video — try another one.")
    title = meta["title"]
    meta_dur = meta.get("duration")
    cleaned = clean_title(title)
    lyric_cands = find_lyric_candidates(title, hint)
    lrc_best = None
    if mode == "karaoke":
        texts = [t for t in (hint, title, clean_title(title)) if str(t or "").strip()]
        matched = filter_lyric_matches(lyric_cands, texts, meta_dur, 12)
        lrc_best = pick_lyric_for(matched, meta_dur, 12, texts)
        if lrc_best is None:
            raise ImportFailure("No synced lyrics matched this instrumental within 12 seconds of its length.")
        if not karaoke_candidates([{"title": title, "id": video_id}]):
            raise ImportFailure("That video doesn't look like a karaoke or instrumental track.")
    elif mode != "find_karaoke":
        texts = [t for t in (hint, title, clean_title(title)) if str(t or "").strip()]
        matched = filter_lyric_matches(lyric_cands, texts, meta_dur, 12)
        lrc_best = pick_lyric(matched, meta_dur, texts) if matched else None

    chosen_id = video_id
    chosen_title = title
    chosen_dur = meta_dur
    swapped = False
    fallback = False
    note = None
    requested = {"id": video_id, "title": title}
    if mode == "find_karaoke":
        if not lyric_cands:
            raise ImportFailure("No synced lyrics found for this song.")
        pair = find_karaoke_pair(title, hint, lyric_cands)
        if pair is None:
            raise ImportFailure("Couldn't find a karaoke version that lines up with the lyrics — pick one from the search results, or use the video as-is.")
        chosen, lrc_best = pair
        chosen_id = chosen["id"]
        chosen_title = chosen["title"]
        chosen_dur = chosen.get("duration")
        swapped = True
    elif classify_kind(title) not in ("karaoke", "instrumental"):
        pair = find_karaoke_pair(title, hint, lyric_cands)
        if pair is not None:
            chosen, lrc_best = pair
            chosen_id = chosen["id"]
            chosen_title = chosen["title"]
            chosen_dur = chosen.get("duration")
            swapped = True
        elif lyric_cands:
            fallback = True
            note = "No instrumental version matched — added the video you picked."

    if lrc_best is None:
        raise ImportFailure("No synced lyrics found for this song.")

    lrc_text = lrc_best["syncedLyrics"]
    title_display = title_case_if_flat(lrc_best.get("trackName") or "")
    if not title_display:
        title_display = cleaned or title
    sid = slug(title_display) or slug(cleaned) or f"yt-{chosen_id}"
    artist = clean_artist(lrc_best.get("artistName") or "")

    dest = download_audio(chosen_id, sid)
    actual = probe_dur(str(dest))
    if not swapped and mode != "find_karaoke" and not meta_dur and actual > 0 and lyric_cands:
        actual_texts = [t for t in (hint, title, chosen_title, clean_title(title),
                                    clean_title(chosen_title)) if str(t or "").strip()]
        lrc_best = pick_lyric(filter_lyric_matches(lyric_cands, actual_texts, actual, 12),
                              actual, actual_texts)
        lrc_text = lrc_best["syncedLyrics"]
        title_display = title_case_if_flat(lrc_best.get("trackName") or "")
        if not title_display:
            title_display = cleaned or title
        new_sid = slug(title_display) or slug(cleaned) or f"yt-{chosen_id}"
        if new_sid != sid:
            try:
                os.replace(dest, MEDIA / f"{new_sid}.mp3")
                dest = MEDIA / f"{new_sid}.mp3"
                sid = new_sid
            except Exception:
                pass
        artist = clean_artist(lrc_best.get("artistName") or "")
    duration = actual if actual > 0 else (chosen_dur or meta_dur or 0.0)
    if mode == "karaoke" or swapped:
        texts = [t for t in (hint, title, chosen_title, clean_title(title),
                             clean_title(chosen_title)) if str(t or "").strip()]
        if not lyric_matches_song(lrc_best, *texts, ref_duration=duration,
                                  candidates=lyric_cands):
            raise ImportFailure("The chosen track didn't match the synced lyrics for this song.")
        lyr_dur = lrc_best.get("duration")
        if (isinstance(lyr_dur, (int, float)) and lyr_dur > 0
                and isinstance(duration, (int, float)) and duration > 0
                and abs(float(duration) - float(lyr_dur)) > 12):
            raise ImportFailure("The chosen track doesn't line up with the lyrics — duration gap over 12s.")
        if not karaoke_candidates([{"title": chosen_title, "id": chosen_id}]):
            raise ImportFailure("The chosen track doesn't look like a karaoke or instrumental video.")
    has_word_sync = bool(lrc_best.get("hasWordSync")) or bool(
        re.search(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>", lrc_text))
    result = {
        "id": sid,
        "title": title_display,
        "artist": artist,
        "ok": True,
        "duration": duration,
        "lrcDuration": lrc_best.get("duration"),
        "lrc": lrc_text,
        "hasWordSync": has_word_sync,
        "yt": chosen_title,
        "ytId": chosen_id,
    }
    if swapped:
        result["swapped"] = True
        result["requested"] = requested
    elif fallback:
        result["swapped"] = False
        result["fallback"] = True
        result["note"] = note
    if mode == "karaoke":
        result["verified"] = True
    return result


@app.get("/api/ytsearch")
def api_ytsearch(q: str = ""):
    q = str(q or "").strip()
    if not q:
        return {"results": []}
    try:
        return {"results": yt_search_results(q, 12)}
    except Exception as e:
        return {"results": [], "error": (str(e) or "YouTube search failed")[:240]}


@app.post("/api/karaoke-options")
def api_karaoke_options(payload: dict = Body(default=None)):
    if not isinstance(payload, dict):
        payload = {}
    hint = str(payload.get("hint") or "").strip()
    video_id = None
    raw_vid = payload.get("videoId")
    if raw_vid is not None and str(raw_vid).strip():
        video_id = extract_video_id(str(raw_vid).strip())
    if not video_id and payload.get("url") is not None:
        video_id = extract_video_id(str(payload.get("url") or "").strip())
    if not video_id:
        return JSONResponse(status_code=400, content={"error": "Paste a valid YouTube link or pick a video from the results."})
    try:
        meta = yt_video_meta(video_id)
    except Exception:
        return JSONResponse(status_code=422, content={"error": "Couldn't load that YouTube video — try another one."})
    title = meta["title"]
    meta_dur = meta.get("duration")
    karaoke_like = classify_kind(title) in ("karaoke", "instrumental")
    lyric_cands = find_lyric_candidates(title, hint)
    if not lyric_cands:
        return JSONResponse(status_code=422, content={"error": "No synced lyrics found for this song."})
    texts = [t for t in (hint, title, clean_title(title)) if str(t or "").strip()]
    matched = filter_lyric_matches(lyric_cands, texts, meta_dur, 12)
    if not matched:
        return JSONResponse(status_code=422, content={"error": "No synced lyrics matched this song."})
    if isinstance(meta_dur, (int, float)) and meta_dur > 0:
        lyric = pick_lyric(matched, meta_dur, texts)
    else:
        timed = [r for r in matched
                 if isinstance(r.get("duration"), (int, float)) and r["duration"] > 0]
        lyric = pick_lyric(timed, meta_dur, texts) if timed else None
    if lyric is None:
        return JSONResponse(status_code=422, content={"error": "No synced lyrics matched this song."})
    ws = is_word_sync(lyric)
    requested = {
        "id": meta.get("id") or video_id,
        "title": title,
        "duration": meta_dur,
        "karaoke_like": karaoke_like,
    }
    lyric_info = {
        "title": lyric.get("trackName") or "",
        "artist": lyric.get("artistName") or "",
        "duration": lyric.get("duration"),
        "hasWordSync": ws,
    }
    if karaoke_like:
        return {"ok": True, "requested": requested, "lyric": lyric_info, "options": []}
    try:
        search = yt_search_results(karaoke_query(title, hint), 10)
    except Exception as e:
        return JSONResponse(status_code=422, content={"error": (str(e) or "YouTube search failed")[:240]})
    ranked = rank_karaoke(search, lyric)
    if not ranked:
        return JSONResponse(status_code=422, content={"error": "Couldn't find a karaoke version that lines up with the lyrics."})
    options = []
    for score, gap, pos, c in ranked[:4]:
        options.append({
            "videoId": c["id"],
            "title": c["title"],
            "channel": c.get("channel") or "",
            "duration": float(c["duration"]),
            "gap": round(float(gap), 2),
            "hasWordSync": ws,
            "score": round(float(score), 2),
        })
    return {"ok": True, "requested": requested, "lyric": lyric_info, "options": options}


@app.post("/api/import")
def api_import(payload: dict = Body(default=None)):
    if not isinstance(payload, dict):
        payload = {}
    mode = str(payload.get("mode") or "direct").strip()
    hint = str(payload.get("hint") or "").strip()
    if mode not in ("direct", "find_karaoke", "karaoke"):
        return JSONResponse(status_code=400, content={"error": "Unknown import mode."})
    video_id = None
    raw_vid = payload.get("videoId")
    if raw_vid is not None and str(raw_vid).strip():
        video_id = extract_video_id(str(raw_vid).strip())
    if not video_id and payload.get("url") is not None:
        video_id = extract_video_id(str(payload.get("url") or "").strip())
    if not video_id:
        return JSONResponse(status_code=400, content={"error": "Paste a valid YouTube link or pick a video from the results."})
    if not IMPORT_LOCK.acquire(blocking=False):
        return JSONResponse(status_code=409, content={"error": "Another import is already running"})
    try:
        try:
            song = import_song(video_id, mode, hint)
        except ImportFailure as e:
            return JSONResponse(status_code=e.status, content={"error": e.message})
        except Exception as e:
            return JSONResponse(status_code=422, content={"error": (str(e) or "Import failed")[:240]})
        extra = {k: song.pop(k) for k in ("swapped", "requested", "fallback", "note", "verified") if k in song}
        try:
            save_song(song)
        except Exception:
            return JSONResponse(status_code=422, content={"error": "Couldn't update the song library."})
        out = {k: song.get(k) for k in ("id", "title", "artist", "duration", "hasWordSync", "lrc", "yt", "ytId")}
        resp = {"ok": True, "song": out}
        resp.update(extra)
        return resp
    finally:
        IMPORT_LOCK.release()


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
