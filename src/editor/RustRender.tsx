// The Rust render: the saved world's USD drawn by usdcam (backend/render.ts) from the editor's camera, over the editor's
// view. Each frame goes out on zenoh and comes back as this page's video (H.264 over WebRTC, from Desktop's
// zenoh-gateway); one frame at a time, the newest camera wins.
import { useEffect, useMemo, useRef, useState } from "react";
import { CameraView, parseKey, Text, useCameraStream } from "../ui.ts";
import { cameraListeners, view } from "./palette.ts";
import { oneAtATime } from "./one_at_a_time.ts";
import { getState, subscribe, useEditor } from "./store.ts";
import { randomHex } from "../world/defaults.ts";

// this page's own video: another page's camera never shows here
const pageView = `v${randomHex(12)}`;

export function RustRender() {
  const on = useEditor((s) => s.rustRender);
  const box = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<string>("loading the scene…");
  const topic = useMemo(
    () => parseKey(`dimos/world_builder/render/${pageView}/sensor_msgs.Image`),
    [],
  );
  const stream = useCameraStream(on ? topic : null);
  const streamRef = useRef(stream);
  streamRef.current = stream;
  const draw: () => void = useMemo(() =>
    oneAtATime(async () => {
      const target = box.current;
      const camera = view.camera?.get();
      // opened 0: the placeholder world the page starts with, never saved, so usdcam has no scene to draw
      if (!target || !camera || !getState().opened) return;
      // in device pixels (up to 2 per CSS pixel, as the editor's own detail levels count them): a phone gets a sharp
      // picture, and usdcam swaps in a model's coarser version only when it really is that small on screen
      const scale = Math.min(2, globalThis.devicePixelRatio || 1);
      const width = Math.round(target.clientWidth * scale);
      const height = Math.round(target.clientHeight * scale);
      if (!width || !height) return;
      setState("rendering…");
      const response = await fetch("api/internal/render", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          name: getState().project.name,
          view: pageView,
          ...camera,
          width,
          height,
        }),
      });
      const answer = await response.json().catch(() => ({}));
      setState(response.ok ? "usdcam" : `usdcam: ${answer.error ?? response.status}`);
      // frames sent while this page's video channel was still being set up never show: send one until one does
      if (response.ok && !streamRef.current?.video.get().stream) draw();
    }), []);
  useEffect(() => {
    if (!on) return;
    let lastSaved = "";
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
      cameraListeners.delete(draw);
      unsubscribe();
    };
  }, [on, draw]);
  if (!on) return null;
  return (
    <div
      ref={box}
      // over the 3D view, under its controls (z 2) and view cube (z 3)
      style={{ position: "absolute", inset: 0, zIndex: 1, pointerEvents: "none" }}
      data-testid="rust-render"
    >
      <CameraView topic={topic} fill />
      <div style={{ position: "absolute", left: 12, bottom: 12 }}>
        <Text small muted>{state}</Text>
      </div>
    </div>
  );
}
