// theme-test.html's page, in its frame (main.tsx): the real page (App) over a fixed world, one view per
// ?section=<name> (default: edit). Each section is an editor state (world, mode, selection, toggles) and, for a tab, a
// menu or a dialog, the clicks that open it. The stubs load first, so the app never reaches a server, a robot or the
// network.
import "./stubs.ts";
import { createRoot } from "react-dom/client";
import { App } from "../App.tsx";
import { AppProvider, toast } from "../ui.ts";
import {
  getState,
  loadProject,
  openMenu,
  select,
  selectLabel,
  setMode,
  setShowCollision,
} from "../editor/store.ts";
import { office555 } from "../world/examples_office.ts";
import { testCourse } from "../world/examples.ts";
import { emptyProject } from "../world/defaults.ts";
import type { Annotation, Project } from "../world/types.ts";

/** the office, with a labeled goal, a mapping path and an area on its ground floor */
function office(): Project {
  const project = office555();
  const floor = project.activeFloor;
  const labels: Annotation[] = [
    {
      id: "label_goal",
      kind: "point",
      label: "kitchen goal",
      tags: ["nav:goal"],
      floor,
      position: [20, 2, 0],
      yaw: 0,
    },
    {
      id: "label_walk",
      kind: "path",
      label: "mapping walk",
      tags: ["nav:mapping"],
      floor,
      points: [[2, 15, 0], [8, 12, 0], [14, 8, 0], [22, 6, 0]],
    },
    {
      id: "label_area",
      kind: "area",
      label: "lounge",
      tags: [],
      floor,
      points: [[6, 0, 0], [11, 0, 0], [11, 4, 0], [6, 4, 0]],
      height: 2,
    },
  ];
  return { ...project, annotations: [...(project.annotations ?? []), ...labels] };
}

interface Section {
  world?: () => Project;
  /** the item (by name) the inspector is on */
  select?: string;
  setup?: () => void;
  /** clicks, in order, once each target is on the page */
  clicks?: string[];
  after?: () => void;
}

/** a "?" first: only where it's on the page (a phone's sheet buttons) */
const TOOLS_SHEET = '?[data-testid="open-tools"]';
const tab = (value: string) => [TOOLS_SHEET, `[role="tab"][data-value="${value}"]`];

const SECTIONS: Record<string, Section> = {
  edit: { select: "Round table" },
  "tab-shapes": { clicks: tab("shapes") },
  "tab-builders": { clicks: tab("builders") },
  "tab-scene": { clicks: tab("scene") },
  "tab-labels": { clicks: tab("nav"), setup: () => selectLabel("label_walk") },
  "tab-views": { clicks: tab("views") },
  course: { world: testCourse, select: "Ramp" },
  viewer: { setup: () => setMode("view") },
  collision: { setup: () => setShowCollision(true) },
  "fancy-parts": { clicks: ['[data-testid="fancy-parts"]'] },
  "item-menu": {
    select: "Round table",
    after: () => {
      const item = getState().project.items.find((i) => i.name === "Round table");
      if (item) openMenu({ x: Math.min(innerWidth - 280, 480), y: 220, itemId: item.id });
    },
  },
  clips: { clicks: ['[data-testid="clip-badge"]'] },
  open: { clicks: ['[data-testid="open-world"]'] },
  "save-menu": { clicks: ['[aria-label="More save options"]'] },
  "save-as": { clicks: ['[aria-label="More save options"]', '[role="menuitem"]'] },
  export: { clicks: ['[data-testid="export"]'] },
  import: { clicks: [TOOLS_SHEET, '[data-testid="import-open"]'] },
  "sheet-tools": { clicks: [TOOLS_SHEET] },
  "sheet-inspector": { select: "Round table", clicks: ['?[data-testid="open-inspector"]'] },
  toasts: {
    after: () => {
      toast({
        title: "Saved",
        message: "office_555 → ~/dimos_worlds/office_555.json",
        tone: "ok",
        durationMs: 1e9,
      });
      toast({ title: "Library", message: "3 new models", tone: "info", durationMs: 1e9 });
      toast({ title: "Save failed", message: "the disk is full", tone: "danger", durationMs: 1e9 });
    },
  },
  empty: { world: () => emptyProject("untitled_world") },
};

const name = new URLSearchParams(location.search).get("section") ?? "edit";
const section = SECTIONS[name] ?? SECTIONS.edit;
document.documentElement.dataset.themeTestSection = name;

createRoot(document.getElementById("root")!).render(
  <AppProvider>
    <App />
  </AppProvider>,
);

/** opens the section's world and state, clicks each selector once it's on the page, then runs `after` */
function drive() {
  loadProject((section.world ?? office)());
  // the clip check runs 2.5 s after the world changes (ClipBadge's CHECK_AFTER_MS): ready once it has answered
  const opened = performance.now();
  if (section.select) {
    const item = getState().project.items.find((i) => i.name === section.select);
    if (item) select(item.id);
  }
  section.setup?.();
  const clicks = [...(section.clicks ?? [])];
  let tries = 0;
  const timer = setInterval(() => {
    if (!document.querySelector('[data-testid="world-name"]')) return;
    const next = clicks[0];
    if (next) {
      const optional = next.startsWith("?");
      const target = document.querySelector<HTMLElement>(optional ? next.slice(1) : next);
      if (target) {
        clicks.shift();
        tries = 0;
        target.click();
      } else if (optional && ++tries > 10) {
        clicks.shift();
        tries = 0;
      }
      return;
    }
    clearInterval(timer);
    section.after?.();
    // the floor's ambient occlusion is baked 250 ms after a world opens
    const wait = Math.max(600, opened + 3200 - performance.now());
    // drawn: the shooter reads the flag on the top page (main.tsx's frame)
    setTimeout(() => {
      for (const root of new Set([document.documentElement, parent.document.documentElement])) {
        root.dataset.themeTestReady = "1";
      }
    }, wait);
  }, 50);
}
setTimeout(drive, 0);
