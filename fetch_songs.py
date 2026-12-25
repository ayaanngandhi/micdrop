#!/usr/bin/env python3
"""Fetch karaoke backing tracks (yt-dlp) + synced lyrics (lrclib) for the LAN karaoke app."""
import json, os, re, subprocess, sys, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = os.path.dirname(os.path.abspath(__file__))
MEDIA = os.path.join(BASE, "media")
os.makedirs(MEDIA, exist_ok=True)

SONGS = [
    # (title, artist, duration_hint_sec)
    ("Shape of You", "Ed Sheeran", 234),
    ("Perfect", "Ed Sheeran", 263),
    ("Believer", "Imagine Dragons", 204),
    ("Counting Stars", "OneRepublic", 259),
    ("Viva La Vida", "Coldplay", 242),
    ("Don't Stop Believin'", "Journey", 251),
    ("Sweet Caroline", "Neil Diamond", 201),
    ("Bohemian Rhapsody", "Queen", 355),
    ("Take On Me", "a-ha", 225),
    ("Waka Waka", "Shakira", 202),
    ("Shake It Off", "Taylor Swift", 219),
    ("Uptown Funk", "Mark Ronson Bruno Mars", 270),
    ("Dancing Queen", "ABBA", 231),
    ("Kesariya", "Arijit Singh", 268),
    ("Naatu Naatu", "Rahul Sipligunj Kaala Bhairava", 213),
    ("Chaiyya Chaiyya", "Sukhwinder Singh", 407),
    ("Kala Chashma", "Badshah", 187),
    ("Apna Bana Le", "Arijit Singh", 204),
    ("Tum Hi Ho", "Arijit Singh", 262),
    ("Malhari", "Vishal Dadlani", 213),
]

UA = {"User-Agent": "karaoke-lan/1.0 (https://ayaanngandhi.in)"}
DISPLAY_ARTIST = {
    "shape-of-you": "Ed Sheeran", "perfect": "Ed Sheeran", "believer": "Imagine Dragons",
    "counting-stars": "OneRepublic", "viva-la-vida": "Coldplay", "don-t-stop-believin": "Journey",
    "sweet-caroline": "Neil Diamond", "bohemian-rhapsody": "Queen", "take-on-me": "a-ha",
    "waka-waka": "Shakira", "shake-it-off": "Taylor Swift", "uptown-funk": "Mark Ronson, Bruno Mars",
    "dancing-queen": "ABBA", "kesariya": "Arijit Singh", "naatu-naatu": "Rahul Sipligunj, Kaala Bhairava",
    "chaiyya-chaiyya": "Sukhwinder Singh", "kala-chashma": "Badshah, Neha Kakkar",
    "apna-bana-le": "Arijit Singh", "tum-hi-ho": "Arijit Singh", "malhari": "Vishal Dadlani",
}
BAD_WORDS = ["cover", "reaction", "remix", "mashup", "8d", "slowed", "reverb", "tutorial",
             "guitar", "piano", "ukulele", "flute", "sax", "ringtone", "shorts", "sped up",
             "nightcore", "lofi", "lo-fi", "live at", "concert", "behind the scenes"]
GOOD_WORDS = ["karaoke", "instrumental", "backing", "minus", "no vocal", "no guide",
              "karoke", "with out vocal", "without vocal", "no vocals", "vocals removed",
              "backing track", "minus one", "instrumental version"]


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def lrclib(title, artist, hint):
    u = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": title, "artist_name": artist.split()[0] if artist else ""})
    req = urllib.request.Request(u, headers=UA)
    res = json.load(urllib.request.urlopen(req, timeout=20))
    cands = [r for r in res if r.get("syncedLyrics") and r.get("duration")
             and r["syncedLyrics"].count("\n") >= 6]
    if not cands:
        return None
    def score(r):
        d = abs(r["duration"] - hint)
        return (d - (4 if r.get("hasWordSync") else 0), 0 if r.get("hasWordSync") else 1)
    cands.sort(key=score)
    best = cands[0]
    if abs(best["duration"] - hint) > 25:
        return None
    return best


def yt_candidates(title, artist, dur):
    q = f"ytsearch8:{title} {artist.split()[0]} karaoke"
    p = subprocess.run(["yt-dlp", "--flat-playlist", "--no-update", "--print", "%(title)s\t%(duration)s\t%(id)s", q],
                       capture_output=True, text=True, timeout=120)
    out = []
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        t, d, vid = parts
        try:
            d = float(d)
        except Exception:
            continue
        tl = t.lower()
        if any(b in tl for b in BAD_WORDS):
            continue
        good = any(g in tl for g in GOOD_WORDS)
        out.append({"title": t, "dur": d, "id": vid, "good": good, "diff": abs(d - dur)})
    out.sort(key=lambda c: (0 if c["diff"] <= 5 else 1, 0 if c["good"] else 1, c["diff"]))
    return out


def download(vid, dest):
    p = subprocess.run(["yt-dlp", "--no-update", "--no-playlist", "-x", "--audio-format", "mp3",
                        "--audio-quality", "5", "-o", dest + ".%(ext)s", f"https://www.youtube.com/watch?v={vid}"],
                       capture_output=True, text=True, timeout=240)
    return p.returncode == 0 and os.path.exists(dest + ".mp3")


def probe_dur(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=30)
    try:
        return float(p.stdout.strip())
    except Exception:
        return 0.0


def do_song(item):
    title, artist, hint = item
    sid = slug(title)
    display = DISPLAY_ARTIST.get(sid, artist)
    try:
        lrc = lrclib(title, artist, hint)
        if not lrc:
            return {"id": sid, "title": title, "ok": False, "err": "no synced lyrics"}
        ldur = lrc["duration"]
        cands = yt_candidates(title, artist, ldur)
        if not cands:
            return {"id": sid, "title": title, "ok": False, "err": "no yt candidates"}
        dest = os.path.join(MEDIA, sid)
        chosen = None
        for c in cands[:3]:
            if os.path.exists(dest + ".mp3"):
                os.remove(dest + ".mp3")
            if download(c["id"], dest):
                actual = probe_dur(dest + ".mp3")
                if abs(actual - ldur) <= 7:
                    chosen = {**c, "actual": actual}
                    break
        if not chosen:
            return {"id": sid, "title": title, "ok": False, "err": "download/align failed"}
        return {"id": sid, "title": title, "artist": display, "ok": True,
                "duration": chosen["actual"], "lrcDuration": ldur,
                "lrc": lrc["syncedLyrics"], "hasWordSync": bool(lrc.get("hasWordSync")),
                "yt": chosen["title"], "ytId": chosen["id"]}
    except Exception as e:
        return {"id": sid, "title": title, "ok": False, "err": str(e)[:200]}


def main():
    only = set(sys.argv[1:])
    items = [s for s in SONGS if not only or slug(s[0]) in only]
    results = {}
    db_path = os.path.join(BASE, "songs.json")
    if os.path.exists(db_path):
        try:
            results = {r["id"]: r for r in json.load(open(db_path))}
        except Exception:
            results = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(do_song, it): it for it in items}
        for f in as_completed(futs):
            r = f.result()
            print(("OK   " if r["ok"] else "FAIL ") + r["title"] + " — " + (r.get("yt") or r.get("err", "")), flush=True)
            if r["ok"]:
                results[r["id"]] = r
                # write progressively so partial library is usable
                json.dump(list(results.values()), open(db_path, "w"))
    json.dump(list(results.values()), open(db_path, "w"), indent=1)
    print(f"\nTOTAL OK: {sum(1 for r in results.values() if r.get('ok'))}", flush=True)


if __name__ == "__main__":
    main()
