"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ArrowRight, Pause, Play } from "lucide-react";

type DemoId = "euler" | "gradient" | "fourier" | "lorenz";

interface DemoScene {
  id: DemoId;
  label: string;
  formula: string;
  prompt: string;
  code: string;
  renderNote: string;
}

const DEMO_SCENES: ReadonlyArray<DemoScene> = [
  {
    id: "euler",
    label: "Euler's identity",
    formula: "e^(i*pi) + 1 = 0",
    prompt:
      "Show a step-by-step geometric derivation of Euler's identity e^(i*pi) + 1 = 0 on the unit circle from theta = 0 to pi.",
    renderNote: "720p30 MP4 · 3 keyframes passed Visual QA",
    code: `class GeneratedScene(Scene):
    def construct(self):
        plane = ComplexPlane(x_range=[-2, 2], y_range=[-2, 2])
        circle = Circle(radius=1, color=BLUE_C)
        theta = ValueTracker(0.0)
        dot = always_redraw(lambda: Dot(
            plane.n2p(np.exp(1j * theta.get_value())),
            color=YELLOW_C,
        ))
        self.play(Create(plane), Create(circle))
        self.add(dot)
        self.play(theta.animate.set_value(PI), run_time=4)`,
  },
  {
    id: "gradient",
    label: "Gradient descent",
    formula: "x_(t+1) = x_t - alpha * f'(x_t)",
    prompt:
      "Visualize gradient descent on f(x) = 0.28x^2 + 0.45*sin(2.4x) with a tangent line and a rolling dot taking 6 labeled steps toward the minimum.",
    renderNote: "720p30 MP4 · AST & Visual QA verified",
    code: `class GeneratedScene(Scene):
    def construct(self):
        axes = Axes(x_range=[-3, 3, 1], y_range=[-1, 3, 1])
        curve = axes.plot(
            lambda x: 0.28 * x**2 + 0.45 * np.sin(2.4 * x),
            color=BLUE_C,
        )
        x_val = ValueTracker(2.35)
        dot = always_redraw(lambda: Dot(
            axes.c2p(x_val.get_value(), f(x_val.get_value())),
            color=AMBER,
        ))
        self.play(Create(axes), Create(curve))
        self.play(x_val.animate.set_value(-0.55), run_time=4)`,
  },
  {
    id: "fourier",
    label: "Fourier epicycles",
    formula: "f(t) = sum (4 / n*pi) * sin(n*omega*t)",
    prompt:
      "Animate three rotating Fourier epicycles (n = 1, 3, 5) tracing a live square wave approximation across a coordinate grid.",
    renderNote: "720p30 MP4 · Zero overlap or clipped labels",
    code: `class GeneratedScene(Scene):
    def construct(self):
        harmonics = [1, 3, 5]
        t = ValueTracker(0.0)
        circles = VGroup(*[
            Circle(radius=1.2 / n, color=BLUE_B, stroke_opacity=0.6)
            for n in harmonics
        ])
        wave = TracedPath(tip_point, stroke_color=YELLOW_C)
        self.play(Create(circles))
        self.add(wave)
        self.play(t.animate.set_value(TAU), run_time=5)`,
  },
  {
    id: "lorenz",
    label: "Lorenz attractor",
    formula: "dx/dt = 10(y-x), dy/dt = x(28-z)-y",
    prompt:
      "Render a 3D Lorenz strange attractor (sigma=10, rho=28, beta=8/3) with two trajectories starting 0.001 apart to show chaotic divergence on the butterfly wings.",
    renderNote: "720p30 3D · Dual chaotic RK4 trajectories",
    code: `class GeneratedScene(ThreeDScene):
    def construct(self):
        self.set_camera_orientation(phi=72 * DEGREES, theta=-45 * DEGREES)
        axes = ThreeDAxes(x_range=[-25, 25, 10], y_range=[-30, 30, 10], z_range=[0, 50, 10])
        orbit_a = VMobject(color=BLUE_C).set_points_smoothly(rk4_lorenz(0.1, 0.0, 0.0))
        orbit_b = VMobject(color=YELLOW_C).set_points_smoothly(rk4_lorenz(0.101, 0.0, 0.0))
        self.add(axes)
        self.begin_ambient_camera_rotation(rate=0.18)
        self.play(Create(orbit_a), Create(orbit_b), run_time=6)`,
  },
];

type Vec3 = readonly [number, number, number];

