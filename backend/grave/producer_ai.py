"""The AI producer: an LLM picks the genre feel, the instruments, and when and where they play.

Genre profiles (genres.py) tell the model how each style is produced. Optional
Tavily web research adds concrete details about the style the user asks for.
"""
import json
import re

from . import genres, llm, progress, references, research
from .arrange import _brief_wishes, rule_based_plan
from .genres import GENRES
from .instruments import CATALOG, catalog_prompt
from .llm import LLMError
from .patch import patch_prompt
from .plan_schema import PlanError, compute_sections, diff_plans, fx_changes, rescale_regions, sanitize_plan

_PROMPT = """You are gRave's producer: a versatile, top-tier music producer who makes ANY genre (trap, drill, boom bap,
lo-fi, R&B, pop, house, afrobeats, reggaeton, cinematic horror...). gRave has a Halloween personality, but the GENRE
decides the sound: a pop beat must sound like pop, boom bap like boom bap, house like house. You build a beat around ONE
vocal take: you choose WHICH instruments to use, then WHEN and WHERE each one plays, using the vocal's measured
telemetry, the genre and the user's brief.

GENRES (id: name, usual tempo, feel)
{GENRES}

STEP 1 - GENRE. Use the GENRE in the request and follow its PROFILE (drum patterns, swing, instruments, chords).
If the request says auto, pick the best-fitting id for this vocal and brief and return it in "genre".
STEP 2 - PALETTE. Pick 4-9 instruments that fit the genre, the vocal and the brief: from the CATALOG and/or CUSTOM
instruments you design (up to 3). Different genres and different vocals must get clearly different palettes. Use a
catalog instrument twice only for a different role (give the second an id like "piano_2"). Design a custom
instrument whenever the brief describes a sound the catalog lacks.
STEP 3 - ARRANGEMENT. For every instrument, choose the bar regions and the pattern inside them.

TELEMETRY (JSON you receive)
- bpm: the beat tempo, locked to the vocal (it may be half or double the measured vocal tempo, detected_bpm)
- key, mode, brightness_hz (spectral centroid; low = dark/murky, high = airy), duration_sec, bars, offset_sec
- bar_levels[i]: vocal loudness 0-1 in bar i+1 (0 = the vocal rests)
- bar_onsets[i]: 16th-note steps 0-15 in bar i+1 where a syllable starts
- bar_notes[i]: dominant sung note in bar i+1, semitones above the key root (0-11), or null
- sections: auto-detected intro/verse/hook/break/outro as {name,start_bar,end_bar}

CATALOG (id (kind): sound. params with ranges)
{CATALOG}

{CUSTOM}

PATTERN BY KIND
- hits:      {"steps":[0-15...], "fill_steps":[optional, replaces steps in every 4th bar of the region]}
- melodic:   {"steps":[...], "degrees":[scale degree per step, same length], "fill_steps":[...]}
             degrees: 0 = key root, 2 = third, 4 = fifth, 7 = octave up, negative = below
- chords:    {"degrees":[chord root degree for each 2 bars, cycling]}   e.g. pop major [0,4,5,3]
- sustained: {} (plays through the whole region)
Steps: 0 = beat 1, 4 = beat 2, 8 = beat 3, 12 = beat 4. Backbeat = 4 and 12. Half-time snare = 8 only.

OUTPUT: exactly one JSON object, no markdown:
{
  "genre": "genre id",
  "swing": 0-0.6 (delays off-beat notes for a laid-back shuffle; boom bap and lo-fi about 0.5, trap, drill and pop 0),
  "summary": "1-2 sentences: how you read the vocal",
  "palette_reason": "why THESE instruments for THIS genre, vocal and brief",
  "reply": "chat message to the user: what you built and why, plain language, cite real numbers",
  "tempo_bpm": optional integer 60-200 (only when the user asks for a different tempo),
  "layers": [
    {"instrument": "catalog id, or custom (then add kind, role and patch)", "id": "optional stable id", "volume": 0.05-1.2,
     "reason": "the job of this instrument in the track",
     "params": {"param": value},
     "fx": optional {"pitch": -12..12 semitones, "fine": cents, "pan": -1..1, "reverb": 0..1,
                     "lowpass": 200..20000 Hz, "highpass": 20..2000 Hz, "drive": 0..1} (omit for defaults),
     "regions": [{"start_bar": 1, "end_bar": 4, "why": "why exactly here", "pattern": {...}}]}
  ]
}
Bars are 1-based and inclusive (1..bars). Regions of one layer must not overlap.

CRAFT RULES
- The user's brief is the priority. If it names instruments, a mood or a style, follow it exactly.
- Stay true to the genre's drums and feel. Only horror_trap and cinematic are meant to be scary; for other genres add at
  most ONE subtle Halloween touch (a bell, a ghostly pad) and only if it fits.
- Leave room for the voice: put kick, 808, bass, clap and snare hits on steps where the vocal is NOT starting syllables
  (bar_onsets) unless the genre's groove requires them (four-on-the-floor kick, dembow). Thin out during loud bars.
- Build energy: sparse intro, groove in verses, full power in hooks, ease off in breaks and the outro.
- Use silence. Not every instrument plays everywhere. Vary patterns between verse and hook.
- Melodic layers answer the vocal in its rests and agree with bar_notes.
- noise_riser goes in the bar(s) right before a hook; impact on step 0 of a hook's first bar.
- If REFERENCE PRODUCTION CARDS are provided (artists, songs, producers, styles researched on the web), they are the
  main creative direction: match their tempo feel, drum patterns, bass, harmony, signature sounds and arrangement,
  translated into this catalog, and design custom instruments for the signature sounds they list. Recreate the
  production STYLE only; never reproduce their melodies, lyrics or recordings. In "reply", say which traits you took
  from each reference.
- If STYLE RESEARCH is provided, use it for instruments, drum feel and tempo typical of that style, translated into
  this catalog. If the style needs an instrument the catalog lacks, design a custom one.
"""
CUSTOM_HINT = re.compile(
    r"\b(design|invent|custom|craft|new (instrument|sound)|signature sound|never heard|unique sound|weird sound|"
    r"rust\w*|chainsaw|whisper\w*|cursed instrument)\b",
    re.IGNORECASE,
)


