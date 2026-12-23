"""Background music for videos, generated on the spot: no licence, no key, no network.

Every track is composed here from a seed (key, tempo, chords and rhythm vary with
it), so the music is original and free to post anywhere. It is a calm lo-fi loop:
soft chord pads, a plucked arpeggio, a light kick, snare and hi-hat.

    python -m app.music --video demo.mp4 --out demo-music.mp4 --seed 7

needs only the `ffmpeg` binary.
"""
from __future__ import annotations

import argparse
import math
import random
import shutil
import struct
import subprocess
import tempfile
import wave
from array import array
from pathlib import Path

RATE = 32000

# Chord progressions as scale degrees of a major key (I, vi, IV, V and friends).
PROGRESSIONS = [
    [0, 5, 3, 4],  # I  vi IV V
    [0, 4, 5, 3],  # I  V  vi IV
    [5, 3, 0, 4],  # vi IV I  V
    [0, 3, 5, 4],  # I  IV vi V
]
MAJOR = [0, 2, 4, 5, 7, 9, 11]
ROOTS = {"C": 48, "D": 50, "Eb": 51, "F": 53, "G": 55, "A": 57}  # MIDI numbers


def midi_to_hz(note: float) -> float:
    """Frequency of a MIDI note number (69 = A4 = 440 Hz)."""
    return 440.0 * 2 ** ((note - 69) / 12)


def chord_notes(root: int, degree: int) -> list[int]:
    """A seventh chord built on a scale degree of the major key at `root`."""
    return [root + 12 * ((degree + step) // 7) + MAJOR[(degree + step) % 7] for step in (0, 2, 4, 6)]


def plan_track(seed: int) -> dict:
    """Pick key, tempo and progression from the seed. Pure, so it is easy to test."""
    rng = random.Random(seed)
    key = rng.choice(sorted(ROOTS))
    return {
        "key": key,
        "root": ROOTS[key],
        "bpm": rng.choice([84, 88, 92, 96]),
        "progression": rng.choice(PROGRESSIONS),
        "arp_pattern": rng.choice([[0, 1, 2, 3, 2, 1, 2, 3], [0, 2, 1, 3, 0, 2, 3, 2], [3, 2, 1, 0, 1, 2, 3, 1]]),
    }


def _add(buf: array, start: int, samples) -> None:
    end = min(len(buf), start + len(samples))
    for i in range(start, end):
        buf[i] += samples[i - start]


def _tone(freq: float, seconds: float, attack: float, release: float, volume: float, harmonics=(1.0,)) -> list[float]:
    n = int(seconds * RATE)
    a, r = max(1, int(attack * RATE)), max(1, int(release * RATE))
    step = [2 * math.pi * freq * (h + 1) / RATE for h in range(len(harmonics))]
    out = []
    for i in range(n):
        env = min(1.0, i / a) * min(1.0, (n - i) / r)
        out.append(volume * env * sum(w * math.sin(s * i) for w, s in zip(harmonics, step)))
    return out


def _pluck(freq: float, seconds: float, volume: float) -> list[float]:
    n = int(seconds * RATE)
    w = 2 * math.pi * freq / RATE
    return [volume * math.exp(-6.0 * i / n) * (math.sin(w * i) + 0.3 * math.sin(2 * w * i)) for i in range(n)]


def _kick(volume: float) -> list[float]:
    n = int(0.25 * RATE)
    out, phase = [], 0.0
    for i in range(n):
        t = i / RATE
        phase += 2 * math.pi * (45 + 90 * math.exp(-t * 30)) / RATE
        out.append(volume * math.exp(-t * 14) * math.sin(phase))
    return out


def _noise(seconds: float, decay: float, volume: float, rng: random.Random) -> list[float]:
    n = int(seconds * RATE)
    out, prev = [], 0.0
    for i in range(n):
        prev = 0.6 * prev + 0.4 * (rng.random() * 2 - 1)  # softened white noise
        out.append(volume * math.exp(-decay * i / RATE) * prev)
    return out


def render(seconds: float, seed: int = 0) -> array:
    """Render a mono track of `seconds` at RATE, values in -1..1."""
    plan = plan_track(seed)
    rng = random.Random(seed + 1)
    beat = 60.0 / plan["bpm"]
    bar = 4 * beat
    buf = array("f", [0.0]) * int(seconds * RATE)
    kick, hat = _kick(0.55), _noise(0.05, 60, 0.05, rng)
    snare = _noise(0.18, 18, 0.12, rng)
    bars = math.ceil(seconds / bar)
    for b in range(bars):
        notes = chord_notes(plan["root"], plan["progression"][b % 4])
        t0 = int(b * bar * RATE)
        for note in notes:  # pad
            _add(buf, t0, _tone(midi_to_hz(note), bar + 0.3, 0.4, 0.6, 0.05, (1.0, 0.25, 0.1)))
        _add(buf, t0, _tone(midi_to_hz(notes[0] - 12), bar, 0.02, 0.3, 0.12, (1.0, 0.2)))  # bass
        for k, idx in enumerate(plan["arp_pattern"]):  # eighth-note arpeggio
            _add(buf, t0 + int(k * beat / 2 * RATE), _pluck(midi_to_hz(notes[idx] + 12), beat * 0.9, 0.07))
        for q in range(4):
            tq = t0 + int(q * beat * RATE)
            if q in (0, 2):
                _add(buf, tq, kick)
            if q in (1, 3):
                _add(buf, tq, snare)
            _add(buf, tq, hat)
            _add(buf, tq + int(beat / 2 * RATE), hat)
    peak = max(1e-6, max(abs(v) for v in buf))
    gain = 0.8 / peak
    fade = int(1.5 * RATE)
    n = len(buf)
    for i in range(n):
        env = min(1.0, i / fade, (n - i) / fade)
        buf[i] *= gain * env
    return buf


def write_wav(path: Path, samples: array) -> Path:
    """Save mono 16-bit PCM."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32767)) for v in samples))
    return path


def video_duration(video: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def add_music(video: Path, out: Path, seed: int = 0, volume: float = 0.6) -> Path:
    """Lay a freshly composed track under `video` (any sound it has is replaced)."""
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg is not installed")
    seconds = video_duration(video)
    with tempfile.TemporaryDirectory() as tmp:
        track = write_wav(Path(tmp) / "music.wav", render(seconds + 0.5, seed))
        proc = subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(track),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
            "-af", f"lowpass=f=7000,volume={volume}", "-c:a", "aac", "-b:a", "128k", "-shortest",
            "-movflags", "+faststart", str(out),
        ], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-500:]}")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Add original background music to a video.")
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=0, help="changes key, tempo and chords")
    parser.add_argument("--volume", type=float, default=0.6)
    args = parser.parse_args()
    add_music(args.video, args.out, args.seed, args.volume)
    plan = plan_track(args.seed)
    print(f"{args.out}: {plan['key']} major, {plan['bpm']} bpm")


if __name__ == "__main__":
    main()


__all__ = ["add_music", "render", "plan_track", "chord_notes", "midi_to_hz", "write_wav"]