function integrateLorenz(x0: number, y0: number, z0: number, steps: number, dt: number): Vec3[] {
  const sigma = 10;
  const rho = 28;
  const beta = 8 / 3;
  const deriv = (x: number, y: number, z: number): Vec3 => [
    sigma * (y - x),
    x * (rho - z) - y,
    x * y - beta * z,
  ];
  const pts: Vec3[] = [];
  let x = x0;
  let y = y0;
  let z = z0;
  for (let i = 0; i < steps; i++) {
    pts.push([x, y, z]);
    const [k1x, k1y, k1z] = deriv(x, y, z);
    const [k2x, k2y, k2z] = deriv(x + 0.5 * dt * k1x, y + 0.5 * dt * k1y, z + 0.5 * dt * k1z);
    const [k3x, k3y, k3z] = deriv(x + 0.5 * dt * k2x, y + 0.5 * dt * k2y, z + 0.5 * dt * k2z);
    const [k4x, k4y, k4z] = deriv(x + dt * k3x, y + dt * k3y, z + dt * k3z);
    x += (dt / 6) * (k1x + 2 * k2x + 2 * k3x + k4x);
    y += (dt / 6) * (k1y + 2 * k2y + 2 * k3y + k4y);
    z += (dt / 6) * (k1z + 2 * k2z + 2 * k3z + k4z);
  }
  return pts;
}

const LORENZ_WARMUP = 450;
const LORENZ_STEPS = 2000;
const LORENZ_RAW_A = integrateLorenz(1.0, 1.0, 1.0, LORENZ_WARMUP + LORENZ_STEPS, 0.0085);
const LORENZ_A = LORENZ_RAW_A.slice(LORENZ_WARMUP);
// Branch orbit B from the warmed-up attractor state with a tiny perturbation so divergence happens in-view
const LORENZ_B_START = LORENZ_A[0];
const LORENZ_B = integrateLorenz(
  LORENZ_B_START[0] + 0.04,
  LORENZ_B_START[1],
  LORENZ_B_START[2],
  LORENZ_STEPS,
  0.0085
);

