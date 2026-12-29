"""Tests for triagent.video — Reel encoding.

ffmpeg isn't guaranteed locally, so the command construction is asserted
directly; the actual encode is exercised in CI where ffmpeg is preinstalled.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from triagent.video import (
    DEFAULT_DURATION,
    REEL_H,
    REEL_W,
    FFmpegMissing,
    build_reel,
    build_reel_command,
)


class TestBuildReelCommand:
    def test_outputs_reel_dimensions(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"))
        joined = " ".join(cmd)
        assert f"s={REEL_W}x{REEL_H}" in joined

    def test_silent_when_no_audio(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"))
        assert "-an" in cmd
        assert "aac" not in cmd

    def test_includes_audio_when_given(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"), audio_path=Path("a.mp3"))
        assert "a.mp3" in cmd
        assert "aac" in cmd
        assert "-an" not in cmd

    def test_audio_is_trimmed_to_clip(self):
        """A track longer than the clip must not stretch the video."""
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"), audio_path=Path("a.mp3"))
        assert "-shortest" in cmd

    def test_audio_fades_out(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"), audio_path=Path("a.mp3"))
        assert any("afade" in c for c in cmd)

    def test_faststart_for_streaming(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"))
        assert "+faststart" in cmd

    def test_h264_codec(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"))
        assert "libx264" in cmd

    def test_duration_is_honoured(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"), duration=12)
        assert ":d=360:" in " ".join(cmd)

    def test_default_duration_used(self):
        cmd = build_reel_command(Path("f.png"), Path("o.mp4"))
        assert f":d={DEFAULT_DURATION * 30}:" in " ".join(cmd)

    def test_overwrites_existing_output(self):
        assert "-y" in build_reel_command(Path("f.png"), Path("o.mp4"))


class TestBuildReel:
    def test_raises_when_ffmpeg_absent(self, tmp_path):
        with patch("triagent.video.ffmpeg_available", return_value=False):
            with pytest.raises(FFmpegMissing, match="ffmpeg is required"):
                build_reel(tmp_path / "f.png", tmp_path / "o.mp4")

    def test_missing_audio_degrades_to_silent(self, tmp_path):
        """A misconfigured audio path shouldn't kill the whole run."""
        out = tmp_path / "o.mp4"
        out.write_bytes(b"x")
        proc = MagicMock(returncode=0, stderr="")
        with (
            patch("triagent.video.ffmpeg_available", return_value=True),
            patch("triagent.video.subprocess.run", return_value=proc) as run,
        ):
            build_reel(tmp_path / "f.png", out, audio_path=tmp_path / "nope.mp3")
        assert "-an" in run.call_args[0][0]

    def test_raises_on_ffmpeg_failure(self, tmp_path):
        proc = MagicMock(returncode=1, stderr="boom")
        with (
            patch("triagent.video.ffmpeg_available", return_value=True),
            patch("triagent.video.subprocess.run", return_value=proc),
        ):
            with pytest.raises(RuntimeError, match="ffmpeg exited 1"):
                build_reel(tmp_path / "f.png", tmp_path / "o.mp4")


class TestPickMusic:
    def test_returns_none_without_directory(self, tmp_path):
        from triagent.video import pick_music

        assert pick_music(tmp_path / "absent", "2026-08-10") is None

    def test_returns_none_when_empty(self, tmp_path):
        from triagent.video import pick_music

        (tmp_path / "music").mkdir()
        assert pick_music(tmp_path / "music", "2026-08-10") is None

    def test_ignores_non_audio_files(self, tmp_path):
        from triagent.video import pick_music

        d = tmp_path / "music"
        d.mkdir()
        (d / "README.md").write_text("notes")
        assert pick_music(d, "2026-08-10") is None

    def test_picks_an_audio_file(self, tmp_path):
        from triagent.video import pick_music

        d = tmp_path / "music"
        d.mkdir()
        (d / "a.mp3").write_bytes(b"x")
        assert pick_music(d, "2026-08-10").name == "a.mp3"

    def test_same_day_picks_same_track(self, tmp_path):
        """Retries within a day must not swap the music."""
        from triagent.video import pick_music

        d = tmp_path / "music"
        d.mkdir()
        for n in "abcde":
            (d / f"{n}.mp3").write_bytes(b"x")
        assert pick_music(d, "2026-08-10") == pick_music(d, "2026-08-10")


