// Backend client. There is deliberately no offline fallback: the beat must come
// from the backend (AI planner or its rule-based fallback), never a canned build.

const LOCAL = ['localhost', '127.0.0.1'].includes(globalThis.location?.hostname)
export const BACKEND_HINT = LOCAL
  ? 'Cannot reach the backend. In a terminal run: cd backend, then .\\.venv\\Scripts\\python.exe -m uvicorn main:app --port 8000'
  : 'The backend is waking up (free hosting sleeps when idle). Wait about a minute and try again.'

async function request(path, options) {
  let res
  try {
    res = await fetch(path, options)
  } catch {
    throw new Error(BACKEND_HINT)
  }
  if (!res.ok) {
    let detail = ''
    try {
      const body = await res.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* not JSON */
    }
    // A proxy gave up waiting (Vercel, or the Vite dev proxy): say so instead of "waking up".
    if (!detail && res.status === 504 && !LOCAL) {
      throw new Error('The request took too long and the connection was cut. Try again; it is usually faster the second time.')
    }
    // The Vite dev proxy answers 500/502/504 with no JSON when nothing listens on :8000.
    if (!detail && [500, 502, 503, 504].includes(res.status)) throw new Error(BACKEND_HINT)
    throw new Error(detail || `Request failed (${res.status})`)
  }
  return res
}

// ---- accounts (session lives in an HttpOnly cookie the browser sends automatically) ----
const postJson = (path, body) =>
  request(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) })

export async function getMe() {
  try {
    return (await (await request('/api/auth/me')).json()).user
  } catch {
    return null
  }
}

export async function signup(username, password) {
  return (await (await postJson('/api/auth/signup', { username, password })).json()).user
}

export async function login(username, password) {
  return (await (await postJson('/api/auth/login', { username, password })).json()).user
}

export async function logout() {
  await postJson('/api/auth/logout')
}

// ---- sound library ----
export async function getPresets() {
  return (await request('/api/presets')).json()
}

export async function savePreset(preset) {
  return (
    await request('/api/presets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(preset),
    })
  ).json()
}

export async function deletePreset(id) {
  return (await request(`/api/presets/${encodeURIComponent(id)}`, { method: 'DELETE' })).json()
}

export async function getStatus() {
  try {
    return await (await request('/api/status')).json()
  } catch {
    return null
  }
}

// The instrument catalog (names, kinds, param ranges) for the Inspector.
export async function getInstruments() {
  try {
    return await (await request('/api/instruments')).json()
  } catch {
    return null
  }
}

// Knob ranges for editing AI-designed custom instruments.
export async function getPatchSpec() {
  try {
    return await (await request('/api/patch-spec')).json()
  } catch {
    return null
  }
}

export async function getGenres() {
  try {
    return await (await request('/api/genres')).json()
  } catch {
    return null
  }
}

export async function produce(wavBlob, brief, genre, references, onStage) {
  const form = new FormData()
  form.append('file', wavBlob, 'vocal.wav')
  form.append('brief', brief ?? '')
  form.append('genre', genre || 'auto')
  form.append('references', references ?? '')
  // If the backend restarts mid-job (a deploy going live, or a memory restart on free
  // hosting), the job is lost. Start it again once, automatically.
  for (let attempt = 0; ; attempt++) {
    onStage?.(attempt ? 'The backend restarted, starting your beat again' : 'Uploading your vocal')
    const { job_id: jobId } = await (await request('/api/produce', { method: 'POST', body: form })).json()
    try {
      return await waitForJob(jobId, onStage)
    } catch (e) {
      if (attempt > 0 || !/expired|restarted/i.test(e.message)) throw e
    }
  }
}

export async function revise(sessionId, plan, message, onStage) {
  const { job_id: jobId } = await (await postJson('/api/revise', { session_id: sessionId, plan, message })).json()
  return waitForJob(jobId, onStage)
}

// Slow work runs as a backend job; poll until it finishes so no single request is long
// enough for a hosting proxy to cut it off.
const MAX_WAIT_MS = 5 * 60 * 1000
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function waitForJob(jobId, onStage) {
  const started = Date.now()
  let misses = 0
  while (Date.now() - started < MAX_WAIT_MS) {
    // Poll quickly at first (cached references finish in seconds), then back off.
    await sleep(Date.now() - started < 10000 ? 800 : 2000)
    let job
    try {
      job = await (await request(`/api/jobs/${encodeURIComponent(jobId)}`)).json()
      misses = 0
    } catch (e) {
      if (/expired|restarted/i.test(e.message) || ++misses >= 5) throw e
      continue // one flaky poll is fine; keep waiting
    }
    if (job.status === 'pending' && job.stage) onStage?.(`${job.stage}… (${job.elapsed}s)`)
    if (job.status === 'done') return job.result
    if (job.status === 'error') {
      throw new Error(typeof job.detail === 'string' ? job.detail : `Request failed (${job.code})`)
    }
  }
  throw new Error('The producer is taking unusually long. Try again in a minute.')
}

export async function curse(wavBlob, settings) {
  const form = new FormData()
  form.append('file', wavBlob, 'vocal.wav')
  form.append('settings', JSON.stringify(settings))
  return (await request('/api/curse', { method: 'POST', body: form })).blob()
}
