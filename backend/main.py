"""FastAPI app for the gRave frontend. Run from backend/: uvicorn main:app --port 8000"""
import atexit
import json
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from grave import auth, db, genres, llm, presets, producer_ai, progress, research
from grave.analysis import analyze_vocal
from grave.audio_io import ALLOWED_SUFFIXES
from grave.instruments import catalog_spec
from grave.patch import patch_spec
from grave.fx import curse_vocal
from grave.llm import LLMError
from grave.plan_schema import PlanError

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_SESSIONS = 8

app = FastAPI(title="gRave", description="Haunted AI audio studio backend")


@app.on_event("startup")
def _warm_up_analysis():
    """Compile the audio analysis in the background right after boot (or waking from sleep)."""
    from grave.analysis import warm_up

    def run():
        started = time.time()
        try:
            warm_up()
            progress.log.warning("analysis warm-up done in %.1fs", time.time() - started)
        except Exception as e:  # never block startup
            progress.log.warning("analysis warm-up skipped: %s", e)

    threading.Thread(target=run, daemon=True).start()

# Uploaded vocals live in a temp folder so chat revisions can re-analyze them.
SESSION_ROOT = Path(tempfile.mkdtemp(prefix="grave_"))
atexit.register(shutil.rmtree, SESSION_ROOT, ignore_errors=True)
SESSIONS: "OrderedDict[str, dict]" = OrderedDict()


def _remember(session_id: str, path: Path, analysis: dict) -> None:
    SESSIONS[session_id] = {"path": path, "analysis": analysis}
    while len(SESSIONS) > MAX_SESSIONS:
        _, old = SESSIONS.popitem(last=False)
        shutil.rmtree(old["path"].parent, ignore_errors=True)


class CurseSettings(BaseModel):
    pitch_semitones: float = Field(-3.0, ge=-12, le=12)
    formant_warp: float = Field(-30.0, ge=-100, le=100)
    reverb_mix: float = Field(0.4, ge=0, le=1)
    grit: float = Field(0.0, ge=0, le=1)


class ReviseBody(BaseModel):
    session_id: str
    plan: dict  # includes "bpm" so undo/redo can re-sync the backend's analysis
    message: str = Field(min_length=1, max_length=1000)


async def _save_upload(file: UploadFile, folder: Path) -> Path:
    # Never trust the client filename: keep only a vetted suffix.
    suffix = Path(file.filename or "").suffix.lower() or ".wav"
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(415, f"Unsupported audio type '{suffix}'. Use WAV, MP3, FLAC or OGG.")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"vocal{suffix}"
    size = 0
    with dest.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "File too large (25 MB max).")
            out.write(chunk)
    return dest


@app.get("/api/health")
def health():
    return {"status": "alive", "haunted": True}


@app.get("/api/status")
def status():
    return {"ai": llm.describe(), "research": {"configured": research.configured()},
            "library": {"storage": presets.storage_name()}}


@app.get("/api/instruments")
def instruments():
    return catalog_spec()


@app.get("/api/patch-spec")
def get_patch_spec():
    return patch_spec()


@app.get("/api/genres")
def get_genres():
    return genres.genre_spec()


# ---- accounts ----------------------------------------------------------------------

