"""FAILURES #1: posts on the campaign's song are credited even when the
campaign's stored sound, the names or the creators' sound differ."""
from campaign_manager.services import matching, scheduler
from campaign_manager.services import sound_heal as sh

SID = "7400000000000000001"
SECOND = "7400000000000000099"


def test_sound_id_from_ids_and_music_urls_only():
    assert sh.sound_id_from(SID) == SID
    assert sh.sound_id_from(f"https://www.tiktok.com/music/Cafe-Noir-{SID}?lang=en") == SID
    assert sh.sound_id_from("https://www.tiktok.com/@a/video/7400000000000000123") == ""
    assert sh.sound_id_from(None) == ""


def test_sound_saved_as_music_url_still_matches():
    ids, _, _ = matching.build_sound_sets({"additional_sounds": [f"https://www.tiktok.com/music/x-{SID}"]})
    video = {"url": "u", "music_id": SID}
    assert matching.match_videos([video], ids, set(), set(), "")


def test_accents_and_punctuation_do_not_hide_a_post():
    meta = {"artist": "Beyoncé", "song": "Café Noir"}
    ids, keys, words = matching.build_sound_sets(meta)
    video = {"url": "u", "song": "Cafe Noir!", "artist": "BEYONCE"}
    [hit] = matching.match_videos([video], ids, keys, words, meta["artist"])
    assert hit["match_strategy"] == "folded_song_key"


def test_original_sound_discovery_folds_and_splits_artist_credits():
    video = {"url": "u", "account": "@c1", "song": "original sound", "artist": "ROSALIA, Someone",
             "music_id": SECOND, "is_original_sound": True}
    extra, found = matching.discover_original_sounds([video], [], {SID}, ["c1"], "Rosalía")
    assert found == [SECOND] and extra[0]["url"] == "u"


def test_repair_reads_sound_id_from_official_url_and_cleans_extras():
    updates, candidates = sh.repair_campaign_sounds([{
        "slug": "a", "sound_id": "", "official_sound": f"https://www.tiktok.com/music/song-{SID}",
        "additional_sounds": [f"https://www.tiktok.com/music/b-{SECOND}", SECOND],
    }])
    assert updates == {"a": {"sound_id": SID, "additional_sounds": [SECOND]}}
    assert candidates == []


def _round(slug, sound="", start="2026-12-01", **kw):
    return {"slug": slug, "artist": "Wynne", "song": "Drunk", "sound_id": sound,
            "additional_sounds": kw.get("extra", []), "start_date": start}


def test_new_round_without_sound_takes_its_earlier_round_sound():
    r1 = _round("wynne_drunk", SID, "2026-11-01", extra=[SECOND])
    r2 = _round("wynne_drunk_round_2")
    updates, candidates = sh.repair_campaign_sounds([r2], [r1, r2])
    fix = updates["wynne_drunk_round_2"]
    assert fix["sound_id"] == SID and fix["additional_sounds"] == [SECOND]
    assert candidates == []


def test_round_sound_that_cannot_be_settled_names_one_action():
    r1 = _round("wynne_drunk", SID)
    r2 = _round("wynne_drunk_round_2", "7400000000000000777")
    r3 = _round("wynne_drunk_round_3")
    updates, [cand] = sh.repair_campaign_sounds([r3], [r1, r2, r3])
    assert updates == {} and "Set the TikTok sound on wynne_drunk_round_3" in cand["action"]
    undated = _round("wynne_drunk_round_4", start="")
    updates, [cand] = sh.repair_campaign_sounds([undated], [r1, undated])
    assert updates == {} and "no start date" in cand["action"]


def _post(who, sid=SECOND, n=0, song="original sound - somebody"):
    return {"url": f"https://www.tiktok.com/@{who}/video/{n}", "account": f"@{who}", "music_id": sid, "song": song}


def test_second_original_sound_used_by_many_booked_creators_is_registered():
    videos = [_post("a", n=1), _post("b", n=2), _post("c", n=3), _post("d", sid="7400000000000000555", n=4, song="x"),
              _post("stranger", n=5)]
    register, candidates = sh.find_unregistered_sounds(videos, [], ["a", "b", "c", "d"], {SID}, {})
    assert register == [SECOND] and candidates == []
    found = sh.register_matches(videos, set(register), [], ["a", "b", "c", "d"])
    assert sorted(v["account"] for v in found) == ["@a", "@b", "@c"]


def test_second_sound_is_never_taken_from_another_campaign_or_from_noise():
    videos = [_post("a", n=1), _post("b", n=2), _post("c", n=3)]
    assert sh.find_unregistered_sounds(videos, [], ["a", "b", "c"], {SID}, {SECOND: "other"}) == ([], [])
    assert sh.find_unregistered_sounds(videos[:2], [], ["a", "b", "c"], {SID}, {}) == ([], [])
    roster = [f"x{n}" for n in range(20)] + ["a", "b", "c"]
    crowd = videos + [_post(f"x{n}", sid="7400000000000000600", n=100 + n, song="y") for n in range(20)]
    assert sh.find_unregistered_sounds(crowd, [], roster, {SID}, {}) == ([], [])


