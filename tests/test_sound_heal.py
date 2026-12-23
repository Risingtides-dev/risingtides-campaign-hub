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
        shared_videos=shared, sound_owners={SID: "camp"}, sound_pins={},
    )
    assert writes["fields"] == {"additional_sounds": [SECOND]}
    assert result["total_matches"] == 3
    assert SECOND in result["discovered_sound_ids"]


def test_apostrophes_still_word_match():
    meta = {"artist": "Wynne", "song": "Don't Stop"}
    ids, keys, words = matching.build_sound_sets(meta)
    video = {"url": "u", "song": "Dont Stop (sped up)", "artist": "Wynne"}
    assert matching.match_videos([video], ids, keys, words, meta["artist"])


import pytest


@pytest.mark.parametrize("pinned_to, added", [
    ("__hold__", False), ("__none__", False), ("other_campaign", False), ("camp", True),
    (None, False),  # pins unreadable (no database here): skip discovery, tell a person
])
def test_cron_never_adds_a_sound_the_scraper_pinned_elsewhere(monkeypatch, pinned_to, added):
    from campaign_manager.services import tracker_discovery

    creators = [{"username": u, "platform": "tiktok", "status": "active"} for u in "abc"]
    # Both discovery paths would take SECOND: the artist matches and 3 of 3
    # booked creators use it.
    shared = {u: [dict(_post(u, n=i + 1), timestamp="2026-12-10T10:00:00",
                    artist="Artist", is_original_sound=True)] for i, u in enumerate("abc")}
    writes = {}
    monkeypatch.setattr(scheduler, "_import_scraper", lambda: (None, lambda *a: False))
    monkeypatch.setattr(scheduler._db, "get_creators", lambda slug: creators)
    monkeypatch.setattr(scheduler._db, "get_matched_videos", lambda slug: [])
    monkeypatch.setattr(scheduler._db, "get_campaign", lambda slug: {"additional_sounds": []})
    monkeypatch.setattr(scheduler._db, "update_campaign_fields", lambda slug, f: writes.__setitem__("fields", f))
    monkeypatch.setattr(scheduler._db, "replace_matched_videos", lambda slug, rows: None)
    monkeypatch.setattr(scheduler._db, "save_creators", lambda slug, rows: None)
    monkeypatch.setattr(scheduler._db, "update_campaign_stats", lambda *a: None)
    monkeypatch.setattr(scheduler._db, "save_scrape_log", lambda *a: None)
    monkeypatch.setattr(tracker_discovery, "find_trackers_for_campaign", lambda meta: [])
    result = scheduler._refresh_single_campaign(
        "camp", {"sound_id": SID, "artist": "Artist", "song": "Song", "start_date": "2026-12-01"},
        shared_videos=shared, sound_owners={SID: "camp"},
        sound_pins=None if pinned_to is None else {SECOND: {pinned_to}},
    )
    if pinned_to is None:
        assert [c["reason"] for c in result["sound_candidates"]] == ["sound_pins_unreadable"]
    assert (SECOND in result["discovered_sound_ids"]) is added
    assert (SECOND in writes.get("fields", {}).get("additional_sounds", [])) is added