class Credentials(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


def current_user(request: Request) -> dict | None:
    return auth.read_token(request.cookies.get(auth.COOKIE))


def require_user(request: Request) -> dict:
    user = current_user(request)
    if not user:
        raise HTTPException(401, "Log in to use your library.")
    return user


def _start_session(response: Response, request: Request, user: dict) -> dict:
    response.set_cookie(
        auth.COOKIE, auth.make_token(user), max_age=auth.SESSION_DAYS * 86400, httponly=True,
        samesite="lax", secure=request.url.scheme == "https", path="/",
    )
    return {"user": {"username": user["username"]}}


def _auth_call(fn):
    try:
        return fn()
    except auth.AuthError as e:
        raise HTTPException(e.status, str(e)) from None
    except db.StoreError as e:
        raise HTTPException(e.status, str(e)) from None


@app.get("/api/auth/me")
def me(request: Request):
    user = current_user(request)
    return {"user": {"username": user["username"]} if user else None}


@app.post("/api/auth/signup")
def signup(body: Credentials, request: Request, response: Response):
    user = _auth_call(lambda: auth.signup(body.username, body.password))
    return _start_session(response, request, user)


@app.post("/api/auth/login")
def login(body: Credentials, request: Request, response: Response):
    client = request.client.host if request.client else ""
    user = _auth_call(lambda: auth.login(body.username, body.password, client))
    return _start_session(response, request, user)


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(auth.COOKIE, path="/")
    return {"user": None}


# ---- sound library ---------------------------------------------------------------

@app.get("/api/presets")
def list_presets(request: Request):
    """Built-in presets for everyone; saved presets for the signed-in account only."""
    user = current_user(request)
    error, mine = "", []
    if user:
        try:
            mine = presets.user_presets(user["id"])
        except presets.PresetError as e:
            error = str(e)
    return {
        "builtin": presets.builtin_presets(), "user": mine, "storage": presets.storage_name(),
        "signed_in": bool(user), "error": error,
    }


@app.post("/api/presets")
def save_preset(request: Request, body: dict = Body(...)):
    user = require_user(request)
    try:
        return presets.create_preset(body, user["id"])
    except presets.PresetError as e:
        raise HTTPException(e.status, str(e)) from e


@app.delete("/api/presets/{preset_id}")
def remove_preset(preset_id: str, request: Request):
    user = require_user(request)
    try:
        presets.delete_preset(preset_id, user["id"])
    except presets.PresetError as e:
        raise HTTPException(e.status, str(e)) from e
    return {"ok": True}


@app.post("/api/analyze")
async def analyze(file: UploadFile = File(...), bpm: float | None = Form(None)):
    with tempfile.TemporaryDirectory() as tmp:
        path = await _save_upload(file, Path(tmp))
        try:
            return await run_in_threadpool(analyze_vocal, str(path), bpm)
        except Exception as e:
            raise HTTPException(422, f"Could not analyze that audio: {e}") from e


# ---- background jobs -----------------------------------------------------------------
# Producing a beat can take a minute (analysis + LLM + web research). Hosting proxies
# (e.g. Vercel in front of Render) cut long requests off, so slow work runs in a thread:
# the POST returns a job id at once and the browser polls GET /api/jobs/{id}.

JOBS: dict[str, dict] = {}
JOB_TTL = 15 * 60  # seconds a finished job is kept
_jobs_lock = threading.Lock()


def _start_job(work) -> dict:
    """Run `work()` in a thread. Its return value is the result; HTTPException becomes an error."""
    job_id = uuid.uuid4().hex
    now = time.time()
    with _jobs_lock:
        for jid in [j for j, v in JOBS.items() if now - v["created"] > JOB_TTL]:
            JOBS.pop(jid, None)
        JOBS[job_id] = {"status": "pending", "created": now}

    def set_stage(stage: str):
        with _jobs_lock:
            if job_id in JOBS:
                JOBS[job_id]["stage"] = stage

    def run():
        progress.bind(set_stage)
        try:
            outcome = {"status": "done", "result": work()}
        except HTTPException as e:
            outcome = {"status": "error", "code": e.status_code, "detail": e.detail}
        except Exception as e:  # never leave a job pending forever
            outcome = {"status": "error", "code": 500, "detail": f"Something went wrong: {type(e).__name__}"}
        finally:
            progress.finish()
        with _jobs_lock:
            JOBS[job_id].update(outcome)

    threading.Thread(target=run, daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, "That job expired or the backend restarted. Try again.")
    if job["status"] == "pending":
        return {"status": "pending", "elapsed": round(time.time() - job["created"]), "stage": job.get("stage", "")}
    if job["status"] == "error":
        return {"status": "error", "code": job["code"], "detail": job["detail"]}
    return {"status": "done", "result": job["result"]}


@app.post("/api/produce", status_code=202)
async def produce(
    file: UploadFile = File(...),
    brief: str = Form(""),
    genre: str = Form(genres.AUTO),
    references: str = Form(""),
    bpm: float | None = Form(None),
):
    """Save the vocal, then analyze it and plan the beat in a background job."""
    if genre != genres.AUTO and not genres.valid(genre):
        raise HTTPException(422, f"Unknown genre '{genre[:40]}'.")
    session_id = uuid.uuid4().hex
    folder = SESSION_ROOT / session_id
    try:
        path = await _save_upload(file, folder)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    brief, references = brief[:1000], references[:300]

    def work():
        try:
            try:
                progress.report("Listening to your vocal")
                analysis = analyze_vocal(str(path), bpm)
            except Exception as e:
                raise HTTPException(422, f"Could not analyze that audio: {e}") from e

            def reanalyze(new_bpm: int) -> dict:  # half/double time for the genre
                return analyze_vocal(str(path), new_bpm)

            result = producer_ai.produce(analysis, brief, genre, reanalyze, references)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        _remember(session_id, path, result["analysis"])
        return {"session_id": session_id, **result}

    return _start_job(work)


@app.post("/api/revise", status_code=202)
def revise(body: ReviseBody):
    """Apply a chat request to the current plan using the AI producer (background job)."""
    session = SESSIONS.get(body.session_id)
    if session is None:
        raise HTTPException(404, "That session expired (the backend restarted). Re-add your vocal.")

    def reanalyze(bpm: int) -> dict:
        fresh = analyze_vocal(str(session["path"]), bpm)
        session["analysis"] = fresh
        return fresh

    def work():
        progress.report("Reading your request")
        try:
            client_bpm = body.plan.get("bpm")
            if isinstance(client_bpm, (int, float)) and 60 <= client_bpm <= 200 and int(client_bpm) != session["analysis"]["bpm"]:
                reanalyze(int(client_bpm))  # the UI is at a different tempo (e.g. after undo)
            return producer_ai.revise(session["analysis"], body.plan, body.message, reanalyze)
        except LLMError as e:
            raise HTTPException(503, str(e)) from e
        except PlanError as e:
            raise HTTPException(502, f"The AI answered, but not with a usable plan: {e}") from e

    return _start_job(work)


@app.post("/api/curse")
async def curse(file: UploadFile = File(...), settings: str = Form("{}")):
    try:
        cfg = CurseSettings(**json.loads(settings))
    except (ValueError, TypeError) as e:
        raise HTTPException(422, f"Bad settings: {e}") from e

    tmp = Path(tempfile.mkdtemp())
    try:
        path = await _save_upload(file, tmp)
        out = tmp / "cursed.wav"
        await run_in_threadpool(curse_vocal, str(path), str(out), **cfg.model_dump())
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return FileResponse(
        out, media_type="audio/wav", filename="cursed.wav",
        background=BackgroundTask(shutil.rmtree, tmp, ignore_errors=True),
    )