def test_strict_campaign_second_sound_goes_to_a_person():
    videos = [_post("a", n=1), _post("b", n=2), _post("c", n=3)]
    register, [cand] = sh.find_unregistered_sounds(videos, [], ["a", "b", "c"], {SID}, {}, slug="s",
                                                   match_strategy="strict")
    assert register == [] and cand["sound_id"] == SECOND and "add it to the campaign's sounds" in cand["action"]


def test_campaign_refresh_registers_and_credits_the_second_sound(monkeypatch):
    from campaign_manager.services import tracker_discovery

    creators = [{"username": u, "platform": "tiktok", "status": "active"} for u in "abc"]
    shared = {u: [dict(_post(u, n=i + 1), timestamp="2026-12-10T10:00:00")] for i, u in enumerate("abc")}
    writes = {}
    monkeypatch.setattr(scheduler, "_import_scraper", lambda: (None, lambda *a: False))
    monkeypatch.setattr(scheduler._db, "get_creators", lambda slug: creators)
    monkeypatch.setattr(scheduler._db, "get_matched_videos", lambda slug: [])
    monkeypatch.setattr(scheduler._db, "get_campaign", lambda slug: {"additional_sounds": []})
    monkeypatch.setattr(scheduler._db, "update_campaign_fields", lambda slug, f: writes.__setitem__("fields", f))
    monkeypatch.setattr(scheduler._db, "replace_matched_videos", lambda slug, rows: writes.__setitem__("stored", rows))
    monkeypatch.setattr(scheduler._db, "save_creators", lambda slug, rows: None)
    monkeypatch.setattr(scheduler._db, "update_campaign_stats", lambda *a: None)
    monkeypatch.setattr(scheduler._db, "save_scrape_log", lambda *a: None)
    monkeypatch.setattr(tracker_discovery, "find_trackers_for_campaign", lambda meta: [])
    result = scheduler._refresh_single_campaign(
        "camp", {"sound_id": SID, "artist": "Artist", "song": "Song", "start_date": "2026-12-01"},
        shared_videos=shared, sound_owners={SID: "camp"},
    )
    assert writes["fields"] == {"additional_sounds": [SECOND]}
    assert result["total_matches"] == 3
    assert SECOND in result["discovered_sound_ids"]


def test_apostrophes_still_word_match():
    meta = {"artist": "Wynne", "song": "Don't Stop"}
    ids, keys, words = matching.build_sound_sets(meta)
    video = {"url": "u", "song": "Dont Stop (sped up)", "artist": "Wynne"}
    assert matching.match_videos([video], ids, keys, words, meta["artist"])


def test_a_sister_campaigns_main_sound_is_never_discovered():
    # Feed My Obsession's creator posts on Summer Is A State Of Mind's main sound (same artist):
    # it is Summer's post, so Feed My Obsession neither matches nor discovers it.
    summer = "7717730047297194765"
    video = {"url": "u", "account": "@c1", "song": "original sound", "artist": "Bebe Rexha",
             "music_id": summer, "is_original_sound": True}
    extra, found = matching.discover_original_sounds([video], [], {SID}, ["c1"], "Bebe Rexha", taken={summer})
    assert (extra, found) == ([], [])


def test_a_completed_campaign_still_owns_its_sounds():
    owners = scheduler._sound_owners([
        {"slug": "forrest_frank_smile", "completion_status": "completed", "sound_id": "7400000000000000777",
         "additional_sounds": [SECOND]},
        {"slug": "billy_joel", "completion_status": "booked", "sound_id": SID},
    ])
    assert owners == {"7400000000000000777": "forrest_frank_smile", SECOND: "forrest_frank_smile", SID: "billy_joel"}
    videos = [_post("a", n=1), _post("b", n=2), _post("c", n=3)]
    others = {sid: o for sid, o in owners.items() if o != "billy_joel"}
    assert sh.find_unregistered_sounds(videos, [], ["a", "b", "c"], {SID}, others) == ([], [])


def test_an_open_campaign_wins_a_sound_a_completed_one_also_holds():
    owners = scheduler._sound_owners([
        {"slug": "old", "completion_status": "completed", "sound_id": SID},
        {"slug": "new", "completion_status": "booked", "sound_id": SID},
    ])
    assert owners == {SID: "new"}


def test_only_a_completed_earlier_round_hands_its_sound_on():
    owners = {SID: "wynne_drunk", SECOND: "wynne_drunk_round_2", "7400000000000000777": "billy_joel"}
    got = scheduler._foreign_owners(owners, "wynne_drunk_round_3", frozenset({"wynne_drunk"}))
    assert got == {SECOND: "wynne_drunk_round_2", "7400000000000000777": "billy_joel"}
