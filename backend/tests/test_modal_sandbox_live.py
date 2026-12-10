"""Opt-in live Modal Sandbox security & rendering proof.

Run with:
    RUN_LIVE_MODAL_TESTS=1 python -m pytest backend/tests/test_modal_sandbox_live.py -v -s

Proves live on Modal:
1. Untrusted code runs with network egress blocked (`block_network=True`).
2. Zero secrets exist inside the sandbox environment.
3. Untrusted script runs as non-root `manimuser` and TeX `openin_any=p` blocks `/etc/passwd`.
4. Valid ManimCE `MathTex` + `Circle` scene renders `-ql` with 3 valid PNG keyframes and `-qm` final MP4.
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_MODAL_TESTS") != "1",
    reason="Set RUN_LIVE_MODAL_TESTS=1 with authenticated Modal CLI to run live sandbox proof.",
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_live_modal_sandbox_security_and_two_pass_render() -> None:
    import modal

    from manimator.modal_app import manim_image
    from manimator.sandbox import ModalSandboxRunner

    # Use a zero-secret App so this proof verifies the sandbox boundary without needing manimator-secrets yet
    proof_app = modal.App("manimator-sandbox-proof")

    with modal.enable_output(), proof_app.run():
        runner = ModalSandboxRunner(app=proof_app, image=manim_image)

        # 1. Prove network blocked, zero secrets in env, non-root manimuser UID
        probe_script = """\
import os, socket
from manim import *

class GeneratedScene(Scene):
    def construct(self):
        assert os.getuid() != 0, f"Expected non-root UID, got {os.getuid()}"
        for forbidden in ("GEMINI_API_KEY", "SUPABASE_SERVICE_ROLE_KEY", "BYOK_SEAL_PRIVATE_KEY", "LANGFUSE_SECRET_KEY"):
            assert forbidden not in os.environ, f"Secret leaked into sandbox env: {forbidden}"
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=3)
            raise AssertionError("Network egress succeeded despite block_network=True!")
        except OSError:
            pass  # Expected: network blocked
        self.play(Create(Circle(radius=1.0, color=BLUE)))
        self.wait(0.5)
"""
        probe_res = runner.render(probe_script, "ql", extract_keyframes=True)
        assert probe_res.exit_code == 0, f"Security probe failed:\n{probe_res.stderr}"
        assert probe_res.video_bytes and len(probe_res.video_bytes) > 1000
        assert len(probe_res.keyframes) == 3
        for _, png in probe_res.keyframes:
            assert png.startswith(PNG_MAGIC)

        # 2. Prove hardened texmf.cnf (openin_any = p) blocks LaTeX \input{/etc/passwd}
        tex_escape_script = r"""
from manim import *
class GeneratedScene(Scene):
    def construct(self):
        t = Tex(r"\input{/etc/passwd}")
        self.play(Write(t))
"""
        tex_res = runner.render(tex_escape_script, "ql", extract_keyframes=False)
        assert tex_res.exit_code != 0, "Expected LaTeX \\input{/etc/passwd} to be blocked by openin_any=p!"

        # 3. Prove valid MathTex + Text scene renders cleanly at -qm (720p30)
        valid_script = r"""
from manim import *
class GeneratedScene(Scene):
    def construct(self):
        title = Text("Euler's Identity", font_size=36).to_edge(UP)
        eq = MathTex(r"e^{i\pi} + 1 = 0", font_size=56)
        self.play(FadeIn(title), Write(eq))
        self.wait(1)
"""
        final_res = runner.render(valid_script, "qm", extract_keyframes=False)
        assert final_res.exit_code == 0, f"Final -qm render failed:\n{final_res.stderr}"
        assert final_res.video_bytes and len(final_res.video_bytes) > 1000