def test_cron_never_adds_another_open_campaigns_sound(monkeypatch):
    from campaign_manager.services import tracker_discovery

    camp_a = {"slug": "camp_a", "sound_id": SID, "artist": "Artist", "song": "Song A", "start_date": "2026-12-01"}
    camp_b = {"slug": "camp_b", "sound_id": SECOND, "artist": "Artist", "song": "Song B", "start_date": "2026-12-01"}
    creators = [{"username": "c1", "platform": "tiktok", "status": "active"}]
    shared = {"c1": [dict(_post("c1", sid=SECOND, n=1), timestamp="2026-12-10T10:00:00",
                          artist="Artist", is_original_sound=True)]}
    writes = {}
    monkeypatch.setattr(scheduler, "_import_scraper", lambda: (None, lambda *a: False))
    monkeypatch.setattr(scheduler._db, "get_creators", lambda slug: creators)
    monkeypatch.setattr(scheduler._db, "get_matched_videos", lambda slug: [])
    monkeypatch.setattr(scheduler._db, "get_campaign", lambda slug: {"additional_sounds": []})
    monkeypatch.setattr(scheduler._db, "update_campaign_fields", lambda slug, f: writes.__setitem__("fields", f))
    monkeypatch.setattr(scheduler._db, "replace_matched_videos", lambda slug, rows: None)
    monkeypatch.setattr(scheduler._db, "save_creators", lambda slug, rows: None)
    monkeypatch.setattr(scheduler._db, "update_campaign_stats", lambda *a: None)
    monkeypatch.setattr(scheduler._db, "save_scrape_log", lambda *a: None)
    monkeypatch.setattr(tracker_discovery, "find_trackers_for_campaign", lambda meta: [])
    result = scheduler._refresh_single_campaign(
        "camp_a", camp_a, shared_videos=shared,
        sound_owners=scheduler._sound_owners([camp_a, camp_b]), sound_pins={},
    )
    assert SECOND not in result["discovered_sound_ids"]
    assert SECOND not in writes.get("fields", {}).get("additional_sounds", [])
    assert result["total_matches"] == 0


def _camp(slug, sound, status="booked", **kw):
    return {"slug": slug, "sound_id": sound, "artist": slug, "song": slug, "start_date": "2026-12-01",
            "completion_status": status, "additional_sounds": [], **kw}


def _run(monkeypatch, camps, rosters, videos, only=None):
    """A whole refresh run on fake storage: (sounds added per slug, summary)."""
    from types import SimpleNamespace
    from campaign_manager.services import tracker_discovery

    added = {}
    db = scheduler._db
    monkeypatch.setattr(scheduler, "_import_scraper", lambda: (None, lambda *a: False))
    monkeypatch.setattr(scheduler, "_tiktok_fetch_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "_scrape_creator_accounts_v2", lambda names, **_kw: (
        [dict(v) for v in videos if v["account"].lstrip("@") in names], [], [],
        {n: {"status": "ok", "video_count": 1} for n in names}))
    monkeypatch.setattr(scheduler, "_self_heal_accounts", lambda *a, **_kw: {
        "account_errors": [], "account_reads": {}, "account_tiers": {}, "renamed_accounts": [], "apify_fallback": {},
        "account_watchdog": {}, "self_heal_errors": [], "phone_tier_handles": []})
    monkeypatch.setattr(db, "list_campaigns", lambda **_kw: camps)
    monkeypatch.setattr(db, "get_sound_pins", lambda: {})
    monkeypatch.setattr(db, "get_creators", lambda slug: [
        {"username": u, "platform": "tiktok", "status": "active"} for u in rosters.get(slug, "")])
    monkeypatch.setattr(db, "get_matched_videos", lambda slug: [])
    monkeypatch.setattr(db, "get_campaign", lambda slug: {"additional_sounds": []})
    monkeypatch.setattr(db, "update_campaign_fields",
                        lambda slug, f: "additional_sounds" in f and added.update({slug: f["additional_sounds"]}))
    for name in ("replace_matched_videos", "save_creators", "update_campaign_stats", "save_scrape_log",
                 "finish_cron_log"):
        monkeypatch.setattr(db, name, lambda *a: None)
    monkeypatch.setattr(db, "get_cron_log_by_id", lambda _id: None)
    for name in ("_post_campaign_refresh_slack", "_post_new_matches_digest_slack", "_post_active_sounds_slack"):
        monkeypatch.setattr(scheduler, name, lambda *a: None)
    monkeypatch.setattr(tracker_discovery, "find_trackers_for_campaign", lambda meta: [])
    monkeypatch.setattr("campaign_manager.services.tides_tracker.auto_track_submitted_videos",
                        lambda **_kw: SimpleNamespace(trackers_polled=0, trackers_failed=0,
                                                      submission_ids_found=0, queue_rows_auto_tracked=0))
    result = scheduler._run_campaign_refresh(only, None, SimpleNamespace(assert_held=lambda: None), 7)
    assert result["summary"]["campaigns_failed"] == 0
    return added, result["summary"]