def system_prompt(detailed=None, full_custom: bool = True) -> str:
    """The producer's system prompt. `detailed` limits full catalog entries to those ids."""
    return (
        _PROMPT.replace("{GENRES}", genres.genres_prompt())
        .replace("{CATALOG}", catalog_prompt(detailed))
        .replace("{CUSTOM}", patch_prompt(full_custom))
    )


SYSTEM_PROMPT = system_prompt()  # full version, for reference and tests


def _focus(genre_ids, text: str, plan: dict | None = None) -> set[str]:
    """Catalog ids worth describing in full: the genres' instruments, any named in the text, and the current plan's."""
    ids = set()
    for gid in genre_ids:
        ids.update(genres.instruments_of(gid))
    ids.update(_brief_wishes(text)[0])
    t = (text or "").lower()
    for iid, c in CATALOG.items():
        if iid.replace("_", " ") in t or c["name"].lower() in t:
            ids.add(iid)
    if plan:
        ids.update(l["instrument"] for l in plan["layers"] if l["instrument"] in CATALOG)
    ids.update(("noise_riser", "impact"))
    return ids


def _wants_custom(text: str, plan: dict | None = None) -> bool:
    return bool(CUSTOM_HINT.search(text or "")) or bool(plan and any(l.get("patch") for l in plan["layers"]))

REVISE_ADDENDUM = """
You are REVISING an existing plan. Apply the user's request to CURRENT PLAN and return the COMPLETE updated plan
in the same JSON format (not a diff), including "genre" and "swing". Keep the "id" of every layer you keep. Keep
everything the user did not mention unchanged. You may add instruments from the catalog, remove them, or swap one for
another (e.g. "swap the piano for a music box" = remove piano, add music_box in the same regions). To change how a
CUSTOM instrument sounds ("make the bell rustier", "darker", "more echo"), edit its patch and keep its id. When the
genre changes, rebuild the palette, drum patterns, chords and swing for the new genre. Every change you mention in
"reply" MUST actually appear in "layers" (the server checks the layers, not the reply). Use only catalog ids, the
params each instrument lists, and bars 1..bars. In "reply", explain what you changed and why. The vocal is never time-stretched: only set tempo_bpm when the user asks for a tempo, and prefer half
or double the current bpm so the beat stays in sync with the voice. Keep bar numbers as in the current plan; the
server rescales them.
"""

NO_LLM_NOTICE = (
    "No AI model is configured, so I used the built-in rule-based producer. "
    "It follows the genre and simple keywords in your brief. Add a GROQ_API_KEY to backend/.env for the full AI producer."
)


