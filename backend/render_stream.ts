// The Rust render's frames on zenoh: each one a dimos sensor_msgs.Image (rgb8), which Desktop's zenoh-gateway turns
// into a hardware-encoded H.264 track for the page (its dimos_lcm_image encoding).

/** zenoh-deno's open/Config, from its release folder (the module plus each platform's native library) */
interface ZenohDeno {
  open(config: unknown, options: { zenohVersion: string }): Promise<ZenohSession>;
  Config: new () => { insertJson5(path: string, value: string): unknown };
}
interface ZenohSession {
  put(key: string, payload: Uint8Array): Promise<void>;
  declarePublisher(key: string): Promise<ZenohPublisher>;
  close(): Promise<void>;
}
interface ZenohPublisher {
  matchingListener(
    options: { handler: (status: { matching(): boolean }) => void },
  ): Promise<unknown>;
  matchingStatus(): Promise<{ matching(): boolean }>;
  undeclare(): Promise<void>;
}

/** a page's view: a publisher (only to hear when its page listens), the last frame for it, and whether it listens yet */
interface View {
  publisher: ZenohPublisher;
  last: Uint8Array | null;
  matching: boolean;
}

/** where a page's view is published: dimos's key form, dimos/<topic>/<type> */
export function renderKey(view: string): string {
  return `dimos/world_builder/render/${view}/sensor_msgs.Image`;
}

// dimos-lcm's sensor_msgs.Image fingerprint, as lcm-gen computes it
const IMAGE_FINGERPRINT = [0x53, 0x5c, 0xfa, 0xce, 0x1f, 0x4f, 0x57, 0x17];

/** an LCM sensor_msgs.Image (big-endian): fingerprint, data length, header, height, width, encoding, is_bigendian, step, data */
export function encodeImage(
  rgb: Uint8Array,
  width: number,
  height: number,
  seq: number,
): Uint8Array {
  const encoding = new TextEncoder().encode("rgb8\0");
  const frameId = new TextEncoder().encode("\0");
  const head = 8 + 4 + (12 + 4 + frameId.length) + 8 + (4 + encoding.length) + 1 + 4;
  const out = new Uint8Array(head + rgb.length);
  const view = new DataView(out.buffer);
  out.set(IMAGE_FINGERPRINT, 0);
  let at = 8;
  const i32 = (value: number) => {
    view.setInt32(at, value);
    at += 4;
  };
  i32(rgb.length);
  const now = Date.now();
  i32(seq);
  i32(Math.floor(now / 1000));
  i32((now % 1000) * 1e6);
  i32(frameId.length);
  out.set(frameId, at);
  at += frameId.length;
  i32(height);
  i32(width);
  i32(encoding.length);
  out.set(encoding, at);
  at += encoding.length;
  out[at++] = 0;
  i32(width * 3);
  out.set(rgb, at);
  return out;
}

/** publishes frames; the zenoh session opens on the first one */
export class RenderStream {
  #module: string;
  #connect: string;
  #session: Promise<ZenohSession> | null = null;
  #seq = 0;
  #views = new Map<string, Promise<View>>();

  /** module: zenoh-deno's mod.ts; connect: DIMOS_APP's zenohConnect (endpoints, comma-separated; "" = none) */
  constructor(module: string, connect: string) {
    this.#module = module;
    this.#connect = connect;
  }

  async publish(view: string, rgb: Uint8Array, width: number, height: number) {
    if (!this.#session) {
      this.#session = import(this.#module).then((zenoh: ZenohDeno) => {
        // a peer of this machine's sessions, as Desktop's own is: scouting on loopback, listening on 127.0.0.1
        const config = new zenoh.Config();
        config.insertJson5("listen/endpoints", JSON.stringify(["tcp/127.0.0.1:0"]));
        config.insertJson5(
          "scouting/multicast/interface",
          JSON.stringify(Deno.build.os === "darwin" ? "lo0" : "lo"),
        );
        const endpoints = this.#connect.split(",").map((endpoint) => endpoint.trim()).filter(
          Boolean,
        );
        if (endpoints.length) config.insertJson5("connect/endpoints", JSON.stringify(endpoints));
        // 1.6.2: what Desktop's zenoh-gateway runs (1.7.0-1.10.1 can deadlock answering admin-space queries)
        return zenoh.open(config, { zenohVersion: "1.6.2" });
      });
      this.#session.catch(() => this.#session = null);
    }
    const session = await this.#session;
    let opened = this.#views.get(view);
    if (!opened) {
      opened = this.#open(session, view);
      this.#views.set(view, opened);
      opened.catch(() => this.#views.delete(view));
    }
    const state = await opened;
    state.last = encodeImage(rgb, width, height, this.#seq++);
    // until its page listens the matching listener holds it; then the session's put (a new publisher's first can be lost)
    if (state.matching) await session.put(renderKey(view), state.last);
  }

  /** a view's publisher: a page that subscribes after its frame was made gets that frame then; it goes when the page does */
  async #open(session: ZenohSession, view: string): Promise<View> {
    const publisher = await session.declarePublisher(renderKey(view));
    const state: View = { publisher, last: null, matching: false };
    let seen = false;
    await publisher.matchingListener({
      handler: (status) => {
        state.matching = status.matching();
        if (state.matching) {
          seen = true;
          if (state.last) session.put(renderKey(view), state.last).catch(() => {});
        } else if (seen) {
          this.#views.delete(view);
          state.publisher.undeclare().catch(() => {});
        }
      },
    });
    state.matching ||= (await publisher.matchingStatus()).matching();
    return state;
  }

  async close() {
    const session = await this.#session?.catch(() => null);
    this.#session = null;
    this.#views.clear();
    await session?.close();
  }
}
