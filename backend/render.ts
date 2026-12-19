// The Rust render (usdcam, crates.io): a world's USD drawn from the page's camera, one `usdcam poses` process per scene version.

export interface RenderRequest {
  scene: string;
  eye: number[];
  target: number[];
  fov: number;
  width: number;
  height: number;
}

interface Running {
  key: string;
  child: Deno.ChildProcess;
  writer: WritableStreamDefaultWriter<Uint8Array>;
  reader: ReadableStreamDefaultReader<Uint8Array>;
  buffered: Uint8Array;
}

/** renders one frame at a time; a process lives while its scene file and image size stay the same */
export class RustRender {
  #binary: string;
  #running: Running | null = null;
  #busy: Promise<unknown> = Promise.resolve();

  constructor(binary: string) {
    this.#binary = binary;
  }

  /** the frame as raw RGB8, width * height * 3 bytes */
  render(request: RenderRequest): Promise<Uint8Array<ArrayBuffer>> {
    const run = this.#busy.catch(() => {}).then(() => this.#render(request));
    this.#busy = run;
    return run;
  }

  async #render(request: RenderRequest): Promise<Uint8Array<ArrayBuffer>> {
    const stat = await Deno.stat(request.scene);
    const key =
      `${request.scene}:${stat.mtime?.getTime()}:${request.width}x${request.height}:${request.fov}`;
    if (this.#running?.key !== key) {
      await this.close();
      const child = new Deno.Command(this.#binary, {
        args: [
          "poses",
          request.scene,
          "--width",
          String(request.width),
          "--height",
          String(request.height),
          "--fovy",
          String(request.fov),
        ],
        stdin: "piped",
        stdout: "piped",
        stderr: "inherit",
      }).spawn();
      this.#running = {
        key,
        child,
        writer: child.stdin.getWriter(),
        reader: child.stdout.getReader(),
        buffered: new Uint8Array(0),
      };
    }
    const running = this.#running!;
    const pose = { eye: request.eye, target: request.target, up: [0, 0, 1] };
    await running.writer.write(new TextEncoder().encode(JSON.stringify(pose) + "\n"));
    const size = request.width * request.height * 3;
    while (running.buffered.length < size) {
      const { value, done } = await running.reader.read();
      if (done) {
        this.#running = null;
        throw new Error("usdcam stopped (it couldn't load or draw the scene: see the app's log)");
      }
      const joined = new Uint8Array(running.buffered.length + value.length);
      joined.set(running.buffered);
      joined.set(value, running.buffered.length);
      running.buffered = joined;
    }
    const frame = running.buffered.slice(0, size);
    running.buffered = running.buffered.slice(size);
    return frame;
  }

  async close() {
    const running = this.#running;
    this.#running = null;
    if (!running) return;
    await running.writer.close().catch(() => {});
    try {
      running.child.kill();
    } catch {
      // already gone
    }
    await running.child.status.catch(() => {});
  }
}
