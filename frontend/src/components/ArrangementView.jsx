import { useEffect, useRef, useState } from 'react'
import Waveform from './Waveform'
import { barRange } from '../lib/plan'

const SECTION_STYLE = {
  intro: 'bg-bone/10 text-bone/60',
  verse: 'bg-spirit/25 text-spirit',
  hook: 'bg-blood/30 text-blood',
  break: 'bg-bone/5 text-bone/40',
  outro: 'bg-bone/10 text-bone/60',
}

// Small icon buttons for row tools (move, duplicate, add block).
function RowTools({ label, tools }) {
  return (
    <div className="flex shrink-0 gap-0.5" role="group" aria-label={`${label} row tools`}>
      {tools.map((t) => (
        <button key={t.icon} type="button" onClick={t.onClick} disabled={!!t.disabled}
          aria-label={t.label} title={t.disabled || t.label}
          className="h-5 w-5 rounded border border-spirit/30 text-[10px] leading-none text-bone/70 hover:border-ecto hover:text-ecto disabled:opacity-25 focus-visible:outline-2 focus-visible:outline-ecto">
          {t.icon}
        </button>
      ))}
    </div>
  )
}

function LaneHeader({ label, color, mix, selected, onSelect, onMix, tools }) {
  const btn = (active, cls) =>
    `h-6 w-6 rounded border text-[11px] font-bold focus-visible:outline-2 focus-visible:outline-ecto ${
      active ? cls : 'border-spirit/40 text-bone/70 hover:border-spirit'
    }`
  return (
    <div className={`flex w-48 shrink-0 flex-col justify-between gap-2 border-r border-spirit/20 p-2 ${selected ? 'bg-slab' : 'bg-tomb'}`}>
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={onSelect}
          aria-pressed={selected}
          className="flex min-w-0 flex-1 items-center gap-2 text-left text-sm font-semibold focus-visible:outline-2 focus-visible:outline-ecto"
        >
          <span className="h-3 w-3 shrink-0 rounded-full" style={{ background: color }} aria-hidden="true" />
          <span className="truncate">{label}</span>
        </button>
        {tools && <RowTools label={label} tools={tools} />}
      </div>
      <div className="flex items-center gap-1.5">
        <button type="button" aria-label={`Mute ${label}`} aria-pressed={mix.mute} onClick={() => onMix({ mute: !mix.mute })} className={btn(mix.mute, 'border-blood bg-blood/30 text-blood')}>M</button>
        <button type="button" aria-label={`Solo ${label}`} aria-pressed={mix.solo} onClick={() => onMix({ solo: !mix.solo })} className={btn(mix.solo, 'border-ecto bg-ecto/20 text-ecto')}>S</button>
        <input
          type="range" min="0" max="1.2" step="0.01" value={mix.volume}
          aria-label={`${label} volume`}
          onChange={(e) => onMix({ volume: Number(e.target.value) })}
          className="w-full accent-spirit"
        />
      </div>
    </div>
  )
}

// Room a block may use: between the previous and next block of the same instrument.
function bounds(layer, i, bars) {
  return { min: layer.regions[i - 1]?.end ?? 0, max: layer.regions[i + 1]?.start ?? bars }
}

// New start/end after dragging `db` bars. mode: move | start (left edge) | end (right edge).
function applyDelta(mode, s0, e0, db, min, max) {
  if (mode === 'move') {
    const len = e0 - s0
    const s = Math.min(Math.max(min, s0 + db), max - len)
    return { start: s, end: s + len }
  }
  if (mode === 'start') return { start: Math.min(Math.max(min, s0 + db), e0 - 1), end: e0 }
  return { start: s0, end: Math.max(Math.min(max, e0 + db), s0 + 1) }
}