THIRD = "7400000000000000333"
SHARED_POSTS = [dict(_post(u, n=i + 1), timestamp="2026-12-10T10:00:00") for i, u in enumerate("abc")]


def _sounds_fit_several(summary):
    return [c for c in summary["sound_candidates"] if c["reason"] == "sound_fits_several_campaigns"]


def test_run_never_takes_a_finished_campaigns_sound(monkeypatch):
    camps = [_camp("finished", SECOND, "completed"), _camp("live", SID)]
    added, _ = _run(monkeypatch, camps, {"live": "abc"}, SHARED_POSTS)
    assert added == {}


def test_run_gives_a_new_sound_of_a_shared_artist_to_one_campaign_only(monkeypatch):
    # Same artist and one shared creator: both campaigns would discover it.
    camps = [_camp("song_a", SID, artist="Artist"), _camp("song_b", THIRD, artist="Artist")]
    post = dict(SHARED_POSTS[0], artist="Artist", is_original_sound=True)
    added, _ = _run(monkeypatch, camps, {"song_a": "a", "song_b": "a"}, [post])
    assert added == {"song_a": [SECOND]}


def test_a_sound_that_fits_two_songs_is_added_to_none_and_named_once(monkeypatch):
    camps = [_camp("song_a", SID), _camp("song_b", THIRD)]
    added, summary = _run(monkeypatch, camps, {"song_a": "abc", "song_b": "abc"}, SHARED_POSTS)
    [cand] = _sounds_fit_several(summary)
    assert added == {}
    assert cand["sound_id"] == SECOND and "song_a, song_b" in cand["action"]


def test_a_scoped_run_leaves_second_sounds_to_the_next_full_run(monkeypatch):
    # A scoped run reads only its own creators ("d" and "e" are never read), so it cannot tell who else fits.
    camps = [_camp("song_a", SID), _camp("song_b", THIRD)]
    posts = [dict(_post(u, n=i + 1), timestamp="2026-12-10T10:00:00") for i, u in enumerate("abcde")]
    rosters = {"song_a": "abc", "song_b": "ade"}
    assert _run(monkeypatch, camps, rosters, posts, ["song_a"])[0] == {}
    added, summary = _run(monkeypatch, camps, rosters, posts)
    assert added == {} and len(_sounds_fit_several(summary)) == 1


def test_a_second_sound_only_one_song_fits_is_still_added(monkeypatch):
    camps = [_camp("song_a", SID), _camp("song_b", THIRD)]
    added, summary = _run(monkeypatch, camps, {"song_a": "abc", "song_b": "ab"}, SHARED_POSTS)
    assert added == {"song_a": [SECOND]} and _sounds_fit_several(summary) == []


def test_rounds_of_the_same_song_may_share_a_sound(monkeypatch):
    # An earlier round owns it, finished or open, under either round name.
    for later in ("song_round_2", "song_r2"):
        for status in ("completed", "booked"):
            camps = [_camp("song", SECOND, status, start_date="2026-11-01"), _camp(later, SID)]
            added, _ = _run(monkeypatch, camps, {later: "abc"}, SHARED_POSTS)
            assert added == {later: [SECOND]}
    # Two open rounds both fit a new sound: that is one song, not a contest.
    camps = [_camp("song", SID), _camp("song_round_2", THIRD)]
    added, summary = _run(monkeypatch, camps, {"song": "abc", "song_round_2": "abc"}, SHARED_POSTS)
    assert added == {"song": [SECOND], "song_round_2": [SECOND]} and _sounds_fit_several(summary) == []


def test_an_open_campaign_wins_a_sound_a_finished_one_also_holds():
    owners = scheduler._sound_owners([_camp("old", SID, "completed"), _camp("new", SID)])
    assert owners == {SID: "new"}
