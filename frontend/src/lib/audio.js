// Generic audio helpers: decoding, waveform peaks, time formatting.

export async function decodeBlob(ctx, blob) {
  return ctx.decodeAudioData(await blob.arrayBuffer())
}

export function computePeaks(buffer, count = 400) {
  const data = buffer.getChannelData(0)
  const block = Math.max(1, Math.floor(data.length / count))
  const peaks = new Float32Array(count)
  for (let i = 0; i < count; i++) {
    let max = 0
    for (let j = i * block; j < Math.min((i + 1) * block, data.length); j++) {
      const v = Math.abs(data[j])
      if (v > max) max = v
    }
    peaks[i] = max
  }
  return peaks
}

// Encode an AudioBuffer as 16-bit mono WAV. The backend reads WAV everywhere,
// while browsers record WebM/Opus which it cannot.
export function audioBufferToWav(buffer) {
  const n = buffer.length
  const mono = new Float32Array(n)
  for (let c = 0; c < buffer.numberOfChannels; c++) {
    const ch = buffer.getChannelData(c)
    for (let i = 0; i < n; i++) mono[i] += ch[i] / buffer.numberOfChannels
  }
  const out = new DataView(new ArrayBuffer(44 + n * 2))
  const str = (o, s) => [...s].forEach((ch, i) => out.setUint8(o + i, ch.charCodeAt(0)))
  str(0, 'RIFF'); out.setUint32(4, 36 + n * 2, true); str(8, 'WAVE'); str(12, 'fmt ')
  out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, 1, true)
  out.setUint32(24, buffer.sampleRate, true); out.setUint32(28, buffer.sampleRate * 2, true)
  out.setUint16(32, 2, true); out.setUint16(34, 16, true); str(36, 'data'); out.setUint32(40, n * 2, true)
  for (let i = 0; i < n; i++) {
    const s = Math.max(-1, Math.min(1, mono[i]))
    out.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true)
  }
  return new Blob([out], { type: 'audio/wav' })
}

// Mono copy at a lower sample rate. The backend analyzes at 22050 Hz anyway, so this
// halves the upload with no change to the analysis (keeps requests small behind proxies).
export async function resampleMono(buffer, rate = 22050) {
  if (buffer.sampleRate <= rate && buffer.numberOfChannels === 1) return buffer
  const ctx = new OfflineAudioContext(1, Math.ceil(buffer.duration * rate), rate)
  const src = ctx.createBufferSource()
  src.buffer = buffer
  src.connect(ctx.destination)
  src.start()
  return ctx.startRendering()
}

// Stereo (or mono) 16-bit PCM WAV, keeping every channel. Used for exports.
export function audioBufferToStereoWav(buffer) {
  const channels = Math.min(2, buffer.numberOfChannels)
  const n = buffer.length
  const bytes = n * channels * 2
  const out = new DataView(new ArrayBuffer(44 + bytes))
  const str = (o, s) => [...s].forEach((ch, i) => out.setUint8(o + i, ch.charCodeAt(0)))
  str(0, 'RIFF'); out.setUint32(4, 36 + bytes, true); str(8, 'WAVE'); str(12, 'fmt ')
  out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, channels, true)
  out.setUint32(24, buffer.sampleRate, true); out.setUint32(28, buffer.sampleRate * channels * 2, true)
  out.setUint16(32, channels * 2, true); out.setUint16(34, 16, true); str(36, 'data'); out.setUint32(40, bytes, true)
  const data = Array.from({ length: channels }, (_, c) => buffer.getChannelData(c))
  let o = 44
  for (let i = 0; i < n; i++) {
    for (let c = 0; c < channels; c++) {
      const s = Math.max(-1, Math.min(1, data[c][i]))
      out.setInt16(o, s < 0 ? s * 0x8000 : s * 0x7fff, true)
      o += 2
    }
  }
  return new Blob([out], { type: 'audio/wav' })
}

export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function formatTime(seconds) {
  const m = Math.floor(seconds / 60)
  const s = Math.floor(seconds % 60)
  const ms = Math.floor((seconds % 1) * 100)
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${String(ms).padStart(2, '0')}`
}
