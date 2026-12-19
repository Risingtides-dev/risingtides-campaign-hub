"""Shared video matching and merge logic for campaign scraping.

Used by both the scheduler (daily cron) and the manual refresh endpoint
to ensure consistent matching behavior.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Dict, List, Set, Tuple


def core_song_name(s: str) -> str:
    """Normalize a song title for fuzzy matching.

    Strips feat/ft/promo/remix suffixes so 'FEVER DREAM (feat. X) Promo'
    matches 'FEVER DREAM'.
    """
    s = re.sub(r"\s*\(feat\..*?\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\(ft\..*?\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*feat\..*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+promo\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+remix\s*$", "", s, flags=re.IGNORECASE)
    return s.strip().lower()


# Song titles that are TikTok's default label for unattributed creator
# audio (or otherwise carry no fuzzy-matching signal). A campaign whose
# `song` is one of these can't drive song-key or word-overlap matching
# without false-positive-matching every single original-sound video on
# TikTok — for those campaigns, sound_id alone is the only safe path.
_GENERIC_SONG_TITLES = frozenset({
    "",
    "original sound",
    "original audio",
    "sound",
    "audio",
})


def _is_generic_song_title(title: str) -> bool:
    return core_song_name(title or "") in _GENERIC_SONG_TITLES


def build_sound_sets(meta: dict) -> Tuple[Set[str], Set[str], Set[str]]:
    """Build matching sets from campaign metadata.

    Returns (sound_ids, sound_keys, core_song_words).

    When tt_artist_label and tt_track_name are set on a campaign, those
    are used for matching instead of the regular artist/song fields. This
    is critical for original sounds where TikTok labels the artist
    differently (e.g. "Music for the Soul" instead of "Sam Barber").
    """
    sound_ids: Set[str] = set()
    if meta.get("sound_id"):
        sound_ids.add(str(meta["sound_id"]))
    for sid in (meta.get("additional_sounds") or []):
        if sid:
            sound_ids.add(str(sid))
    # A sound saved as its TikTok music-page URL still matches by its id.
    from campaign_manager.services.sound_heal import sound_id_from
    sound_ids |= {sound_id_from(s) for s in sound_ids} - {""}

    # Use TikTok-specific labels when available, fall back to campaign fields
    artist = meta.get("artist", "")
    song = meta.get("song", "")
    tt_artist = (meta.get("tt_artist_label") or "").strip()
    tt_track = (meta.get("tt_track_name") or "").strip()

    sound_keys: Set[str] = set()
    # Always add the campaign artist/song key, UNLESS the song title is
    # generic (e.g. 'original sound') — in that case the key would match
    # every original-sound video on TikTok.
    if song and artist and not _is_generic_song_title(song):
        sound_keys.add(f"{song.lower().strip()} - {artist.lower().strip()}")
        core = core_song_name(song)
        sound_keys.add(f"{core} - {artist.lower().strip()}")

    # If TikTok labels are set, add those as matching keys too. Same
    # generic-title guard applies.
    if tt_track and tt_artist and not _is_generic_song_title(tt_track):
        sound_keys.add(f"{tt_track.lower().strip()} - {tt_artist.lower().strip()}")
        core_tt = core_song_name(tt_track)
        sound_keys.add(f"{core_tt} - {tt_artist.lower().strip()}")

    # Word-overlap matching is also unsafe on generic titles. Skip.
    core_song_words: Set[str] = set()
    if song and not _is_generic_song_title(song):
        core = core_song_name(song)
        core_song_words = {w for w in core.split() if len(w) > 2}

    return sound_ids, sound_keys, core_song_words


# Splits multi-artist credits ("Wynne, Conductor Williams", "A & B",
# "A feat. B", "A x B") so a campaign artist matches when it's any one of them.
# " and " is deliberately NOT a separator — it's part of many band names.
_ARTIST_SEPARATORS = re.compile(r"\s*(?:,|&|\+|\bx\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b)\s*", re.IGNORECASE)


def artist_names(raw: str) -> Set[str]:
    """Lowercased full credit plus each individual credited artist."""
    full = (raw or "").lower().strip()
    if not full:
        return set()
    parts = {p.strip() for p in _ARTIST_SEPARATORS.split(full) if p and p.strip()}
    return {full} | parts


def match_videos(
    all_videos: List[Dict],
    sound_ids: Set[str],
    sound_keys: Set[str],
    core_song_words: Set[str],
    artist: str,
    match_fn=None,
    tt_artist_label: str = "",
    match_strategy: str = "fuzzy",
) -> List[Dict]:
    """Match videos to campaign sounds.

    match_strategy controls which fallback strategies are allowed:
        - "strict": sound_id only. No fuzzy fallback. Required for original
          sound campaigns where two campaigns share an artist (e.g. Stella
          Lefty I-Know-I-Know vs Boston) — fuzzy fallback would scoop the
          wrong videos into the wrong campaign.
        - "fuzzy": full multi-strategy chain (sound_id, music_id, song-key,
          word overlap + artist). Used for licensed-song campaigns where the
          fuzzy fallbacks are safe.

    Each matched video is tagged with a `match_strategy` field so the
    cron summary can report HOW matches were found (sound_id vs fuzzy).
    A run that's heavy on `fuzzy` matches in a multi-original-sound-campaign
    setup is a signal that something's drifting.
    """
    from campaign_manager.services.sound_heal import fold

    matched = []

    # Build set of artist name variants to check against (accent/punct folded)
    artist_variants: Set[str] = set()
    if artist:
        artist_variants.add(fold(artist))
    if tt_artist_label:
        artist_variants.add(fold(tt_artist_label))
    artist_variants.discard("")
    folded_keys = set()
    for key in sound_keys:
        song_part, sep, artist_part = key.partition(" - ")
        if sep:
            folded_keys.add(f"{fold(song_part)} - {fold(artist_part)}")
    folded_words = {w for w in fold(" ".join(sorted(core_song_words))).split() if len(w) > 2}

    for video in all_videos:
        # Strategy 1: direct sound_id check (always tried, all modes)
        vid_sid = video.get("extracted_sound_id") or video.get("music_id", "")
        if vid_sid and vid_sid in sound_ids:
            v = dict(video)
            v["match_strategy"] = "sound_id"
            matched.append(v)
            continue

        # In strict mode, sound_id is the ONLY allowed match path. Stop here.
        if match_strategy == "strict":
            continue

        # Strategy 2: master_tracker multi-strategy (music_id + song-key)
        if match_fn and match_fn(video, sound_ids, sound_keys):
            v = dict(video)
            v["match_strategy"] = v.get("match_strategy") or "music_id_or_song_key"
            matched.append(v)
            continue

        # Strategy 2b: the same song key once accents and punctuation are
        # folded away ("Beyoncé" vs "Beyonce", "Ñengo" vs "Nengo").
        v_song = video.get("song", "") or ""
        if v_song and video.get("artist") and folded_keys and (
                f"{fold(core_song_name(v_song))} - {fold(video.get('artist'))}" in folded_keys
                or f"{fold(v_song)} - {fold(video.get('artist'))}" in folded_keys):
            v = dict(video)
            v["match_strategy"] = "folded_song_key"
            matched.append(v)
            continue

        # Strategy 3: fuzzy word overlap + artist match (LAST RESORT)
        v_artists = {fold(a) for a in artist_names(video.get("artist", ""))}
        if core_song_words and v_song:
            v_words = set(fold(core_song_name(v_song)).split())
            overlap = folded_words & v_words
            if overlap and artist_variants and v_artists & artist_variants:
                v = dict(video)
                v["match_strategy"] = "fuzzy_word_overlap"
                matched.append(v)

    return matched


def discover_original_sounds(
    all_videos: List[Dict],
    matched: List[Dict],
    sound_ids: Set[str],
    usernames: List[str],
    artist: str,
    tt_artist_label: str = "",
    match_strategy: str = "fuzzy",
    taken: Set[str] = frozenset(),
) -> Tuple[List[Dict], List[str]]:
    """Auto-discover original sound IDs from campaign creator videos.

    ``taken``: sound ids that belong to another campaign (any campaign's own
    sound, open or completed). Those are never discovered here: a booked
    creator posting on a sister campaign's sound is delivering for that one
    (12-19: Feed My Obsession kept taking Summer Is A State Of Mind's sound).

    DISABLED in strict mode. In multi-campaign-per-artist setups (e.g.
    Stella Lefty I-Know-I-Know vs Boston) auto-discovery would attach a
    new sound ID to whichever campaign happened to scan first, which is
    exactly the false-positive class that strict mode exists to prevent.

    In fuzzy mode: when a creator posts using "original sound" but the
    artist matches, capture the sound ID and add the video to matches.

    Checks against both the campaign artist name AND the tt_artist_label
    (TikTok-specific artist name) when available.

    Returns (additional_matched, discovered_sound_ids).
    """
    if match_strategy == "strict":
        return [], []
    if not artist and not tt_artist_label:
        return [], []

    from campaign_manager.services.sound_heal import fold

    # Build the set of artist names to match against (accent/punct folded)
    artist_variants: Set[str] = set()
    if artist:
        artist_variants.add(fold(artist))
    if tt_artist_label:
        artist_variants.add(fold(tt_artist_label))
    artist_variants.discard("")

    creator_set = {u.lower() for u in usernames}
    matched_urls = {v.get("url") for v in matched}

    additional = []
    discovered = []

    for video in all_videos:
        if video.get("url") in matched_urls:
            continue
        vid_account = (video.get("account", "") or "").lstrip("@").lower()
        if vid_account not in creator_set:
            continue

        vid_song = (video.get("song", "") or "").lower()
        vid_artists = {fold(a) for a in artist_names(video.get("artist", "") or "")}
        vid_music_id = video.get("extracted_sound_id") or video.get("music_id", "")
        is_orig = video.get("is_original_sound", False) or vid_song.startswith("original sound")

        if (is_orig and vid_artists & artist_variants and vid_music_id and vid_music_id not in sound_ids
                and vid_music_id not in taken):
            v = dict(video)
            v["match_strategy"] = "discovered_original_sound"
            additional.append(v)
            discovered.append(vid_music_id)
            sound_ids.add(vid_music_id)
            matched_urls.add(video.get("url"))

    return additional, discovered


_TIKTOK_POST_ID = re.compile(r"tiktok\.com/@[^/]+/(?:video|photo)/(\d+)")


def post_identity(url: str) -> str:
    """Stable identity of a post URL.

    A TikTok post keeps its numeric id when the creator changes handle, but
    its URL changes from ``@old/video/<id>`` to ``@new/video/<id>``. Keying on
    the id keeps a renamed creator's old posts from coming back as new matches
    (double counts, duplicate tracker pastes). Other URLs key on themselves.
    """
    match = _TIKTOK_POST_ID.search(url or "")
    return f"tiktok:{match.group(1)}" if match else (url or "")


def merge_matched_videos(
    existing: List[Dict],
    newly_matched: List[Dict],
) -> Tuple[List[Dict], int]:
    """Merge newly matched videos with existing ones.

    - New posts are appended.
    - Existing posts get their view/like counts UPDATED with fresh data. A
      TikTok post is the same post under any handle in its URL; the stored
      row (and its URL) is kept.

    Returns (merged_list, new_match_count).
    """
    # Index fresh data by post identity for stat updates
    fresh_by_url = {}
    for v in newly_matched:
        url = v.get("url")
        if url:
            fresh_by_url[post_identity(url)] = v

    # Update existing videos with fresh stats
    updated_existing = []
    for v in existing:
        key = post_identity(v.get("url", ""))
        if key in fresh_by_url:
            fresh = fresh_by_url.pop(key)
            # Create updated copy with fresh stats but keep existing metadata.
            updated = dict(v)
            # Data-integrity fix (sweep #4): take the MAX of fresh vs existing
            # for views/likes, never blindly overwrite. A re-scrape that came
            # back 0/None (rate-limited, partial page, momentary 404 on a
            # still-live post) was clobbering a real recorded count down to 0
            # and persisting it to Postgres — silently deflating campaign
            # totals / client-facing numbers. Views & likes are monotonic on
            # TikTok, so max() is the correct merge: a real increase wins, a
            # transient zero can't lower a count.
            updated["views"] = max(int(v.get("views", 0) or 0), int(fresh.get("views", 0) or 0))
            updated["likes"] = max(int(v.get("likes", 0) or 0), int(fresh.get("likes", 0) or 0))
            # Also update sound info if we now have it
            if fresh.get("extracted_sound_id") and not v.get("extracted_sound_id"):
                updated["extracted_sound_id"] = fresh["extracted_sound_id"]
            if fresh.get("extracted_song_title") and not v.get("extracted_song_title"):
                updated["extracted_song_title"] = fresh["extracted_song_title"]
            updated_existing.append(updated)
        else:
            updated_existing.append(v)

    # Remaining in fresh_by_url are genuinely new matches
    new_matches = list(fresh_by_url.values())
    merged = updated_existing + new_matches

    return merged, len(new_matches)


def update_creator_post_counts(
    creators: List[Dict],
    matched_videos: List[Dict],
) -> List[Dict]:
    """Update posts_matched and posts_done for each creator based on matched videos.

    Counts are per (handle, platform): a creator booked for both TikTok and
    Instagram on one campaign gets TikToks credited to the TikTok booking and
    reels to the Instagram booking.
    """
    account_counts: Dict[Tuple[str, str], int] = {}
    for v in matched_videos:
        acct = (v.get("account", "") or "").lstrip("@").lower()
        if acct:
            key = (acct, (v.get("platform") or "tiktok").lower())
            account_counts[key] = account_counts.get(key, 0) + 1

    updated = []
    for c in creators:
        c = dict(c)  # immutable — new copy
        key = (c.get("username", "").lower(), (c.get("platform") or "tiktok").lower())
        c["posts_matched"] = account_counts.get(key, 0)
        c["posts_done"] = account_counts.get(key, 0)
        updated.append(c)

    return updated
