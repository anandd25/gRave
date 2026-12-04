import { useEffect, useMemo, useRef, useState } from 'react'
import {
  curse, deletePreset, getGenres, getInstruments, getMe, getPatchSpec, getPresets, getStatus, logout, produce, revise,
  savePreset,
} from './lib/api'
import { audioBufferToStereoWav, audioBufferToWav, downloadBlob, resampleMono } from './lib/audio'
import {
  addBlockedReason, addRegion, applyPresetToLayer, arrToPlan, duplicateBlockedReason, duplicateLayer, layerFromPreset,
  moveLayer, planToArr, presetFromLayer, regionsText,
} from './lib/plan'
import { renderLayer } from './lib/synth'
import { useEngine } from './hooks/useEngine'
import Transport from './components/Transport'
import VocalIntake from './components/VocalIntake'
import ArrangementView from './components/ArrangementView'
import Inspector from './components/Inspector'
import AnalysisPanel from './components/AnalysisPanel'
import ChatPanel from './components/ChatPanel'
import CursePanel from './components/CursePanel'
import TrickOrTreat from './components/TrickOrTreat'
import Library from './components/Library'
import AuthDialog from './components/AuthDialog'
import { AmbientLayer, GraveyardFooter, Pumpkin, Ghost } from './components/Decor'

const INITIAL_VOCAL_MIX = { volume: 1, mute: false, solo: false, reverb: 0.25 }
const INITIAL_CURSE = { pitch_semitones: -3, formant_warp: -30, reverb_mix: 0.4, grit: 0 }

