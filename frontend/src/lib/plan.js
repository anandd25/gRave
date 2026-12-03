// Converts between the backend plan (1-based inclusive bars) and the UI arrangement
// (0-based, end exclusive). The backend owns the instrument catalog and validation;
// each layer arrives with its name, color, synth engine and pattern kind resolved.

// Per-instrument sound controls (mirrors FX_LIMITS in backend/grave/plan_schema.py).
export const DEFAULT_FX = { pitch: 0, fine: 0, pan: 0, reverb: 0, lowpass: 20000, highpass: 20, drive: 0 }
export const isDefaultFx = (fx) => Object.entries(DEFAULT_FX).every(([k, v]) => (fx?.[k] ?? v) === v)

// Keep the user's row order across AI edits: known layers stay where they were,
// new ones go at the end in the order the AI listed them.
function keepOrder(layers, previous) {
  const pos = new Map((previous ?? []).map((l, i) => [l.id, i]))
  return layers
    .map((l, i) => ({ l, key: pos.has(l.id) ? pos.get(l.id) : 1000 + i }))
    .sort((a, b) => a.key - b.key)
    .map((x) => x.l)
}

export function planToArr(plan, analysis, previous) {
  const old = Object.fromEntries((previous?.layers ?? []).map((l) => [l.id, l]))
  const arr = buildArr(plan, analysis, old)
  if (previous) arr.layers = keepOrder(arr.layers, previous.layers)
  return arr
}

function buildArr(plan, analysis, old) {
  return {
    bpm: plan.bpm,
    genre: plan.genre,
    genreName: plan.genre_name,
    swing: plan.swing ?? 0,
    key: { pc: plan.key_pc, mode: plan.mode },
    keyLabel: plan.key,
    bars: plan.bars,
    offset: plan.offset_sec,
    duration: analysis.duration_sec,
    summary: plan.summary,
    paletteReason: plan.palette_reason,
    sections: plan.sections.map((s) => ({ name: s.name, start: s.start_bar - 1, end: s.end_bar })),
    layers: plan.layers.map((l) => ({
      id: l.id,
      instrument: l.instrument,
      engine: l.engine,
      kind: l.kind,
      role: l.role,
      name: l.name,
      color: l.color,
      volume: l.volume,
      mute: old[l.id]?.mute ?? false,
      solo: old[l.id]?.solo ?? false,
      reason: l.reason,
      params: l.params,
      patch: l.patch ?? null,
      fx: { ...DEFAULT_FX, ...(l.fx ?? {}) },
      regions: l.regions.map((r) => ({ start: r.start_bar - 1, end: r.end_bar, why: r.why, pattern: r.pattern })),
    })),
  }
}

export function arrToPlan(arr) {
  return {
    genre: arr.genre,
    swing: arr.swing,
    summary: arr.summary ?? '',
    palette_reason: arr.paletteReason ?? '',
    layers: arr.layers.map((l) => ({
      id: l.id,
      instrument: l.instrument,
      volume: l.volume,
      reason: l.reason,
      params: l.params,
      ...(l.patch ? { kind: l.kind, role: l.role, patch: l.patch } : {}),
      fx: l.fx,
      regions: l.regions.map((r) => ({ start_bar: r.start + 1, end_bar: r.end, why: r.why ?? '', pattern: r.pattern })),
    })),
  }
}

// ---- sound library presets -> beat layers ---------------------------------------
// Limits mirror backend/grave/plan_schema.py (MAX_LAYERS) and patch.py (MAX_CUSTOM).
export const MAX_LAYERS = 9
export const MAX_CUSTOM = 3
const CUSTOM_STEPS = { hits: [0, 8], melodic: [0, 6, 10], chords: [], sustained: [] }
const CHORDS = { minor: [0, 5, 2, 6], major: [0, 4, 5, 3] }

