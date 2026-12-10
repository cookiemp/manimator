"""Isolated Manim sandbox execution seam (SandboxRunner protocol + ModalSandboxRunner + FakeSandboxRunner)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Quality = Literal["ql", "qm"]

DRAFT_TIMEOUT_SECONDS = 45
FINAL_TIMEOUT_SECONDS = 90
MAX_VIDEO_BYTES = 12 * 1024 * 1024  # 12 MB cap
MAX_KEYFRAME_BYTES = 2 * 1024 * 1024  # 2 MB cap per PNG
MAX_STDERR_BYTES = 8 * 1024  # 8 KB cap

# Root-owned 0700 runner baked into /opt/manim_runner.py inside manim_image.
# Drops privileges to `manimuser`, runs ManimCE with rlimits and thread caps, drains stdout/stderr
# into a bounded 8 KB tail buffer (zero RAM flood), kills all manimuser processes on exit, walks
# every path component with O_DIRECTORY|O_NOFOLLOW + O_NONBLOCK + uid check before copying into
# root-only /tmp/verified/, validates stream/duration/dimensions via ffprobe, re-encodes if >12 MB,
# and extracts 3 clamped PNG keyframes.
MANIM_RUNNER_SCRIPT = r'''#!/usr/bin/env python3
import json
import math
import os
import pwd
import resource
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

MAX_VIDEO_BYTES = 12 * 1024 * 1024
MAX_KEYFRAME_BYTES = 2 * 1024 * 1024
MAX_STDERR_BYTES = 8 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _write_result(verified_dir: str, payload: dict) -> None:
    with open(os.path.join(verified_dir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f)


def _kill_manimuser(uid: int) -> None:
    try:
        subprocess.run(["pkill", "-9", "-u", str(uid)], check=False, timeout=5)
    except Exception:
        pass


def _copy_regular_nofollow_under(
    base_dir: str,
    rel_parts: list[str],
    dst: str,
    expected_uid: int,
    max_bytes: int,
) -> int:
    """Walk every directory component with O_NOFOLLOW|O_DIRECTORY and open final file with O_NONBLOCK."""
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)

    dfd = os.open(base_dir, dir_flags)
    fd = -1
    try:
        for part in rel_parts[:-1]:
            next_dfd = os.open(part, dir_flags, dir_fd=dfd)
            os.close(dfd)
            dfd = next_dfd
            st_dir = os.fstat(dfd)
            if not stat.S_ISDIR(st_dir.st_mode) or st_dir.st_uid != expected_uid:
                raise RuntimeError(f"Directory ownership/type check failed for {part}")

        fd = os.open(rel_parts[-1], file_flags, dir_fd=dfd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError("Output artifact is not a regular file.")
        if st.st_uid != expected_uid:
            raise RuntimeError("Output artifact UID mismatch.")
        if st.st_size <= 0:
            raise RuntimeError("Output artifact is empty.")
        if st.st_size > max_bytes:
            raise RuntimeError(f"Output artifact exceeds {max_bytes} bytes.")

        written = 0
        with os.fdopen(fd, "rb") as fin, open(dst, "wb") as fout:
            fd = -1  # owned by fin
            while True:
                chunk = fin.read(65536)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise RuntimeError(f"Output artifact exceeded {max_bytes} bytes during copy.")
                fout.write(chunk)
        return written
    finally:
        if fd >= 0:
            os.close(fd)
        if dfd >= 0:
            os.close(dfd)


def _ffprobe_validate(video_path: str) -> float:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height:format=duration",
            "-of",
            "json",
            video_path,
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {proc.stderr[-500:]}")
    info = json.loads(proc.stdout)
    streams = info.get("streams") or []
    if not streams:
        raise RuntimeError("No video stream found in rendered MP4.")
    stream = streams[0]
    codec = str(stream.get("codec_name") or "").lower()
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    duration = float((info.get("format") or {}).get("duration") or 0.0)
    if codec != "h264":
        raise RuntimeError(f"Unexpected video codec: {codec}")
    if width <= 0 or height <= 0 or width > 1280 or height > 720:
        raise RuntimeError(f"Video dimensions out of bounds: {width}x{height}")
    if not math.isfinite(duration) or not (0.2 <= duration <= 120.0):
        raise RuntimeError(f"Video duration out of bounds: {duration}")
    return duration


def _extract_keyframes(video_path: str, verified_dir: str, duration: float) -> list[str]:
    names: list[str] = []
    for label, pct in (("frame_25.png", 0.25), ("frame_60.png", 0.60), ("frame_95.png", 0.95)):
        ts = min(duration * pct, max(0.0, duration - 0.1))
        out_path = os.path.join(verified_dir, label)
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{ts:.3f}",
                "-i",
                video_path,
                "-frames:v",
                "1",
                "-threads",
                "2",
                out_path,
            ],
            capture_output=True,
            timeout=15,
        )
        if proc.returncode != 0 or not os.path.isfile(out_path):
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-sseof",
                    "-0.1",
                    "-i",
                    video_path,
                    "-frames:v",
                    "1",
                    "-threads",
                    "2",
                    out_path,
                ],
                capture_output=True,
                timeout=15,
            )
        if os.path.isfile(out_path) and os.path.getsize(out_path) <= MAX_KEYFRAME_BYTES:
            with open(out_path, "rb") as f:
                if f.read(8) == PNG_MAGIC:
                    names.append(label)
    return names


def _drain_bounded_tail(pipe, tail_holder: list[bytes], limit: int = MAX_STDERR_BYTES) -> None:
    buf = bytearray()
    try:
        while True:
            chunk = pipe.read(4096)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > limit * 2:
                del buf[:-limit]
    except Exception:
        pass
    finally:
        tail_holder.append(bytes(buf[-limit:]))
        try:
            pipe.close()
        except Exception:
            pass


def main() -> int:
    quality = sys.argv[1] if len(sys.argv) > 1 else "ql"
    extract_kf = (sys.argv[2] if len(sys.argv) > 2 else "0") == "1"
    timeout_s = int(sys.argv[3]) if len(sys.argv) > 3 else 45

    work_dir = "/tmp/work"
    verified_dir = "/tmp/verified"
    shutil.rmtree(work_dir, ignore_errors=True)
    shutil.rmtree(verified_dir, ignore_errors=True)
    os.makedirs(work_dir, mode=0o700, exist_ok=True)
    os.makedirs(verified_dir, mode=0o700, exist_ok=True)

    pw = pwd.getpwnam("manimuser")
    os.chown(work_dir, pw.pw_uid, pw.pw_gid)

    scene_dst = os.path.join(work_dir, "scene.py")
    shutil.copyfile("/tmp/scene.py", scene_dst)
    os.chown(scene_dst, pw.pw_uid, pw.pw_gid)
    os.chmod(scene_dst, 0o644)

    def _drop_privs() -> None:
        os.setsid()
        os.setgid(pw.pw_gid)
        os.setuid(pw.pw_uid)
        resource.setrlimit(resource.RLIMIT_CPU, (timeout_s + 5, timeout_s + 5))
        resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
        resource.setrlimit(resource.RLIMIT_FSIZE, (100 * 1024 * 1024, 100 * 1024 * 1024))

    clean_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": pw.pw_dir,
        "USER": "manimuser",
        "TMPDIR": work_dir,
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "MALLOC_ARENA_MAX": "2",
    }

    cmd = [
        "manim",
        f"-{quality}",
        "--media_dir",
        os.path.join(work_dir, "media"),
        "--output_file",
        "output.mp4",
        scene_dst,
        "GeneratedScene",
    ]

    t0 = time.monotonic()
    timed_out = False
    exit_code = 1
    tail_holder: list[bytes] = []

    proc = subprocess.Popen(
        cmd,
        cwd=work_dir,
        env=clean_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        preexec_fn=_drop_privs,
    )
    reader = threading.Thread(
        target=_drain_bounded_tail,
        args=(proc.stdout, tail_holder, MAX_STDERR_BYTES),
        daemon=True,
    )
    reader.start()

    try:
        try:
            exit_code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            exit_code = 124
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                proc.kill()
            _kill_manimuser(pw.pw_uid)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
    finally:
        _kill_manimuser(pw.pw_uid)
        reader.join(timeout=2)

    stderr_text = (tail_holder[0] if tail_holder else b"").decode("utf-8", errors="replace")
    duration_ms = int((time.monotonic() - t0) * 1000)
    if timed_out or exit_code != 0:
        _write_result(
            verified_dir,
            {
                "exit_code": exit_code,
                "timed_out": timed_out,
                "video_too_large": False,
                "stderr": stderr_text,
                "duration_ms": duration_ms,
                "keyframes": [],
            },
        )
        return 0

    quality_dir = "480p15" if quality == "ql" else "720p30"
    rel_parts = ["media", "videos", "scene", quality_dir, "output.mp4"]
    verified_mp4 = os.path.join(verified_dir, "output.mp4")

    try:
        raw_size = _copy_regular_nofollow_under(
            work_dir, rel_parts, verified_mp4, pw.pw_uid, 50 * 1024 * 1024
        )
        video_duration = _ffprobe_validate(verified_mp4)

        if raw_size > MAX_VIDEO_BYTES:
            reencoded = os.path.join(verified_dir, "reencoded.mp4")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    verified_mp4,
                    "-c:v",
                    "libx264",
                    "-crf",
                    "28",
                    "-threads",
                    "2",
                    "-movflags",
                    "+faststart",
                    reencoded,
                ],
                capture_output=True,
                timeout=30,
                check=True,
            )
            os.replace(reencoded, verified_mp4)
            if os.path.getsize(verified_mp4) > MAX_VIDEO_BYTES:
                os.remove(verified_mp4)
                _write_result(
                    verified_dir,
                    {
                        "exit_code": 42,
                        "timed_out": False,
                        "video_too_large": True,
                        "stderr": "Rendered video exceeded 12 MB even after CRF-28 re-encode.",
                        "duration_ms": duration_ms,
                        "keyframes": [],
                    },
                )
                return 0

        keyframes = _extract_keyframes(verified_mp4, verified_dir, video_duration) if extract_kf else []
        _write_result(
            verified_dir,
            {
                "exit_code": 0,
                "timed_out": False,
                "video_too_large": False,
                "stderr": stderr_text,
                "duration_ms": duration_ms,
                "keyframes": keyframes,
            },
        )
    except Exception as exc:
        _write_result(
            verified_dir,
            {
                "exit_code": 1,
                "timed_out": False,
                "video_too_large": False,
                "stderr": f"Post-render verification failed: {exc}\n{stderr_text}"[-MAX_STDERR_BYTES:],
                "duration_ms": duration_ms,
                "keyframes": [],
            },
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    video_bytes: bytes | None = None
    keyframes: tuple[tuple[str, bytes], ...] = field(default_factory=tuple)
    stderr: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    video_too_large: bool = False


@runtime_checkable
class SandboxRunner(Protocol):
    """Deep isolated execution seam: script in -> verified MP4 + keyframes + truncated stderr out."""

    def render(
        self,
        script: str,
        quality: Quality,
        *,
        extract_keyframes: bool = False,
    ) -> SandboxResult: ...


class FakeSandboxRunner:
    """Deterministic in-memory SandboxRunner test double."""

    def __init__(self, outcomes: list[SandboxResult] | None = None) -> None:
        self._outcomes: list[SandboxResult] = list(outcomes or [])
        self.calls: list[tuple[str, Quality, bool]] = []

    def render(
        self,
        script: str,
        quality: Quality,
        *,
        extract_keyframes: bool = False,
    ) -> SandboxResult:
        self.calls.append((script, quality, extract_keyframes))
        if not self._outcomes:
            return SandboxResult(exit_code=0, video_bytes=b"FAKE_MP4", duration_ms=100)
        return self._outcomes.pop(0)


class ModalSandboxRunner:
    """Production SandboxRunner executing untrusted Manim scripts inside a network-blocked Modal Sandbox."""

    def __init__(
        self,
        *,
        app: Any,
        image: Any,
        draft_timeout_s: int = DRAFT_TIMEOUT_SECONDS,
        final_timeout_s: int = FINAL_TIMEOUT_SECONDS,
        cpu: float = 2.0,
        memory_mb: int = 2048,
    ) -> None:
        self._app = app
        self._image = image
        self._draft_timeout_s = draft_timeout_s
        self._final_timeout_s = final_timeout_s
        self._cpu = cpu
        self._memory_mb = memory_mb

    def render(
        self,
        script: str,
        quality: Quality,
        *,
        extract_keyframes: bool = False,
    ) -> SandboxResult:
        import modal

        render_timeout = self._draft_timeout_s if quality == "ql" else self._final_timeout_s
        exec_timeout = render_timeout + 120
        sandbox_timeout = max(180, render_timeout + 150)
        t0 = time.perf_counter()

        sb = modal.Sandbox.create(
            "sleep",
            str(sandbox_timeout),
            image=self._image,
            app=self._app,
            block_network=True,
            timeout=sandbox_timeout,
            cpu=self._cpu,
            memory=self._memory_mb,
            secrets=[],
        )
        try:
            sb.filesystem.write_text(script, "/tmp/scene.py")

            proc = sb.exec(
                "python",
                "/opt/manim_runner.py",
                quality,
                "1" if extract_keyframes else "0",
                str(render_timeout),
                timeout=exec_timeout,
            )
            try:
                proc.wait()
            except TimeoutError:
                return SandboxResult(
                    exit_code=124,
                    stderr="Sandbox runner timed out before completing.",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    timed_out=True,
                )

            try:
                meta = json.loads(sb.filesystem.read_text("/tmp/verified/result.json"))
            except Exception as exc:
                rc = getattr(proc, "returncode", None)
                return SandboxResult(
                    exit_code=int(rc) if isinstance(rc, int) and rc != 0 else 1,
                    stderr=f"Sandbox exited without result.json ({type(exc).__name__}).",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    timed_out=(rc == 124),
                )

            exit_code = int(meta.get("exit_code", 1))
            timed_out = bool(meta.get("timed_out", False))
            video_too_large = bool(meta.get("video_too_large", False))
            stderr = str(meta.get("stderr", ""))[-MAX_STDERR_BYTES:]
            duration_ms = int(meta.get("duration_ms") or (time.perf_counter() - t0) * 1000)

            if exit_code != 0:
                return SandboxResult(
                    exit_code=exit_code,
                    stderr=stderr,
                    duration_ms=duration_ms,
                    timed_out=timed_out,
                    video_too_large=video_too_large,
                )

            video_bytes = sb.filesystem.read_bytes("/tmp/verified/output.mp4")

            keyframes: list[tuple[str, bytes]] = []
            for kf_name in meta.get("keyframes") or []:
                keyframes.append((str(kf_name), sb.filesystem.read_bytes(f"/tmp/verified/{kf_name}")))

            return SandboxResult(
                exit_code=0,
                video_bytes=video_bytes,
                keyframes=tuple(keyframes),
                stderr=stderr,
                duration_ms=duration_ms,
            )
        finally:
            try:
                sb.terminate()
            except Exception:
                pass
