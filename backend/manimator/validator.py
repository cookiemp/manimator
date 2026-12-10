"""Fast (<10ms) Python AST static validator for generated ManimCE v0.19 scripts.

IMPORTANT: AST validation is a fast fail-early cost saver to catch forbidden imports,
reflection tricks, file-read Mobjects, deprecated ManimGL APIs, and obvious resource
abuse *before* allocating a Modal sandbox. The real security boundary is the
network-blocked, unprivileged, zero-secret Modal Sandbox.
"""

from __future__ import annotations

import ast
import re
import time

from manimator.contracts import ValidationIssue, ValidationResult

ALLOWED_TOP_LEVEL_MODULES: frozenset[str] = frozenset(
    {
        "manim",
        "numpy",
        "math",
        "random",
        "itertools",
        "functools",
        "collections",
        "typing",
        "dataclasses",
        "colorsys",
    }
)

ALLOWED_SCENE_BASES: frozenset[str] = frozenset(
    {
        "Scene",
        "ThreeDScene",
        "MovingCameraScene",
        "ZoomedScene",
        "VectorScene",
        "LinearTransformationScene",
    }
)

FORBIDDEN_BUILTINS: frozenset[str] = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "breakpoint",
        "input",
        "memoryview",
        "exit",
        "quit",
        "help",
        "license",
        "credits",
        "tempconfig",
    }
)

FORBIDDEN_DUNDERS_AND_GADGETS: frozenset[str] = frozenset(
    {
        "__class__",
        "__bases__",
        "__base__",
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__dict__",
        "__code__",
        "__mro__",
        "__import__",
        "__getattribute__",
        "__setattr__",
        "__delattr__",
        "__setitem__",
        "__closure__",
        "__func__",
        "__self__",
        "__loader__",
        "__spec__",
        "__file__",
        "__cached__",
        "__path__",
        "__package__",
        "__reduce__",
        "__reduce_ex__",
        "__getstate__",
        "__setstate__",
        "__traceback__",
        # Frame / generator / coroutine escape gadgets
        "gi_frame",
        "cr_frame",
        "ag_frame",
        "tb_frame",
        "f_builtins",
        "f_globals",
        "f_locals",
        "f_back",
        # Stdlib module leaks on whitelisted modules (random._os, typing.sys)
        "_os",
        "sys",
        "ctypeslib",
    }
)

FORBIDDEN_NUMPY_FILE_OPS: frozenset[str] = frozenset(
    {
        "load",
        "save",
        "savez",
        "savez_compressed",
        "fromfile",
        "loadtxt",
        "genfromtxt",
        "savetxt",
        "memmap",
    }
)

FORBIDDEN_MANIM_APIS: dict[str, str] = {
    "Code": "File-reading mobject `Code` is disallowed in sandboxed renders.",
    "SVGMobject": "File-reading mobject `SVGMobject` is disallowed in sandboxed renders.",
    "ImageMobject": "File-reading mobject `ImageMobject` is disallowed in sandboxed renders.",
    "ImageMobjectFromCamera": "`ImageMobjectFromCamera` is disallowed in sandboxed renders.",
    "add_sound": "File-reading method `add_sound` is disallowed in sandboxed renders.",
    "TexTemplate": "`TexTemplate` is disallowed (cannot inject custom LaTeX preamble).",
    "TexTemplateLibrary": "`TexTemplateLibrary` is disallowed in sandboxed renders.",
    "OpenGLMobject": "OpenGL renderer mobjects are unsupported in headless Cairo rendering.",
    "OpenGLVMobject": "OpenGL renderer mobjects are unsupported in headless Cairo rendering.",
}

DEPRECATED_MANIMGL_APIS: dict[str, str] = {
    "ShowCreation": "Use `Create` instead of deprecated ManimGL `ShowCreation`.",
    "TextMobject": "Use `Text` or `Tex` instead of deprecated ManimGL `TextMobject`.",
    "TexMobject": "Use `MathTex` instead of deprecated ManimGL `TexMobject`.",
    "GraphScene": "Use `Axes` + `axes.plot(...)` instead of deprecated `GraphScene`.",
    "ApplyMethod": "Use `.animate.<method>(...)` instead of deprecated `ApplyMethod`.",
    "FadeInFrom": "Use `FadeIn(mob, shift=...)` instead of deprecated `FadeInFrom`.",
    "FadeOutAndShift": "Use `FadeOut(mob, shift=...)` instead of deprecated `FadeOutAndShift`.",
    "ShowPassingFlashWithThinningStrokeWidth": "Use `ShowPassingFlash` in ManimCE v0.19.",
}