export default function App() {
  const [arr, setArr] = useState(null)
  const [analysis, setAnalysis] = useState(null)
  const [sessionId, setSessionId] = useState(null)
  const [source, setSource] = useState(null)
  const [model, setModel] = useState(null)
  const [ai, setAi] = useState(undefined) // undefined = checking, null = backend offline
  const [webResearch, setWebResearch] = useState(false)
  const [catalog, setCatalog] = useState(null)
  const [patchSpec, setPatchSpec] = useState(null)
  const [genres, setGenres] = useState(null)
  const [genre, setGenre] = useState('auto')
  const [refs, setRefs] = useState('')
  const [libraryOpen, setLibraryOpen] = useState(false)
  const [library, setLibrary] = useState(null)
  const [libraryLoading, setLibraryLoading] = useState(false)
  const [user, setUser] = useState(null)
  const [auth, setAuth] = useState({ open: false, reason: '' })
  const [vocalMix, setVocalMix] = useState(INITIAL_VOCAL_MIX)
  const [vocalName, setVocalName] = useState('')
  const [brief, setBrief] = useState('')
  const [selectedId, setSelectedId] = useState(null)
  const [changedIds, setChangedIds] = useState([])
  const [messages, setMessages] = useState([])
  const [history, setHistory] = useState([])
  const [stage, setStage] = useState('idle') // idle | listening | thinking
  const [chatBusy, setChatBusy] = useState(false)
  const [jobStage, setJobStage] = useState('') // live step from the backend, e.g. "Researching Gunna… (12s)"
  const [rendering, setRendering] = useState(false)
  const [error, setError] = useState('')
  const [curseSettings, setCurseSettings] = useState(INITIAL_CURSE)
  const [curseBusy, setCurseBusy] = useState(false)
  const [cursed, setCursed] = useState(false)
  const [curseStatus, setCurseStatus] = useState('')
  const [exporting, setExporting] = useState(false)

  const wavRef = useRef(null) // the clean vocal as full-quality WAV (playback, curse FX)
  const analysisWavRef = useRef(null) // smaller 22.05 kHz mono copy, uploaded for analysis
  const sigRef = useRef({})
  const renderingRef = useRef(false) // true from an edit until its sounds are rebuilt (covers the debounce)

  const mix = useMemo(
    () => ({ vocal: vocalMix, ...Object.fromEntries((arr?.layers ?? []).map((l) => [l.id, l])) }),
    [vocalMix, arr],
  )
  const engine = useEngine(mix, vocalMix.reverb)
  const engineRef = useRef(engine)
  engineRef.current = engine

  useEffect(() => {
    getStatus().then((s) => {
      setAi(s ? s.ai : null)
      setWebResearch(!!s?.research?.configured)
    })
    getInstruments().then(setCatalog)
    getPatchSpec().then(setPatchSpec)
    getGenres().then(setGenres)
    getMe().then(setUser)
  }, [])

  // Render only the instruments whose plan changed, then restart playback if it was running.
  useEffect(() => {
    if (!arr) return undefined
    let cancelled = false
    renderingRef.current = true
    const timer = setTimeout(async () => {
      const info = { bpm: arr.bpm, key: arr.key, bars: arr.bars, offset: arr.offset, swing: arr.swing }
      const live = new Set(arr.layers.map((l) => l.id))
      for (const id of Object.keys(sigRef.current)) {
        if (!live.has(id)) {
          engineRef.current.removeBuffer(id)
          delete sigRef.current[id]
        }
      }
      let rendered = false
      for (const layer of arr.layers) {
        const { pitch, fine, lowpass, highpass, drive } = layer.fx ?? {} // pan/reverb are live, no re-render
        const sig = JSON.stringify([layer.engine, layer.kind, layer.regions, layer.params, layer.patch,
          [pitch, fine, lowpass, highpass, drive], info])
        if (sigRef.current[layer.id] === sig) continue
        sigRef.current[layer.id] = sig
        setRendering(true)
        const buffer = await renderLayer(layer, info)
        if (cancelled) {
          delete sigRef.current[layer.id]
          return
        }
        engineRef.current.setBuffer(layer.id, buffer)
        rendered = true
      }
      setRendering(false)
      renderingRef.current = false
      if (rendered && engineRef.current.playing) engineRef.current.play()
    }, 250)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [arr])

  const say = (msg) => setMessages((m) => [...m, msg])

  async function runProduce(wav, briefText) {
    setStage('thinking')
    let res
    try {
      res = await produce(wav, briefText, genre, refs, setJobStage)
    } finally {
      setJobStage('')
    }
    const next = planToArr(res.plan, res.analysis)
    setAnalysis(res.analysis)
    setSessionId(res.session_id)
    setSource(res.source)
    setModel(res.model)
    setArr(next)
    setHistory([])
    setSelectedId(null)
    setChangedIds(next.layers.map((l) => l.id))
    const a = res.analysis
    const msgs = [
      {
        role: 'ai',
        text: [
          `I listened: your vocal moves at about ${a.detected_bpm ?? a.bpm} BPM in ${a.key}, brightness near ${a.brightness_hz} Hz.`,
          `Genre: ${res.plan.genre_name}, beat at ${a.bpm} BPM`
            + (a.detected_bpm && a.detected_bpm !== a.bpm ? ` (${a.bpm > a.detected_bpm ? 'double' : 'half'} time, still locked to your voice)` : '')
            + `, ${a.bars} bars.`,
          res.plan.summary,
        ].filter(Boolean).join(' '),
      },
      {
        role: 'ai',
        text: [res.plan.palette_reason, res.plan.reply || 'Here is what I placed and why:'].filter(Boolean).join(' '),
        changes: next.layers.map((l) => `${l.name} at ${regionsText(l.regions)}. ${l.reason}`),
        sources: res.research?.sources,
        references: res.references,
      },
    ]
    if (res.notice) msgs.push({ role: 'ai', error: res.source === 'rules' && !!res.model, text: res.notice })
    msgs.push({ role: 'ai', text: 'Press Raise to hear it. Click any block to see why it is there, or tell me what to change.' })
    setMessages(msgs)
  }

  async function handleVocal(blob, name) {
    setError('')
    engine.stop()
    setStage('listening')
    try {
      const buffer = await engine.loadVocal(blob)
      wavRef.current = audioBufferToWav(buffer)
      analysisWavRef.current = audioBufferToWav(await resampleMono(buffer))
      setVocalName(name)
      setCursed(false)
      setCurseStatus('')
      await runProduce(analysisWavRef.current, brief)
    } catch (e) {
      setError(e.message || 'Could not read that audio. Try a WAV or MP3.')
    } finally {
      setStage('idle')
    }
  }

  async function handleReproduce() {
    if (!analysisWavRef.current) return
    setError('')
    engine.stop()
    try {
      await runProduce(analysisWavRef.current, brief)
    } catch (e) {
      setError(e.message)
    } finally {
      setStage('idle')
    }
  }

  async function handleCommand(text) {
    if (!arr || !sessionId) return
    if (/^\s*(undo|revert|go back)\b/i.test(text)) return undo()
    say({ role: 'user', text })
    setChatBusy(true)
    try {
      const res = await revise(sessionId, { ...arrToPlan(arr), bpm: arr.bpm }, text, setJobStage)
        .finally(() => setJobStage(''))
      const changed = res.changes.length > 0
      if (changed) {
        setHistory((h) => [...h.slice(-19), { arr, analysis, vocalMix }])
        setArr(planToArr(res.plan, res.analysis, arr))
        setAnalysis(res.analysis)
      }
      setChangedIds(res.changed_ids)
      // The list below the message is computed from the real beat, so it is the source of truth.
      say({
        role: 'ai',
        error: !changed && !res.question,
        text: changed || res.question
          ? (res.plan.reply || 'Done.')
          : (res.plan.reply || "I couldn't apply that change. The beat is unchanged."),
        changesTitle: changed ? 'What actually changed:' : '',
        changes: res.changes,
        sources: res.research?.sources,
        references: res.references,
      })
      if (res.research?.error) say({ role: 'ai', error: true, text: res.research.error })
      if (res.notice) say({ role: 'ai', error: true, text: res.notice })
    } catch (e) {
      say({ role: 'ai', error: true, text: e.message })
    } finally {
      setChatBusy(false)
    }
  }

  function undo() {
    const prev = history[history.length - 1]
    if (!prev) return say({ role: 'ai', text: 'Nothing to undo yet.' })
    setHistory((h) => h.slice(0, -1))
    setArr(prev.arr)
    setAnalysis(prev.analysis)
    setVocalMix(prev.vocalMix)
    setChangedIds([])
    say({ role: 'ai', text: 'Undid the last change.' })
  }

  const updateLayer = (id, fn) => setArr((a) => ({ ...a, layers: a.layers.map((l) => (l.id === id ? fn(l) : l)) }))

  // ---- row tools (all undoable) ----
  const remember = () => setHistory((h) => [...h.slice(-19), { arr, analysis, vocalMix }])

  function moveRow(id, delta) {
    remember()
    setArr((a) => ({ ...a, layers: moveLayer(a.layers, id, delta) }))
  }

  function duplicateRow(id) {
    const layer = arr.layers.find((l) => l.id === id)
    const blocked = duplicateBlockedReason(arr, layer)
    if (blocked) return say({ role: 'ai', error: true, text: blocked })
    const copy = duplicateLayer(layer, arr)
    remember()
    setArr((a) => {
      const i = a.layers.findIndex((l) => l.id === id)
      return { ...a, layers: [...a.layers.slice(0, i + 1), copy, ...a.layers.slice(i + 1)] }
    })
    setSelectedId(copy.id)
    setChangedIds([copy.id])
  }

  function addBlock(id, atBar) {
    const layer = arr.layers.find((l) => l.id === id)
    const regions = addRegion(layer, arr, atBar)
    if (!regions) return
    remember()
    updateLayer(id, (l) => ({ ...l, regions }))
    setSelectedId(id)
    setChangedIds([id])
  }

  function removeBlock(id, index) {
    remember()
    updateLayer(id, (l) => ({ ...l, regions: l.regions.filter((_, i) => i !== index) }))
    setChangedIds([id])
  }

  // Slide or resize one block on the timeline (undoable). Only that instrument re-renders.
  function updateRegion(id, index, patch) {
    setHistory((h) => [...h.slice(-19), { arr, analysis, vocalMix }])
    updateLayer(id, (l) => ({ ...l, regions: l.regions.map((r, i) => (i === index ? { ...r, ...patch } : r)) }))
    setChangedIds([id])
  }

  // ---- accounts ----
  const askLogin = (reason = '') => setAuth({ open: true, reason })

  function onSignedIn(u) {
    setUser(u)
    setAuth({ open: false, reason: '' })
    if (libraryOpen || library) loadLibrary() // show this account's presets
  }

  async function onLogout() {
    try {
      await logout()
    } finally {
      setUser(null)
      setLibrary((l) => (l ? { ...l, user: [], signed_in: false } : l))
    }
  }

  // ---- sound library ----
  async function loadLibrary() {
    setLibraryLoading(true)
    try {
      setLibrary(await getPresets())
    } catch (e) {
      setLibrary((l) => ({ builtin: l?.builtin ?? [], user: l?.user ?? [], storage: l?.storage, error: e.message }))
    } finally {
      setLibraryLoading(false)
    }
  }

  function openLibrary() {
    setLibraryOpen(true)
    loadLibrary()
  }

  // Short audition: two bars of the preset in the beat's key and tempo (or 120 BPM, A minor).
  async function previewPreset(preset) {
    const info = arr
      ? { bpm: arr.bpm, key: arr.key, bars: 2, offset: 0, swing: arr.swing }
      : { bpm: 120, key: { pc: 9, mode: 'minor' }, bars: 2, offset: 0, swing: 0 }
    const layer = layerFromPreset(preset, { layers: [], bars: 2, key: info.key }, catalog)
    engine.preview(await renderLayer(layer, info))
  }

  function addPreset(preset) {
    if (!arr) return
    const blocked = addBlockedReason(arr, preset)
    if (blocked) return say({ role: 'ai', error: true, text: blocked })
    const layer = layerFromPreset(preset, arr, catalog)
    setHistory((h) => [...h.slice(-19), { arr, analysis, vocalMix }])
    setArr((a) => ({ ...a, layers: [...a.layers, layer] }))
    setSelectedId(layer.id)
    setChangedIds([layer.id])
    say({ role: 'ai', text: `Added ${layer.name} from the library across the whole song. Drag its block to place it, or edit its pattern in the Inspector.` })
  }

  function applyPreset(preset) {
    const layer = arr?.layers.find((l) => l.id === selectedId)
    if (!layer) return
    const next = applyPresetToLayer(preset, layer, arr, catalog)
    setHistory((h) => [...h.slice(-19), { arr, analysis, vocalMix }])
    setArr((a) => ({ ...a, layers: a.layers.map((l) => (l.id === layer.id ? next : l)) }))
    setSelectedId(next.id)
    setChangedIds([next.id])
    say({ role: 'ai', text: `${layer.name} now uses the ${preset.name} sound. Its parts and mix stayed the same.` })
  }

  async function savePresetFromLayer(layer, name, description) {
    let saved
    try {
      saved = await savePreset(presetFromLayer(layer, name, description))
    } catch (e) {
      if (/log in/i.test(e.message)) { // session expired
        setUser(null)
        askLogin('Your session ended. Log in again to save.')
      }
      throw e
    }
    setLibrary((l) => (l ? { ...l, user: [saved, ...(l.user ?? [])], error: '' } : l))
    return saved
  }

  async function removePreset(preset) {
    if (!window.confirm(`Delete "${preset.name}" from your library?`)) return
    try {
      await deletePreset(preset.id)
      setLibrary((l) => ({ ...l, user: l.user.filter((p) => p.id !== preset.id), error: '' }))
    } catch (e) {
      setLibrary((l) => ({ ...l, error: e.message }))
    }
  }

  function removeLayer(id) {
    setHistory((h) => [...h.slice(-19), { arr, analysis, vocalMix }])
    setArr((a) => ({ ...a, layers: a.layers.filter((l) => l.id !== id) }))
    setSelectedId(null)
  }

  async function handleCurse() {
    setCurseBusy(true)
    setCurseStatus('')
    try {
      await engine.loadVocal(await curse(wavRef.current, curseSettings))
      setCursed(true)
      setCurseStatus('Vocal cursed. Press Raise to hear it.')
    } catch (e) {
      setCurseStatus(e.message)
    } finally {
      setCurseBusy(false)
    }
  }

  // ---- export ----
  async function handleExport(include) {
    if (!arr) return
    setExporting(true)
    try {
      // Sounds re-render ~250 ms after an edit; wait so the file matches what's on screen.
      for (let i = 0; i < 40 && renderingRef.current; i++) await new Promise((r) => setTimeout(r, 250))
      const buffer = await engine.renderMix(include)
      const slug = (s) => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
      const part = { all: 'mix', beat: 'beat', vocal: 'vocal' }[include]
      const name = ['grave', slug(arr.genreName), `${arr.bpm}bpm`, slug(arr.keyLabel), part].filter(Boolean).join('_')
      downloadBlob(audioBufferToStereoWav(buffer), `${name}.wav`)
      say({ role: 'ai', text: `Exported ${name}.wav (${Math.round(buffer.duration)}s, stereo, 44.1 kHz).` })
    } catch (e) {
      say({ role: 'ai', error: true, text: `Export failed: ${e.message}` })
    } finally {
      setExporting(false)
    }
  }

  async function handleRestore() {
    await engine.loadVocal(wavRef.current)
    setCursed(false)
    setCurseStatus('Original vocal restored.')
  }

  const progress = engine.duration ? engine.time / engine.duration : 0
  const busyMsg = jobStage
    || (stage === 'listening' ? 'Listening to your vocal…'
      : stage === 'thinking' ? 'Planning your beat…'
        : rendering ? 'Building the sounds…' : '')
  const aiLabel =
    ai === undefined ? 'Checking backend…'
      : ai === null ? 'Backend offline'
        : ai.configured ? `AI: ${ai.model}` : 'AI not configured (rule-based)'

  return (
    <>
      <AmbientLayer />
      <Library
        open={libraryOpen}
        onOpen={openLibrary}
        onClose={() => setLibraryOpen(false)}
        library={library}
        loading={libraryLoading}
        arr={arr}
        selected={arr?.layers.find((l) => l.id === selectedId) ?? null}
        onPreview={previewPreset}
        onAdd={addPreset}
        onApply={applyPreset}
        onDelete={removePreset}
        onRefresh={loadLibrary}
        user={user}
        onLogin={() => askLogin('Log in to save your own sounds.')}
      />
      <AuthDialog
        open={auth.open}
        reason={auth.reason}
        onClose={() => setAuth({ open: false, reason: '' })}
        onSignedIn={onSignedIn}
      />
      <div className="relative z-10 mx-auto flex min-h-full max-w-7xl flex-col gap-4 p-4">
        <header className="flex items-end justify-between">
          <div className="flex items-end gap-3">
            <Pumpkin className="bob h-14 w-14" />
            <div>
              <h1 className="flicker font-display text-5xl tracking-wide text-ecto glow-ecto">gRave</h1>
              <p className="text-xs uppercase tracking-[0.3em] text-bone/50">The Haunted AI Audio Studio</p>
            </div>
            <Ghost className="bob h-10 w-10" />
          </div>
          <div className="text-right text-xs">
            <div className="mb-1 flex items-center justify-end gap-2">
              {user ? (
                <>
                  <span className="text-bone/70">👻 {user.username}</span>
                  <button type="button" onClick={onLogout}
                    className="rounded border border-spirit/40 px-2 py-0.5 text-bone/70 hover:border-spirit focus-visible:outline-2 focus-visible:outline-ecto">
                    Log out
                  </button>
                </>
              ) : (
                <button type="button" onClick={() => askLogin()}
                  className="rounded border border-spirit px-2 py-0.5 font-bold text-spirit hover:bg-spirit/10 focus-visible:outline-2 focus-visible:outline-ecto">
                  Log in / Sign up
                </button>
              )}
            </div>
            <p className="text-spirit">Kiroween '26</p>
            <p className={ai?.configured ? 'text-ecto' : 'text-orange-400'} role="status">{aiLabel}</p>
            {ai && <p className={webResearch ? 'text-ecto/80' : 'text-bone/40'}>{webResearch ? 'Web research: on (Tavily)' : 'Web research: off'}</p>}
          </div>
        </header>

        <Transport
          playing={engine.playing}
          time={engine.time}
          duration={engine.duration}
          disabled={!arr}
          status={busyMsg}
          onPlay={engine.play}
          onStop={engine.stop}
          exporting={exporting}
          onExport={handleExport}
        />

        <main className="grid flex-1 gap-4 lg:grid-cols-[1fr_22rem]">
          <div className="flex min-w-0 flex-col gap-4">
            <ArrangementView
              arr={arr}
              peaks={engine.peaks}
              timelineSec={engine.duration}
              vocalMix={vocalMix}
              onVocalMix={(patch) => setVocalMix((v) => ({ ...v, ...patch }))}
              onLayerMix={(id, patch) => updateLayer(id, (l) => ({ ...l, ...patch }))}
              selectedId={selectedId}
              onSelect={setSelectedId}
              changedIds={changedIds}
              progress={progress}
              onRegionChange={updateRegion}
              onMoveLayer={moveRow}
              onDuplicateLayer={duplicateRow}
              onAddRegion={addBlock}
              onRemoveRegion={removeBlock}
              duplicateBlocked={(layer) => duplicateBlockedReason(arr, layer)}
            />
            <div className="grid gap-4 md:grid-cols-2">
              <Inspector
                arr={arr}
                catalog={catalog}
                patchSpec={patchSpec}
                selectedId={selectedId}
                vocalMix={vocalMix}
                onVocalMix={(patch) => setVocalMix((v) => ({ ...v, ...patch }))}
                onUpdateLayer={updateLayer}
                onRemoveLayer={removeLayer}
                onSavePreset={savePresetFromLayer}
                signedIn={!!user}
                onLogin={() => askLogin('Log in to save sounds to your library.')}
              />
              <div className="flex flex-col gap-4">
                <AnalysisPanel analysis={analysis} arr={arr} source={source} model={model} />
                <CursePanel
                  settings={curseSettings}
                  onChange={setCurseSettings}
                  busy={curseBusy}
                  disabled={!wavRef.current}
                  cursed={cursed}
                  status={curseStatus}
                  onCurse={handleCurse}
                  onRestore={handleRestore}
                />
                <TrickOrTreat disabled={!arr || chatBusy} onCommand={handleCommand} />
              </div>
            </div>
          </div>

          <div className="flex flex-col gap-4">
            <VocalIntake
              vocalName={vocalName}
              busy={stage !== 'idle'}
              error={error}
              brief={brief}
              onBrief={setBrief}
              genre={genre}
              genres={genres}
              onGenre={setGenre}
              refs={refs}
              onRefs={setRefs}
              onVocal={handleVocal}
              onReproduce={handleReproduce}
            />
            <ChatPanel
              messages={messages}
              disabled={!arr}
              thinking={chatBusy}
              canUndo={history.length > 0}
              onSend={handleCommand}
              onUndo={undo}
            />
          </div>
        </main>
        <GraveyardFooter />
      </div>
    </>
  )
}
