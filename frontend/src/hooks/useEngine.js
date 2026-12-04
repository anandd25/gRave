import { useCallback, useEffect, useRef, useState } from 'react'
import { decodeBlob, computePeaks } from '../lib/audio'

function makeImpulse(ctx, seconds = 2.8) {
  const len = Math.floor(ctx.sampleRate * seconds)
  const buf = ctx.createBuffer(2, len, ctx.sampleRate)
  for (let c = 0; c < 2; c++) {
    const d = buf.getChannelData(c)
    for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / len) ** 3
  }
  return buf
}

// Web Audio multitrack engine. `mix` is { [trackId]: { volume, mute, solo } };
// `reverb` (0..1) is the wet amount on the vocal track.
export function useEngine(mix, reverb) {
  const ctxRef = useRef(null)
  const impulseRef = useRef(null)
  const gainsRef = useRef({})
  const sourcesRef = useRef([])
  const startedAtRef = useRef(0)
  const rafRef = useRef(0)
  const buffersRef = useRef({})

  const [peaks, setPeaks] = useState({})
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [duration, setDuration] = useState(0)

  const getCtx = useCallback(() => {
    if (!ctxRef.current) ctxRef.current = new AudioContext()
    return ctxRef.current
  }, [])

  const refreshDuration = () =>
    setDuration(Math.max(0, ...Object.values(buffersRef.current).map((b) => b.duration)))

  // Volume, mute/solo, pan and reverb send update live while playing (no re-render).
  const applyGains = useCallback(() => {
    const anySolo = Object.values(mix).some((m) => m.solo)
    for (const [id, nodes] of Object.entries(gainsRef.current)) {
      const m = mix[id]
      if (!m) continue
      const audible = !m.mute && (!anySolo || m.solo)
      nodes.gain.gain.value = audible ? m.volume : 0
      nodes.pan.pan.value = id === 'vocal' ? 0 : (m.fx?.pan ?? 0)
      nodes.send.gain.value = (id === 'vocal' ? reverb : (m.fx?.reverb ?? 0)) * 0.9
    }
  }, [mix, reverb])

  useEffect(applyGains, [applyGains])

  const stop = useCallback(() => {
    cancelAnimationFrame(rafRef.current)
    sourcesRef.current.forEach((s) => {
      try { s.stop() } catch { /* already stopped */ }
    })
    sourcesRef.current = []
    setPlaying(false)
    setTime(0)
  }, [])

  const play = useCallback(async () => {
    const ctx = getCtx()
    if (ctx.state === 'suspended') await ctx.resume()
    stop()
    const total = Math.max(0, ...Object.values(buffersRef.current).map((b) => b.duration))
    if (!total) return
    gainsRef.current = {}
    // One shared crypt reverb; every track (vocal included) has its own send level.
    if (!impulseRef.current) impulseRef.current = makeImpulse(ctx)
    const conv = ctx.createConvolver()
    conv.buffer = impulseRef.current
    conv.connect(ctx.destination)
    for (const [id, buffer] of Object.entries(buffersRef.current)) {
      const src = ctx.createBufferSource()
      const gain = ctx.createGain()
      const pan = ctx.createStereoPanner()
      const send = ctx.createGain()
      src.buffer = buffer
      src.connect(gain)
      gain.connect(pan).connect(ctx.destination)
      gain.connect(send).connect(conv)
      gainsRef.current[id] = { gain, pan, send }
      src.start()
      sourcesRef.current.push(src)
    }
    applyGains()
    startedAtRef.current = ctx.currentTime
    setPlaying(true)
    const tick = () => {
      const elapsed = ctx.currentTime - startedAtRef.current
      if (elapsed >= total) return stop()
      setTime(elapsed)
      rafRef.current = requestAnimationFrame(tick)
    }
    tick()
  }, [applyGains, getCtx, stop])

  const setBuffer = useCallback((id, buffer) => {
    buffersRef.current[id] = buffer
    setPeaks((p) => ({ ...p, [id]: computePeaks(buffer) }))
    refreshDuration()
  }, [])

  const removeBuffer = useCallback((id) => {
    delete buffersRef.current[id]
    setPeaks((p) => {
      const { [id]: _gone, ...rest } = p
      return rest
    })
    refreshDuration()
  }, [])

  const loadVocal = useCallback(
    async (blob) => {
      const buffer = await decodeBlob(getCtx(), blob)
      setBuffer('vocal', buffer)
      return buffer
    },
    [getCtx, setBuffer],
  )

  // Mix every track offline exactly like playback (volume, mute/solo, pan, reverb sends)
  // into one stereo buffer, then normalize so the loudest peak sits just under 0 dBFS.
  // `include`: 'all' (full mix), 'beat' (no vocal) or 'vocal' (vocal only).
  const renderMix = useCallback(async (include = 'all') => {
    const entries = Object.entries(buffersRef.current).filter(([id]) =>
      include === 'all' ? true : include === 'vocal' ? id === 'vocal' : id !== 'vocal')
    if (!entries.length) throw new Error('Nothing to export yet.')
    const rate = 44100
    const tail = 2.5 // let reverb and ringing notes fade out
    const total = Math.max(...entries.map(([, b]) => b.duration)) + tail
    const ctx = new OfflineAudioContext(2, Math.ceil(total * rate), rate)
    const conv = ctx.createConvolver()
    conv.buffer = makeImpulse(ctx)
    conv.connect(ctx.destination)
    const anySolo = entries.some(([id]) => mix[id]?.solo)
    for (const [id, buffer] of entries) {
      const m = mix[id]
      if (!m || m.mute || (anySolo && !m.solo)) continue
      const src = ctx.createBufferSource()
      const gain = ctx.createGain()
      const pan = ctx.createStereoPanner()
      const send = ctx.createGain()
      src.buffer = buffer
      gain.gain.value = m.volume
      pan.pan.value = id === 'vocal' ? 0 : (m.fx?.pan ?? 0)
      send.gain.value = (id === 'vocal' ? reverb : (m.fx?.reverb ?? 0)) * 0.9
      src.connect(gain)
      gain.connect(pan).connect(ctx.destination)
      gain.connect(send).connect(conv)
      src.start()
    }
    const out = await ctx.startRendering()
    let peak = 0
    for (let c = 0; c < out.numberOfChannels; c++) {
      const d = out.getChannelData(c)
      for (let i = 0; i < d.length; i++) peak = Math.max(peak, Math.abs(d[i]))
    }
    if (!peak) throw new Error('The mix is silent. Unmute something first.')
    const g = 0.89 / peak // about -1 dBFS
    for (let c = 0; c < out.numberOfChannels; c++) {
      const d = out.getChannelData(c)
      for (let i = 0; i < d.length; i++) d[i] *= g
    }
    return out
  }, [mix, reverb])

  // Audition a sound (library preview) without touching the arrangement. One at a time.
  const previewRef = useRef(null)
  const preview = useCallback(
    async (buffer) => {
      const ctx = getCtx()
      if (ctx.state === 'suspended') await ctx.resume()
      try { previewRef.current?.stop() } catch { /* already stopped */ }
      const src = ctx.createBufferSource()
      const gain = ctx.createGain()
      gain.gain.value = 0.8
      src.buffer = buffer
      src.connect(gain).connect(ctx.destination)
      src.start()
      previewRef.current = src
    },
    [getCtx],
  )

  useEffect(
    () => () => {
      cancelAnimationFrame(rafRef.current)
      ctxRef.current?.close()
      ctxRef.current = null
    },
    [],
  )

  return { peaks, playing, time, duration, play, stop, loadVocal, setBuffer, removeBuffer, preview, renderMix }
}
