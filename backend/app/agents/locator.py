"""Stable addresses within an immutable evidence snapshot."""
from hashlib import sha256
import re


def addresses(key: str, fragment: str) -> dict[str, int]:
    return {
        "f" + sha256(f"{key}\0{number}\0{line}".encode()).hexdigest()[:16]: number
        for number, line in enumerate(fragment.splitlines(), 1) if line.strip()
    }


def creation_sources(rows):
    return [row["evidence_id"] for row in rows if row.get("music_entity") == "composition"
            and any(re.search(r"вспоминал|воспоминани|по словам|recalled|according to", line, re.I)
                    and re.search(r"придум|партии|показывал|демонстрир|сочин|спел|wrote|composed|demo\b", line, re.I)
                    for line in row["fragment"].splitlines())]
