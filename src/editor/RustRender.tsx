// The Rust render: the saved world's USD drawn by usdcam (backend/render.ts) from the editor's camera, over the editor's
// view; one frame at a time, the newest camera wins.
import { useEffect, useRef, useState } from "react";
import { Text } from "../ui.ts";
import { cameraListeners, view } from "./palette.ts";
import { oneAtATime } from "./one_at_a_time.ts";
import { getState, subscribe, useEditor } from "./store.ts";

export function RustRender() {
  const on = useEditor((s) => s.rustRender);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [state, setState] = useState<string>("loading the scene…");
  useEffect(() => {
    if (!on) return;
    let alive = true;
    let lastSaved = "";
    const draw = oneAtATime(async () => {
      const target = canvas.current;
      const camera = view.camera?.get();
      // opened 0: the placeholder world the page starts with, never saved, so usdcam has no scene to draw
      if (!alive || !target || !camera || !getState().opened) return;
      const width = target.clientWidth;
      const height = target.clientHeight;
      if (!width || !height) return;
      setState("rendering…");
      const response = await fetch("api/internal/render", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ name: getState().project.name, ...camera, width, height }),
      });
      if (!response.ok) {
        setState(`usdcam: ${(await response.json().catch(() => ({}))).error ?? response.status}`);
        return;
      }
      const rgb = new Uint8Array(await response.arrayBuffer());
      const pixels = new ImageData(width, height);
      for (let i = 0, j = 0; i < rgb.length; i += 3, j += 4) {
        pixels.data[j] = rgb[i];
        pixels.data[j + 1] = rgb[i + 1];
        pixels.data[j + 2] = rgb[i + 2];
        pixels.data[j + 3] = 255;
      }
      target.width = width;
      target.height = height;
      target.getContext("2d")?.putImageData(pixels, 0, 0);
      setState("usdcam");
    });
    cameraListeners.add(draw);
    // a save writes a new scene file: draw it again
    const unsubscribe = subscribe(() => {
      const saved = `${getState().project.name}:${getState().revision}`;
      if (saved !== lastSaved) {
        lastSaved = saved;
        draw();
      }
    });
    draw();
    return () => {
      alive = false;
      cameraListeners.delete(draw);
      unsubscribe();
    };
  }, [on]);
  if (!on) return null;
  return (
    <div
      // over the 3D view, under its controls (z 2) and view cube (z 3)
      style={{ position: "absolute", inset: 0, zIndex: 1, pointerEvents: "none" }}
      data-testid="rust-render"
    >
      <canvas ref={canvas} style={{ width: "100%", height: "100%", display: "block" }} />
      <div style={{ position: "absolute", right: 12, bottom: 12 }}>
        <Text small muted>{state}</Text>
      </div>
    </div>
  );
}