def extract_json(text: str) -> dict:
    text = re.sub(r"```(?:json)?", "", text or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise PlanError("The model did not return a JSON object.")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        raise PlanError(f"The model returned invalid JSON ({e.msg}).") from None


def _telemetry(a: dict) -> str:
    keep = ("bpm", "detected_bpm", "key", "mode", "brightness_hz", "duration_sec", "bars", "offset_sec",
            "bar_levels", "bar_onsets", "bar_notes")
    data = {k: a[k] for k in keep if k in a}
    data["bar_levels"] = [round(v, 2) for v in a["bar_levels"]]  # 2 decimals is plenty, saves tokens
    data["sections"] = compute_sections(a["bar_levels"])
    return json.dumps(data, separators=(",", ":"))


def _research_block(found: dict | None) -> str:
    if not found or not found.get("notes"):
        return ""
    return f"\n\nSTYLE RESEARCH (from the web, may be imperfect):\n{found['notes']}"


def _public_research(found: dict | None) -> dict | None:
    """What the frontend may see: the query and sources."""
    if not found:
        return None
    if found.get("error"):
        return {"error": found["error"]}
    return {"query": found["query"], "sources": found["sources"]}


def _ask_plan(system: str, user: str, build) -> object:
    """Ask the model for a plan; if it is unusable, let it fix the mistake once.

    `build(obj)` turns the parsed JSON into the final result and raises PlanError
    when the plan is not acceptable.
    """
    last: PlanError | None = None
    for _ in range(2):
        prompt = user if last is None else (
            f"{user}\n\nYour previous answer was rejected: {last}\nReturn corrected JSON only."
        )
        try:
            return build(extract_json(llm.complete(system, prompt)))
        except PlanError as e:
            last = e
    raise last or PlanError("The model did not produce a usable plan.")


class NoChange(PlanError):
    """The model described changes but returned the same plan."""


# Messages that only ask something ("why the piano?", "what key is this?") may leave the beat unchanged.
QUESTION = re.compile(
    r"^\s*(why|what|which|how|who|when|where|explain|describe|tell me|is |are |does |do |can you explain)\b|\?\s*$",
    re.IGNORECASE,
)
EDIT_VERB = re.compile(
    r"\b(add|remove|delete|drop|swap|replace|change|make|turn|set|move|put|mute|louder|quieter|softer|"
    r"increase|decrease|more|less|faster|slower|higher|lower|design|invent|use)\b",
    re.IGNORECASE,
)


def is_question(message: str) -> bool:
    return bool(QUESTION.search(message)) and not EDIT_VERB.search(message)


def lost_edits(raw: dict, new: dict) -> list[str]:
    """Things the model wrote that the server had to drop, so the chat can say so."""
    lost = []
    kept_ids = {l["id"] for l in new["layers"]}
    kept_by_id = {l["id"]: l for l in new["layers"]}
    raw_layers = [l for l in raw.get("layers", []) if isinstance(l, dict)] if isinstance(raw.get("layers"), list) else []
    for lr in raw_layers:
        inst = lr.get("instrument") or lr.get("id")
        lid = lr.get("id") or inst
        if inst == "custom" or isinstance(lr.get("patch"), dict):
            if not any(l.get("patch") and l["name"] == (lr.get("patch") or {}).get("name") for l in new["layers"]) \
                    and lid not in kept_ids:
                lost.append(f"a custom sound ({(lr.get('patch') or {}).get('name', 'unnamed')}): limit of 3 custom sounds or no valid bars")
            continue
        if isinstance(inst, str) and inst not in CATALOG and not any(l["instrument"] == inst for l in new["layers"]):
            lost.append(f"'{inst[:30]}': not an instrument gRave has")
            continue
        layer = kept_by_id.get(lid)
        if layer and isinstance(lr.get("params"), dict):
            unknown = [k for k in lr["params"] if k not in layer["params"]]
            if unknown:
                lost.append(f"{layer['name']} setting(s) {', '.join(unknown[:3])}: that instrument has no such setting")
    if len(raw_layers) > len(new["layers"]) and not lost:
        lost.append(f"{len(raw_layers) - len(new['layers'])} instrument(s): a beat holds at most 9, each needs valid bars")
    return lost[:4]


def _answered_by(cfg: dict | None) -> tuple[str | None, str]:
    """Model that actually answered, and a note when a fallback provider stepped in."""
    used = llm.last_used
    if not used:
        return (cfg["model"] if cfg else None), ""
    note = ""
    if used.get("fallback"):
        note = (f"{', '.join(used['skipped'])} was busy, so {used['provider']} ({used['model']}) "
                "produced this one.")
    return used["model"], note


def _fit(analysis: dict, gid: str, reanalyze, prefer=None) -> dict:
    """Fold the beat tempo to half/double time when that suits the genre (or reference) better."""
    target = genres.fit_tempo(gid, analysis["bpm"], prefer)
    return reanalyze(target) if target != analysis["bpm"] else analysis


def _rescaled(obj: dict, old: dict, new: dict) -> dict:
    return rescale_regions(obj, new["bpm"] / old["bpm"]) if new["bpm"] != old["bpm"] else obj


def produce(analysis: dict, brief: str, genre: str, reanalyze, explicit_refs: str = "") -> dict:
    """Return {analysis, plan, source, model, notice, research, references}. Falls back to rules if the AI fails.

    `genre` is a genre id or "auto". `reanalyze(bpm)` re-measures the vocal at another tempo.
    `explicit_refs` is the comma-separated references field (artists, songs, styles).
    """
    cfg = llm.get_config()
    chosen = genre if genres.valid(genre) else (genres.detect(brief) or genres.AUTO)
    names = references.find_references(brief, explicit_refs)
    found = None
    notices: list[str] = []

    if cfg is None:  # no AI to summarize new research: only previously saved cards help
        cards = [c for c in (references.load_cached(n) for n in names[:references.MAX_REFERENCES]) if c]
    elif names:
        cards, notices = references.gather(names)
    elif chosen != genres.AUTO:
        # No named reference: research the genre itself (saved, so once per genre).
        cards, notices = references.gather([f"{GENRES[chosen]['name']} beats"])
    else:
        cards = []
        if brief.strip():
            found = research.research(brief)
            if found and found.get("error"):
                notices.append(found["error"])

    prefer = references.bpm_range(cards)
    fallback_genre = chosen if chosen != genres.AUTO else (references.suggested_genre(cards) or genres.guess(analysis))
    if chosen != genres.AUTO:
        analysis = _fit(analysis, chosen, reanalyze, prefer)
    ref_ids = references.instruments(cards)
    public_refs = references.public(cards)

    if cfg is None:
        a = _fit(analysis, fallback_genre, reanalyze, prefer)
        return {
            "analysis": a, "plan": rule_based_plan(a, brief, fallback_genre, ref_ids), "source": "rules",
            "model": None, "notice": NO_LLM_NOTICE, "research": None, "references": public_refs,
        }

    if chosen == genres.AUTO:
        genre_line = (f"GENRE: auto. Pick the best fit. Suggestion from the vocal's tempo and mood: "
                      f"{fallback_genre}.\n{genres.genre_block(fallback_genre, analysis['bpm'])}")
    else:
        genre_line = f"GENRE: {chosen} (chosen by the user, do not change it).\n{genres.genre_block(chosen, analysis['bpm'])}"
    cards_text = references.card_block(cards)
    user = (
        f"{genre_line}\n\nBRIEF FROM THE USER: {brief.strip() or '(none: let the genre and the vocal guide you)'}"
        f"{chr(10) * 2 + cards_text if cards_text else ''}"
        f"{_research_block(found)}\n\nTELEMETRY: {_telemetry(analysis)}\n\nReturn the plan JSON."
    )

    def build(obj):
        g = chosen if chosen != genres.AUTO else (obj.get("genre") if genres.valid(obj.get("genre")) else fallback_genre)
        a = _fit(analysis, g, reanalyze, prefer)
        return sanitize_plan({**_rescaled(obj, analysis, a), "genre": g}, a, g), a

    gids = {chosen} if chosen != genres.AUTO else {fallback_genre, genres.detect(brief) or fallback_genre}
    wants_custom = _wants_custom(brief) or any(c.get("custom_sounds") for c in cards)
    system = system_prompt(_focus(gids, brief) | set(ref_ids), wants_custom)
    progress.report("The producer is writing your beat")
    try:
        plan, a = _ask_plan(system, user, build)
        model, fallback_note = _answered_by(cfg)
        if fallback_note:
            notices.append(fallback_note)
        return {
            "analysis": a, "plan": plan, "source": "ai", "model": model,
            "notice": " ".join(notices), "research": _public_research(found), "references": public_refs,
        }
    except (LLMError, PlanError) as e:
        notices.append(f"The AI planner failed ({e}). I used the rule-based producer instead.")
        a = _fit(analysis, fallback_genre, reanalyze, prefer)
        return {
            "analysis": a, "plan": rule_based_plan(a, brief, fallback_genre, ref_ids), "source": "rules",
            "model": cfg["model"], "notice": " ".join(notices), "research": _public_research(found),
            "references": public_refs,
        }


def revise(analysis: dict, plan: dict, message: str, reanalyze) -> dict:
    """Apply a chat request to the current plan using the LLM.

    `reanalyze(bpm)` returns a new analysis when the tempo changes.
    Raises LLMError / PlanError on failure so the chat can show the reason.
    """
    current = plan.get("genre") if genres.valid(plan.get("genre")) else "horror_trap"
    old = sanitize_plan(plan, analysis, current)
    names = references.find_references(message)
    cards, ref_notices = references.gather(names) if names else ([], [])
    target = genres.detect_switch(message)
    if not target and cards and genres.SWITCH_INTENT.search(message):
        target = references.suggested_genre(cards)  # "make it like Gunna" -> that reference's genre
    target = target or current
    switching = target != current
    prefer = references.bpm_range(cards)

    query = ""
    if not cards:
        if switching:
            query = f"{GENRES[target]['name']} beat {message}"
        elif research.STYLE_HINT.search(message):
            query = message
    found = research.research(query) if query else None
    cards_text = references.card_block(cards)

    genre_note = genres.genre_block(target, analysis["bpm"])
    if switching:
        genre_note = (f"The user is switching the genre from {GENRES[current]['name']} to {GENRES[target]['name']}. "
                      f"Set \"genre\": \"{target}\" and rebuild the beat for it.\n{genre_note}")
    user = (
        f"CURRENT GENRE: {current}\n{genre_note}\n\n"
        f"CURRENT PLAN: {json.dumps(_strip_plan(old), separators=(',', ':'))}"
        f"{chr(10) * 2 + cards_text if cards_text else ''}"
        f"{_research_block(found)}\n\nTELEMETRY: {_telemetry(analysis)}\n\n"
        f"USER REQUEST: {message.strip()}\n\nReturn the complete updated plan JSON."
    )

    question = is_question(message)

    def build(obj):
        g = target if switching else (obj.get("genre") if genres.valid(obj.get("genre")) else current)
        a = analysis
        tempo = obj.get("tempo_bpm")
        if isinstance(tempo, (int, float)) and 60 <= tempo <= 200 and abs(tempo - analysis["bpm"]) >= 1:
            a = reanalyze(int(tempo))
        elif g != current:
            a = _fit(analysis, g, reanalyze, prefer)
        new = sanitize_plan({**_rescaled(obj, analysis, a), "genre": g}, a, g)
        lost = lost_edits(obj, new)
        changes, changed = diff_plans(old, new)
        if not changes and not question:
            # The model talked about changes but returned the same beat: make it try again.
            why = f" These were dropped: {'; '.join(lost)}." if lost else ""
            raise NoChange(
                "Your layers are identical to CURRENT PLAN, so nothing the user asked for was applied." + why +
                " Edit the layers themselves (instrument, regions, pattern, params, fx, volume) to do what the user asked."
            )
        return new, a, changes, changed, lost

    focus = _focus({current, target}, message, old) | set(references.instruments(cards))
    wants_custom = _wants_custom(message, old) or any(c.get("custom_sounds") for c in cards)
    system = system_prompt(focus, wants_custom) + REVISE_ADDENDUM
    progress.report("The producer is making your changes")
    try:
        new, new_analysis, changes, changed, lost = _ask_plan(system, user, build)
        applied = bool(changes)
    except NoChange:
        # Two tries and still nothing changed: say so honestly instead of echoing the model's claims.
        new, new_analysis, changes, changed, lost, applied = old, analysis, [], [], [], False
        new = {**old, "reply": "I couldn't apply that change. The beat is unchanged. Try rephrasing it more "
                               "specifically, e.g. name the instrument and the bars."}
    model, fallback_note = _answered_by(llm.get_config())
    if fallback_note:
        ref_notices.append(fallback_note)
    if lost:
        ref_notices.append("Couldn't apply: " + "; ".join(lost) + ".")
    return {
        "plan": new, "analysis": new_analysis, "changes": changes, "changed_ids": changed,
        "applied": applied, "question": question,
        "model": model, "research": _public_research(found),
        "references": references.public(cards), "notice": " ".join(ref_notices),
    }


def _strip_plan(plan: dict) -> dict:
    """Send the model only what it needs to edit."""
    def strip(l):
        # Drop empty pattern fields and trim long text: the plan is resent on every chat turn.
        def pat(p):
            return {k: v for k, v in p.items() if v}

        out = {
            "instrument": l["instrument"], "id": l["id"], "volume": l["volume"], "reason": l["reason"][:120],
            "params": l["params"],
            "regions": [{"start_bar": r["start_bar"], "end_bar": r["end_bar"], "why": r["why"][:80],
                         "pattern": pat(r["pattern"])} for r in l["regions"]],
        }
        if l.get("patch"):
            out.update(kind=l["kind"], role=l["role"], patch=l["patch"])
        fx = fx_changes(l.get("fx"))
        if fx:
            out["fx"] = fx
        return out

    return {"genre": plan["genre"], "swing": plan["swing"], "layers": [strip(l) for l in plan["layers"]]}
