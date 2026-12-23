import importlib.util, os

_p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "repair_foreign_sounds.py")
_s = importlib.util.spec_from_file_location("repair_foreign_sounds", _p)
r = importlib.util.module_from_spec(_s)
_s.loader.exec_module(r)

TREND, SOUND_B, OWN = "7400000000000000002", "7400000000000000003", "7400000000000000001"


def test_only_another_campaigns_main_sound_comes_off_and_only_open_campaigns_change():
    camps = [
        {"slug": "trend_song", "sound_id": TREND, "additional_sounds": [], "completion_status": "completed"},
        {"slug": "song_a", "sound_id": "1", "additional_sounds": [OWN, TREND], "completion_status": "booked"},
        {"slug": "song_b", "sound_id": SOUND_B, "additional_sounds": "[]", "completion_status": "booked"},
        {"slug": "song_c", "sound_id": "2", "additional_sounds": f'["{SOUND_B}"]', "completion_status": "booked"},
        {"slug": "old", "sound_id": "3", "additional_sounds": [TREND], "completion_status": "completed"},
        {"slug": "clean", "sound_id": "4", "additional_sounds": [OWN], "completion_status": "booked"},
    ]
    assert r.plan(camps) == {
        "song_a": {"keep": [OWN], "foreign": {TREND: "trend_song"}},
        "song_c": {"keep": [], "foreign": {SOUND_B: "song_b"}},
    }


def test_a_shared_extra_sound_stays_only_where_it_belongs_and_skip_is_left_alone():
    camps = [
        {"slug": "trend_song", "sound_id": "9", "additional_sounds": [TREND], "completion_status": "booked"},
        {"slug": "song_a", "sound_id": "1", "additional_sounds": [TREND], "completion_status": "booked"},
        {"slug": "internal", "sound_id": "2", "additional_sounds": [TREND], "completion_status": "booked"},
    ]
    assert r.plan(camps, shared={TREND: "trend_song"}, skip={"internal"}) == {
        "song_a": {"keep": [], "foreign": {TREND: "trend_song"}}}


def test_another_round_of_the_same_song_keeps_its_shared_sound_and_the_owner_is_stable():
    camps = [
        {"slug": "song_d_round_2", "sound_id": OWN, "additional_sounds": [], "completion_status": "booked"},
        {"slug": "song_d", "sound_id": OWN, "additional_sounds": [], "completion_status": "completed"},
        {"slug": "song_d_round_3", "sound_id": "5", "additional_sounds": [OWN], "completion_status": "booked"},
        {"slug": "other", "sound_id": "6", "additional_sounds": [OWN], "completion_status": "booked"},
    ]
    assert r.plan(camps) == {"other": {"keep": [], "foreign": {OWN: "song_d_round_2"}}}
    assert r.plan(list(reversed(camps))) == r.plan(camps)


def test_posts_on_another_campaigns_sound_are_set_aside_even_after_the_sound_was_taken_off():
    camps = [
        {"slug": "song_b", "sound_id": SOUND_B, "additional_sounds": [], "completion_status": "booked"},
        {"slug": "song_c", "sound_id": "2", "additional_sounds": [], "completion_status": "booked"},
        {"slug": "song_b_round_2", "sound_id": "8", "additional_sounds": [], "completion_status": "booked"},
        {"slug": "internal", "sound_id": "3", "additional_sounds": [], "completion_status": "booked"},
    ]
    counts = [("song_c", SOUND_B, 27), ("song_b", SOUND_B, 5), ("song_b_round_2", SOUND_B, 4), ("internal", SOUND_B, 9),
              ("song_c", "2", 30)]
    assert r.strays(camps, counts, skip={"internal"}) == {"song_c": {SOUND_B: ("song_b", 27)}}


def test_rounds_are_told_apart_from_campaigns_the_same_way_as_in_the_app():
    from campaign_manager.services.sound_heal import _round_family
    for slug in ("song", "song_round_2", "song_r2", "song_r2_remix", "song_b_2", ""):
        assert r._family(slug) == _round_family(slug)
    assert r._family("song_r2") == r._family("song_round_3") == "song"


def test_dry_run_asks_the_database_for_a_read_only_session(monkeypatch):
    import psycopg2
    seen = []

    class Conn:
        def set_session(self, readonly):
            seen.append(readonly)

        def cursor(self):
            return self

        def execute(self, sql, args=None):
            assert seen == [True] and sql.lstrip().startswith("SELECT")

        def fetchall(self):
            return []

    monkeypatch.setenv("DATABASE_PUBLIC_URL", "postgresql://unused")
    monkeypatch.setattr(psycopg2, "connect", lambda _url: Conn())
    r.main_(False, {}, set())
    assert seen == [True]


def test_a_sound_pinned_to_nobody_comes_off_but_one_on_hold_stays():
    pins = r.pinned([("71", "__none__"), ("72", "__hold__"), ("73", "song_a"), ("74", "song_a"), ("74", "song_b"), ("75", "__none__")])
    assert pins == {"71": "__none__", "73": "song_a", "75": "__none__"}
    camps = [{"slug": "song_a", "sound_id": "75", "additional_sounds": ["73"], "completion_status": "booked"},
             {"slug": "song_a_r2", "sound_id": "9", "additional_sounds": ["75"], "completion_status": "booked"},
             {"slug": "song_c", "sound_id": "8", "additional_sounds": ["71", "72", "73", "74"], "completion_status": "booked"}]
    # A campaign's own main sound, and its other rounds, beat a "nobody" pin.
    assert r.plan(camps, pins=pins) == {"song_c": {"keep": ["72", "74"], "foreign": {"71": "__none__", "73": "song_a"}}}
    counts = [("song_a", "75", 3), ("song_a_r2", "75", 3), ("song_c", "71", 5), ("song_c", "72", 5)]
    assert r.strays(camps, counts, pins=pins) == {"song_c": {"71": ("__none__", 5)}}