DEPRECATED_METHODS: dict[str, str] = {
    "get_graph": "Use `axes.plot(...)` instead of deprecated `get_graph(...)`.",
}

_BAD_RAW_TEX_SINGLE_RE = re.compile(r"^r'[^']+'$")
_BAD_RAW_TEX_DOUBLE_RE = re.compile(r'^r"[^"]+"$')

MAX_RANGE_LENGTH = 500
MAX_WAIT_SECONDS = 15.0
MAX_RUN_TIME_SECONDS = 15.0
MAX_POW_RESULT = 1_000_000


def _const_number(node: ast.AST) -> float | int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        inner = _const_number(node.operand)
        if inner is not None:
            return -inner if isinstance(node.op, ast.USub) else +inner
    return None


def _is_truthy_constant(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        if isinstance(node.operand, ast.Constant):
            return not bool(node.operand.value)
    return False


def _direct_loop_contains_exit(stmts: list[ast.stmt]) -> bool:
    """Check if statements contain a break/return/raise that exits THIS loop (ignoring nested loops/defs)."""
    for stmt in stmts:
        if isinstance(stmt, (ast.Break, ast.Return, ast.Raise)):
            return True
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # A break inside a nested loop or return inside a nested def does NOT exit the outer loop.
            continue
        if isinstance(stmt, ast.If):
            # Ignore statically-false `if False: break`
            if isinstance(stmt.test, ast.Constant) and not bool(stmt.test.value):
                if _direct_loop_contains_exit(stmt.orelse):
                    return True
            else:
                if _direct_loop_contains_exit(stmt.body) or _direct_loop_contains_exit(stmt.orelse):
                    return True
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            if _direct_loop_contains_exit(stmt.body):
                return True
        elif isinstance(stmt, ast.Try):
            if (
                _direct_loop_contains_exit(stmt.body)
                or _direct_loop_contains_exit(stmt.orelse)
                or _direct_loop_contains_exit(stmt.finalbody)
                or any(_direct_loop_contains_exit(h.body) for h in stmt.handlers)
            ):
                return True
    return False


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _base_name(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _expr_references_config(node: ast.AST) -> bool:
    if isinstance(node, ast.Name) and node.id == "config":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "config":
        return True
    return False


class _ManimASTVisitor(ast.NodeVisitor):
    def __init__(self, source: str) -> None:
        self._source = source
        self.issues: list[ValidationIssue] = []
        self.has_generated_scene = False
        self.generated_scene_valid_base = False
        self.generated_scene_has_construct = False
        self.generated_scene_has_animation = False

        self._valid_scene_bases: set[str] = set(ALLOWED_SCENE_BASES)
        self._itertools_aliases: set[str] = {"itertools"}
        self._numpy_aliases: set[str] = {"numpy", "np"}
        self._imported_infinite_iters: set[str] = set()
        self._in_generated_scene = False
        self._scene_self_param = "self"
        # Track top-level helper functions that call `.play()` / `.wait()`
        self._helpers_with_animation: set[str] = set()
        self._called_functions_in_scene: set[str] = set()

    def _add(self, code: str, message: str, node: ast.AST | None = None) -> None:
        self.issues.append(
            ValidationIssue(
                code=code,
                message=message,
                line=getattr(node, "lineno", None),
                col=getattr(node, "col_offset", None),
            )
        )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top = alias.name.split(".", 1)[0]
            if top not in ALLOWED_TOP_LEVEL_MODULES:
                self._add(
                    "FORBIDDEN_IMPORT",
                    f"Import `{alias.name}` is not allowed. Allowed top-level packages: {sorted(ALLOWED_TOP_LEVEL_MODULES)}.",
                    node,
                )
            elif top == "manim" and "." in alias.name:
                self._add(
                    "FORBIDDEN_MANIM_SUBMODULE",
                    f"Deep submodule import `{alias.name}` is disallowed; use `from manim import *`.",
                    node,
                )
            elif alias.name == "itertools":
                self._itertools_aliases.add(alias.asname or "itertools")
            elif alias.name == "numpy":
                self._numpy_aliases.add(alias.asname or "numpy")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level and node.level > 0:
            self._add("FORBIDDEN_IMPORT", "Relative imports are disallowed.", node)
            return

        module = node.module or ""
        top = module.split(".", 1)[0]
        if top not in ALLOWED_TOP_LEVEL_MODULES:
            self._add(
                "FORBIDDEN_IMPORT",
                f"Import from `{module}` is not allowed.",
                node,
            )
            return

        if top == "manim" and "." in module:
            self._add(
                "FORBIDDEN_MANIM_SUBMODULE",
                f"Deep submodule import from `{module}` is disallowed; use `from manim import *`.",
                node,
            )
            return

        for alias in node.names:
            if top == "manim":
                if alias.name in FORBIDDEN_MANIM_APIS:
                    self._add("FORBIDDEN_MANIM_API", FORBIDDEN_MANIM_APIS[alias.name], node)
                if alias.name in ("config", "tempconfig"):
                    self._add("FORBIDDEN_CONFIG_MUTATION", f"Importing `{alias.name}` from manim is disallowed.", node)
                if alias.name in ALLOWED_SCENE_BASES and alias.asname:
                    self._valid_scene_bases.add(alias.asname)
            elif top == "itertools":
                if alias.name == "*":
                    self._add("INFINITE_LOOP", "Wildcard `from itertools import *` is disallowed.", node)
                elif alias.name in ("count", "cycle", "repeat"):
                    self._imported_infinite_iters.add(alias.asname or alias.name)
            elif top == "numpy":
                if alias.name in FORBIDDEN_NUMPY_FILE_OPS or alias.name == "ctypeslib":
                    self._add("FORBIDDEN_CALL", f"Importing `numpy.{alias.name}` is disallowed.", node)

        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if not self._in_generated_scene:
            # Record top-level helpers that call `<param>.play(...)` or `<param>.wait(...)`.
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr in ("play", "wait")
                ):
                    self._helpers_with_animation.add(node.name)
                    break
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for stmt in node.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and target.id == "CONFIG":
                        self._add(
                            "DEPRECATED_MANIMGL_API",
                            "Class-level `CONFIG` dict is deprecated ManimGL syntax; set attributes in `construct(self)`.",
                            stmt,
                        )

        bases = [_base_name(b) for b in node.bases]
        inherits_valid_scene = any(b in self._valid_scene_bases for b in bases)

        if node.name != "GeneratedScene":
            if inherits_valid_scene:
                self._valid_scene_bases.add(node.name)
            self.generic_visit(node)
            return

        self.has_generated_scene = True
        if inherits_valid_scene:
            self.generated_scene_valid_base = True
        else:
            self._add(
                "INVALID_SCENE_BASE",
                f"`GeneratedScene` must inherit from one of {sorted(ALLOWED_SCENE_BASES)}.",
                node,
            )

        prev_in_scene = self._in_generated_scene
        prev_self_param = self._scene_self_param
        self._in_generated_scene = True

        for item in node.body:
            if isinstance(item, ast.AsyncFunctionDef) and item.name == "construct":
                self._add("INVALID_CONSTRUCT", "`construct` must be a synchronous `def construct(self):`.", item)
            elif isinstance(item, ast.FunctionDef) and item.name == "construct":
                self.generated_scene_has_construct = True
                if item.args.args:
                    self._scene_self_param = item.args.args[0].arg

        self.generic_visit(node)
        self._in_generated_scene = prev_in_scene
        self._scene_self_param = prev_self_param

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in FORBIDDEN_DUNDERS_AND_GADGETS:
            self._add("FORBIDDEN_DUNDER", f"Access to `{node.id}` is disallowed.", node)
        elif node.id in FORBIDDEN_BUILTINS:
            self._add("FORBIDDEN_CALL", f"Reference to `{node.id}` is disallowed.", node)
        elif node.id in FORBIDDEN_MANIM_APIS:
            self._add("FORBIDDEN_MANIM_API", FORBIDDEN_MANIM_APIS[node.id], node)
        elif node.id in DEPRECATED_MANIMGL_APIS:
            self._add("DEPRECATED_MANIMGL_API", DEPRECATED_MANIMGL_APIS[node.id], node)
        elif node.id == "config":
            self._add("FORBIDDEN_CONFIG_MUTATION", "Direct access to Manim `config` is disallowed.", node)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in FORBIDDEN_DUNDERS_AND_GADGETS:
            self._add("FORBIDDEN_DUNDER", f"Attribute `{node.attr}` is disallowed.", node)
        elif node.attr in FORBIDDEN_BUILTINS:
            self._add("FORBIDDEN_CALL", f"Attribute `{node.attr}` is disallowed.", node)
        elif node.attr in FORBIDDEN_MANIM_APIS:
            self._add("FORBIDDEN_MANIM_API", FORBIDDEN_MANIM_APIS[node.attr], node)
        elif node.attr == "config":
            self._add("FORBIDDEN_CONFIG_MUTATION", "Accessing `.config` is disallowed.", node)
        elif node.attr == "get_graph":
            self._add("DEPRECATED_MANIMGL_API", DEPRECATED_METHODS["get_graph"], node)
        elif (
            isinstance(node.value, ast.Name)
            and node.value.id in self._numpy_aliases
            and node.attr in FORBIDDEN_NUMPY_FILE_OPS
        ):
            self._add("FORBIDDEN_CALL", f"NumPy file I/O `{node.value.id}.{node.attr}` is disallowed.", node)
        self.generic_visit(node)

    def visit_While(self, node: ast.While) -> None:
        if _is_truthy_constant(node.test) and not _direct_loop_contains_exit(node.body):
            self._add(
                "INFINITE_LOOP",
                "Unbounded `while <truthy>:` loop without `break`/`return` is disallowed.",
                node,
            )
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Pow):
            # Detect nested exponentiation on either side: `10 ** 10 ** 10` or `(2 ** 19) ** 19`
            if (isinstance(node.right, ast.BinOp) and isinstance(node.right.op, ast.Pow)) or (
                isinstance(node.left, ast.BinOp) and isinstance(node.left.op, ast.Pow)
            ):
                self._add("RESOURCE_ABUSE", "Nested exponentiation is disallowed.", node)
            else:
                left = _const_number(node.left)
                right = _const_number(node.right)
                if left is not None and right is not None:
                    self._check_pow_bounds(left, right, node)
        self.generic_visit(node)

    def _check_pow_bounds(self, left: float | int, right: float | int, node: ast.AST) -> None:
        if abs(left) >= 2 and right > 100:
            self._add("RESOURCE_ABUSE", "Excessive exponentiation literal.", node)
        elif right >= 0:
            try:
                if abs(left**right) > MAX_POW_RESULT:
                    self._add(
                        "RESOURCE_ABUSE",
                        f"Exponentiation literal exceeds safe bound ({MAX_POW_RESULT}).",
                        node,
                    )
            except OverflowError:
                self._add("RESOURCE_ABUSE", "Excessive exponentiation literal.", node)

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node.func)

        # Track animation calls & helper calls inside GeneratedScene
        if self._in_generated_scene:
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == self._scene_self_param
                and node.func.attr in ("play", "wait")
            ):
                self.generated_scene_has_animation = True
            elif isinstance(node.func, ast.Name):
                self._called_functions_in_scene.add(node.func.id)

        # Block 3-arg or starred `type(...)`
        if isinstance(node.func, ast.Name) and node.func.id == "type":
            if len(node.args) != 1 or any(isinstance(a, ast.Starred) for a in node.args):
                self._add("FORBIDDEN_CALL", "Only 1-argument `type(x)` is allowed.", node)

        # Block excessive pow(a, b)
        if isinstance(node.func, ast.Name) and node.func.id == "pow" and len(node.args) >= 2:
            left = _const_number(node.args[0])
            right = _const_number(node.args[1])
            if left is not None and right is not None:
                self._check_pow_bounds(left, right, node)

        # Format-string dunder traversal check (block non-literal receiver or `__` in literal, and str.format)
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("format", "format_map"):
            if isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str):
                if "__" in node.func.value.value:
                    self._add(
                        "FORBIDDEN_DUNDER",
                        "Format string containing `__` attribute traversal is disallowed.",
                        node,
                    )
            else:
                self._add(
                    "FORBIDDEN_DUNDER",
                    "Dynamic `.format()` / `.format_map()` on non-literal strings is disallowed; use f-strings.",
                    node,
                )

        # Invalid MathTex("r'...'") / Tex("r'...'") bug from V1 (ignore genuine Python raw strings like r"r'(t) = r'")
        if name in ("MathTex", "Tex"):
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    segment = (ast.get_source_segment(self._source, arg) or "").lstrip()
                    is_python_raw = segment.startswith(("r'", 'r"', "R'", 'R"'))
                    stripped = arg.value.strip()
                    if not is_python_raw and (
                        _BAD_RAW_TEX_SINGLE_RE.match(stripped)
                        or _BAD_RAW_TEX_DOUBLE_RE.match(stripped)
                    ):
                        self._add(
                            "INVALID_RAW_STRING_TEX",
                            f'Invalid double-quoted raw string in `{name}(...)`. Use `{name}(r"...")` instead of `{name}("r\'...\'")`.',
                            arg,
                        )

        # Infinite itertools helpers
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            if node.func.value.id in self._itertools_aliases and node.func.attr in ("count", "cycle"):
                self._add("INFINITE_LOOP", f"`itertools.{node.func.attr}()` is disallowed.", node)
            if node.func.value.id in self._itertools_aliases and node.func.attr == "repeat":
                if _is_unbounded_repeat(node):
                    self._add("INFINITE_LOOP", "Unbounded `itertools.repeat()` is disallowed.", node)
        elif isinstance(node.func, ast.Name) and node.func.id in self._imported_infinite_iters:
            if node.func.id == "repeat" and not _is_unbounded_repeat(node):
                pass
            else:
                self._add("INFINITE_LOOP", f"Unbounded `{node.func.id}()` is disallowed.", node)

        # Range length cap
        if isinstance(node.func, ast.Name) and node.func.id == "range":
            if len(node.args) == 1:
                stop = _const_number(node.args[0])
                if stop is not None and stop > MAX_RANGE_LENGTH:
                    self._add("RESOURCE_ABUSE", f"`range({stop})` exceeds limit of {MAX_RANGE_LENGTH}.", node)
            elif len(node.args) >= 2:
                start = _const_number(node.args[0])
                stop = _const_number(node.args[1])
                if start is not None and stop is not None and abs(stop - start) > MAX_RANGE_LENGTH:
                    self._add("RESOURCE_ABUSE", f"`range({start}, {stop})` exceeds limit of {MAX_RANGE_LENGTH}.", node)

        # Excessive self.wait(...) or run_time=...
        if (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == self._scene_self_param
            and node.func.attr == "wait"
        ):
            wait_val = None
            if node.args:
                wait_val = _const_number(node.args[0])
            for kw in node.keywords:
                if kw.arg == "duration":
                    wait_val = _const_number(kw.value)
            if wait_val is not None and wait_val > MAX_WAIT_SECONDS:
                self._add(
                    "RESOURCE_ABUSE",
                    f"`self.wait({wait_val})` exceeds maximum single pause of {MAX_WAIT_SECONDS}s.",
                    node,
                )

        for kw in node.keywords:
            if kw.arg == "run_time":
                rt = _const_number(kw.value)
                if rt is not None and rt > MAX_RUN_TIME_SECONDS:
                    self._add(
                        "RESOURCE_ABUSE",
                        f"`run_time={rt}` exceeds maximum animation duration of {MAX_RUN_TIME_SECONDS}s.",
                        kw,
                    )

        self.generic_visit(node)