function drawLorenz(ctx: CanvasRenderingContext2D, w: number, h: number, phase: number) {
  const cx = w * 0.5;
  const cy = h * 0.54;
  const scale = Math.min(w, h) * 0.015;
  const yaw = phase * Math.PI * 2 * 0.45 + 0.55;
  const cosY = Math.cos(yaw);
  const sinY = Math.sin(yaw);
  const pitch = 0.24;
  const cosP = Math.cos(pitch);
  const sinP = Math.sin(pitch);

  const project = ([x, y, z]: Vec3): [number, number] => {
    const zCentered = z - 25;
    const rx = x * cosY - y * sinY;
    const ry = x * sinY + y * cosY;
    const rz = zCentered * cosP - ry * sinP;
    const depth = 1 / (1 + (ry * cosP + zCentered * sinP) * 0.006);
    return [cx + rx * scale * depth, cy - rz * scale * depth];
  };

  // Full symmetric 3D axes centered at (0, 0, 25) so both butterfly wings sit cleanly inside
  ctx.strokeStyle = "rgba(147, 162, 184, 0.24)";
  ctx.lineWidth = 1;
  const axisPairs: ReadonlyArray<readonly [Vec3, Vec3, string]> = [
    [[-24, 0, 25], [24, 0, 25], "x"],
    [[0, -24, 25], [0, 24, 25], "y"],
    [[0, 0, 3], [0, 0, 48], "z"],
  ];
  ctx.fillStyle = "rgba(147, 162, 184, 0.65)";
  ctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
  for (const [a, b, label] of axisPairs) {
    const [ax, ay] = project(a);
    const [bx, by] = project(b);
    ctx.beginPath();
    ctx.moveTo(ax, ay);
    ctx.lineTo(bx, by);
    ctx.stroke();
    ctx.fillText(label, bx + 5, by + 4);
  }

  // Faint full attractor manifold so both butterfly wings are legible from frame 1
  ctx.strokeStyle = "rgba(99, 149, 255, 0.14)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let i = 0; i < LORENZ_STEPS; i += 2) {
    const [px, py] = project(LORENZ_A[i]);
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.stroke();

  // Active dual chaotic orbits racing and diverging across both wings
  const head = Math.max(80, Math.floor((0.12 + 0.88 * (phase % 1)) * (LORENZ_STEPS - 1)));
  const tailStart = Math.max(0, head - 520);

  const drawOrbit = (pts: Vec3[], stroke: string, headColor: string) => {
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1.85;
    ctx.beginPath();
    for (let i = tailStart; i <= head; i++) {
      const [px, py] = project(pts[i]);
      if (i === tailStart) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.stroke();

    const [hx, hy] = project(pts[head]);
    ctx.fillStyle = headColor;
    ctx.beginPath();
    ctx.arc(hx, hy, 4.5, 0, Math.PI * 2);
    ctx.fill();
  };

  drawOrbit(LORENZ_A, "rgba(99, 149, 255, 0.92)", "#6395FF");
  drawOrbit(LORENZ_B, "rgba(251, 191, 36, 0.88)", "#FBBF24");

  const pa = LORENZ_A[head];
  const pb = LORENZ_B[head];
  const delta = Math.hypot(pa[0] - pb[0], pa[1] - pb[1], pa[2] - pb[2]);

  ctx.fillStyle = "#EEF2F8";
  ctx.font = "600 13px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.fillText(`sigma=10  rho=28  |delta| = ${delta.toFixed(2)}`, 20, 32);
}

function drawEuler(ctx: CanvasRenderingContext2D, w: number, h: number, phase: number) {
  const cx = w * 0.48;
  const cy = h * 0.54;
  const r = Math.min(w, h) * 0.3;

  ctx.strokeStyle = "rgba(147, 162, 184, 0.24)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(cx - r * 1.4, cy);
  ctx.lineTo(cx + r * 1.4, cy);
  ctx.moveTo(cx, cy - r * 1.3);
  ctx.lineTo(cx, cy + r * 1.22);
  ctx.stroke();

  ctx.strokeStyle = "rgba(99, 149, 255, 0.38)";
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.stroke();

  const cycle = phase % 1;
  const eased =
    cycle < 0.72
      ? 1 - Math.pow(1 - cycle / 0.72, 3)
      : cycle < 0.9
        ? 1
        : 1 - (cycle - 0.9) / 0.1;
  const theta = eased * Math.PI;

  ctx.strokeStyle = "#6395FF";
  ctx.lineWidth = 2.6;
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, -theta, true);
  ctx.stroke();

  const px = cx + Math.cos(theta) * r;
  const py = cy - Math.sin(theta) * r;

  ctx.strokeStyle = "#4ADE80";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(cx, cy);
  ctx.lineTo(px, cy);
  ctx.stroke();

  ctx.strokeStyle = "#F59E0B";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(px, cy);
  ctx.lineTo(px, py);
  ctx.stroke();

  ctx.strokeStyle = "#EEF2F8";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(cx, cy);
  ctx.lineTo(px, py);
  ctx.stroke();

  ctx.fillStyle = "#FBBF24";
  ctx.beginPath();
  ctx.arc(px, py, 5.5, 0, Math.PI * 2);
  ctx.fill();

  ctx.fillStyle = "rgba(238, 242, 248, 0.85)";
  ctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.fillText("Re", cx + r * 1.2, cy - 8);
  ctx.fillText("Im", cx + 8, cy - r * 1.12);
  ctx.fillStyle = "#93A2B8";
  ctx.fillText("-1", cx - r - 20, cy + 16);
  ctx.fillText("1", cx + r + 8, cy + 16);

  ctx.fillStyle = "#EEF2F8";
  ctx.font = "600 13px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.fillText(`theta = ${(theta / Math.PI).toFixed(2)} pi`, 20, 32);
  if (theta > Math.PI * 0.96 && w > 360) {
    ctx.fillStyle = "#FBBF24";
    ctx.fillText("e^(i*pi) + 1 = 0", w - 165, 32);
  }
}

