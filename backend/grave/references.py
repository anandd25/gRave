"""Reference research: learn how an artist, song, producer or style is produced.

Flow for each reference the user names ("Gunna", "Tame Impala", "a horror movie trailer"):
  1. find it in the brief / chat message / references field,
  2. look it up on the web (Tavily, production-focused sites),
  3. have the LLM condense the findings into a small "production card" in gRave's terms
     (genre id, tempo range, drums, bass, harmony, sound design, catalog instruments),
  4. save the card in backend/cache/references/ so each reference is researched once.

The producer then recreates the STYLE (tempo feel, drums, sounds, arrangement). It never
copies melodies, lyrics or recordings.
"""
import json
import re
import time
from pathlib import Path

from . import llm, research
from .genres import DISPLAY_ORDER, GENRES, valid as valid_genre
from .instruments import CATALOG
from .llm import LLMError

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache" / "references"
MAX_REFERENCES = 2  # per request: each new card costs a search and an LLM call
CARD_ANSWER_TOKENS = 1200

# "like X", "sounds like X", "in the style of X", "inspired by X", "X type beat", "X vibes"
_AFTER = re.compile(
    r"(?<!would )(?<!'d )(?<!i )\b(?:sounds? like|something like|a bit like|kind of like|kinda like|more like|like|"
    r"similar to|in the style of|style of|inspired by|influenced by|reminiscent of|reminds me of|channel(?:ing)?|"
    r"a la|à la)\s+(?P<x>[^.;!?\n]+)",
    re.IGNORECASE,
)
_BEFORE = re.compile(
    r"(?P<x>(?:[\w'&$.-]+\s+){0,3}[\w'&$.-]+)\s+(?:type beat|type of beat|style beat|inspired beat|vibes?|esque)\b",
    re.IGNORECASE,
)
_SPLIT = re.compile(r"\s*(?:,|;|/|\+|&|\band\b|\bor\b|\bx\b|\bmeets\b|\bplus\b)\s*", re.IGNORECASE)
_CUT = re.compile(r"\s+(?:with|but|for|on|at|that|which|where|while|mixed|in the|in a|so|because|then)\b.*$", re.IGNORECASE)
_LEADING = {
    "a", "an", "the", "some", "make", "me", "give", "it", "this", "that", "my", "dark", "chill", "sad", "happy",
    "hard", "bouncy", "slow", "fast", "upbeat", "new", "old", "real", "proper", "classic", "more", "something",
}
_GENERIC = {
    "beat", "beats", "song", "songs", "track", "music", "vibe", "vibes", "sound", "sounds", "style", "it", "this",
    "that", "something", "one", "those", "these", "him", "her", "them", "us", "you", "me", "before", "before it",
}


def _clean(chunk: str) -> str:
    chunk = _CUT.sub("", chunk.strip(" '\"-:"))
    words = chunk.split()
    while words and words[0].lower() in _LEADING:
        words.pop(0)
    while words and words[-1].lower() in {"beat", "beats", "song", "track", "vibe", "vibes", "style", "please"}:
        words.pop()
    text = " ".join(words[:6]).strip(" '\"-:")
    return "" if not text or text.lower() in _GENERIC or len(text) < 2 else text


def find_references(text: str, explicit: str = "") -> list[str]:
    """Artist / song / style names from an explicit list and from phrases in the text."""
    found: list[str] = []

    def add(name: str):
        name = _clean(name)
        if name and name.lower() not in {f.lower() for f in found}:
            found.append(name)

    for part in _SPLIT.split(explicit or ""):
        add(part)
    for m in _AFTER.finditer(text or ""):
        for part in _SPLIT.split(m.group("x")):
            add(part)
    for m in _BEFORE.finditer(text or ""):
        add(m.group("x"))
    return found


# ---- cache ---------------------------------------------------------------------

def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "reference"


def load_cached(name: str) -> dict | None:
    path = CACHE_DIR / f"{_slug(name)}.json"
    try:
        card = json.loads(path.read_text(encoding="utf-8"))
        return sanitize_card(card, card.get("name") or name, card.get("sources"))
    except (OSError, ValueError):
        return None


def _save(card: dict) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = CACHE_DIR / f"{_slug(card['name'])}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(card, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass  # caching is an optimization; never fail the request over it


