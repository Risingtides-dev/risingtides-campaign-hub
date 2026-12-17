"""Shape checks for the upstream services the scrape reads (FAILURES #23).

Each upstream answer is checked against the fields our code depends on
before it is used. A changed shape is refused, not guessed at: the caller
gets the same "unknown" result it gets for an outage (never an empty list or
zeros posing as real data), and the problem is recorded so the run summary
carries it and the Studio alert route sends it to a person. The recorded
contracts are pinned in tests/fixtures/contracts/ and run in CI.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List

log = logging.getLogger(__name__)

_LOCK = threading.Lock()
_PROBLEMS: Dict[str, List[str]] = {}


class ContractBroken(ValueError):
    """An upstream answer no longer has a field our code relies on."""

    def __init__(self, dependency: str, problems: List[str]):
        self.dependency, self.problems = dependency, problems
        super().__init__(f"contract: {dependency} changed shape: {'; '.join(problems)}")


def _missing(obj: Any, keys, where: str) -> List[str]:
    if not isinstance(obj, dict):
        return [f"{where} is {type(obj).__name__}, not an object"]
    return [f"{where} has no '{k}'" for k in keys if k not in obj]


TRACKER_PAGE_SIZE = 100


def tracker_page(payload: Any, url_keys=("video_url",)) -> List[str]:
    """GET <tracker>/api/public/<id>: a videos[] list whose entries carry one
    of `url_keys`. A full page (100 videos) must also carry next_cursor (null
    on the last page): without it a renamed paging field would stop after
    page one and look complete. A short page is complete either way."""
    problems = _missing(payload, ("videos",), "tracker page")
    if problems:
        return problems
    videos = payload["videos"]
    if not isinstance(videos, list):
        return ["tracker page 'videos' is not a list"]
    if len(videos) >= TRACKER_PAGE_SIZE and "next_cursor" not in payload:
        problems.append("full tracker page has no 'next_cursor'")
    entries = [v for v in videos if isinstance(v, dict)][:5]  # junk entries are skipped by the parsers
    for v in entries:
        if not any(k in v for k in url_keys):
            problems.append(f"tracker video has none of {', '.join(url_keys)}")
    return problems


def cobrand_promotion(promotion: Any) -> List[str]:
    """Share page __NEXT_DATA__ props.pageProps.promotion."""
    problems = _missing(promotion, ("id", "name", "status", "live_submission_count",
                                    "draft_submission_count", "activations"), "cobrand promotion")
    if not problems and not isinstance(promotion["activations"], list):
        problems.append("cobrand promotion 'activations' is not a list")
    if not problems:
        for act in promotion["activations"][:3]:
            problems += _missing(act, ("id", "name", "segment"), "cobrand activation")
            if isinstance(act, dict) and isinstance(act.get("segment"), dict):
                problems += _missing(act["segment"], ("social_sounds",), "cobrand segment")
    return problems


def cobrand_submissions_page(data: Any) -> List[str]:
    """list_promotion_submissions: items[].social_content.{play_count,url,
    author.username} and links.{has_next,next} for paging."""
    problems = _missing(data, ("items", "links"), "cobrand submissions page")
    if problems:
        return problems
    problems += _missing(data["links"], ("has_next", "next"), "cobrand links")
    if not isinstance(data["items"], list):
        return problems + ["cobrand submissions 'items' is not a list"]
    for item in data["items"][:5]:
        problems += _missing(item, ("social_content",), "cobrand submission")
        content = item.get("social_content") if isinstance(item, dict) else None
        if isinstance(content, dict):
            problems += _missing(content, ("play_count", "like_count", "comment_count",
                                           "share_count", "url", "author"), "cobrand social_content")
            if isinstance(content.get("author"), dict):
                problems += _missing(content["author"], ("username",), "cobrand author")
    return problems


def check(dependency: str, problems: List[str]) -> None:
    """Record and raise when an answer broke its contract."""
    if not problems:
        return
    problems = sorted(set(problems))[:5]
    with _LOCK:
        _PROBLEMS[dependency] = problems
    log.error("Upstream %s changed shape; its data is refused: %s", dependency, "; ".join(problems))
    raise ContractBroken(dependency, problems)


def take() -> Dict[str, List[str]]:
    """Problems recorded since the last call (for one run summary)."""
    with _LOCK:
        out = dict(_PROBLEMS)
        _PROBLEMS.clear()
    return out
