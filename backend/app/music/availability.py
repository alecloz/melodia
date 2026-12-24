import json
from pathlib import Path

from backend.app.music.factory import is_provider_enabled
from backend.app.music.models import Provider
from backend.app.music.providers.local import load_library, resolve_local_file
from backend.app.music.ranking import normalize


INDEX_PATH = Path(__file__).with_name("availability.json")


def load_availability():
    try:
        data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def sort_by_availability(recordings):
    online = load_availability()
    local_enabled = is_provider_enabled(Provider.LOCAL)
    library = load_library() if local_enabled else {}

    def available(recording):
        providers = online.get(recording.recording_id, [])

        if any(
            provider in providers and is_provider_enabled(Provider(provider))
            for provider in ("zvuk", "yandex")
        ):
            return True

        if any(
            source.provider in ("zvuk", "yandex")
            and is_provider_enabled(Provider(source.provider))
            for source in recording.approved_playback or []
        ):
            return True

        if local_enabled:
            key = (normalize(recording.artist), normalize(recording.title))
            filename = library.get(key)

            if filename and resolve_local_file(filename) is not None:
                return True

        return False

    return sorted(recordings, key=lambda recording: not available(recording))
