"""Rate-limited MusicBrainz candidate discovery for the catalog CLI."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import re
from time import monotonic, sleep
import unicodedata

import requests

from backend.app.catalog.research_sources import USER_AGENT
from backend.app.music.providers.musicbrainz import MusicBrainzProvider


class DiscoveryPaused(RuntimeError):
    """Keep the checkpoint and retry in a later run."""


class MusicBrainzDiscovery:
    ARTISTS = "https://musicbrainz.org/ws/2/artist"
    AREAS = "https://musicbrainz.org/ws/2/area"

    def __init__(self, cache, *, session=None, pause=sleep, clock=monotonic):
        self.cache = cache
        self.session = session or requests.Session()
        self.pause = pause
        self.clock = clock
        self.next_request = 0.0

    def get(self, url, params):
        key = requests.Request("GET", url, params=params).prepare().url
        cached = self.cache.cached_document(key)
        if cached is not None:
            return json.loads(cached)
        for attempt in range(3):
            self.pause(max(0, self.next_request - self.clock()))
            self.next_request = self.clock() + 1.1
            retry_after = 0
            try:
                response = self.session.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=(3, 10))
            except requests.RequestException:
                reason = "network_error"
            else:
                if response.ok:
                    try:
                        result = response.json()
                    except ValueError:
                        raise DiscoveryPaused("invalid_response") from None
                    if not isinstance(result, dict):
                        raise DiscoveryPaused("invalid_response")
                    self.cache.cache_document(key, json.dumps(result, ensure_ascii=False))
                    return result
                reason = f"http_{response.status_code}"
                if response.status_code not in (408, 429, 500, 502, 503, 504):
                    raise DiscoveryPaused(reason)
                retry_after = retry_delay(response.headers.get("Retry-After"))
            if attempt == 2 or retry_after > 30:
                raise DiscoveryPaused(reason)
            self.pause(max(2 ** attempt, retry_after))
        raise AssertionError("Bounded retry loop exited")

    def discover(self, era, *, title=None, artist=None):
        territory = {"US": "US", "ENGLAND": "GB", "RU": "SU" if era.year < 1992 else "RU"}[era.country_key]
        dates = f"firstreleasedate:[{era.year}-01-01 TO {era.year}-12-31]"
        if title and artist:
            query = f'recording:"{escape(title)}" AND artist:"{escape(artist)}" AND {dates}'
        else:
            query = f"country:{territory} AND {dates}"
        payload = self.get(MusicBrainzProvider.BASE_URL, {"query": query, "fmt": "json", "limit": 25})
        if not isinstance(payload.get("recordings"), list):
            raise DiscoveryPaused("invalid_response")
        candidates = []
        seen = set()
        for item in payload["recordings"]:
            credits = item.get("artist-credit", [])
            first_release = item.get("first-release-date") or ""
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            matches = not title or (
                normalized(item["title"]) == normalized(title)
                and normalized("".join(credit["name"] + credit.get("joinphrase", "") for credit in credits))
                == normalized(artist)
            )
            reason = "first_release_and_artist_origin_need_evidence"
            status = "needs_review"
            origin = None
            if not matches:
                status, reason = "rejected", "title_or_artist_mismatch"
            elif re.search(r"\b(remix|remaster(?:ed)?|karaoke|demo|live)\b", item.get("disambiguation", ""), re.I):
                status, reason = "rejected", "alternate_version"
            elif first_release[:4] != str(era.year):
                status, reason = "rejected", "missing_or_mismatched_first_release"
            elif title and len(credits) == 1 and credits[0].get("artist", {}).get("id"):
                origin = self.origin_region(credits[0]["artist"]["id"])
                expected = {"US": {"US"}, "ENGLAND": {"GB-ENG"}, "RU": {"RU", "SU"} if era.year <= 1991 else {"RU"}}
                if origin and origin not in expected[era.country_key]:
                    status, reason = "rejected", "artist_origin_outside_scope"
                elif origin:
                    reason = "origin_matches_original_release_needs_evidence"
            candidates.append({
                "status": status, "reason": reason, "origin_region": origin,
                "title": item["title"],
                "artist_credit": [credit["name"] for credit in credits],
                "artist_ids": [credit["artist"]["id"] for credit in credits if credit.get("artist", {}).get("id")],
                "recording_first_release": first_release or None,
                "recording": f"https://musicbrainz.org/recording/{item['id']}",
                "disambiguation": item.get("disambiguation", ""),
            })
        return candidates

    def origin_region(self, artist_id):
        artist = self.get(f"{self.ARTISTS}/{artist_id}", {"fmt": "json"})
        # A current artist area can describe a later residence. Use the place of birth or formation.
        area = artist.get("begin-area") or {}
        visited = set()
        for _ in range(4):
            subdivisions = area.get("iso-3166-2-codes") or []
            if len(subdivisions) == 1 and subdivisions[0] in {"GB-ENG", "GB-SCT", "GB-WLS", "GB-NIR"}:
                return subdivisions[0]
            countries = area.get("iso-3166-1-codes") or []
            if len(countries) == 1:
                return countries[0] if countries[0] != "GB" else None
            area_id = area.get("id")
            if not area_id or area_id in visited:
                break
            visited.add(area_id)
            details = self.get(f"{self.AREAS}/{area_id}", {"fmt": "json", "inc": "area-rels"})
            if details.get("iso-3166-1-codes") or details.get("iso-3166-2-codes"):
                area = details
                continue
            parents = [rel["area"] for rel in details.get("relations", [])
                       if rel.get("type") == "part of" and rel.get("direction") == "backward" and not rel.get("ended")]
            if len(parents) != 1:
                break
            area = parents[0]
        return None


def escape(value):
    return value.replace("\\", "\\\\").replace('"', '\\"')


def normalized(value):
    return "".join(char for char in unicodedata.normalize("NFKC", value).casefold() if char.isalnum())


def retry_delay(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0
