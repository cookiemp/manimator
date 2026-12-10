import crypto from "node:crypto";
import net from "node:net";
import { PROMPT_VERSION } from "./contracts.ts";

export const MAX_PROMPT_LENGTH = 1500;
export const DEFAULT_BYOK_TTL_SECONDS = 600;

const BYOK_KEY_RE = /^AIza[0-9A-Za-z_-]{35}$/;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SHA256_HEX_RE = /^[0-9a-f]{64}$/i;
const CONTROL_CHAR_RE = /[\p{Cc}\p{Cf}\p{Cs}]/gu;
// Exact Python str.isspace() set (includes \x1c-\x1f, \x85 NEL; excludes \ufeff BOM)
const PYTHON_SPACE_RE = /[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]/g;
const COLLAPSE_WS_RE = /\s+/g;

export function isValidUuid(value: string): boolean {
  return UUID_RE.test(value);
}

export function isValidSha256Hex(value: string): boolean {
  return SHA256_HEX_RE.test(value);
}

/**
 * Exact parity with Python `manimator.hashing.canonicalize_prompt` across all Unicode 0x0000..0x10FFFF:
 * NFKC -> map Python whitespace to ASCII space -> strip Cc/Cf/Cs -> collapse & trim -> code-point length <= 1500.
 */
export function canonicalizePrompt(raw: string): string {
  if (typeof raw !== "string") {
    throw new Error("Prompt must be a string.");
  }
  const normalized = raw.normalize("NFKC");
  const withSpaces = normalized.replace(PYTHON_SPACE_RE, " ");
  const cleaned = withSpaces.replace(CONTROL_CHAR_RE, "");
  const collapsed = cleaned.replace(COLLAPSE_WS_RE, " ").trim();

  if (!collapsed) {
    throw new Error("Prompt must not be empty.");
  }
  if ([...collapsed].length > MAX_PROMPT_LENGTH) {
    throw new Error(`Prompt exceeds maximum length of ${MAX_PROMPT_LENGTH} characters.`);
  }
  return collapsed;
}

/**
 * Escape non-ASCII code points to `\uXXXX` so JSON matches Python `json.dumps(..., ensure_ascii=True)`.
 */
function jsonDumpsEnsureAscii(value: unknown): string {
  return JSON.stringify(value).replace(/[\u0080-\uffff]/g, (ch) => {
    return "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0");
  });
}

export function computeCodeHash(code: string): string {
  const normalized = code.replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
  return crypto.createHash("sha256").update(normalized, "utf8").digest("hex");
}

export function computePromptHash(
  prompt: string,
  options?: { promptVersion?: string; previousCode?: string | null }
): string {
  const canonical = canonicalizePrompt(prompt);
  const version = options?.promptVersion ?? PROMPT_VERSION;
  const prevHash =
    options?.previousCode !== undefined && options?.previousCode !== null
      ? computeCodeHash(options.previousCode)
      : null;
  const payload = jsonDumpsEnsureAscii([version, canonical, prevHash]);
  return crypto.createHash("sha256").update(payload, "utf8").digest("hex");
}

export function validateByokKeyFormat(apiKey: string): boolean {
  return typeof apiKey === "string" && BYOK_KEY_RE.test(apiKey.trim());
}

/**
 * Encrypt a BYOK Gemini API key into a job-bound, TTL-bounded RSA-OAEP-SHA256 envelope.
 * Exact binary parity with Python `manimator.scrubbing.unseal_byok_key`.
 */
export function sealByokKey(
  apiKey: string,
  jobId: string,
  publicKeyPem: string,
  options?: { ttlSeconds?: number; nowSec?: number }
): string {
  const cleanedKey = apiKey.trim();
  if (!validateByokKeyFormat(cleanedKey)) {
    throw new Error("Invalid Gemini API key format.");
  }
  if (!jobId || !jobId.trim()) {
    throw new Error("jobId is required to seal a BYOK key.");
  }
  const pem = publicKeyPem.replace(/\\n/g, "\n");
  const nowSec = options?.nowSec ?? Math.floor(Date.now() / 1000);
  const ttl = options?.ttlSeconds ?? DEFAULT_BYOK_TTL_SECONDS;
  const payload = JSON.stringify({ k: cleanedKey, job_id: jobId, exp: nowSec + ttl });

  const ciphertext = crypto.publicEncrypt(
    {
      key: pem,
      padding: crypto.constants.RSA_PKCS1_OAEP_PADDING,
      oaepHash: "sha256",
    },
    Buffer.from(payload, "utf8")
  );
  return ciphertext.toString("base64url");
}

