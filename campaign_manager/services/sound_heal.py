"""Campaign sounds that heal themselves (FAILURES #1).

A booked post is only credited when its sound is one the campaign is
registered on. These helpers close the ways a campaign ends up registered on
the wrong thing, or on nothing:

* a sound stored as a TikTok music URL instead of its id;
* a new round created with no sound while its earlier round has one;
* names that differ only by accents or punctuation ("Beyoncé" / "Beyonce");
* booked creators posting on a second, unregistered "original sound".

Every repair is recorded. Only a case the rules cannot settle safely (two
rounds disagree on the sound, a strict campaign's candidate sound) becomes a
candidate for a person, and it names the one action needed.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Set, Tuple

_SOUND_ID = re.compile(r"\d{10,}")
_MUSIC_URL_ID = re.compile(r"tiktok\.com/music/[^?#]*?(\d{10,})(?=[/?#]|$)", re.IGNORECASE)
_ROUND_SUFFIX = re.compile(r"_r(?:ound_)?\d+$")

# A second sound is registered automatically only when enough of the
# campaign's own booked creators use it: at least this many creators...
CLUSTER_MIN_CREATORS = 3
# ...and at least this share of the booked creators who posted in the window.
CLUSTER_MIN_SHARE = 0.3


def sound_id_from(raw) -> str:
    """The TikTok sound id in an id or a music-page URL; '' when there is none."""
    s = str(raw or "").strip()
    if _SOUND_ID.fullmatch(s):
        return s
    m = _MUSIC_URL_ID.search(s)
    return m.group(1) if m else ""


def fold(text) -> str:
    """Lowercase, accents removed, punctuation turned into spaces."""
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = re.sub(r"[^\w\s]|_", " ", s)
    return " ".join(s.split())


def campaign_sound_ids(meta: dict) -> Set[str]:
    ids = {sound_id_from(meta.get("sound_id"))}
    ids |= {sound_id_from(x) for x in (meta.get("additional_sounds") or [])}
    ids.discard("")
    return ids


def _round_family(slug: str) -> str:
    return _ROUND_SUFFIX.sub("", slug or "")


def repair_campaign_sounds(campaigns: List[dict], all_campaigns: Optional[List[dict]] = None
                           ) -> Tuple[Dict[str, dict], List[dict]]:
    """Fix stored sound fields that cannot match anything.

    Returns ``(updates, candidates)``: ``updates`` maps slug to the fields to
    write; ``candidates`` lists what needs a person, each with ``action``.
    """
    from campaign_manager.utils.helpers import round_start_date

    every = all_campaigns if all_campaigns is not None else campaigns
    updates: Dict[str, dict] = {}
    candidates: List[dict] = []
    for meta in campaigns:
        slug = meta.get("slug") or ""
        fix: dict = {}
        extras = list(meta.get("additional_sounds") or [])
        cleaned: List[str] = []
        for raw in extras:
            value = sound_id_from(raw) or str(raw or "").strip()
            if value and value not in cleaned:
                cleaned.append(value)
        if cleaned != extras:
            fix["additional_sounds"] = cleaned
        primary = sound_id_from(meta.get("sound_id"))
        if not primary:
            from_url = sound_id_from(meta.get("official_sound"))
            if from_url:
                fix["sound_id"] = from_url
            elif not {sound_id_from(x) for x in cleaned} - {""}:
                # No sound at all: an earlier round of the same song lends its own.
                family = _round_family(slug)
                siblings = [
                    c for c in every
                    if c.get("slug") != slug and _round_family(c.get("slug") or "") == family
                    and fold(c.get("artist")) == fold(meta.get("artist"))
                    and fold(c.get("song")) == fold(meta.get("song"))
                    and campaign_sound_ids(c)
                ]
                choices = {sound_id_from(c.get("sound_id")) for c in siblings} - {""}
                if len(choices) == 1 and round_start_date(meta.get("start_date")) is not None:
                    source = next(c for c in siblings if sound_id_from(c.get("sound_id")) in choices)
                    fix["sound_id"] = choices.pop()
                    fix["additional_sounds"] = sorted(campaign_sound_ids(source) - {fix["sound_id"]})
                    fix["_note"] = f"sound copied from round {source.get('slug')}"
                elif siblings or choices:
                    candidates.append({
                        "slug": slug, "reason": "round_has_no_sound",
                        "action": (f"Set the TikTok sound on {slug}: its earlier rounds use "
                                   f"{', '.join(sorted(choices)) or 'no usable sound'}"
                                   + ("" if round_start_date(meta.get("start_date")) else
                                      " and it has no start date") + "."),
                    })
        if fix:
            updates[slug] = fix
    return updates, candidates


def _video_sound(video: dict) -> str:
    return sound_id_from(video.get("extracted_sound_id")) or sound_id_from(video.get("music_id"))


def _is_original_label(video: dict) -> bool:
    if video.get("is_original_sound"):
        return True
    for key in ("song", "extracted_song_title"):
        title = fold(video.get(key))
        if title.startswith("original sound") or title.startswith("original audio") \
                or title.startswith("sonido original") or title.startswith("son original"):
            return True
    return False


def find_unregistered_sounds(videos: Iterable[dict], matched: Iterable[dict], usernames: Iterable[str],
                             own_ids: Set[str], owner_of: Dict[str, str], *, slug: str = "",
                             match_strategy: str = "fuzzy") -> Tuple[List[str], List[dict]]:
    """A second "original sound" many of this campaign's booked creators use.

    ``owner_of`` maps every sound id registered on any other song's campaign to
    that campaign; such a sound is never taken. Returns ``(register,
    candidates)``. A strict campaign never auto-registers: its qualifying
    sound becomes a candidate naming the one action.
    """
    booked = {u.lstrip("@").lower() for u in usernames if u}
    matched_urls = {v.get("url") for v in matched}
    posted: Set[str] = set()
    users: Dict[str, Set[str]] = {}
    sample: Dict[str, dict] = {}
    for v in videos:
        if v.get("platform", "tiktok") != "tiktok":
            continue
        who = (v.get("account") or "").lstrip("@").lower()
        if who not in booked:
            continue
        posted.add(who)
        sid = _video_sound(v)
        if (not sid or sid in own_ids or sid in owner_of or v.get("url") in matched_urls
                or not _is_original_label(v)):
            continue
        users.setdefault(sid, set()).add(who)
        sample.setdefault(sid, v)
    register: List[str] = []
    candidates: List[dict] = []
    for sid, who in sorted(users.items()):
        if len(who) < CLUSTER_MIN_CREATORS or len(who) < CLUSTER_MIN_SHARE * len(posted):
            continue
        if match_strategy == "strict":
            candidates.append({
                "slug": slug, "reason": "strict_campaign_second_sound", "sound_id": sid,
                "creators": sorted(who),
                "action": (f"Check sound {sid} ({len(who)} of {len(posted)} booked creators on {slug} "
                           f"use it) and add it to the campaign's sounds if it is the song."),
            })
            continue
        register.append(sid)
    return register, candidates


def register_matches(videos: Iterable[dict], sound_ids: Set[str], matched: Iterable[dict],
                     usernames: Iterable[str]) -> List[dict]:
    """Booked creators' posts on newly registered sounds, tagged for the report."""
    booked = {u.lstrip("@").lower() for u in usernames if u}
    seen = {v.get("url") for v in matched}
    out = []
    for v in videos:
        if v.get("url") in seen or (v.get("account") or "").lstrip("@").lower() not in booked:
            continue
        if _video_sound(v) in sound_ids:
            row = dict(v)
            row["match_strategy"] = "auto_registered_sound"
            out.append(row)
            seen.add(v.get("url"))
    return out
