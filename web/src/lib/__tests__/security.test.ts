import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
import path from "node:path";
import test from "node:test";
import {
  canonicalizePrompt,
  computePromptHash,
  extractNormalizedIp,
  isAllowedOrigin,
  normalizeClientIp,
  readBoundedText,
  scrubSecrets,
  sealByokKey,
  signModalDispatch,
  validateByokKeyFormat,
} from "../security.ts";

const FAKE_BYOK = "AIza" + "K".repeat(35);
const BACKEND_DIR = path.resolve(import.meta.dirname, "../../../../backend");

test("canonicalizePrompt matches whitespace, NFKC, BOM, NEL, and code-point length", () => {
  assert.equal(
    canonicalizePrompt("  Explain\u200b  Ｆｏｕｒｉｅｒ\n\tTransform\x0bNow\x85End\ufeffTail  "),
    "Explain Fourier Transform Now EndTail"
  );
  // 1499 ASCII + 1 astral emoji = 1500 code points (valid in both Python and JS)
  assert.equal([...canonicalizePrompt("a".repeat(1499) + "🚀")].length, 1500);
  assert.throws(() => canonicalizePrompt("   \u200b\n "));
  assert.throws(() => canonicalizePrompt("a".repeat(1501)));
});

test("IP normalization handles IPv4, IPv6 /64, embedded IPv4, hex IPv4-mapped, and ports", () => {
  assert.equal(normalizeClientIp("203.0.113.42"), "203.0.113.42/32");
  assert.equal(normalizeClientIp("203.0.113.42:54321"), "203.0.113.42/32");
  assert.equal(normalizeClientIp("::ffff:203.0.113.42"), "203.0.113.42/32");
  assert.equal(normalizeClientIp("0:0:0:0:0:ffff:192.0.2.1"), "192.0.2.1/32");
  assert.equal(normalizeClientIp("::ffff:c000:0201"), "192.0.2.1/32");
  assert.equal(
    normalizeClientIp("2001:db8::1:2:3:192.0.2.1"),
    "2001:0db8:0000:0001::/64"
  );
  assert.equal(
    normalizeClientIp("[2001:db8:abcd:12::1]"),
    "2001:0db8:abcd:0012::/64"
  );
  assert.equal(
    normalizeClientIp("2001:db8:abcd:12:ffff:ffff:ffff:9999"),
    "2001:0db8:abcd:0012::/64"
  );

  // Edge header skips garbage hops and picks rightmost valid IP
  const h = new Headers({
    "x-forwarded-for": "1.2.3.4, 5.6.7.8",
    "x-vercel-forwarded-for": "unknown, 198.51.100.9",
  });
  assert.equal(extractNormalizedIp(h), "198.51.100.9/32");
});

test("isAllowedOrigin handles MCP (no Origin), reverse proxies, and rejects cross-origin", () => {
  assert.equal(isAllowedOrigin(new Request("https://manimator.app/api/render")), true);
  assert.equal(
    isAllowedOrigin(
      new Request("http://localhost:3000/api/render", {
        headers: {
          origin: "https://manimator.app",
          "x-forwarded-host": "manimator.app",
          "x-forwarded-proto": "https",
        },
      })
    ),
    true
  );
  assert.equal(
    isAllowedOrigin(
      new Request("https://manimator.app/api/render", {
        headers: { origin: "https://evil.example" },
      })
    ),
    false
  );
});

test("scrubSecrets redacts quoted JSON, httpx headers, query params, and BYOK keys", () => {
  const fakeLangfuse = "sk-" + "lf-1234567890";
  const raw =
    `{"Authorization": "Bearer super_secret_123"} ` +
    `Headers({'x-goog-api-key': '${FAKE_BYOK}'}) ` +
    `GET https://example.com?key=abc123&access_token=tok_456 ${fakeLangfuse}`;
  const cleaned = scrubSecrets(raw, [FAKE_BYOK]);
  assert.equal(cleaned.includes(FAKE_BYOK), false);
  assert.equal(cleaned.includes("super_secret_123"), false);
  assert.equal(cleaned.includes("tok_456"), false);
  assert.equal(cleaned.includes(fakeLangfuse), false);
  assert.equal(validateByokKeyFormat(FAKE_BYOK), true);
  assert.equal(validateByokKeyFormat("bad-key"), false);
});

test("readBoundedText aborts oversized streams without buffering entire payload", async () => {
  let chunksRead = 0;
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      chunksRead++;
      controller.enqueue(new Uint8Array(1024));
      if (chunksRead >= 50) controller.close();
    },
  });
  const req = new Request("https://manimator.app/api/render", {
    method: "POST",
    body: stream,
    // @ts-expect-error duplex is required by Node fetch for streaming bodies
    duplex: "half",
  });
  const res = await readBoundedText(req, 4096);
  assert.equal(res, null);
  assert.ok(chunksRead <= 6, `Expected early cancel, read ${chunksRead} chunks`);
});

test("Cross-language parity: Node sealByokKey -> Python unseal_byok_key, prompt_hash, and HMAC", () => {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("rsa", {
    modulusLength: 2048,
    publicKeyEncoding: { type: "spki", format: "pem" },
    privateKeyEncoding: { type: "pkcs8", format: "pem" },
  });

  const jobId = "11111111-2222-4333-8444-555555555555";
  const nowSec = 1_750_000_000;
  const sealed = sealByokKey(FAKE_BYOK, jobId, publicKey, { ttlSeconds: 600, nowSec });

  const prompt = "Plot y = sin(x) for π ∈ [-3, 3]";
  const prevCode = "from manim import *\r\n# previous\r\n";
  const tsHash = computePromptHash(prompt, { previousCode: prevCode });

  const hmacSecret = "super-secret-webhook-key";
  const body = JSON.stringify({ job_id: jobId, sealed_byok: sealed });
  const { timestamp, signature } = signModalDispatch(hmacSecret, body, nowSec);

  const pyScript = `
import json, sys
sys.path.insert(0, ${JSON.stringify(BACKEND_DIR)})
from manimator.scrubbing import unseal_byok_key
from manimator.hashing import compute_prompt_hash
from manimator.modal_app import verify_hmac_signature

data = json.loads(sys.stdin.read())
unsealed = unseal_byok_key(data["sealed"], data["job_id"], data["priv_pem"], now=data["now"] + 120)
py_hash = compute_prompt_hash(data["prompt"], previous_code=data["prev_code"])
hmac_ok = verify_hmac_signature(
    secret=data["hmac_secret"],
    timestamp_header=data["timestamp"],
    signature_header=data["signature"],
    raw_body=data["body"].encode("utf-8"),
    now=data["now"] + 10,
)
print(json.dumps({"unsealed": unsealed, "py_hash": py_hash, "hmac_ok": hmac_ok}))
`;

  const out = execFileSync("python", ["-c", pyScript], {
    input: JSON.stringify({
      sealed,
      job_id: jobId,
      priv_pem: privateKey,
      now: nowSec,
      prompt,
      prev_code: prevCode,
      hmac_secret: hmacSecret,
      timestamp,
      signature,
      body,
    }),
    encoding: "utf8",
    env: { ...process.env, MODAL_CONFIG_PATH: process.platform === "win32" ? "NUL" : "/dev/null" },
  });

  const result = JSON.parse(out.trim()) as { unsealed: string; py_hash: string; hmac_ok: boolean };
  assert.equal(result.unsealed, FAKE_BYOK);
  assert.equal(result.py_hash, tsHash);
  assert.equal(result.hmac_ok, true);
});
