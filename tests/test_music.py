import shutil
import subprocess
import wave

import pytest

from app import music


def test_plan_is_stable_per_seed_and_varies():
    assert music.plan_track(5) == music.plan_track(5)
    plans = {tuple(sorted(music.plan_track(s).items(), key=str)) .__repr__() for s in range(12)}
    assert len(plans) > 1


def test_chord_notes_build_a_seventh_chord():
    # C major seventh on degree 0: C E G B
    assert music.chord_notes(48, 0) == [48, 52, 55, 59]
    assert round(music.midi_to_hz(69)) == 440


def test_render_is_normalised_and_fades(tmp_path):
    samples = music.render(3.0, seed=2)
    assert len(samples) == 3 * music.RATE
    assert max(abs(v) for v in samples) <= 0.81
    assert abs(samples[0]) < 1e-3 and abs(samples[-1]) < 1e-2
    path = music.write_wav(tmp_path / "t.wav", samples)
    with wave.open(str(path)) as w:
        assert w.getframerate() == music.RATE and w.getnframes() == len(samples)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_add_music_gives_the_video_a_soundtrack(tmp_path):
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=160x120:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True)
    out = music.add_music(video, tmp_path / "out.mp4", seed=1)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                            "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout
    assert "audio" in probe and "video" in probe
