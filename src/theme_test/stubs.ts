// theme-test.html's stand-ins, installed before the app's modules run: a fixed clock, random and ids, this page's own
// storage (the app's saved panels, camera and settings never leak in or out; the skin choice is Desktop's, so it
// stays real), still grass, a zenoh connection that never connects anywhere, and a fetch that answers the app's
// server from fixtures. Anything else (the bundle's own files) goes to the real fetch.
import type { Clip } from "../world/clips.ts";
import { windTime } from "../editor/nature.ts";

// ---- clock, random, ids ----
export const NOW_MS = 1_795_000_000_000;
const RealDate = Date;
class FixedDate extends RealDate {
  constructor(...args: unknown[]) {
    // deno-lint-ignore no-explicit-any
    super(...((args.length ? args : [NOW_MS]) as [any]));
  }
  static override now() {
    return NOW_MS;
  }
}
globalThis.Date = FixedDate as DateConstructor;
let seed = 0x2f6b1e;
const next = () => {
  seed = (seed + 0x6d2b79f5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
Math.random = next;
crypto.getRandomValues = (<T extends ArrayBufferView | null>(array: T): T => {
  if (array) {
    const bytes = new Uint8Array(array.buffer, array.byteOffset, array.byteLength);
    for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(next() * 256);
  }
  return array;
}) as Crypto["getRandomValues"];

// ---- storage: Desktop's skin choice is real, the rest is this page's own ----
const SHARED = new Set(["dimos.theme", "portal.theme", "portal.corners"]);
const own = new Map<string, string>();
const real = {
  get: Storage.prototype.getItem,
  set: Storage.prototype.setItem,
  remove: Storage.prototype.removeItem,
};
Storage.prototype.getItem = function (key: string) {
  return this !== localStorage || SHARED.has(key) ? real.get.call(this, key) : own.get(key) ?? null;
};
Storage.prototype.setItem = function (key: string, value: string) {
  if (this !== localStorage || SHARED.has(key)) real.set.call(this, key, value);
  else own.set(key, String(value));
};
Storage.prototype.removeItem = function (key: string) {
  if (this !== localStorage || SHARED.has(key)) real.remove.call(this, key);
  else own.delete(key);
};

// ---- grass holds still (its sway reads the clock every frame) ----
Object.defineProperty(windTime, "value", { get: () => 0, set: () => {} });

// ---- zenoh: connected, silent ----
const fakeZenoh = new Proxy({ state: "connected" } as Record<string | symbol, unknown>, {
  get(target, prop) {
    if (prop in target) return target[prop];
    if (prop === "then") return undefined;
    // subscribe*, onState, onReconnect, publish*, close, query: do nothing (a subscription's unsubscribe too)
    return () => () => {};
  },
});
(globalThis as Record<symbol, unknown>)[Symbol.for("dim-app.zenoh")] = fakeZenoh;

// ---- fetch ----
const side = (key: string, name: string, kind: string, structure: boolean) => ({
  id: null,
  key,
  name,
  kind,
  structure,
  asImported: false,
});
export const CLIPS: Clip[] = [
  {
    severity: "problem",
    a: side("bean_bag", "Bean bag", "primitive", false),
    b: side("round_table", "Round table", "primitive", false),
    depth_m: 0.12,
    at: [9.4, 3.1, 0.3],
    message: "Bean bag passes 12 cm into Round table",
  },
  {
    severity: "expected",
    a: side("column", "Column", "primitive", true),
    b: side("roof", "Roof", "slab", true),
    depth_m: 0.05,
    at: [14, 2, 3.2],
    message: "structure meeting structure",
  },
];

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const realFetch = globalThis.fetch.bind(globalThis);

globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(input instanceof Request ? input.url : String(input), location.href);
  const method = (init?.method ?? (input instanceof Request ? input.method : "GET")).toUpperCase();
  const api = /\/api\/(.*)$/.exec(url.pathname)?.[1];
  if (api === undefined && !/\/gateways\//.test(url.pathname)) return realFetch(input, init);
  switch (api) {
    case "library":
      // the sample worlds' models, copied into the build (library_plugin.ts)
      return realFetch("theme-test-library/index.json");
    case "projects":
      return Promise.resolve(json({ projects: ["office_555", "test_course", "clutter_yard"] }));
    case "internal/linked":
      return Promise.resolve(json({ office_555: "~/dimos_worlds/office_555.json" }));
    case "internal/dirs":
      return Promise.resolve(json({
        path: "/Users/demo/dimos_worlds",
        parent: "/Users/demo",
        home: "/Users/demo",
        dirs: ["office_555", "test_course", "old"],
        files: ["office_555.json", "yard.json"],
        worlds: ["office_555", "test_course"],
      }));
    case "check":
      return Promise.resolve(json({ clips: CLIPS, problems: 1, expected: 1, warnings: [] }));
  }
  if (api?.startsWith("internal/projects/") && method === "PUT") {
    return Promise.resolve(json({ saved: "office_555", version: "v1" }));
  }
  return Promise.resolve(
    method === "GET" ? json({ error: "not in the theme test" }, 404) : json({ ok: true }),
  );
};