// Layer ids must match what the backend accepts: "<instrument>" / "<instrument>_2", or "custom_<slug>".
function freeId(base, taken) {
  if (!taken.has(base)) return base
  let n = 2
  while (taken.has(`${base}_${n}`)) n++
  return `${base}_${n}`
}

function defaultPattern(preset, catalog, mode) {
  if (preset.kind === 'sustained') return { steps: [], degrees: [], fill_steps: [] }
  if (preset.kind === 'chords') return { steps: [], degrees: [...(CHORDS[mode] ?? CHORDS.minor)], fill_steps: [] }
  const steps = [...(catalog?.[preset.instrument]?.default_steps ?? CUSTOM_STEPS[preset.kind] ?? [0])]
  return { steps, degrees: preset.kind === 'melodic' ? steps.map(() => 0) : [], fill_steps: [] }
}

// Convert a pattern between compatible kinds (hits <-> melodic). Returns null if incompatible.
function convertPattern(pattern, from, to) {
  if (from === to) return structuredClone(pattern)
  if (from === 'hits' && to === 'melodic') return { ...pattern, degrees: pattern.steps.map(() => 0) }
  if (from === 'melodic' && to === 'hits') return { ...pattern, degrees: [] }
  return null
}

export const canApply = (preset, layer) => !!layer && !!convertPattern({ steps: [], degrees: [] }, layer.kind, preset.kind)

// Checks the backend limits. Returns an error message, or '' when the preset can be added.
export function addBlockedReason(arr, preset, replacing = null) {
  const others = arr.layers.filter((l) => l.id !== replacing?.id)
  if (others.length >= MAX_LAYERS) return `A beat can have at most ${MAX_LAYERS} instruments. Remove one first.`
  if (preset.instrument === 'custom' && others.filter((l) => l.patch).length >= MAX_CUSTOM) {
    return `A beat can have at most ${MAX_CUSTOM} custom instruments.`
  }
  return ''
}

// The sound part of a layer, built from a preset (no bars or pattern).
function soundFrom(preset, catalog, taken) {
  const custom = preset.instrument === 'custom'
  const slug = preset.name.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 24) || 'sound'
  const id = freeId(custom ? `custom_${slug}` : preset.instrument, taken)
  const baseName = custom ? preset.name : (catalog?.[preset.instrument]?.name ?? preset.name)
  const n = id.match(/_(\d+)$/)?.[1]
  return {
    id,
    instrument: preset.instrument,
    engine: preset.engine,
    kind: preset.kind,
    role: preset.role,
    name: custom || !n ? baseName : `${baseName} ${n}`,
    color: preset.color,
    params: structuredClone(preset.params ?? {}),
    fx: { ...DEFAULT_FX, ...(preset.fx ?? {}) },
    patch: preset.patch ? structuredClone({ ...preset.patch, name: preset.name }) : null,
  }
}

// A new layer that plays the preset across the whole song; drag it to where you want it.
export function layerFromPreset(preset, arr, catalog) {
  const taken = new Set(arr.layers.map((l) => l.id))
  return {
    ...soundFrom(preset, catalog, taken),
    volume: catalog?.[preset.instrument]?.volume ?? 0.4,
    mute: false,
    solo: false,
    reason: `Added from the library: ${preset.name}.`,
    regions: [{ start: 0, end: arr.bars, why: 'Added from the library', pattern: defaultPattern(preset, catalog, arr.key.mode) }],
  }
}

// Swap a layer's sound for the preset, keeping its sections, patterns, volume and mix.
export function applyPresetToLayer(preset, layer, arr, catalog) {
  const taken = new Set(arr.layers.filter((l) => l.id !== layer.id).map((l) => l.id))
  const sound = soundFrom(preset, catalog, taken)
  return {
    ...layer,
    ...sound,
    reason: `${layer.reason ? `${layer.reason} ` : ''}Sound swapped to ${preset.name} from the library.`,
    regions: layer.regions.map((r) => ({ ...r, pattern: convertPattern(r.pattern, layer.kind, preset.kind) })),
  }
}