# ---- card building ---------------------------------------------------------------

_CARD_PROMPT = """You are a music production analyst. From the WEB RESEARCH, describe HOW the reference's music is
PRODUCED, so another producer can recreate the style (never its melodies, lyrics or recordings). Be concrete:
tempo, drum pattern feel, bass type, chords, signature sounds, effects, arrangement. Output one JSON object only:
{"name": "reference as given", "kind": "artist|producer|song|album|genre|style",
 "summary": "one sentence on the overall sound",
 "genre": "closest id from: GENRE_IDS",
 "bpm": [low, high], "swing": 0-0.6,
 "mood": "...", "drums": "...", "bass": "...", "harmony": "...", "sound_design": "...", "arrangement": "...",
 "instruments": ["up to 8 closest ids from: INSTRUMENT_IDS"],
 "custom_sounds": ["up to 3 short descriptions of signature sounds those ids cannot make"],
 "avoid": "what would sound wrong for this style",
 "confidence": "high|medium|low"}
Keep each text field under 30 words. If the research is thin, use well-established knowledge and set confidence low."""


def _card_system() -> str:
    return (_CARD_PROMPT.replace("GENRE_IDS", ", ".join(DISPLAY_ORDER))
            .replace("INSTRUMENT_IDS", ", ".join(CATALOG)))


def _text(v, limit=220) -> str:
    return " ".join(v.split())[:limit] if isinstance(v, str) else ""