export function signModalDispatch(
  secret: string,
  rawBody: string | Buffer,
  nowSec?: number
): { timestamp: string; signature: string } {
  const ts = String(nowSec ?? Math.floor(Date.now() / 1000));
  const bodyBuf = typeof rawBody === "string" ? Buffer.from(rawBody, "utf8") : rawBody;
  const prefixBuf = Buffer.from(`${ts}.`, "ascii");
  const signature = crypto
    .createHmac("sha256", secret)
    .update(Buffer.concat([prefixBuf, bodyBuf]))
    .digest("hex");
  return { timestamp: ts, signature };
}

function stripBracketsAndPort(raw: string): string {
  const s = raw.trim();
  if (s.startsWith("[")) {
    const end = s.indexOf("]");
    if (end !== -1) return s.slice(1, end);
  }
  // IPv4 with port: 203.0.113.42:54321
  const v4Port = /^(\d+\.\d+\.\d+\.\d+):\d+$/.exec(s);
  if (v4Port) return v4Port[1];
  return s;
}

function parseIpv6Words(ip: string): number[] | null {
  const cleaned = ip.split("%")[0].toLowerCase();
  const halves = cleaned.split("::");
  if (halves.length > 2) return null;

  const parseSide = (side: string): number[] | null => {
    if (!side) return [];
    const tokens = side.split(":");
    const words: number[] = [];
    for (let i = 0; i < tokens.length; i++) {
      const tok = tokens[i];
      if (tok.includes(".")) {
        // Trailing embedded IPv4 contributes 2 16-bit words
        if (i !== tokens.length - 1 || !net.isIPv4(tok)) return null;
        const octets = tok.split(".").map((n) => Number(n));
        words.push((octets[0] << 8) | octets[1], (octets[2] << 8) | octets[3]);
      } else {
        if (!/^[0-9a-f]{1,4}$/.test(tok)) return null;
        words.push(parseInt(tok, 16));
      }
    }
    return words;
  };

  const left = parseSide(halves[0]);
  const right = halves.length === 2 ? parseSide(halves[1]) : [];
  if (!left || !right) return null;

  if (halves.length === 1) {
    return left.length === 8 ? left : null;
  }
  const missing = 8 - (left.length + right.length);
  if (missing < 1) return null;
  return [...left, ...Array<number>(missing).fill(0), ...right];
}

/**
 * Normalize IPv4 (and all IPv4-mapped IPv6 forms) to `/32` and native IPv6 to `/64` prefix.
 */
export function normalizeClientIp(rawIp: string): string {
  const cleaned = stripBracketsAndPort(rawIp);
  if (!cleaned) return "unknown";
  if (net.isIPv4(cleaned)) {
    return `${cleaned}/32`;
  }
  if (net.isIPv6(cleaned)) {
    const words = parseIpv6Words(cleaned);
    if (!words) return "unknown";
    // Detect IPv4-mapped IPv6: 0:0:0:0:0:ffff:<hi>:<lo>
    if (
      words[0] === 0 &&
      words[1] === 0 &&
      words[2] === 0 &&
      words[3] === 0 &&
      words[4] === 0 &&
      words[5] === 0xffff
    ) {
      const a = (words[6] >> 8) & 0xff;
      const b = words[6] & 0xff;
      const c = (words[7] >> 8) & 0xff;
      const d = words[7] & 0xff;
      return `${a}.${b}.${c}.${d}/32`;
    }
    const prefix = words
      .slice(0, 4)
      .map((w) => w.toString(16).padStart(4, "0"))
      .join(":");
    return `${prefix}::/64`;
  }
  return "unknown";
}

function pickRightmostValidIp(headerVal: string | null): string | null {
  if (!headerVal) return null;
  const hops = headerVal
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  for (let i = hops.length - 1; i >= 0; i--) {
    const norm = normalizeClientIp(hops[i]);
    if (norm !== "unknown") return norm;
  }
  return null;
}

