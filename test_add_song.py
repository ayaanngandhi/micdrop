#!/usr/bin/python3.12
"""UI check for adding a song from YouTube (all API calls mocked)."""
import asyncio
import json
import os
import urllib.parse

from playwright.async_api import async_playwright

BASE = os.environ.get("KARAOKE_BASE", "http://127.0.0.1:8710").rstrip("/")
SHOT = "/tmp/karaoke-add-song-"
YT_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            executable_path="/usr/bin/google-chrome-stable",
            args=[
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
                "--mute-audio",
            ],
        )
        ctx = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)))

        imports = []
        search_queries = []
        options_calls = []

        async def ytsearch(route):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query).get("q", [""])[0]
            search_queries.append(q)
            if q.startswith("http"):
                results = [{
                    "id": "dQw4w9WgXcQ",
                    "title": "Kesariya (Official Video)",
                    "duration": 268.0,
                    "channel": "T-Series",
                    "kind": "original",
                }]
            elif q == "broken":
                results = [{
                    "id": "errvid00001",
                    "title": "Broken Song",
                    "duration": 120.0,
                    "channel": "Test Channel",
                    "kind": "other",
                }]
            elif q == "swapme":
                results = [{
                    "id": "swapvid0001",
                    "title": "Kesariya (Official Video)",
                    "duration": 268.0,
                    "channel": "T-Series",
                    "kind": "original",
                }]
            elif q == "fallback":
                results = [{
                    "id": "fallback0001",
                    "title": "Fallback Song (Official Video)",
                    "duration": 200.0,
                    "channel": "Test Channel",
                    "kind": "original",
                }]
            else:
                results = [
                    {
                        "id": "karaoke0001",
                        "title": "Kesariya (Karaoke Version)",
                        "duration": 268.4,
                        "channel": "Karaoke Nights",
                        "kind": "karaoke",
                    },
                    {
                        "id": "origvid0001",
                        "title": "Kesariya - Arijit Singh (Official Video)",
                        "duration": 268.0,
                        "channel": "T-Series",
                        "kind": "original",
                    },
                ]
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps({"results": results}))

        async def ytkaraoke_options(route):
            body = json.loads(route.request.post_data or "{}")
            options_calls.append(body)
            vid = body.get("videoId") or ("dQw4w9WgXcQ" if body.get("url") else "")
            if vid == "errvid00001":
                await route.fulfill(status=422, content_type="application/json",
                                    body=json.dumps({"error": "No synced lyrics found for this song."}))
                return
            if vid == "swapvid0001":
                data = {
                    "ok": True,
                    "requested": {
                        "id": "swapvid0001",
                        "title": "Kesariya (Official Video)",
                        "duration": 268.0,
                        "karaoke_like": False,
                    },
                    "lyric": {
                        "title": "Kesariya",
                        "artist": "Arijit Singh",
                        "duration": 268.0,
                        "hasWordSync": True,
                    },
                    "options": [
                        {
                            "videoId": "karaoke0001",
                            "title": "Kesariya (Karaoke Version)",
                            "channel": "Karaoke Nights",
                            "duration": 268.4,
                            "gap": 0.4,
                            "hasWordSync": True,
                            "score": -5.6,
                        },
                        {
                            "videoId": "tiny0000001",
                            "title": "Kesariya [Karaoke]",
                            "channel": "tiny channel",
                            "duration": 268.0,
                            "gap": 0.0,
                            "hasWordSync": True,
                            "score": 0.0,
                        },
                    ],
                }
            else:
                data = {
                    "ok": True,
                    "requested": {
                        "id": vid,
                        "title": "Kesariya (Official Video)",
                        "duration": 268.0,
                        "karaoke_like": False,
                    },
                    "lyric": {
                        "title": "Kesariya",
                        "artist": "Arijit Singh",
                        "duration": 268.0,
                        "hasWordSync": True,
                    },
                    "options": [
                        {
                            "videoId": "karaoke0001",
                            "title": "Kesariya (Karaoke Version)",
                            "channel": "Karaoke Nights",
                            "duration": 268.4,
                            "gap": 0.4,
                            "hasWordSync": True,
                            "score": -5.6,
                        },
                    ],
                }
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(data))

        async def ytimport(route):
            body = json.loads(route.request.post_data or "{}")
            imports.append(body)
            if body.get("videoId") == "errvid00001":
                await route.fulfill(status=422, content_type="application/json",
                                    body=json.dumps({"error": "No synced lyrics found for this song."}))
                return
            if body.get("videoId") == "swapvid0001":
                song = {
                    "id": "kesariya",
                    "title": "Kesariya",
                    "artist": "Arijit Singh",
                    "duration": 268.0,
                    "hasWordSync": True,
                    "lrc": "[00:00.00]Kesariya\n[00:04.00]Kesariya re\n[00:08.00]Rang jale\n",
                    "yt": "Kesariya (Karaoke Version)",
                    "ytId": "karaoke0001",
                }
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True, "song": song, "swapped": True,
                                                     "requested": {"id": "swapvid0001",
                                                                   "title": "Kesariya (Official Video)"}}))
                return
            if body.get("videoId") == "fallback0001":
                song = {
                    "id": "fallback-song",
                    "title": "Fallback Song",
                    "artist": "Test Artist",
                    "duration": 200.0,
                    "hasWordSync": False,
                    "lrc": "[00:00.00]Fallback\n[00:04.00]Song line\n",
                    "yt": "Fallback Song (Official Video)",
                    "ytId": "fallback0001",
                }
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True, "song": song, "swapped": False,
                                                     "fallback": True,
                                                     "note": "No instrumental version matched — added the video you picked."}))
                return
            if body.get("mode") in ("find_karaoke", "karaoke"):
                song = {
                    "id": "kesariya-karaoke",
                    "title": "Kesariya (Karaoke)",
                    "artist": "Arijit Singh",
                    "duration": 268.0,
                    "hasWordSync": False,
                    "lrc": "[00:00.00]Kesariya\n[00:04.00]Kesariya re\n[00:08.00]Rang jale\n",
                    "yt": "Kesariya Karaoke",
                    "ytId": body.get("videoId") or "karaoke0001",
                }
            else:
                song = {
                    "id": "kesariya",
                    "title": "Kesariya",
                    "artist": "Arijit Singh",
                    "duration": 268.0,
                    "hasWordSync": True,
                    "lrc": "[00:00.00]Kesariya\n[00:04.00]Kesariya re\n[00:08.00]Rang jale\n",
                    "yt": "Kesariya (Karaoke Version)",
                    "ytId": body.get("videoId") or "dQw4w9WgXcQ",
                }
            resp = {"ok": True, "song": song}
            if body.get("mode") == "karaoke":
                resp["verified"] = True
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(resp))

        await page.route("**/api/ytsearch**", ytsearch)
        await page.route("**/api/karaoke-options**", ytkaraoke_options)
        await page.route("**/api/import", ytimport)

        await page.goto(BASE + "/screen", wait_until="networkidle")
        await page.wait_for_selector(".song-tile", timeout=15000)

        # idle button opens the drawer on Songs and focuses the input
        await page.click("#btnIdleAdd")
        await page.wait_for_selector("#drawer.open", timeout=5000)
        await page.wait_for_function("() => document.activeElement && document.activeElement.id === 'ytQuery'")
        print("idle add opens drawer and focuses #ytQuery")

        # 1) search by name -> results -> karaoke-kind row imports direct
        await page.fill("#ytQuery", "kesariya")
        await page.press("#ytQuery", "Enter")
        await page.wait_for_selector("#ytResults .yt-item", timeout=8000)
        n = await page.locator("#ytResults .yt-item").count()
        first_txt = await page.locator("#ytResults .yt-item").first.inner_text()
        assert n == 2, f"expected 2 results, got {n}"
        assert "Kesariya" in first_txt and "4:28" in first_txt and "Karaoke" in first_txt, first_txt
        print("search renders results:", n, "|", first_txt.replace("\n", " / "))
        await page.screenshot(path=SHOT + "search.png")

        await page.click('#ytResults .yt-item[data-id="karaoke0001"]')
        await page.wait_for_function("() => document.querySelector('#nowTitle')?.textContent === 'Kesariya'", timeout=8000)
        assert imports[-1] == {"videoId": "karaoke0001", "mode": "direct", "hint": "kesariya"}, imports[-1]
        assert await page.locator('.song-tile[data-id="kesariya"]').count() == 1
        assert await page.locator('#songList .srow[data-id="kesariya"]').count() == 1
        assert await page.evaluate("() => !document.querySelector('#drawer').classList.contains('open')")
        assert await page.input_value("#ytQuery") == ""
        print("karaoke row direct import merged song, started it, closed drawer; body:", imports[-1])

        # 2) non-karaoke row click -> options confirmation -> add chosen option
        await page.click("#btnSongs")
        await page.wait_for_selector("#drawer.open", timeout=5000)
        await page.fill("#ytQuery", "swapme")
        await page.press("#ytQuery", "Enter")
        await page.wait_for_selector('#ytResults .yt-item[data-id="swapvid0001"]', timeout=8000)
        await page.click('#ytResults .yt-item[data-id="swapvid0001"]')
        await page.wait_for_selector("#ytOptions .yt-option", timeout=8000)
        assert options_calls[-1] == {"videoId": "swapvid0001", "hint": "swapme"}, options_calls[-1]
        head_txt = await page.locator(".yt-options-head").inner_text()
        assert "Instrumental for “Kesariya (Official Video)”" in head_txt, head_txt
        assert "Lyrics: Kesariya · Arijit Singh" in head_txt, head_txt
        gap_txts = await page.locator("#ytOptions .yt-gap").all_inner_texts()
        assert gap_txts and "±0.4s" in gap_txts[0], gap_txts
        opt_txts = await page.locator("#ytOptions .yt-option").all_inner_texts()
        assert len(opt_txts) == 2, opt_txts
        assert "Kesariya (Karaoke Version)" in opt_txts[0] and "Karaoke Nights" in opt_txts[0], opt_txts
        assert "Kesariya [Karaoke]" in opt_txts[1] and "tiny channel" in opt_txts[1], opt_txts
        assert await page.locator("#ytOptions .yt-item.yt-option").count() == 2
        assert await page.locator(".yt-use-original").count() == 1
        print("options shown:", head_txt.replace("\n", " | "), "|", [t.split("\n")[0] for t in opt_txts])
        await page.screenshot(path=SHOT + "options.png")
        await page.click('#ytOptions .yt-option[data-id="karaoke0001"]')
        await page.wait_for_function("() => document.querySelector('#nowTitle')?.textContent === 'Kesariya (Karaoke)'", timeout=8000)
        assert imports[-1] == {"videoId": "karaoke0001", "mode": "karaoke", "hint": "swapme"}, imports[-1]
        assert await page.locator('.song-tile[data-id="kesariya-karaoke"]').count() == 1
        print("karaoke option import body:", imports[-1])

        # 3) download original instead -> direct mode (swap status still shown)
        await page.click("#btnSongs")
        await page.wait_for_selector("#drawer.open", timeout=5000)
        await page.fill("#ytQuery", "swapme")
        await page.press("#ytQuery", "Enter")
        await page.wait_for_selector('#ytResults .yt-item[data-id="swapvid0001"]', timeout=8000)
        await page.click('#ytResults .yt-item[data-id="swapvid0001"]')
        await page.wait_for_selector(".yt-use-original", timeout=8000)
        await page.click(".yt-use-original")
        await page.wait_for_function(
            "() => (document.querySelector('#ytStatus')?.textContent || '').includes('karaoke version')",
            timeout=8000)
        swap_status = await page.text_content("#ytStatus")
        assert "Kesariya" in swap_status and "Kesariya (Karaoke Version)" in swap_status, swap_status
        assert imports[-1] == {"videoId": "swapvid0001", "mode": "direct", "hint": "swapme"}, imports[-1]
        print("download-original direct import status:", swap_status)

        # 4) download original with fallback shows the note
        await page.click("#btnSongs")
        await page.wait_for_selector("#drawer.open", timeout=5000)
        await page.fill("#ytQuery", "fallback")
        await page.press("#ytQuery", "Enter")
        await page.wait_for_selector('#ytResults .yt-item[data-id="fallback0001"]', timeout=8000)
        await page.click('#ytResults .yt-item[data-id="fallback0001"]')
        await page.wait_for_selector(".yt-use-original", timeout=8000)
        await page.click(".yt-use-original")
        await page.wait_for_function(
            "() => (document.querySelector('#ytStatus')?.textContent || '').includes('No instrumental version matched')",
            timeout=8000)
        fallback_status = await page.text_content("#ytStatus")
        assert "added the video you picked" in fallback_status, fallback_status
        assert imports[-1] == {"videoId": "fallback0001", "mode": "direct", "hint": "fallback"}, imports[-1]
        print("fallback import status:", fallback_status)

        # 5) paste a URL -> URL card with two actions -> find instrumental shows options
        await page.click("#btnSongs")
        await page.wait_for_selector("#drawer.open", timeout=5000)
        await page.fill("#ytQuery", YT_URL)
        await page.click("#ytSearchBtn")
        await page.wait_for_selector("#ytResults .yt-find-karaoke", timeout=8000)
        await page.wait_for_selector("#ytResults .yt-use-direct", timeout=8000)
        assert await page.locator('#ytResults .yt-item[data-id="dQw4w9WgXcQ"]').count() == 1
        assert "Find instrumental + lyrics" in await page.locator(".yt-find-karaoke").inner_text()
        assert "Use this video" in await page.locator(".yt-use-direct").inner_text()
        print("URL search shows two actions")
        await page.screenshot(path=SHOT + "url.png")

        await page.click(".yt-find-karaoke")
        await page.wait_for_selector("#ytOptions .yt-option", timeout=8000)
        assert options_calls[-1] == {"url": YT_URL, "hint": YT_URL}, options_calls[-1]
        assert "Kesariya (Karaoke Version)" in await page.locator("#ytOptions .yt-option").first.inner_text()
        assert "Instrumental for" in await page.locator(".yt-options-head").inner_text()
        print("URL flow shows options:", options_calls[-1])
        await page.screenshot(path=SHOT + "url-options.png")
        await page.click('#ytOptions .yt-option[data-id="karaoke0001"]')
        await page.wait_for_function("() => document.querySelector('#nowTitle')?.textContent === 'Kesariya (Karaoke)'", timeout=8000)
        assert imports[-1] == {"videoId": "karaoke0001", "mode": "karaoke", "hint": YT_URL}, imports[-1]
        assert await page.locator('.song-tile[data-id="kesariya-karaoke"]').count() == 1
        print("URL karaoke option import body:", imports[-1])

        # 6) paste URL -> use this video directly
        await page.click("#btnSongs")
        await page.wait_for_selector("#drawer.open", timeout=5000)
        await page.fill("#ytQuery", YT_URL)
        await page.press("#ytQuery", "Enter")
        await page.wait_for_selector("#ytResults .yt-use-direct", timeout=8000)
        await page.click(".yt-use-direct")
        await page.wait_for_function("() => document.querySelector('#nowTitle')?.textContent === 'Kesariya'", timeout=8000)
        assert imports[-1] == {"url": YT_URL, "mode": "direct"}, imports[-1]
        print("direct URL import body:", imports[-1])

        # 7) API error renders in #ytError and the panel stays usable
        await page.click("#btnSongs")
        await page.wait_for_selector("#drawer.open", timeout=5000)
        await page.fill("#ytQuery", "broken")
        await page.press("#ytQuery", "Enter")
        await page.wait_for_selector('#ytResults .yt-item[data-id="errvid00001"]', timeout=8000)
        await page.click('#ytResults .yt-item[data-id="errvid00001"]')
        await page.wait_for_selector("#ytError:not([hidden])", timeout=8000)
        err_txt = await page.locator("#ytError").inner_text()
        assert "No synced lyrics" in err_txt, err_txt
        assert await page.locator("#ytSearchBtn").is_enabled()
        assert await page.locator("#ytQuery").is_enabled()
        print("error rendered in #ytError:", err_txt)
        await page.screenshot(path=SHOT + "error.png")

        # panel remains usable: another search succeeds and clears the error
        await page.fill("#ytQuery", "kesariya")
        await page.press("#ytQuery", "Enter")
        await page.wait_for_selector("#ytResults .yt-item", timeout=8000)
        assert await page.evaluate("() => document.querySelector('#ytError').hidden")
        print("panel usable after error; queries:", search_queries)

        print("ERRORS:", errors if errors else "none")
        await browser.close()
        assert not errors, errors


asyncio.run(main())
