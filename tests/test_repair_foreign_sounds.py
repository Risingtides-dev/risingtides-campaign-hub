import importlib.util, os

_p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "repair_foreign_sounds.py")
_s = importlib.util.spec_from_file_location("repair_foreign_sounds", _p)
r = importlib.util.module_from_spec(_s)
_s.loader.exec_module(r)

FF, SUMMER, OWN = "7702515212615682830", "7717730047297194765", "7400000000000000001"


def test_only_another_campaigns_main_sound_comes_off_and_only_open_campaigns_change():
    camps = [
        {"slug": "forrest_frank_smile", "sound_id": FF, "additional_sounds": [], "completion_status": "completed"},
        {"slug": "billy_joel", "sound_id": "1", "additional_sounds": [OWN, FF], "completion_status": "booked"},
        {"slug": "summer", "sound_id": SUMMER, "additional_sounds": "[]", "completion_status": "booked"},
        {"slug": "fmo", "sound_id": "2", "additional_sounds": f'["{SUMMER}"]', "completion_status": "booked"},
        {"slug": "old", "sound_id": "3", "additional_sounds": [FF], "completion_status": "completed"},
        {"slug": "clean", "sound_id": "4", "additional_sounds": [OWN], "completion_status": "booked"},
    ]
    assert r.plan(camps) == {
        "billy_joel": {"keep": [OWN], "foreign": {FF: "forrest_frank_smile"}},
        "fmo": {"keep": [], "foreign": {SUMMER: "summer"}},
    }


def test_a_shared_extra_sound_stays_only_where_it_belongs_and_skip_is_left_alone():
    camps = [
        {"slug": "forrest_frank_smile", "sound_id": "9", "additional_sounds": [FF], "completion_status": "booked"},
        {"slug": "billy_joel", "sound_id": "1", "additional_sounds": [FF], "completion_status": "booked"},
        {"slug": "internal", "sound_id": "2", "additional_sounds": [FF], "completion_status": "booked"},
    ]
    assert r.plan(camps, shared={FF: "forrest_frank_smile"}, skip={"internal"}) == {
        "billy_joel": {"keep": [], "foreign": {FF: "forrest_frank_smile"}}}