def _is_unbounded_repeat(node: ast.Call) -> bool:
    if len(node.args) >= 2:
        if isinstance(node.args[1], ast.Constant) and node.args[1].value is None:
            return True
        return False
    for kw in node.keywords:
        if kw.arg == "times":
            if isinstance(kw.value, ast.Constant) and kw.value.value is None:
                return True
            return False
    return True


def validate_manim_code(source: str) -> ValidationResult:
    """Validate generated Python source via AST in <10ms before sandbox allocation."""
    start = time.perf_counter()

    if not source or not source.strip():
        return ValidationResult(
            valid=False,
            issues=(ValidationIssue(code="EMPTY_CODE", message="Generated code is empty."),),
            duration_ms=(time.perf_counter() - start) * 1000.0,
        )

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return ValidationResult(
            valid=False,
            issues=(
                ValidationIssue(
                    code="SYNTAX_ERROR",
                    message=f"SyntaxError: {exc.msg}",
                    line=exc.lineno,
                    col=exc.offset,
                ),
            ),
            duration_ms=(time.perf_counter() - start) * 1000.0,
        )

    visitor = _ManimASTVisitor(source)
    visitor.visit(tree)

    if not visitor.has_generated_scene:
        visitor.issues.append(
            ValidationIssue(
                code="MISSING_SCENE_CLASS",
                message="Script must define `class GeneratedScene(Scene):` (or another ManimCE Scene subclass).",
            )
        )
    else:
        if not visitor.generated_scene_has_construct:
            visitor.issues.append(
                ValidationIssue(
                    code="MISSING_CONSTRUCT",
                    message="`GeneratedScene` must define `def construct(self):`.",
                )
            )
        has_helper_anim = bool(
            visitor._helpers_with_animation & visitor._called_functions_in_scene
        )
        if not visitor.generated_scene_has_animation and not has_helper_anim:
            visitor.issues.append(
                ValidationIssue(
                    code="NO_ANIMATIONS",
                    message="`GeneratedScene` must contain at least one `self.play(...)` or `self.wait(...)` call.",
                )
            )

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    return ValidationResult(
        valid=len(visitor.issues) == 0,
        issues=tuple(visitor.issues),
        duration_ms=elapsed_ms,
    )
