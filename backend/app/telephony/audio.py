"""Lightweight 16-bit PCM audio framing, resampling, and RMS energy VAD for Exotel AgentStream."""

from __future__ import annotations

import array
import io
import math
import wave
from dataclasses import dataclass, field

EXOTEL_FRAME_ALIGNMENT = 320
EXOTEL_MIN_CHUNK_BYTES = 3200
EXOTEL_MAX_CHUNK_BYTES = 100_000


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 8000) -> bytes:
    """Wrap raw 16-bit mono little-endian PCM into a WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def wav_bytes_to_pcm16(wav_bytes: bytes) -> tuple[bytes, int]:
    """Extract mono 16-bit PCM and sample rate from a WAV file payload."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth * 8}-bit")

    if channels == 1:
        return raw, sample_rate

    samples = array.array("h")
    samples.frombytes(raw)
    mono = array.array("h")
    for idx in range(0, len(samples) - (channels - 1), channels):
        avg = sum(samples[idx + c] for c in range(channels)) // channels
        mono.append(max(-32768, min(32767, avg)))
    return mono.tobytes(), sample_rate


def resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Linearly resample 16-bit signed mono PCM between sample rates (e.g. 8k <-> 16k/22.05k)."""
    if src_rate == dst_rate or not pcm_bytes:
        return pcm_bytes

    src = array.array("h")
    src.frombytes(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)])
    n_src = len(src)
    if n_src < 2:
        return pcm_bytes

    n_dst = max(1, int(round(n_src * (dst_rate / src_rate))))
    dst = array.array("h")
    ratio = (n_src - 1) / max(1, n_dst - 1) if n_dst > 1 else 0.0

    for i in range(n_dst):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        s0 = src[idx]
        s1 = src[idx + 1] if idx + 1 < n_src else s0
        val = int(round(s0 + (s1 - s0) * frac))
        dst.append(max(-32768, min(32767, val)))

    return dst.tobytes()


def chunk_pcm_for_exotel(pcm_bytes: bytes, sample_rate: int = 8000) -> list[bytes]:
    """Pad to 320-byte boundaries and slice into ~200ms frames within Exotel size limits."""
    if not pcm_bytes:
        return []
    rem = len(pcm_bytes) % EXOTEL_FRAME_ALIGNMENT
    if rem:
        pcm_bytes += b"\x00" * (EXOTEL_FRAME_ALIGNMENT - rem)

    # 200ms of 16-bit mono PCM: 3200 bytes @ 8kHz, 6400 bytes @ 16kHz
    target_200ms = int((sample_rate * 2) * 0.2)
    chunk_size = max(EXOTEL_MIN_CHUNK_BYTES, min(EXOTEL_MAX_CHUNK_BYTES, target_200ms))
    chunk_size -= chunk_size % EXOTEL_FRAME_ALIGNMENT
    if chunk_size < EXOTEL_MIN_CHUNK_BYTES:
        chunk_size = EXOTEL_MIN_CHUNK_BYTES

    chunks: list[bytes] = []
    for i in range(0, len(pcm_bytes), chunk_size):
        piece = pcm_bytes[i : i + chunk_size]
        tail_rem = len(piece) % EXOTEL_FRAME_ALIGNMENT
        if tail_rem:
            piece += b"\x00" * (EXOTEL_FRAME_ALIGNMENT - tail_rem)
        chunks.append(piece)
    return chunks


def compute_pcm_rms(pcm_bytes: bytes) -> float:
    """Compute root-mean-square amplitude of 16-bit signed mono PCM bytes."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if not samples:
        return 0.0
    total_sq = sum(s * s for s in samples)
    return math.sqrt(total_sq / len(samples))


@dataclass
class EnergyVAD:
    """Adaptive RMS energy turn detector with thinking-pause grace (~1150ms for clauses) and pre-roll."""

    sample_rate: int = 16000
    speech_threshold_rms: float = 360.0
    min_speech_ms: int = 300
    silence_hang_ms: int = 650
    thinking_hang_ms: int = 1150
    max_utterance_ms: int = 18000
    pre_roll_chunks: int = 4

    _pre_roll: list[bytes] = field(default_factory=list)
    _buffer: bytearray = field(default_factory=bytearray)
    _in_speech: bool = False
    _speech_ms: float = 0.0
    _silence_ms: float = 0.0
    _total_ms: float = 0.0
    _noise_floor_rms: float = 120.0

    def reset(self) -> None:
        self._pre_roll.clear()
        self._buffer.clear()
        self._in_speech = False
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._total_ms = 0.0

    def process_chunk(self, pcm_bytes: bytes) -> bytes | None:
        """Feed one incoming PCM chunk; returns complete utterance PCM when speaker finishes."""
        if not pcm_bytes:
            return None
        chunk_ms = (len(pcm_bytes) / 2.0) / self.sample_rate * 1000.0
        rms = compute_pcm_rms(pcm_bytes)

        dynamic_threshold = max(self.speech_threshold_rms, self._noise_floor_rms * 2.4)
        is_voiced = rms >= dynamic_threshold

        if not self._in_speech:
            if not is_voiced:
                # Slowly track steady ambient line noise without jumping on transients
                self._noise_floor_rms = 0.9 * self._noise_floor_rms + 0.1 * min(rms, 450.0)
            if is_voiced:
                self._in_speech = True
                for pre in self._pre_roll:
                    self._buffer.extend(pre)
                self._pre_roll.clear()
                self._buffer.extend(pcm_bytes)
                self._speech_ms = chunk_ms
                self._silence_ms = 0.0
                self._total_ms = len(self._buffer) / 2.0 / self.sample_rate * 1000.0
            else:
                self._pre_roll.append(pcm_bytes)
                if len(self._pre_roll) > self.pre_roll_chunks:
                    self._pre_roll.pop(0)
            return None

        self._buffer.extend(pcm_bytes)
        self._total_ms += chunk_ms
        if is_voiced:
            self._speech_ms += chunk_ms
            self._silence_ms = 0.0
        else:
            self._silence_ms += chunk_ms

        if self._total_ms >= self.max_utterance_ms:
            utterance = bytes(self._buffer) if self._speech_ms >= self.min_speech_ms else None
            self.reset()
            return utterance

        # Multi-clause turns (>=900ms speech) get ~1150ms grace so mid-sentence thinking pauses aren't chopped;
        # brief opening fragments (<900ms) get +250ms grace; explicit tight thresholds (<500ms) are honored directly.
        if self.silence_hang_ms < 500:
            effective_hang_ms = self.silence_hang_ms
        elif self._speech_ms >= 900:
            effective_hang_ms = max(self.silence_hang_ms, self.thinking_hang_ms)
        else:
            effective_hang_ms = self.silence_hang_ms + 250
        if self._silence_ms >= effective_hang_ms:
            utterance = bytes(self._buffer) if self._speech_ms >= self.min_speech_ms else None
            self.reset()
            return utterance

        return None

