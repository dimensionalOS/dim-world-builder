// Theme variables as three.js colors: the page never hard-codes a color, it asks the theme.
import * as THREE from "three";
import { onTheme, type ThemeInfo } from "dimos-react";

let probe: HTMLElement | null = null;
let pixel: CanvasRenderingContext2D | null = null;
// the theme's worked-out values (dimos-react's onTheme), kept current on every theme change
let themeValues: ThemeInfo["values"] = {};
onTheme((theme) => (themeValues = theme.values));

/** resolves `var(--name)` from the theme's worked-out values, else (before they arrive, or any other CSS color) through the browser */
export function themeColor(css: string, fallback = "gray"): THREE.Color {
  const name = /^var\((--[a-z0-9-]+)/.exec(css)?.[1];
  const value = name ? themeValues[name] : undefined;
  if (value?.kind === "color") {
    return new THREE.Color().setRGB(
      value.rgba[0],
      value.rgba[1],
      value.rgba[2],
      THREE.SRGBColorSpace,
    );
  }
  if (!probe) {
    probe = document.createElement("span");
    probe.style.display = "none";
    document.body.appendChild(probe);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    pixel = canvas.getContext("2d", { willReadFrequently: true });
  }
  probe.style.color = fallback;
  probe.style.color = css;
  // a canvas normalizes every color syntax (oklch, color-mix, color()) to sRGB bytes
  const ctx = pixel!;
  ctx.clearRect(0, 0, 1, 1);
  ctx.fillStyle = getComputedStyle(probe).color;
  ctx.fillRect(0, 0, 1, 1);
  const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
  return new THREE.Color().setRGB(r / 255, g / 255, b / 255, THREE.SRGBColorSpace);
}