class TestSlideshowCommand:
    def _slides(self, n=3):
        return [Path(f"s{i}.png") for i in range(n)]

    def test_one_input_per_slide(self):
        from triagent.video import build_slideshow_command

        cmd = build_slideshow_command(self._slides(3), Path("o.mp4"))
        assert cmd.count("-i") == 3
        assert "-loop" not in cmd  # see TestRealLength

    def test_concatenates_all_slides(self):
        from triagent.video import build_slideshow_command

        cmd = " ".join(build_slideshow_command(self._slides(3), Path("o.mp4")))
        assert "concat=n=3" in cmd

    def test_outputs_reel_dimensions(self):
        from triagent.video import REEL_H, REEL_W, build_slideshow_command

        cmd = " ".join(build_slideshow_command(self._slides(), Path("o.mp4")))
        assert f"s={REEL_W}x{REEL_H}" in cmd

    def test_silent_without_audio(self):
        from triagent.video import build_slideshow_command

        cmd = build_slideshow_command(self._slides(), Path("o.mp4"))
        assert "-an" in cmd and "aac" not in cmd

    def test_maps_audio_track_when_given(self):
        from triagent.video import build_slideshow_command

        cmd = build_slideshow_command(
            self._slides(3), Path("o.mp4"), audio_path=Path("m.mp3")
        )
        assert "m.mp3" in cmd
        assert "aac" in cmd
        # audio is input index 3 when there are 3 slides
        assert "3:a" in cmd

    def test_audio_never_extends_the_video(self):
        from triagent.video import build_slideshow_command

        cmd = build_slideshow_command(
            self._slides(), Path("o.mp4"), audio_path=Path("m.mp3")
        )
        assert "-shortest" in cmd

    def test_audio_fades_out(self):
        from triagent.video import build_slideshow_command

        cmd = " ".join(
            build_slideshow_command(
                self._slides(), Path("o.mp4"), audio_path=Path("m.mp3")
            )
        )
        assert "afade" in cmd

    def test_rejects_empty_slide_list(self):
        from triagent.video import build_slideshow

        with pytest.raises(ValueError, match="no slides"):
            build_slideshow([], Path("o.mp4"))

    def test_missing_audio_degrades_to_silent(self, tmp_path):
        from unittest.mock import MagicMock, patch
        from triagent.video import build_slideshow

        out = tmp_path / "o.mp4"
        out.write_bytes(b"x")
        proc = MagicMock(returncode=0, stderr="")
        with (
            patch("triagent.video.ffmpeg_available", return_value=True),
            patch("triagent.video.subprocess.run", return_value=proc) as run,
        ):
            build_slideshow([tmp_path / "s.png"], out, audio_path=tmp_path / "no.mp3")
        assert "-an" in run.call_args[0][0]


class TestDurations:
    def test_one_duration_per_slide(self):
        from triagent.video import build_slideshow_command

        cmd = " ".join(build_slideshow_command(
            [Path("a.png"), Path("b.png")], Path("o.mp4"), seconds_per_slide=[2.0, 4.0]
        ))
        assert ":d=60:" in cmd and ":d=120:" in cmd

    def test_a_length_mismatch_is_refused(self):
        from triagent.video import build_slideshow_command

        with pytest.raises(ValueError, match="2 slides but 1"):
            build_slideshow_command(
                [Path("a.png"), Path("b.png")], Path("o.mp4"), seconds_per_slide=[2.0]
            )


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg"
)
class TestRealLength:
    """The argv looked right for months while the video ran until the music stopped,
    stuck on slide one. Only measuring an encoded file catches that."""

    def _seconds(self, path):
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, check=True,
        )
        return float(out.stdout)

    def _stills(self, tmp_path):
        from PIL import Image

        paths = []
        for i, colour in enumerate(("red", "blue")):
            paths.append(tmp_path / f"{i}.png")
            Image.new("RGB", (108, 192), colour).save(paths[-1])
        return paths

    def test_slideshow_lasts_the_sum_of_its_slides(self, tmp_path):
        from triagent.video import build_slideshow

        out = build_slideshow(self._stills(tmp_path), tmp_path / "o.mp4", seconds_per_slide=[1.0, 2.0])
        assert self._seconds(out) == pytest.approx(3.0, abs=0.2)

    def test_single_still_reel_lasts_its_duration(self, tmp_path):
        out = build_reel(self._stills(tmp_path)[0], tmp_path / "o.mp4", duration=1)
        assert self._seconds(out) == pytest.approx(1.0, abs=0.2)
