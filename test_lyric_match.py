#!/usr/bin/python3
"""Unit checks for lyric title matching / selection."""
import server


def entry(id_, track, artist, duration, lrc="[00:00.15] test line"):
    return {
        "id": id_, "trackName": track, "artistName": artist,
        "duration": duration, "syncedLyrics": lrc, "hasWordSync": False,
    }


def main():
    texts = ["Kanye West – All Falls Down (karaoke)", "Kanye West - All Falls Down"]
    bad = entry(1, "Kanye West", "Atmosphere", 242.0)
    good = entry(30681665, "All Falls Down", "Kanye West", 240.0,
                 "[00:00.15] Oh, when it all (yeah), it all falls down")
    out = entry(2, "All Falls Down", "Kanye West", 290.0)
    cands = [bad, good, out]

    assert server.lyric_title_hit(bad, texts)[0] == 2, server.lyric_title_hit(bad, texts)
    assert server.lyric_title_hit(good, texts)[0] == 3, server.lyric_title_hit(good, texts)
    assert server.lyric_title_hit(good, texts)[1] is True
    assert server.lyric_title_hit(bad, texts)[1] is False

    picked = server.pick_lyric(cands, 241.7, texts)
    assert picked is not None and picked["id"] == 30681665, picked
    assert picked["trackName"] == "All Falls Down"
    assert picked["artistName"] == "Kanye West"

    assert server.lyric_matches_song(good, *texts, ref_duration=241.7, candidates=cands)
    assert not server.lyric_matches_song(bad, *texts, ref_duration=241.7, candidates=cands)
    filtered = server.filter_lyric_matches(cands, texts, 241.7, 12)
    assert good in filtered and bad not in filtered, filtered

    kes_texts = ["Kesariya (Official Video)", "Kesariya - Arijit Singh"]
    kes = entry(10, "Kesariya", "Arijit Singh", 268.0, "[00:00.00] Kesariya")
    kes_bad = entry(11, "Kesariya", "Other Artist", 268.0, "[00:00.00] nope")
    kes_out = entry(12, "Kesariya", "Arijit Singh", 290.0)
    picked2 = server.pick_lyric([kes_bad, kes, kes_out], 268.0, kes_texts)
    assert picked2 is kes, picked2
    assert picked2["trackName"] == "Kesariya"
    assert picked2["artistName"] == "Arijit Singh"
    print("lyric matching checks passed")


if __name__ == "__main__":
    main()