def sanitize_card(raw, name: str, sources=None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    bpm = raw.get("bpm")
    lo = hi = None
    if isinstance(bpm, list) and len(bpm) == 2:
        try:
            lo, hi = sorted(int(round(float(x))) for x in bpm)
            lo, hi = max(50, min(200, lo)), max(50, min(200, hi))
        except (TypeError, ValueError):
            lo = hi = None
    try:
        swing = max(0.0, min(0.6, float(raw.get("swing", 0))))
    except (TypeError, ValueError):
        swing = 0.0
    insts = [i for i in raw.get("instruments", []) if isinstance(i, str) and i in CATALOG][:8] \
        if isinstance(raw.get("instruments"), list) else []
    customs = [_text(c, 100) for c in raw.get("custom_sounds", []) if _text(c, 100)][:3] \
        if isinstance(raw.get("custom_sounds"), list) else []
    kind = raw.get("kind") if raw.get("kind") in ("artist", "producer", "song", "album", "genre", "style") else "style"
    conf = raw.get("confidence") if raw.get("confidence") in ("high", "medium", "low") else "low"
    clean_sources = [
        {"title": _text(s.get("title"), 120) or s.get("url"), "url": s["url"]}
        for s in (sources or [])
        if isinstance(s, dict) and isinstance(s.get("url"), str) and s["url"].startswith("http")
    ][:5]
    return {
        "name": _text(raw.get("name"), 60) or name, "kind": kind, "summary": _text(raw.get("summary"), 240),
        "genre": raw.get("genre") if valid_genre(raw.get("genre")) else None,
        "bpm": [lo, hi] if lo else None, "swing": round(swing, 2),
        **{k: _text(raw.get(k)) for k in ("mood", "drums", "bass", "harmony", "sound_design", "arrangement", "avoid")},
        "instruments": insts, "custom_sounds": customs, "confidence": conf, "sources": clean_sources,
        "created": raw.get("created") if isinstance(raw.get("created"), str) else time.strftime("%Y-%m-%d"),
    }


def get_card(name: str, refresh: bool = False) -> dict:
    """Production card for one reference: from cache, or researched now.

    Returns the card with "cached": bool, or {"name", "error"} when it cannot be built.
    """
    if not refresh:
        cached = load_cached(name)
        if cached:
            return {**cached, "cached": True}
    if not research.configured():
        return {"name": name, "error": "Web research is off (no TAVILY_API_KEY), so I could not look it up."}
    try:
        found = research.search_reference(name)
    except research.ResearchError as e:
        return {"name": name, "error": str(e)}
    if not found["notes"]:
        return {"name": name, "error": f"The web search found nothing useful about {name}."}

    user = f"REFERENCE: {name}\n\nWEB RESEARCH:\n{found['notes']}\n\nReturn the production card JSON."
    try:
        from .producer_ai import extract_json  # local import: producer_ai imports this module

        raw = extract_json(llm.complete(_card_system(), user, max_answer=CARD_ANSWER_TOKENS))
    except (LLMError, ValueError) as e:
        # Still useful: hand the producer the raw findings, but do not cache them.
        return {
            "name": name, "kind": "style", "summary": "", "raw_notes": found["notes"][:900],
            "sources": found["sources"], "confidence": "low", "cached": False,
            "warning": f"Could not summarize the research ({e}); using raw notes.",
        }
    card = sanitize_card({**raw, "name": name}, name, found["sources"])
    _save(card)
    return {**card, "cached": False}


def gather(names: list[str]) -> tuple[list[dict], list[str]]:
    """Cards for up to MAX_REFERENCES names, plus human-readable notices.

    New references are researched in parallel (each is a web search plus an LLM call).
    """
    from concurrent.futures import ThreadPoolExecutor

    from . import progress

    wanted = names[:MAX_REFERENCES]
    new = [n for n in wanted if not load_cached(n)]
    if new:
        progress.report(f"Researching {', '.join(new)}")
    with ThreadPoolExecutor(max_workers=max(1, len(wanted))) as pool:
        results = list(pool.map(get_card, wanted))
    cards, notices = [], []
    for card in results:
        if card.get("error"):
            notices.append(f"{card['name']}: {card['error']}")
        else:
            if card.get("warning"):
                notices.append(f"{card['name']}: {card['warning']}")
            cards.append(card)
    if len(names) > MAX_REFERENCES:
        notices.append(f"I researched the first {MAX_REFERENCES} references only: {', '.join(names[:MAX_REFERENCES])}.")
    return cards, notices


# ---- using cards -------------------------------------------------------------------

def card_block(cards: list[dict]) -> str:
    """Compact text for the producer's prompt."""
    if not cards:
        return ""
    lines = ["REFERENCE PRODUCTION CARDS (researched on the web; recreate the STYLE, never copy melodies, lyrics or "
             "recordings; blend several references and explain how in reply):"]
    for c in cards:
        if c.get("raw_notes"):
            lines.append(f"- {c['name']}: raw research: {c['raw_notes']}")
            continue
        head = f"- {c['name']} ({c['kind']}, confidence {c['confidence']})"
        if c.get("genre"):
            head += f": closest genre {c['genre']}"
        if c.get("bpm"):
            head += f", {c['bpm'][0]}-{c['bpm'][1]} BPM"
        if c.get("swing"):
            head += f", swing {c['swing']}"
        parts = [head + "."]
        for k in ("summary", "mood", "drums", "bass", "harmony", "sound_design", "arrangement", "avoid"):
            if c.get(k):
                parts.append(f"{k.replace('_', ' ').capitalize()}: {c[k]}")
        if c.get("instruments"):
            parts.append("Closest catalog instruments: " + ", ".join(c["instruments"]))
        if c.get("custom_sounds"):
            parts.append("Signature sounds to design as custom instruments: " + "; ".join(c["custom_sounds"]))
        lines.append(" ".join(parts))
    return "\n".join(lines)


def suggested_genre(cards: list[dict]) -> str | None:
    for c in cards:
        if c.get("genre"):
            return c["genre"]
    return None


def bpm_range(cards: list[dict]) -> tuple[int, int] | None:
    for c in cards:
        if c.get("bpm"):
            return tuple(c["bpm"])
    return None


def instruments(cards: list[dict]) -> list[str]:
    out = []
    for c in cards:
        for i in c.get("instruments", []):
            if i not in out:
                out.append(i)
    return out


def public(cards: list[dict]) -> list[dict]:
    """What the frontend shows: name, summary, genre, confidence, whether it came from cache, sources."""
    return [
        {
            "name": c["name"], "kind": c.get("kind"), "summary": c.get("summary") or "",
            "genre": c.get("genre"), "genre_name": GENRES[c["genre"]]["name"] if c.get("genre") else None,
            "bpm": c.get("bpm"), "confidence": c.get("confidence"), "cached": c.get("cached", False),
            "sources": c.get("sources", []),
        }
        for c in cards
    ]
