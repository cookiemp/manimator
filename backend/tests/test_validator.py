"""Unit and adversarial security tests for the <10ms ManimCE AST static validator."""

from __future__ import annotations

import pytest

from manimator.validator import validate_manim_code

VALID_SCENE = """\
from manim import *
import numpy as np
import math

class CustomBadge(VGroup):
    def __init__(self, label: str, **kwargs):
        super().__init__(**kwargs)
        self.add(Circle(radius=0.5), Text(label))

class GeneratedScene(Scene):
    def _animate_intro(self):
        eq = MathTex(r"e^{i\\pi} + 1 = 0")
        self.play(Write(eq))
        self.wait(1)

    def construct(self):
        self._animate_intro()
        axes = Axes(x_range=[-3, 3, 1], y_range=[-2, 2, 1])
        curve = axes.plot(lambda x: np.sin(x), color=BLUE)
        self.play(Create(axes), Create(curve))
        self.wait(1)
"""


def test_valid_scene_passes_fast() -> None:
    result = validate_manim_code(VALID_SCENE)
    assert result.valid is True, result.format_feedback()
    assert result.issues == ()
    assert result.duration_ms < 25.0  # Typically <2ms


def test_syntax_error_and_empty_code() -> None:
    assert validate_manim_code("").valid is False
    res = validate_manim_code("class GeneratedScene(Scene):\n  def construct(self):\n    self.play(")
    assert res.valid is False
    assert res.issues[0].code == "SYNTAX_ERROR"


def test_missing_scene_construct_or_animations() -> None:
    no_scene = "from manim import *\nx = 1\n"
    assert any(i.code == "MISSING_SCENE_CLASS" for i in validate_manim_code(no_scene).issues)

    no_anim = """\
from manim import *
class GeneratedScene(Scene):
    def construct(self):
        self.add(Circle(radius=1))
"""
    assert any(i.code == "NO_ANIMATIONS" for i in validate_manim_code(no_anim).issues)


@pytest.mark.parametrize(
    ("snippet", "expected_code"),
    [
        ("import os\n", "FORBIDDEN_IMPORT"),
        ("import subprocess\n", "FORBIDDEN_IMPORT"),
        ("from pathlib import Path\n", "FORBIDDEN_IMPORT"),
        ("import requests\n", "FORBIDDEN_IMPORT"),
        ("import manim.utils.file_ops\n", "FORBIDDEN_MANIM_SUBMODULE"),
        ("from manim._config import config\n", "FORBIDDEN_MANIM_SUBMODULE"),
        ("from manim import config\n", "FORBIDDEN_CONFIG_MUTATION"),
        ("x = open('/etc/passwd')\n", "FORBIDDEN_CALL"),
        ("x = eval('1+1')\n", "FORBIDDEN_CALL"),
        ("x = getattr(self, 'play')\n", "FORBIDDEN_CALL"),
        ("x = type('Evil', (), {})\n", "FORBIDDEN_CALL"),
        ("x = ().__class__.__bases__[0].__subclasses__()\n", "FORBIDDEN_DUNDER"),
        ("x = '{0.__init__.__globals__}'.format(self)\n", "FORBIDDEN_DUNDER"),
        ("config.pixel_height = 4000\n", "FORBIDDEN_CONFIG_MUTATION"),
        ("c = Code(file_name='/etc/passwd')\n", "FORBIDDEN_MANIM_API"),
        ("s = SVGMobject('/etc/passwd')\n", "FORBIDDEN_MANIM_API"),
        ("i = ImageMobject('/etc/passwd')\n", "FORBIDDEN_MANIM_API"),
        ("self.add_sound('/etc/passwd')\n", "FORBIDDEN_MANIM_API"),
        ("t = TexTemplate()\n", "FORBIDDEN_MANIM_API"),
        ("self.play(ShowCreation(Circle()))\n", "DEPRECATED_MANIMGL_API"),
        ("t = TextMobject('hi')\n", "DEPRECATED_MANIMGL_API"),
        ("m = MathTex(\"r'x^2'\")\n", "INVALID_RAW_STRING_TEX"),
        ("while 1:\n    pass\n", "INFINITE_LOOP"),
        ("import itertools\nfor _ in itertools.count():\n    pass\n", "INFINITE_LOOP"),
        ("for _ in range(1000):\n    pass\n", "RESOURCE_ABUSE"),
        ("x = 10 ** 10 ** 10\n", "RESOURCE_ABUSE"),
        ("self.wait(30)\n", "RESOURCE_ABUSE"),
        ("self.play(Create(Circle()), run_time=25)\n", "RESOURCE_ABUSE"),
        # Regression tests from Slice 1.1 adversarial review
        ("f = open\nf('/etc/passwd')\n", "FORBIDDEN_CALL"),
        ("e = eval\ne('1+1')\n", "FORBIDDEN_CALL"),
        ("tc = tempconfig\ntc({'pixel_height': 4000})\n", "FORBIDDEN_CALL"),
        ("import random\nrandom._os.getcwd()\n", "FORBIDDEN_DUNDER"),
        ("import numpy as np\nnp.load('/etc/passwd')\n", "FORBIDDEN_CALL"),
        ("s = '{0.__init__.__globals__}'\ns.format(self)\n", "FORBIDDEN_DUNDER"),
        ("config.update({'pixel_height': 4000})\n", "FORBIDDEN_CONFIG_MUTATION"),
        ("while not False:\n    pass\n", "INFINITE_LOOP"),
        ("while True:\n    for _ in [1]:\n        break\n", "INFINITE_LOOP"),
        ("from itertools import *\n", "INFINITE_LOOP"),
        ("import itertools\nitertools.repeat(1, times=None)\n", "INFINITE_LOOP"),
        ("x = 10 ** +1000\n", "RESOURCE_ABUSE"),
        ("x = (2 ** 19) ** 19\n", "RESOURCE_ABUSE"),
        ("x = pow(10, 1000000)\n", "RESOURCE_ABUSE"),
        ("self.wait(+30)\n", "RESOURCE_ABUSE"),
    ],
)
def test_adversarial_and_deprecated_patterns_blocked(snippet: str, expected_code: str) -> None:
    indented = "\n".join("        " + line for line in snippet.splitlines())
    code = f"""\
from manim import *
class GeneratedScene(Scene):
    def construct(self):
{indented}
        self.play(Create(Circle(radius=1)))
"""
    result = validate_manim_code(code)
    assert result.valid is False, f"Expected failure ({expected_code}) for:\n{snippet}"
    assert any(i.code == expected_code for i in result.issues), (
        f"Expected {expected_code}, got {[i.code for i in result.issues]}"
    )


def test_valid_manimce_edge_cases_pass_without_false_positives() -> None:
    # Scene alias, local subclass, helper function animation, prime notation MathTex
    code = """\
from manim import Scene as BaseScene, Circle, Create, MathTex

def animate_intro(scene):
    eq = MathTex(r"r'(t) = r'")
    scene.play(Create(Circle(radius=1)), Create(eq))

class HelperScene(BaseScene):
    pass

class GeneratedScene(HelperScene):
    def construct(scene):
        animate_intro(scene)
"""
    res = validate_manim_code(code)
    assert res.valid is True, res.format_feedback()


def test_async_construct_rejected() -> None:
    code = """\
from manim import *
class GeneratedScene(Scene):
    async def construct(self):
        self.play(Create(Circle(radius=1)))
"""
    res = validate_manim_code(code)
    assert res.valid is False
    assert any(i.code == "INVALID_CONSTRUCT" for i in res.issues)