// ---- row editing: duplicate, reorder, add blocks ----------------------------------

// A copy of the row (same sound and blocks) with an id/name the backend accepts.
export function duplicateLayer(layer, arr) {
  const taken = new Set(arr.layers.map((l) => l.id))
  const base = layer.patch ? layer.id.replace(/_\d+$/, '') : layer.instrument
  const id = freeId(base, taken)
  const n = id.match(/_(\d+)$/)?.[1]
  const baseName = layer.name.replace(/ \d+$/, '')
  const copy = structuredClone(layer)
  return {
    ...copy,
    id,
    name: n ? `${baseName} ${n}` : baseName,
    patch: copy.patch ? { ...copy.patch, name: n ? `${baseName} ${n}` : baseName } : null,
    solo: false,
    reason: `Copy of ${layer.name}.`,
  }
}

export function duplicateBlockedReason(arr, layer) {
  if (arr.layers.length >= MAX_LAYERS) return `A beat can have at most ${MAX_LAYERS} instruments.`
  if (layer.patch && arr.layers.filter((l) => l.patch).length >= MAX_CUSTOM) {
    return `A beat can have at most ${MAX_CUSTOM} custom instruments.`
  }
  return ''
}

export function moveLayer(layers, id, delta) {
  const i = layers.findIndex((l) => l.id === id)
  const j = i + delta
  if (i < 0 || j < 0 || j >= layers.length) return layers
  const next = [...layers]
  ;[next[i], next[j]] = [next[j], next[i]]
  return next
}

// Free bar ranges in a row (regions are kept sorted by start).
function gaps(regions, bars) {
  const out = []
  let cursor = 0
  for (const r of regions) {
    if (r.start > cursor) out.push({ start: cursor, end: r.start })
    cursor = Math.max(cursor, r.end)
  }
  if (cursor < bars) out.push({ start: cursor, end: bars })
  return out
}

/**
 * New block in a row. `atBar` = where the user double-clicked (or null: first free spot,
 * preferring after the last block). Up to 2 bars long, never overlapping other blocks.
 * Returns the new regions array, or null when the row is full.
 */
export function addRegion(layer, arr, atBar = null) {
  const free = gaps(layer.regions, arr.bars)
  if (!free.length) return null
  let gap = atBar == null ? null : free.find((g) => atBar >= g.start && atBar < g.end)
  if (atBar != null && !gap) return null // clicked on an existing block
  gap = gap ?? free.find((g) => g.start >= (layer.regions.at(-1)?.end ?? 0)) ?? free[0]
  const start = atBar == null ? gap.start : Math.min(atBar, Math.max(gap.start, gap.end - 2))
  const end = Math.min(gap.end, start + 2)
  // Copy the nearest block's pattern so the new block sounds like this instrument.
  const nearest = [...layer.regions].sort((a, b) => Math.abs(a.start - start) - Math.abs(b.start - start))[0]
  const pattern = nearest
    ? structuredClone(nearest.pattern)
    : defaultPattern({ kind: layer.kind, instrument: layer.instrument }, null, arr.key.mode)
  const region = { start, end, why: 'Added by you', pattern }
  return [...layer.regions, region].sort((a, b) => a.start - b.start)
}

// A layer's sound, ready to save as a preset.
export function presetFromLayer(layer, name, description = '') {
  return {
    name,
    description,
    instrument: layer.instrument,
    kind: layer.kind,
    role: layer.role,
    params: layer.params,
    fx: layer.fx,
    patch: layer.patch,
  }
}

export const barRange = (r) => (r.end - r.start === 1 ? `bar ${r.start + 1}` : `bars ${r.start + 1}-${r.end}`)
export const regionsText = (regions) => (regions.length ? regions.map(barRange).join(', ') : 'nowhere')
