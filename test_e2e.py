#!/usr/bin/python3.12
"""End-to-end check: screen picks a song, a fake phone joins as mic, PCM reaches the screen."""
import asyncio
import json
import os
import sys

from playwright.async_api import async_playwright

BASE = os.environ.get("KARAOKE_BASE", "http://127.0.0.1:8700").rstrip("/")
SHOT = "/home/mac/projects/karaoke/shot-"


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
        # ---- screen ----
        sctx = await browser.new_context(viewport={"width": 1440, "height": 900})
        screen = await sctx.new_page()
        errs = []
        screen.on("pageerror", lambda e: errs.append("screen pageerror: " + str(e)))
        screen.on("console", lambda m: errs.append("screen console " + m.type + ": " + m.text) if m.type == "error" else None)
        await screen.goto(BASE + "/screen", wait_until="networkidle")
        await screen.wait_for_selector(".song-tile", timeout=15000)
        n_tiles = await screen.locator(".song-tile").count()
        print("song tiles:", n_tiles)
        await screen.screenshot(path=SHOT + "screen-idle.png")

        # ---- phone mic (own context / origin like a real phone) ----
        mctx = await browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        await mctx.grant_permissions(["microphone"], origin=BASE)
        mic = await mctx.new_page()
        mic.on("pageerror", lambda e: errs.append("mic pageerror: " + str(e)))
        mic.on("console", lambda m: errs.append("mic console " + m.type + ": " + m.text) if m.type == "error" else None)
        await mic.goto(BASE + "/mic", wait_until="networkidle")
        await mic.screenshot(path=SHOT + "mic-join.png")
        await mic.fill("#nameInput", "Ayaan")
        await mic.click("#joinBtn")
        await mic.wait_for_selector("#liveView:not(.hidden)", timeout=15000)
        await mic.wait_for_timeout(1500)
        mic_state = await mic.evaluate("() => document.querySelector('#liveState').textContent")
        print("mic state:", mic_state)
        await mic.screenshot(path=SHOT + "mic-live.png")

        # screen should now list the mic
        await screen.wait_for_selector("#micPills .avatar", timeout=8000)
        print("avatars on screen:", await screen.locator("#micPills .avatar").count())

        # start a song
        await screen.locator(".song-tile").first.click()
        await screen.wait_for_function(
            "() => { const a = document.querySelector('#audio'); return a && a.readyState >= 1 && a.duration; }", timeout=15000)
        # seek just past the first lyric timestamp (intro lengths vary by song)
        first_line = await screen.evaluate(
            r"""async () => {
              const songs = await (await fetch('/api/songs')).json();
              const title = document.querySelector('#nowTitle').textContent;
              const s = songs.find(x => x.title === title) || songs[0];
              const m = /\[(\d+):(\d+(?:\.\d+)?)\]/.exec(s.lrc || '');
              return m ? parseInt(m[1], 10) * 60 + parseFloat(m[2]) : 0;
            }"""
        )
        await screen.evaluate(
            "(t) => { const a = document.querySelector('#audio'); a.currentTime = Math.max(0, Math.min(t + 0.6, (a.duration || 600) - 5)); }",
            first_line,
        )
        await screen.wait_for_selector(".line.now", timeout=10000)
        await screen.wait_for_timeout(2500)
        info = await screen.evaluate("""() => {
          const a = document.querySelector('#audio');
          const now = document.querySelector('.line.now');
          const kd = window.__kd || {};
          return {
            t: a.currentTime, dur: a.duration, paused: a.paused,
            nowLine: now ? now.textContent : null,
            lines: document.querySelectorAll('.line').length,
            nowP: now && now.querySelector('.w') ? getComputedStyle(now.querySelector('.w')).getPropertyValue('--p') : null,
            frames: kd.frames || 0, lastSlot: kd.lastSlot || null, lastRms: kd.lastRms || 0, actx: kd.actx || null,
            title: document.querySelector('#nowTitle').textContent,
          };
        }""")
        print("screen playing:", json.dumps(info))
        await screen.screenshot(path=SHOT + "screen-playing.png")

        # seek forward and confirm the highlighted line moves
        before = info["nowLine"]
        await screen.evaluate("() => { const a = document.querySelector('#audio'); a.currentTime = Math.min(75, (a.duration||120) - 2); }")
        await screen.wait_for_timeout(1200)
        after = await screen.evaluate("() => { const n = document.querySelector('.line.now'); return n ? n.textContent : null; }")
        print("line before seek:", before, "| after seek:", after)

        # phone should show now-playing + line
        await mic.wait_for_timeout(1600)
        phone_now = await mic.evaluate("() => ({title: document.querySelector('#nowTitle').textContent, line: document.querySelector('#nowLine').textContent})")
        print("phone now:", json.dumps(phone_now, ensure_ascii=False))

        # pause/play + drawer
        await screen.click("#btnPlay")
        await screen.wait_for_timeout(300)
        paused = await screen.evaluate("() => document.querySelector('#audio').paused")
        print("paused after toggle:", paused)
        await screen.click("#btnSongs")
        await screen.wait_for_timeout(600)
        await screen.screenshot(path=SHOT + "screen-drawer-songs.png")
        await screen.locator('.tab-btn[data-tab="mics"]').click()
        await screen.wait_for_timeout(600)
        await screen.screenshot(path=SHOT + "screen-drawer-mics.png")
        await screen.locator('.tab-btn[data-tab="invite"]').click()
        await screen.wait_for_timeout(600)
        await screen.screenshot(path=SHOT + "screen-drawer-invite.png")
        await screen.keyboard.press("Escape")

        # wait a bit for frames to accumulate
        await screen.wait_for_timeout(1500)
        kd2 = await screen.evaluate("() => window.__kd || {}")
        print("after: frames", kd2.get("frames"), "actx", kd2.get("actx"), "lastRms", round(kd2.get("lastRms", 0), 5))

        # ---- phase 2: hail mary ----
        await screen.click("#btnHailMary")
        await screen.wait_for_timeout(1200)
        hm = await screen.evaluate("""() => ({
            vis: !document.querySelector('#hailmary').classList.contains('hidden'),
            cards: document.querySelectorAll('.hm-card').length,
            paused: document.querySelector('#audio').paused,
        })""")
        print("hailmary:", hm)
        await screen.wait_for_timeout(1500)
        await screen.screenshot(path=SHOT + "screen-hailmary.png")
        f1 = await screen.evaluate("() => (window.__kd||{}).frames")
        await screen.wait_for_timeout(800)
        f2 = await screen.evaluate("() => (window.__kd||{}).frames")
        print("hailmary frames flowing:", f1, "->", f2)
        await mic.wait_for_timeout(1400)
        print("phone during hailmary:", await mic.evaluate("() => ({t: document.querySelector('#nowTitle').textContent, l: document.querySelector('#nowLine').textContent})"))
        await mic.screenshot(path=SHOT + "mic-live.png")
        await screen.click("#hmBack")
        await screen.wait_for_timeout(600)
        print("back to playing:", await screen.evaluate("() => ({hm: !document.querySelector('#hailmary').classList.contains('hidden'), pl: !document.querySelector('#playing').classList.contains('hidden')})"))

        # ---- phase 3: mic disconnect / reconnect / mute ----
        await mic.click("#discBtn")
        await mic.wait_for_timeout(700)
        print("mic after disconnect:", await mic.evaluate("() => ({state: document.querySelector('#liveState').textContent, reconnectVisible: !document.querySelector('#reconnectBtn').closest('.mic-actions').classList.contains('hidden'), connVisible: !document.querySelector('#actionsConnected').classList.contains('hidden')})"))
        await mic.screenshot(path=SHOT + "mic-disconnected.png")
        await screen.wait_for_timeout(600)
        print("avatars after disconnect:", await screen.locator("#micPills .avatar").count())
        await mic.click("#reconnectBtn")
        await mic.wait_for_timeout(1600)
        print("mic after reconnect:", await mic.evaluate("() => document.querySelector('#liveState').textContent"))
        print("avatars after reconnect:", await screen.locator("#micPills .avatar").count())

        # mute stops frames
        await mic.click("#muteBtn")
        await screen.wait_for_timeout(700)
        await mic.wait_for_timeout(600)
        a = await screen.evaluate("() => (window.__kd||{}).frames")
        await screen.wait_for_timeout(900)
        b = await screen.evaluate("() => (window.__kd||{}).frames")
        print("frames while muted:", a, "->", b, "(should not grow)")
        await mic.click("#muteBtn")
        await screen.wait_for_timeout(1200)
        c = await screen.evaluate("() => (window.__kd||{}).frames")
        print("frames after unmute:", b, "->", c)

        print("ERRORS:", errs[:12] if errs else "none")
        await browser.close()


asyncio.run(main())