export function extractNormalizedIp(headers: Headers): string {
  if (process.env.VERCEL || headers.has("x-vercel-forwarded-for")) {
    const vercelIp = pickRightmostValidIp(headers.get("x-vercel-forwarded-for"));
    if (vercelIp) return vercelIp;
  }
  const realIp = pickRightmostValidIp(headers.get("x-real-ip"));
  if (realIp) return realIp;

  const fwdIp = pickRightmostValidIp(headers.get("x-forwarded-for"));
  if (fwdIp) return fwdIp;

  return "127.0.0.1/32";
}

export function computeIpHash(normalizedIp: string, salt: string): string {
  return crypto.createHmac("sha256", salt).update(normalizedIp, "utf8").digest("hex");
}

/**
 * Reject cross-origin browser requests ONLY when an `Origin` header is present and mismatched.
 * Proxy-aware for Vercel / custom domains, and canonicalizes `ALLOWED_ORIGINS`.
 */
export function isAllowedOrigin(request: Request): boolean {
  const origin = request.headers.get("origin");
  if (!origin) return true;
  try {
    const originNorm = new URL(origin).origin;
    const reqUrlOrigin = new URL(request.url).origin;
    if (originNorm === reqUrlOrigin) return true;

    const fwdHost = request.headers.get("x-forwarded-host")?.split(",")[0]?.trim() || request.headers.get("host")?.trim();
    const fwdProto = request.headers.get("x-forwarded-proto")?.split(",")[0]?.trim() || "https";
    if (fwdHost) {
      const publicOrigin = new URL(`${fwdProto}://${fwdHost}`).origin;
      if (originNorm === publicOrigin) return true;
    }

    const extra = (process.env.ALLOWED_ORIGINS ?? "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    for (const candidate of extra) {
      try {
        if (new URL(candidate).origin === originNorm) return true;
      } catch {
        // ignore malformed env entries
      }
    }
    return false;
  } catch {
    return false;
  }
}

/**
 * Stream request body up to `maxBytes`, aborting immediately if limit is exceeded.
 */
export async function readBoundedText(request: Request, maxBytes: number): Promise<string | null> {
  const contentLen = request.headers.get("content-length");
  if (contentLen && Number(contentLen) > maxBytes) {
    return null;
  }
  const body = request.body;
  if (!body) return "";
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel();
        return null;
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  return Buffer.concat(chunks).toString("utf8");
}

const SCRUB_PATTERNS: ReadonlyArray<[RegExp, string]> = [
  [/AIza[0-9A-Za-z_-]{20,}/g, "[REDACTED]"],
  [/eyJ[A-Za-z0-9_-]{10,}={0,2}\.eyJ[A-Za-z0-9_-]{4,}={0,2}\.[A-Za-z0-9_-]*={0,2}/g, "[REDACTED]"],
  [/(?:sk|pk)-lf-[A-Za-z0-9_-]{8,}/g, "[REDACTED]"],
  [/sb_secret_[A-Za-z0-9_-]{10,}/g, "[REDACTED]"],
  [/([?&](?:key|api_key|apikey|token|access_token|auth|secret)=)[^&\s"'<>]+/gi, "$1[REDACTED]"],
  [
    /(["']?(?:authorization|x-gemini-api-key|x-goog-api-key|apikey|api[_-]?key|access_token)["']?\s*[:=]\s*["']?(?:(?:bearer|basic)\s+)?)[^\s"',;\}]+/gi,
    "$1[REDACTED]",
  ],
];

export function scrubSecrets(
  text: string,
  extraSecrets: readonly (string | null | undefined)[] = []
): string {
  if (!text) return text;
  let result = text;
  const candidates = new Set<string>();
  for (const raw of extraSecrets) {
    if (typeof raw === "string" && raw.trim().length > 0) {
      const s = raw.trim();
      candidates.add(s);
      candidates.add(encodeURIComponent(s));
    }
  }
  for (const s of [...candidates].sort((a, b) => b.length - a.length)) {
    result = result.split(s).join("[REDACTED]");
  }
  for (const [pat, repl] of SCRUB_PATTERNS) {
    result = result.replace(pat, repl);
  }
  return result;
}