export default function ArrangementView({
  arr, peaks, timelineSec, vocalMix, onVocalMix, onLayerMix,
  selectedId, onSelect, changedIds, progress, onRegionChange,
  onMoveLayer, onDuplicateLayer, onAddRegion, onRemoveRegion, duplicateBlocked,
}) {
  const [drag, setDrag] = useState(null) // live preview while a block is being dragged
  const dragRef = useRef(null)
  const commitRef = useRef(onRegionChange)
  commitRef.current = onRegionChange
  const dragging = drag !== null

  useEffect(() => {
    if (!dragging) return undefined
    const move = (e) => {
      const d = dragRef.current
      if (!d) return
      const db = Math.round((e.clientX - d.x0) / d.barPx)
      const next = { ...d, ...applyDelta(d.mode, d.s0, d.e0, db, d.min, d.max) }
      dragRef.current = next
      setDrag(next)
    }
    const up = () => {
      const d = dragRef.current
      dragRef.current = null
      setDrag(null)
      if (d && (d.start !== d.s0 || d.end !== d.e0)) commitRef.current?.(d.layerId, d.index, { start: d.start, end: d.end })
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', up)
    return () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', up)
    }
  }, [dragging])

  if (!arr || !timelineSec) {
    return (
      <section aria-label="Arrangement" className="flex min-h-64 items-center justify-center rounded-lg border border-dashed border-spirit/30 bg-tomb/60 p-6 text-center text-sm text-bone/50">
        Drop in a vocal. The producer will listen, then decide where every instrument goes.
      </section>
    )
  }

  const barSec = 240 / arr.bpm
  const off = arr.offset || 0
  const pctOf = (sec) => `${(sec / timelineSec) * 100}%`
  const at = (bar) => pctOf(off + bar * barSec) // bar position on the timeline
  const span = (bars) => pctOf(bars * barSec)

  function startDrag(e, layer, i, mode) {
    if (e.button !== 0 || !onRegionChange) return
    e.stopPropagation()
    const lane = e.currentTarget.closest('[data-lane]')
    const barPx = (lane.getBoundingClientRect().width * barSec) / timelineSec
    const r = layer.regions[i]
    const d = { layerId: layer.id, index: i, mode, x0: e.clientX, barPx, s0: r.start, e0: r.end, start: r.start, end: r.end,
      ...bounds(layer, i, arr.bars) }
    dragRef.current = d
    setDrag(d)
  }

  // Double-click an empty spot in a row to add a block there.
  function onLaneDoubleClick(e, layer) {
    if (!onAddRegion || e.target.closest('button')) return
    const rect = e.currentTarget.getBoundingClientRect()
    const sec = ((e.clientX - rect.left) / rect.width) * timelineSec
    const bar = Math.floor((sec - off) / barSec)
    if (bar >= 0 && bar < arr.bars) onAddRegion(layer.id, bar)
  }

  // Keyboard: arrows slide the block one bar, Shift+arrows change its length, Delete removes it.
  function onBlockKey(e, layer, i) {
    if ((e.key === 'Delete' || e.key === 'Backspace') && onRemoveRegion && layer.regions.length > 1) {
      e.preventDefault()
      return onRemoveRegion(layer.id, i)
    }
    if (!onRegionChange || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return
    e.preventDefault()
    const r = layer.regions[i]
    const { min, max } = bounds(layer, i, arr.bars)
    const next = applyDelta(e.shiftKey ? 'end' : 'move', r.start, r.end, e.key === 'ArrowLeft' ? -1 : 1, min, max)
    if (next.start !== r.start || next.end !== r.end) onRegionChange(layer.id, i, next)
  }

  // Bar lines start at the beat grid offset, not at zero.
  const grid = (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-y-0 right-0"
      style={{
        left: pctOf(off),
        backgroundImage: 'repeating-linear-gradient(to right, rgba(180,107,255,.16) 0, rgba(180,107,255,.16) 1px, transparent 1px, transparent 100%)',
        backgroundSize: `${(barSec / Math.max(0.01, timelineSec - off)) * 100}% 100%`,
        backgroundRepeat: 'repeat-x',
      }}
    />
  )

  return (
    <section aria-label="Arrangement" className="relative overflow-hidden rounded-lg border border-spirit/30">
      <div className="flex border-b border-spirit/20 bg-tomb">
        <div className="w-48 shrink-0 border-r border-spirit/20 p-2 text-[10px] uppercase tracking-widest text-bone/40">
          {arr.bpm} BPM · {arr.keyLabel}
          <p className="mt-1 normal-case tracking-normal text-bone/30">Drag blocks to slide, edges to resize. Double-click a row to add a block.</p>
        </div>
        <div className="relative h-12 flex-1">
          {Array.from({ length: arr.bars }, (_, i) =>
            i % (arr.bars > 24 ? 4 : 2) === 0 ? (
              <span key={i} className="absolute top-0 text-[10px] text-bone/40" style={{ left: at(i) }}>
                {i + 1}
              </span>
            ) : null,
          )}
          {arr.sections.map((s, i) => (
            <div
              key={i}
              className={`absolute bottom-0 h-5 truncate border-l border-crypt px-1 text-[10px] uppercase leading-5 ${SECTION_STYLE[s.name]}`}
              style={{ left: at(s.start), width: span(s.end - s.start) }}
            >
              {s.name}
            </div>
          ))}
        </div>
      </div>

      <div className="flex border-b border-spirit/20">
        <LaneHeader
          label="Your vocal" color="#e8e1d3" mix={vocalMix}
          selected={selectedId === 'vocal'} onSelect={() => onSelect('vocal')} onMix={onVocalMix}
        />
        <div className="relative h-20 flex-1 bg-crypt/60">
          {grid}
          <div className="absolute inset-y-1 left-0" style={{ width: pctOf(arr.duration) }}>
            <Waveform peaks={peaks.vocal} color="#e8e1d3" progress={progress * (timelineSec / arr.duration)} label="Vocal waveform" />
          </div>
        </div>
      </div>

      {arr.layers.map((layer, li) => (
        <div key={layer.id} className="flex border-b border-spirit/20 last:border-b-0">
          <LaneHeader
            label={layer.name} color={layer.color} mix={layer}
            selected={selectedId === layer.id} onSelect={() => onSelect(layer.id)}
            onMix={(patch) => onLayerMix(layer.id, patch)}
            tools={onMoveLayer && [
              { icon: '▲', label: `Move ${layer.name} up`, onClick: () => onMoveLayer(layer.id, -1), disabled: li === 0 && 'Already at the top' },
              { icon: '▼', label: `Move ${layer.name} down`, onClick: () => onMoveLayer(layer.id, 1),
                disabled: li === arr.layers.length - 1 && 'Already at the bottom' },
              { icon: '⧉', label: `Duplicate ${layer.name} below`, onClick: () => onDuplicateLayer(layer.id),
                disabled: duplicateBlocked?.(layer) },
              { icon: '+', label: `Add a block to ${layer.name}`, onClick: () => onAddRegion(layer.id, null),
                disabled: layer.regions.reduce((n, r) => n + r.end - r.start, 0) >= arr.bars && 'This row is full' },
            ]}
          />
          <div className="relative h-20 flex-1 bg-crypt/60" data-lane onDoubleClick={(e) => onLaneDoubleClick(e, layer)}>
            {grid}
            <div className="absolute inset-y-1 left-0 w-full opacity-60">
              <Waveform peaks={peaks[layer.id]} color={layer.color} progress={progress} label={`${layer.name} waveform`} />
            </div>
            {layer.regions.map((region, i) => {
              const live = drag && drag.layerId === layer.id && drag.index === i
              const r = live ? { ...region, start: drag.start, end: drag.end } : region
              return (
                <button
                  key={i}
                  type="button"
                  onClick={() => onSelect(layer.id)}
                  onPointerDown={(e) => startDrag(e, layer, i, 'move')}
                  onKeyDown={(e) => onBlockKey(e, layer, i)}
                  title={`${r.why || layer.reason}\nDrag to slide, drag the edges to resize, Delete to remove.`}
                  aria-label={`${layer.name}, ${barRange(r)}. ${r.why || layer.reason}. Arrow keys slide it, Shift plus arrow keys resize it, Delete removes it.`}
                  className={`group absolute inset-y-1 touch-none select-none overflow-hidden rounded border px-2 text-left text-[10px] font-bold leading-4 focus-visible:outline-2 focus-visible:outline-ecto ${
                    live ? 'z-10 cursor-grabbing ring-2 ring-bone' : 'cursor-grab'
                  } ${changedIds.includes(layer.id) && !live ? 'ring-2 ring-ecto' : ''} ${layer.mute ? 'opacity-40' : ''}`}
                  style={{
                    left: at(r.start),
                    width: span(r.end - r.start),
                    borderColor: layer.color,
                    background: `${layer.color}${live ? '44' : '26'}`,
                    color: layer.color,
                  }}
                >
                  <span className="block truncate">{layer.name}</span>
                  <span className="block truncate font-normal opacity-80">{barRange(r)}</span>
                  {['start', 'end'].map((edge) => (
                    <span
                      key={edge}
                      aria-hidden="true"
                      onPointerDown={(e) => startDrag(e, layer, i, edge)}
                      className={`absolute inset-y-0 w-2 cursor-ew-resize opacity-0 transition-opacity group-hover:opacity-100 ${
                        edge === 'start' ? 'left-0' : 'right-0'
                      } ${live && drag.mode === edge ? 'opacity-100' : ''}`}
                      style={{ background: layer.color }}
                    />
                  ))}
                </button>
              )
            })}
          </div>
        </div>
      ))}

      <div
        className="pointer-events-none absolute inset-y-0 w-px bg-ecto shadow-[0_0_8px_#7CFF6B]"
        style={{ left: `calc(12rem + (100% - 12rem) * ${progress})` }}
        aria-hidden="true"
      />
    </section>
  )
}