function drawGradient(ctx: CanvasRenderingContext2D, w: number, h: number, phase: number) {
  const padX = Math.max(24, Math.min(48, w * 0.09));
  const padY = 44;
  const plotW = w - padX * 2;
  const plotH = h - padY * 2;

  const f = (x: number) => 0.28 * x * x + 0.45 * Math.sin(2.4 * x) + 0.55;
  const df = (x: number) => 0.56 * x + 1.08 * Math.cos(2.4 * x);
  const toX = (x: number) => padX + ((x + 2.8) / 5.6) * plotW;
  const toY = (y: number) => h - padY - (y / 3.2) * plotH;

  ctx.strokeStyle = "rgba(147, 162, 184, 0.24)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(padX, toY(0));
  ctx.lineTo(w - padX, toY(0));
  ctx.moveTo(toX(0), padY);
  ctx.lineTo(toX(0), h - padY);
  ctx.stroke();

  ctx.strokeStyle = "#6395FF";
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  for (let i = 0; i <= 160; i++) {
    const x = -2.8 + (i / 160) * 5.6;
    const px = toX(x);
    const py = toY(f(x));
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.stroke();

  const steps: number[] = [2.35];
  for (let i = 0; i < 10; i++) {
    const prev = steps[steps.length - 1];
    steps.push(prev - 0.16 * df(prev));
  }

  const cycle = phase % 1;
  const progress = Math.min(1, cycle / 0.82);
  const floatIdx = progress * (steps.length - 1);
  const idx = Math.floor(floatIdx);
  const frac = floatIdx - idx;
  const currX =
    idx >= steps.length - 1
      ? steps[steps.length - 1]
      : steps[idx] + (steps[idx + 1] - steps[idx]) * (1 - Math.pow(1 - frac, 2));
  const currY = f(currX);
  const slope = df(currX);

  for (let i = 0; i <= idx; i++) {
    ctx.fillStyle = "rgba(251, 191, 36, 0.35)";
    ctx.beginPath();
    ctx.arc(toX(steps[i]), toY(f(steps[i])), 3.5, 0, Math.PI * 2);
    ctx.fill();
  }

  const dx = 0.65;
  ctx.strokeStyle = "#4ADE80";
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  ctx.moveTo(toX(currX - dx), toY(currY - slope * dx));
  ctx.lineTo(toX(currX + dx), toY(currY + slope * dx));
  ctx.stroke();

  ctx.fillStyle = "#FBBF24";
  ctx.beginPath();
  ctx.arc(toX(currX), toY(currY), 6, 0, Math.PI * 2);
  ctx.fill();

  ctx.fillStyle = "#EEF2F8";
  ctx.font = "600 13px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.fillText(`step ${idx}/${steps.length - 1}  f'(x) = ${slope.toFixed(2)}`, 20, 32);
}

function drawFourier(ctx: CanvasRenderingContext2D, w: number, h: number, phase: number) {
  const cx = w * 0.28;
  const cy = h * 0.54;
  const baseR = Math.min(w, h) * 0.19;
  const t = phase * Math.PI * 2;
  const harmonics = [1, 3, 5];

  let x = cx;
  let y = cy;
  for (const n of harmonics) {
    const prevX = x;
    const prevY = y;
    const r = baseR * (4 / (n * Math.PI));
    ctx.strokeStyle = "rgba(99, 149, 255, 0.35)";
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    ctx.arc(prevX, prevY, r, 0, Math.PI * 2);
    ctx.stroke();

    x += r * Math.cos(n * t);
    y -= r * Math.sin(n * t);

    ctx.strokeStyle = "#EEF2F8";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(prevX, prevY);
    ctx.lineTo(x, y);
    ctx.stroke();
  }

  const waveStartX = w * 0.52;
  const waveW = w - waveStartX - 20;

  ctx.strokeStyle = "rgba(251, 191, 36, 0.55)";
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(x, y);
  ctx.lineTo(waveStartX, y);
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.strokeStyle = "#FBBF24";
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  const samples = 140;
  for (let i = 0; i <= samples; i++) {
    const dt = (i / samples) * Math.PI * 2.2;
    let wy = cy;
    for (const n of harmonics) {
      wy -= baseR * (4 / (n * Math.PI)) * Math.sin(n * (t - dt));
    }
    const wx = waveStartX + (i / samples) * waveW;
    if (i === 0) ctx.moveTo(wx, wy);
    else ctx.lineTo(wx, wy);
  }
  ctx.stroke();

  ctx.fillStyle = "#FBBF24";
  ctx.beginPath();
  ctx.arc(waveStartX, y, 5, 0, Math.PI * 2);
  ctx.fill();

  ctx.fillStyle = "#EEF2F8";
  ctx.font = "600 13px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.fillText("N = 3 odd harmonics (1, 3, 5)", 20, 32);
}

export function LandingCinemaStage() {
  const [selectedId, setSelectedId] = useState<DemoId>("euler");
  const [playing, setPlaying] = useState(true);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const phaseRef = useRef(0.32);

  const activeScene = DEMO_SCENES.find((s) => s.id === selectedId) ?? DEMO_SCENES[0];

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let rafId = 0;
    let lastTs = performance.now();

    const renderFrame = (ts: number) => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const rect = canvas.getBoundingClientRect();
      const targetW = Math.max(280, Math.floor(rect.width * dpr));
      const targetH = Math.max(200, Math.floor(rect.height * dpr));
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, rect.width, rect.height);

      if (playing && !prefersReduced) {
        const dt = Math.min(0.05, (ts - lastTs) / 1000);
        const speed = selectedId === "lorenz" ? 0.085 : 0.14;
        phaseRef.current = (phaseRef.current + dt * speed) % 1;
      }
      lastTs = ts;

      const phase = prefersReduced ? 0.72 : phaseRef.current;
      if (selectedId === "euler") drawEuler(ctx, rect.width, rect.height, phase);
      else if (selectedId === "gradient") drawGradient(ctx, rect.width, rect.height, phase);
      else if (selectedId === "fourier") drawFourier(ctx, rect.width, rect.height, phase);
      else drawLorenz(ctx, rect.width, rect.height, phase);

      ctx.restore();
      if (playing && !prefersReduced) {
        rafId = window.requestAnimationFrame(renderFrame);
      }
    };

    rafId = window.requestAnimationFrame(renderFrame);
    return () => window.cancelAnimationFrame(rafId);
  }, [selectedId, playing]);

  return (
    <div className="overflow-hidden rounded-2xl border border-[#1e2736] bg-[#090c12] shadow-[0_24px_64px_-20px_rgba(11,16,27,0.32)]">
      {/* Top Cinema Control Bar: 2x2 grid on narrow phones, single inline bar on sm+ */}
      <div className="flex flex-col gap-3 border-b border-[#1e2736] bg-[#0d121c] px-3.5 py-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between sm:px-5">
        <div
          role="tablist"
          aria-label="Interactive math animation demos"
          className="grid w-full grid-cols-2 gap-1 rounded-lg border border-[#1e2736] bg-[#090c12] p-1 sm:inline-flex sm:w-auto sm:gap-0 sm:p-0.5"
        >
          {DEMO_SCENES.map((scene) => {
            const active = scene.id === selectedId;
            return (
              <button
                key={scene.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => {
                  setSelectedId(scene.id);
                  phaseRef.current = 0;
                }}
                className={`rounded-md px-2.5 py-2 text-center text-xs font-medium sm:px-3 sm:py-1.5 sm:text-sm ${
                  active
                    ? "bg-[#1849d6] text-white"
                    : "text-[#93a2b8] hover:text-[#eef2f8]"
                }`}
              >
                {scene.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center justify-between gap-3 text-sm text-[#93a2b8] sm:justify-end">
          <span className="truncate font-mono text-xs text-[#93a2b8] lg:inline">{activeScene.renderNote}</span>
          <button
            type="button"
            onClick={() => setPlaying((p) => !p)}
            aria-label={playing ? "Pause preview animation" : "Play preview animation"}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-[#243044] bg-[#121826] px-3 py-1.5 text-xs font-medium text-[#eef2f8] hover:border-[#394b69]"
          >
            {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            {playing ? "Pause" : "Play"}
          </button>
        </div>
      </div>

      {/* Main Split Cinema Viewport + Manim Source */}
      <div className="grid grid-cols-1 lg:grid-cols-12">
        <div className="cinema-grid relative lg:col-span-7">
          <canvas
            ref={canvasRef}
            aria-label={`Interactive mathematical preview: ${activeScene.label}`}
            className="block h-[260px] w-full sm:h-[360px]"
          />
        </div>

        <div className="flex flex-col justify-between border-t border-[#1e2736] bg-[#0d121c] p-4 sm:p-5 lg:col-span-5 lg:border-t-0 lg:border-l">
          <div>
            <div className="flex items-center justify-between text-xs text-[#93a2b8]">
              <span className="font-mono">GeneratedScene.py</span>
              <span className="font-mono text-[#6395ff]">ManimCE v0.19</span>
            </div>
            <pre className="cinema-scroll mt-3 max-h-[235px] overflow-auto rounded-lg border border-[#1a2230] bg-[#090c12] p-3.5 font-mono text-xs leading-relaxed text-[#d7e0ee]">
              <code>{activeScene.code}</code>
            </pre>
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-[#1e2736] pt-3.5">
            <span className="truncate font-mono text-xs text-[#93a2b8]">{activeScene.formula}</span>
            <Link
              href={`/studio?prompt=${encodeURIComponent(activeScene.prompt)}`}
              className="inline-flex shrink-0 items-center gap-1.5 text-sm font-medium text-[#6395ff] hover:text-[#93b7ff]"
            >
              Open in Studio
              <ArrowRight className="h-4 w-4" />
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
