// The Rust render: the saved world's USD drawn by usdcam (backend/render.ts) from the editor's camera, over the editor's
// view. Each frame goes out on zenoh and comes back as this page's video (H.264 over WebRTC, from Desktop's
// zenoh-gateway); one frame at a time, the newest camera wins.
import { useEffect, useMemo, useRef, useState } from "react";
import { CameraView, parseKey, Text, useCameraStream } from "../ui.ts";
import { cameraListeners, view } from "./palette.ts";
import { oneAtATime } from "./one_at_a_time.ts";
import { getState, subscribe, useEditor } from "./store.ts";

// this page's own video: another page's camera never shows here
// (getRandomValues: randomUUID is only on https pages, and Desktop is often plain http)
const pageView = `v${
  [...crypto.getRandomValues(new Uint8Array(6))].map((byte) => byte.toString(16).padStart(2, "0"))
    .join("")
}`;

export function RustRender() {
  const on = useEditor((s) => s.rustRender);
  const box = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<string>("loading the scene…");
  const topic = useMemo(
    () => parseKey(`dimos/world_builder/render/${pageView}/sensor_msgs.Image`),
    [],
  );
  const stream = useCameraStream(on ? topic : null);
  const draw = useMemo(() =>
    oneAtATime(async () => {
      const target = box.current;
      const camera = view.camera?.get();
      // opened 0: the placeholder world the page starts with, never saved, so usdcam has no scene to draw
      if (!target || !camera || !getState().opened) return;
      const width = target.clientWidth;
      const height = target.clientHeight;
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
  // a frame sent before the video track was up never shows: draw again once it is
  useEffect(() => {
    if (!stream) return;
    let had = false;
    const check = () => {
      const has = Boolean(stream.video.get().stream);
      if (has && !had) draw();
      had = has;
    };
    check();
    return stream.video.subscribe(check);
  }, [stream, draw]);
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
