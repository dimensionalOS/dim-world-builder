import { saveCamera } from "./editor/saved_camera.ts";
import { Component, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import * as api from "./api.ts";
import {
  Button,
  ButtonGroup,
  Checkbox,
  CodeBlock,
  dismissToast,
  Field,
  IconButton,
  List,
  ListRow,
  Menu,
  Modal,
  NumberInput,
  Progress,
  Segmented,
  Tabs,
  Text,
  TextInput,
  toast,
  Toggle,
  useBackendEvents,
} from "./ui.ts";
import { emptyProject, randomHex } from "./world/defaults.ts";
import { testCourse } from "./world/examples.ts";
import { clutterYard } from "./world/examples_clutter.ts";
import { office555 } from "./world/examples_office.ts";
import type { MeshAsset, Project, Vec3 } from "./world/types.ts";
import { packageName } from "./world/keys.ts";
import {
  BuildersPanel,
  Inspector,
  LabelsPanel,
  LibraryPanel,
  ScenePanel,
  ShapesPanel,
  ViewsPanel,
} from "./editor/Panels.tsx";
import { Viewport } from "./editor/Viewport.tsx";
import { ClipBadge } from "./editor/ClipBadge.tsx";
import { layoutCss, Sheet, SidePanel, usePhone } from "./editor/Layout.tsx";
import {
  addItem,
  duplicateItem,
  edit,
  getState,
  groupSelection,
  loadProject,
  openMenu,
  redo,
  refreshProject,
  removeItem,
  removeSelection,
  renameKey,
  renameProject,
  select,
  setActiveFloor,
  setDrawingPath,
  setFancy,
  setGizmo,
  setMode,
  setNavTool,
  setPreviewMotion,
  setRustRender,
  setShowCollision,
  setShowLidar,
  setSnap,
  subscribe,
  undo,
  ungroup,
  useEditor,
  useMenu,
} from "./editor/store.ts";
import { makeItem } from "./world/defaults.ts";
import { importItems, type ImportMeta } from "./world/usd_read.ts";
import { oneAtATime } from "./editor/one_at_a_time.ts";
import { cameraListeners, view } from "./editor/palette.ts";

type Tab = "shapes" | "items" | "builders" | "scene" | "nav" | "views";

export function App() {
  const [assets, setAssets] = useState<MeshAsset[]>([]);
  const [tab, setTab] = useState<Tab>("items");
  const [importing, setImporting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const mode = useEditor((s) => s.mode);
  const project = useEditor((s) => s.project);
  const assetMap = useAssetMap(assets);

  const refreshAssets = useCallback(
    () =>
      api.library().then(setAssets).catch((e) =>
        toast({ title: "Library", message: String(e), tone: "danger" })
      ),
    [],
  );
  useEffect(() => {
    refreshAssets();
    // ?open=<name>: a saved world (POST api/open sends Desktop here); #example opens the test course (handy for
    // demos); otherwise the last world worked on
    // ?open=<a saved world, or a USD file or folder on this machine>&render=rust (the Rust render on)
    const query = new URLSearchParams(location.search);
    const asked = query.get("open");
    if (query.get("render") === "rust") setRustRender(true);
    if (asked) {
      history.replaceState(null, "", location.pathname + location.hash);
      localStorageSet("dim-world-builder.seen-at", String(Date.now()));
      if (/^[~/]|\.usd[acz]?$/i.test(asked)) {
        const opening = toast({ title: "Open", message: `Opening ${asked}…`, durationMs: 0 });
        api.openWorld({ path: asked, show: false }).then((r) => openSaved(r.opened)).catch((e) =>
          toast({ title: "Open", message: `${asked}: ${e}`, tone: "danger" })
        ).finally(() => dismissToast(opening));
      } else openSaved(asked);
      return;
    }
    if (location.hash === "#example" || location.hash === "#clutter") {
      loadProject(location.hash === "#example" ? testCourse() : clutterYard());
      return;
    }
    // a world opened for the user (POST api/open) since this browser last loaded the page wins over the one it had
    const last = localStorageGet("dim-world-builder.project");
    const seen = Number(localStorageGet("dim-world-builder.seen-at") ?? 0);
    localStorageSet("dim-world-builder.seen-at", String(Date.now()));
    api.json<{ name?: string; at?: number }>("api/internal/last-opened").catch(
      () => ({} as { name?: string; at?: number }),
    )
      .then((opened) => {
        if (opened.name && (opened.at ?? 0) > seen) return openSaved(opened.name);
        if (last) api.loadProject(last).then(loadSaved).catch(() => {});
      });
  }, [refreshAssets]);

  // POST api/open (an agent, or this page's own Open dialog) announces the world to switch to
  useBackendEvents((event: { name?: string }) => {
    if (event?.name) openSaved(event.name);
  }, { topic: "open" });

  // the API changed a saved world: if it's this one, show the change live
  useBackendEvents((event: { name?: string }) => {
    if (event?.name && event.name === packageName(getState().project.name)) {
      changedElsewhere(event.name);
    }
  }, { topic: "changed" });

  // POST api/pages/reload: a full reload (a new build); a page with unsaved edits keeps them and says so
  useBackendEvents((event: { world?: string }) => {
    if (event?.world && event.world !== packageName(getState().project.name)) return;
    if (getState().revision === savedRevision) location.reload();
    else {
      toast({
        id: "reload-held",
        title: "New version",
        message: "World Builder was updated: Save your edits, then reload the page to get it",
        tone: "warn",
        durationMs: 0,
      });
    }
  }, { topic: "reload" });

  // edits go to disk only on Save: leaving with unsaved ones asks first
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (getState().revision !== savedRevision) e.preventDefault();
    };
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  }, []);

  useSelectionReport();
  useCameraReport();
  // POST api/camera: an agent moves the view (of the pages in front)
  useBackendEvents((event: { position?: Vec3; target?: Vec3; fov?: number; item_id?: string }) => {
    if (document.visibilityState !== "visible" || !view.camera) return;
    if (event?.item_id && view.camera.frame(event.item_id)) return;
    const now = view.camera.get();
    if (event?.position || event?.target) {
      view.camera.goTo(event.position ?? now.eye, event.target ?? now.target, event.fov ?? now.fov);
    }
  }, { topic: "camera" });
  // POST api/highlight: an agent points at items
  useBackendEvents((event: { ids?: string[]; seconds?: number }) => {
    if (event?.ids?.length) view.camera?.blink(event.ids, event.seconds ?? 3);
  }, { topic: "highlight" });
  useKeyboard();
  const phone = usePhone();
  const [sheet, setSheet] = useState<"tools" | "inspector" | null>(null);
  // a sheet covers the view, so it gets out of the way once something lands or wants a tap in the world
  const itemCount = useEditor((s) => s.project.items.length);
  const wantsTap = useEditor((s) => s.navTool !== null || s.drawingPath !== null);
  const lastCount = useRef(itemCount);
  useEffect(() => {
    if (itemCount > lastCount.current || wantsTap) setSheet(null);
    lastCount.current = itemCount;
  }, [itemCount, wantsTap]);

  const toolPanel = (
    <>
      <Tabs
        value={tab}
        onChange={(t: string) => setTab(t as Tab)}
        items={[
          { value: "items", label: "Items" },
          { value: "shapes", label: "Shapes" },
          { value: "builders", label: "Builders" },
          { value: "scene", label: "Scene" },
          { value: "nav", label: "Labels" },
          { value: "views", label: "Views" },
        ]}
        style={{ padding: "0 8px", ...(phone && { overflowX: "auto", flex: "none" }) }}
      />
      <div
        style={{ flex: 1, overflow: "auto", paddingBottom: "var(--dim-inset-bottom, 0px)" }}
        data-testid="sidebar"
      >
        <PanelBoundary key={tab}>
          {tab === "items" && (
            <LibraryPanel
              assets={assets}
              onImport={() => setImporting(true)}
            />
          )}
          {tab === "shapes" && <ShapesPanel />}
          {tab === "builders" && <BuildersPanel />}
          {tab === "scene" && <ScenePanel />}
          {tab === "nav" && <LabelsPanel />}
          {tab === "views" && <ViewsPanel />}
        </PanelBoundary>
      </div>
    </>
  );
  const inspector = <Inspector assets={assets} />;
  const dropping = useFileDrop(refreshAssets);

  return (
    <div
      className={phone ? "dwb-phone" : undefined}
      data-dropping={dropping || undefined}
      style={{
        position: "fixed",
        inset: 0,
        display: "flex",
        flexDirection: "column",
        background: "var(--dimos-desktop--primary--bg--page)",
        color: "var(--dimos-desktop--primary--fg--normal)",
      }}
    >
      <style>{layoutCss}</style>
      {dropping && (
        <div
          style={{
            position: "absolute",
            inset: 12,
            zIndex: 20,
            pointerEvents: "none",
            display: "grid",
            placeItems: "center",
            border: "2px dashed var(--dimos-desktop--primary--fg--accent)",
            borderRadius: "var(--dimos-desktop--effect--radius-lg)",
          }}
          data-testid="drop-zone"
        >
          <Text>Drop a .glb, .gltf, .obj or USD file to import it where you drop it</Text>
        </div>
      )}
      <header
        style={{
          display: "flex",
          alignItems: "center",
          gap: phone ? 6 : 10,
          padding: phone ? "6px 8px" : "8px 12px",
          borderBottom: "1px solid var(--dimos-desktop--line--normal)",
          background: "var(--dimos-desktop--primary--bg--panel)",
        }}
      >
        <TextInput
          value={project.name}
          onChange={renameProject}
          aria-label="World name"
          style={phone ? { flex: "1 1 0", minWidth: 0 } : { maxWidth: 240 }}
          data-testid="world-name"
        />
        <ProjectMenu phone={phone} />
        <SaveMenu phone={phone} />
        {!phone && <div style={{ flex: 1 }} />}
        <ClipBadge />
        <Segmented
          value={mode}
          items={[{ value: "edit", label: "Edit" }, { value: "view", label: "Viewer" }]}
          onChange={(m: string) => setMode(m as "edit" | "view")}
          data-testid="mode"
        />
        {phone
          ? (
            <IconButton
              icon="download"
              label="Export"
              variant="primary"
              onClick={() => setExporting(true)}
              data-testid="export"
            />
          )
          : (
            <Button
              variant="primary"
              icon="download"
              onClick={() => setExporting(true)}
              data-testid="export"
            >
              Export
            </Button>
          )}
      </header>
      <div style={{ flex: 1, display: "flex", minHeight: 0, position: "relative" }}>
        {mode === "edit" && !phone && (
          <SidePanel
            side="left"
            storageKey="dim-world-builder.panel-left"
            defaultWidth={330}
            style={{
              display: "flex",
              flexDirection: "column",
              background: "var(--dimos-desktop--primary--bg--panel)",
            }}
          >
            {toolPanel}
          </SidePanel>
        )}
        <main style={{ flex: 1, position: "relative", minWidth: 0 }}>
          <Viewport assets={assetMap} />
          {mode === "edit" ? <EditToolbar phone={phone} /> : <ViewerOverlay />}
          {mode === "edit" && <FloorPicker />}
          <CollisionToggle inset={mode !== "edit" || !phone} />
          {mode === "edit" && !phone && (
            <div
              style={{
                position: "absolute",
                bottom: 10,
                left: "50%",
                transform: "translateX(-50%)",
                pointerEvents: "none",
                opacity: 0.7,
                font: "12px system-ui",
                color: "var(--dimos-desktop--compat--muted, #aaa)",
                textShadow: "0 1px 2px rgba(0,0,0,.6)", // theme-ok: kept: a dark shadow keeps the hint readable over the 3D world, which isn't themed
                whiteSpace: "nowrap",
              }}
            >
              drag: pan · shift/right-drag: orbit · wheel: zoom · shift-click: add to selection
            </div>
          )}
        </main>
        {mode === "edit" && !phone && (
          <SidePanel
            side="right"
            storageKey="dim-world-builder.panel-right"
            defaultWidth={320}
            style={{
              display: "flex",
              flexDirection: "column",
              background: "var(--dimos-desktop--primary--bg--panel)",
            }}
          >
            {/* the scroller is inside, so the resize edge (over the border) isn't clipped */}
            <div
              style={{
                flex: 1,
                minHeight: 0,
                overflow: "auto",
                paddingBottom: "var(--dim-inset-bottom, 0px)",
              }}
            >
              {inspector}
            </div>
          </SidePanel>
        )}
        {mode === "edit" && phone && (
          <>
            <Sheet
              open={sheet === "tools"}
              title="Add to the world"
              onClose={() => setSheet(null)}
              testId="sheet-tools"
            >
              {toolPanel}
            </Sheet>
            <Sheet
              open={sheet === "inspector"}
              title="Inspector"
              onClose={() => setSheet(null)}
              testId="sheet-inspector"
            >
              <div style={{ flex: 1, overflow: "auto" }}>{inspector}</div>
            </Sheet>
          </>
        )}
      </div>
      {mode === "edit" && phone && (
        <div
          data-testid="phone-bar"
          style={{
            display: "flex",
            gap: 8,
            padding: "6px 8px",
            paddingBottom: "calc(6px + var(--dim-inset-bottom, env(safe-area-inset-bottom, 0px)))",
            borderTop: "1px solid var(--dimos-desktop--line--normal)",
            background: "var(--dimos-desktop--primary--bg--panel)",
          }}
        >
          <Button
            icon="plus"
            style={{ flex: 1 }}
            pressed={sheet === "tools"}
            onClick={() => setSheet(sheet === "tools" ? null : "tools")}
            data-testid="open-tools"
          >
            Add
          </Button>
          <IconButton icon="rotate-left" label="Undo" onClick={undo} />
          <IconButton icon="rotate-right" label="Redo" onClick={redo} />
          <Button
            icon="settings"
            style={{ flex: 1 }}
            pressed={sheet === "inspector"}
            onClick={() => setSheet(sheet === "inspector" ? null : "inspector")}
            data-testid="open-inspector"
          >
            Inspect
          </Button>
        </div>
      )}
      <ImportDialog
        open={importing}
        onClose={() => setImporting(false)}
        onCooked={async (asset) => {
          await refreshAssets();
          setShowCollision(true);
          addItem(makeItem("mesh", { source: "import", asset: asset.id }, {
            name: asset.name,
            floor: getState().project.activeFloor,
            position: [view.center[0], view.center[1], 0],
          }));
        }}
        onUsd={(id, meta) => {
          const { project } = getState();
          const floor = project.floors.find((f) => f.id === project.activeFloor) ??
            project.floors[0];
          const { record, items } = importItems(id, meta, floor.id, floor.elevation, newItemId);
          edit((p) => ({
            ...p,
            usdImports: [...(p.usdImports ?? []), record],
            items: [...p.items, ...items],
          }));
        }}
      />
      <ExportDialog open={exporting} onClose={() => setExporting(false)} />
      <ItemMenu />
    </div>
  );
}

function useAssetMap(assets: MeshAsset[]) {
  const [map, setMap] = useState<Record<string, MeshAsset>>({});
  useEffect(() => setMap(Object.fromEntries(assets.map((a) => [a.id, a]))), [assets]);
  return map;
}

// the same world asked for twice within a moment (the dialog loads it, then api/open's announcement arrives) loads once
let lastOpened = { name: "", at: 0 };
function openSaved(name: string) {
  if (name === lastOpened.name && Date.now() - lastOpened.at < 3000) return;
  lastOpened = { name, at: Date.now() };
  // a big world's first load after the server starts can take a while: say so until it's in
  const opening = toast({ title: "Open", message: `Opening ${name}…`, durationMs: 0 });
  api.loadProject(name).then(loadSaved).catch((e) =>
    toast({ title: "Open", message: `${name}: ${e}`, tone: "danger" })
  ).finally(() => dismissToast(opening));
}

// the revision last saved (or loaded): a newer one means edits not yet on the server
let savedRevision = 0;
// a save was refused (the world changed elsewhere and couldn't be merged): no merging saves until the user picks
let autosaveHeld = false;
// the Save button's unsaved mark follows savedRevision
const savedListeners = new Set<() => void>();
function setSaved(revision: number) {
  savedRevision = revision;
  savedListeners.forEach((listener) => listener());
}

function loadSaved(project: Project) {
  loadProject(project);
  setSaved(getState().revision);
  autosaveHeld = false;
}

/** take the saved world as it is now (keeping the view and the selection) */
function pullLatest(name: string) {
  return api.loadProject(name).then((project) => {
    refreshProject(project);
    setSaved(getState().revision);
    autosaveHeld = false;
  }).catch((e) => toast({ title: "Update", message: `${name}: ${e}`, tone: "danger" }));
}

/**
 * Saves the page's world. The backend knows which version this page started from: if the world changed since (an
 * agent's edit), it keeps those changes and applies only the items this page changed, and the page takes the result.
 */
function save(announce: boolean) {
  const { project, revision } = getState();
  localStorageSet("dim-world-builder.project", project.name);
  return api.saveProject(project).then((r) => {
    setSaved(Math.max(savedRevision, revision));
    autosaveHeld = false;
    // edits made while it saved go out with the next save (and its merge)
    if (r.merged && getState().revision === revision) {
      refreshProject(r.merged);
      setSaved(getState().revision);
    }
    if (r.merged) {
      toast({
        id: "changed-elsewhere",
        title: "Merged",
        message: `${packageName(project.name)} had changed elsewhere: your edits were added to it`,
      });
    }
    if (announce) {
      toast({
        title: "Saved",
        message: r.alsoSaved ? `${project.name} → ${r.alsoSaved}` : project.name,
        tone: "ok",
      });
    }
  }).catch((e) => {
    if (!(e instanceof api.SaveConflict)) {
      if (announce) toast({ title: "Save failed", message: String(e), tone: "danger" });
      return;
    }
    autosaveHeld = true;
    const name = packageName(project.name);
    toast({
      id: "changed-elsewhere",
      title: "Changed outside this page",
      message:
        `${name} was changed elsewhere and your unsaved edits couldn't be merged into it. They're kept here, unsaved: load the new version (dropping them), or Save as… to keep yours elsewhere.`,
      tone: "warn",
      durationMs: 0,
      action: { label: "Load new version", onClick: () => pullLatest(name) },
    });
  });
}

/** the open world was changed through the API: take it live; with unsaved edits here, keep them (Save merges them in) */
function changedElsewhere(name: string) {
  if (autosaveHeld) return;
  if (getState().revision === savedRevision) {
    pullLatest(name);
    return;
  }
  toast({
    id: "changed-elsewhere",
    title: "Changed elsewhere",
    message: `${name} was changed outside this page: Save adds your unsaved edits to it`,
    tone: "warn",
  });
}

/** the only way a page's edits reach disk; says where they went */
function saveNow() {
  save(true);
}

function localStorageGet(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function localStorageSet(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // private window
  }
}

function useKeyboard() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveNow();
        return;
      }
      const target = e.target as HTMLElement;
      if (target.closest("input, textarea, select, [contenteditable]")) {
        // Esc in a field leaves the field (and the selection alone)
        if (e.key === "Escape") target.blur();
        return;
      }
      const mod = e.metaKey || e.ctrlKey;
      const selected = getState().selected;
      if (mod && e.key.toLowerCase() === "z") {
        e.preventDefault();
        (e.shiftKey ? redo : undo)();
      } else if (mod && e.key.toLowerCase() === "d" && selected) {
        e.preventDefault();
        duplicateItem(selected);
      } else if ((e.key === "Delete" || e.key === "Backspace") && selected) {
        removeSelection();
      } else if (e.key === "Escape") {
        // undo first what's in progress: a gizmo drag (back to where it began), a path being drawn, a tool;
        // then the selection, all of it
        const gizmo = (globalThis as unknown as {
          dimWorldBuilderGizmo?: {
            dragging: boolean;
            reset(): void;
            pointerUp(p: { button: number }): void;
          };
        }).dimWorldBuilderGizmo;
        if (gizmo?.dragging) {
          gizmo.reset();
          gizmo.pointerUp({ button: 0 });
        } else if (getState().navTool) setNavTool(null);
        else if (getState().drawingPath) setDrawingPath(null);
        else select(null);
      } else if (!mod && getState().mode === "edit") {
        const key = e.key.toLowerCase();
        if (key === "t") setGizmo("translate");
        if (key === "r") setGizmo("rotate");
        if (key === "s") setGizmo("scale");
        if (key === "e") setGizmo("extend");
      }
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
}

/** over the view's top-left: the gizmo, the view's switches, undo/redo; a phone keeps the switches behind a button */
function EditToolbar({ phone }: { phone: boolean }) {
  const gizmo = useEditor((s) => s.gizmo);
  const snap = useEditor((s) => s.snap);
  const previewMotion = useEditor((s) => s.previewMotion);
  const rustRender = useEditor((s) => s.rustRender);
  const navTool = useEditor((s) => s.navTool);
  const [more, setMore] = useState(false);
  const switches = (
    <>
      <Toggle size="sm" value={snap} onChange={setSnap} label="Snap" />
      <FancyToggle />
      <Toggle
        size="sm"
        value={rustRender}
        onChange={setRustRender}
        label="Rust render"
        data-testid="rust-render-toggle"
      />
      <Toggle
        size="sm"
        value={previewMotion}
        onChange={setPreviewMotion}
        label="Play motion"
        data-testid="preview-motion"
      />
    </>
  );
  return (
    <div
      data-testid="edit-toolbar"
      style={{
        position: "absolute",
        left: phone ? 8 : 12,
        top: phone ? 8 : 12,
        // clear of the view cube
        maxWidth: phone ? "calc(100% - 120px)" : "calc(100% - 170px)",
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: phone ? 6 : 8,
        padding: 6,
        borderRadius: "var(--dimos-desktop--effect--radius-lg)",
        background:
          "var(--dimos-desktop--overlay--panel, var(--dimos-desktop--primary--bg--raised))",
        boxShadow: "var(--dimos-desktop--effect--shadow)",
      }}
    >
      <Segmented
        size="sm"
        value={gizmo}
        items={phone
          ? [
            { value: "translate", label: "Move" },
            { value: "rotate", label: "Rotate" },
            { value: "scale", label: "Scale" },
            { value: "extend", label: "Extend" },
          ]
          : [
            { value: "translate", label: "Move (T)" },
            { value: "rotate", label: "Rotate (R)" },
            { value: "scale", label: "Scale (S)" },
            { value: "extend", label: "Extend (E)" },
          ]}
        onChange={(g: string) => setGizmo(g as "translate")}
        data-testid="gizmo"
      />
      {phone
        ? (
          <IconButton
            icon="more-horizontal"
            label="View switches"
            size="sm"
            variant={more ? "primary" : "default"}
            onClick={() => setMore(!more)}
            data-testid="toolbar-more"
          />
        )
        : switches}
      {phone && more && (
        <div style={{ flexBasis: "100%", display: "flex", flexDirection: "column", gap: 2 }}>
          {switches}
        </div>
      )}
      {navTool === "tag" && (
        <Button
          size="sm"
          icon="close"
          onClick={() => setNavTool(null)}
          data-testid="tag-tool-done"
        >
          Placing AprilTags: click a wall · Done
        </Button>
      )}
      {!phone && <IconButton icon="rotate-left" label="Undo" size="sm" onClick={undo} />}
      {!phone && <IconButton icon="rotate-right" label="Redo" size="sm" onClick={redo} />}
    </div>
  );
}

/** over the view's bottom-right corner, in both modes and on a phone: the colliders on or off */
function CollisionToggle({ inset }: { inset: boolean }) {
  const showCollision = useEditor((s) => s.showCollision);
  return (
    <div
      style={{
        position: "absolute",
        right: 12,
        // clear of a phone's home bar when no bar of the app's is under the view
        bottom: inset ? "calc(12px + var(--dim-inset-bottom, 0px))" : 12,
        padding: 6,
        borderRadius: "var(--dimos-desktop--effect--radius-lg)",
        background:
          "var(--dimos-desktop--overlay--panel, var(--dimos-desktop--primary--bg--raised))",
        boxShadow: "var(--dimos-desktop--effect--shadow)",
      }}
    >
      <Toggle
        size="sm"
        value={showCollision}
        onChange={setShowCollision}
        label="Collision"
        data-testid="show-collision"
      />
    </div>
  );
}

/** the floors as a stack of buttons over the view's bottom-left corner (top floor on top): the lit one is edited */
function FloorPicker() {
  const floors = useEditor((s) => s.project.floors);
  const active = useEditor((s) => s.project.activeFloor);
  if (floors.length < 2) return null;
  return (
    <div
      data-testid="floor-picker"
      style={{
        position: "absolute",
        left: 12,
        bottom: 12,
        display: "flex",
        flexDirection: "column",
        gap: 4,
        padding: 6,
        borderRadius: "var(--dimos-desktop--effect--radius-lg)",
        background:
          "var(--dimos-desktop--overlay--panel, var(--dimos-desktop--primary--bg--raised))",
        boxShadow: "var(--dimos-desktop--effect--shadow)",
      }}
    >
      {[...floors].sort((a, b) => b.elevation - a.elevation).map((floor) => (
        <Button
          key={floor.id}
          size="sm"
          variant={floor.id === active ? "primary" : "ghost"}
          data-testid={`floor-pick-${floor.id}`}
          onClick={() => {
            setActiveFloor(floor.id);
            // nothing selected, so the inspector shows the floor's settings
            select(null);
          }}
        >
          {floor.name} · {floor.elevation.toFixed(1)} m
        </Button>
      ))}
    </div>
  );
}

/** a panel that throws shows its error in place, instead of taking the whole app down with it */
class PanelBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  override state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  override componentDidCatch(error: Error) {
    console.error("World Builder panel failed:", error);
  }
  override render() {
    if (!this.state.error) return this.props.children;
    return (
      <div
        style={{ padding: 12, display: "flex", flexDirection: "column", gap: 8 }}
        data-testid="panel-error"
      >
        <Text small tone="danger">This panel hit an error: {this.state.error.message}</Text>
        <Button size="sm" onClick={() => this.setState({ error: null })}>Try again</Button>
      </div>
    );
  }
}

const FANCY_PARTS = [
  ["grass", "Grass (and wind)"],
  ["shadows", "Soft shadows"],
  ["occlusion", "Floor shading under furniture"],
  ["detail", "Surface detail (wood, fabric, metal, floors)"],
  ["sky", "Sky and haze"],
] as const;

/** one switch for the costly eye candy, and a chevron that opens a checkbox per part */
function FancyToggle() {
  const fancy = useEditor((s) => s.fancy);
  const [open, setOpen] = useState(false);
  return (
    <div style={{ position: "relative", display: "flex", alignItems: "center", gap: 2 }}>
      <Toggle
        size="sm"
        value={fancy.on}
        onChange={(on: boolean) => setFancy({ on })}
        label="Fancy rendering"
        data-testid="fancy"
      />
      <IconButton
        icon={open ? "chevron-up" : "chevron-down"}
        label="Choose what fancy rendering draws"
        size="sm"
        variant="ghost"
        data-testid="fancy-parts"
        onClick={() => setOpen(!open)}
      />
      {open && (
        <div
          style={{
            position: "absolute",
            top: "calc(100% + 6px)",
            left: 0,
            zIndex: 20,
            display: "flex",
            flexDirection: "column",
            gap: 6,
            padding: 10,
            width: 260,
            borderRadius: "var(--dimos-desktop--effect--radius-lg)",
            background: "var(--dimos-desktop--primary--bg--raised)",
            border: "1px solid var(--dimos-desktop--line--normal)",
            boxShadow: "var(--dimos-desktop--effect--shadow-lg)",
          }}
        >
          {FANCY_PARTS.map(([key, label]) => (
            <Checkbox
              key={key}
              value={fancy[key]}
              disabled={!fancy.on}
              onChange={(on: boolean) => setFancy({ [key]: on })}
              label={label}
              data-testid={`fancy-${key}`}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function ProjectMenu({ phone }: { phone: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      {phone
        ? (
          <IconButton
            icon="folder"
            label="Open"
            onClick={() => setOpen(true)}
            data-testid="open-world"
          />
        )
        : (
          <Button icon="folder" size="sm" onClick={() => setOpen(true)} data-testid="open-world">
            Open
          </Button>
        )}
      <OpenDialog open={open} onClose={() => setOpen(false)} />
    </>
  );
}

type OpenTab = "saved" | "examples" | "file";

/** Open a world: a saved one, an example, a blank one, or any project file / export folder (or an upload) */
function OpenDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [tab, setTab] = useState<OpenTab>("saved");
  const [projects, setProjects] = useState<string[]>([]);
  const [folder, setFolder] = useState(() =>
    localStorageGet("dim-world-builder.open-folder") ?? "~"
  );
  const [listing, setListing] = useState<api.DirListing | null>(null);
  const [busy, setBusy] = useState(false);
  const upload = useRef<HTMLInputElement>(null);
  const current = useEditor((s) => s.project.name);
  useEffect(() => {
    if (open) api.listProjects().then((r) => setProjects(r.projects)).catch(() => {});
  }, [open]);
  useEffect(() => {
    if (!open || tab !== "file") return;
    api.listDirs(folder).then(setListing).catch(() => setListing(null));
    localStorageSet("dim-world-builder.open-folder", folder);
  }, [open, tab, folder]);
  const done = (project: Parameters<typeof loadProject>[0]) => {
    loadProject(project);
    onClose();
  };
  // a file: the backend adopts it among the saved worlds (a project file keeps saving back to itself), then it loads
  const openFile = async (body: { path?: string; project?: unknown }) => {
    setBusy(true);
    try {
      const result = await api.openWorld({ ...body, show: false });
      openSaved(result.opened);
      if (result.savesTo) toast({ title: "Opened", message: `edits save to ${result.savesTo}` });
      onClose();
    } catch (error) {
      toast({ title: "Open", message: String(error), tone: "danger" });
    } finally {
      setBusy(false);
    }
  };
  // an uploaded USD file opens as a new world holding it (the backend copies it in as an import)
  const openUpload = async (file: File) => {
    setBusy(true);
    try {
      let job = await api.usdImportStatus((await api.startUsdImportUpload(file)).job);
      while (job.state === "running") job = await api.usdImportStatus(job.id, job.seen);
      if (job.state === "failed" || !job.result) throw new Error(job.stage);
      done(worldFromImport(file.name.replace(/\.[^.]+$/, ""), job.id, job.result.import));
    } catch (error) {
      toast({ title: "Open", message: `${file.name}: ${error}`, tone: "danger" });
    } finally {
      setBusy(false);
    }
  };
  const join = (name: string) => `${listing?.path.replace(/\/$/, "") ?? folder}/${name}`;
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Open a world"
      size="lg"
      footer={
        <Button
          icon="plus"
          data-testid="open-new"
          onClick={() =>
            done(emptyProject(`world_${new Date().toISOString().slice(5, 10).replace("-", "")}`))}
        >
          New empty world
        </Button>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <Tabs
          value={tab}
          onChange={(t: string) => setTab(t as OpenTab)}
          items={[
            { value: "saved", label: "Saved" },
            { value: "examples", label: "Examples" },
            { value: "file", label: "File" },
          ]}
        />
        <div style={{ height: 360, overflow: "auto" }}>
          {tab === "saved" && (
            <List divided>
              {projects.map((name) => (
                <ListRow
                  key={name}
                  icon="map"
                  title={name}
                  selected={name === current}
                  onClick={() => {
                    openSaved(name);
                    onClose();
                  }}
                  data-testid={`open-saved-${name}`}
                />
              ))}
            </List>
          )}
          {tab === "examples" && (
            <List divided>
              <ListRow icon="map" title="Nav test course" onClick={() => done(testCourse())} />
              <ListRow icon="map" title="Cluttered yard" onClick={() => done(clutterYard())} />
              <ListRow icon="map" title="The office (555)" onClick={() => done(office555())} />
            </List>
          )}
          {tab === "file" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ display: "flex", gap: 8 }}>
                <TextInput
                  value={folder}
                  onChange={setFolder}
                  mono
                  style={{ flex: 1 }}
                  aria-label="Folder or file"
                  data-testid="open-path"
                />
                <Button
                  loading={busy}
                  disabled={!/\.(json|usd|usda|usdc|usdz)$/i.test(folder)}
                  onClick={() => openFile({ path: folder })}
                >
                  Open path
                </Button>
                <Button icon="upload" onClick={() => upload.current?.click()}>Upload…</Button>
                <input
                  ref={upload}
                  type="file"
                  accept=".usd,.usda,.usdc,.usdz,.json,application/json"
                  hidden
                  onChange={async (event) => {
                    const file = event.target.files?.[0];
                    event.target.value = "";
                    if (!file) return;
                    if (/\.usd[acz]?$/i.test(file.name)) return await openUpload(file);
                    try {
                      await openFile({ project: JSON.parse(await file.text()) });
                    } catch (error) {
                      toast({ title: "Open", message: `${file.name}: ${error}`, tone: "danger" });
                    }
                  }}
                />
              </div>
              <Text small muted>
                A USD file (.usda, .usdc, .usdz, .usd) or a folder holding scene.usda. A world World
                Builder wrote keeps saving back to it; anything else opens as a copy whose top prims
                are items. Older .json worlds open too (converted to USD).
              </Text>
              {listing?.error && <Text tone="danger">{listing.error}</Text>}
              {listing && !listing.error && (
                <List divided>
                  <ListRow icon="arrow-up" title=".." onClick={() => setFolder(listing.parent)} />
                  {listing.dirs.map((d) =>
                    listing.worlds.includes(d)
                      ? (
                        <ListRow
                          key={d}
                          icon="map"
                          title={d}
                          subtitle="USD world"
                          onClick={() => openFile({ path: join(d) })}
                        />
                      )
                      : (
                        <ListRow
                          key={d}
                          icon="folder"
                          title={d}
                          onClick={() => setFolder(join(d))}
                        />
                      )
                  )}
                  {listing.files.map((f) => (
                    <ListRow
                      key={f}
                      icon="file"
                      title={f}
                      onClick={() => openFile({ path: join(f) })}
                    />
                  ))}
                </List>
              )}
            </div>
          )}
        </div>
      </div>
    </Modal>
  );
}

function SaveMenu({ phone }: { phone: boolean }) {
  const [saveAs, setSaveAs] = useState(false);
  const revision = useEditor((s) => s.revision);
  const [, rerender] = useState(0);
  useEffect(() => {
    const listener = () => rerender((n) => n + 1);
    savedListeners.add(listener);
    return () => void savedListeners.delete(listener);
  }, []);
  const unsaved = revision !== savedRevision;
  return (
    <>
      <ButtonGroup>
        {phone
          ? (
            <span style={{ position: "relative", display: "inline-flex" }}>
              <IconButton icon="check" label={unsaved ? "Save (unsaved edits)" : "Save"} onClick={saveNow} data-testid="save" data-unsaved={unsaved} />
              {/* the unsaved mark: a dot on the corner */}
              {unsaved && (
                <span
                  aria-hidden
                  style={{ position: "absolute", top: 4, right: 4, width: 8, height: 8, borderRadius: 4, background: "currentColor", pointerEvents: "none" }}
                />
              )}
            </span>
          )
          : (
            <Button icon="check" size="sm" onClick={saveNow} title="Save (⌘S)" data-testid="save" data-unsaved={unsaved}>
              {unsaved ? "Save •" : "Save"}
            </Button>
          )}
        <Menu
          trigger={<IconButton icon="chevron-down" label="More save options" size="sm" />}
          items={[{ label: "Save as file…", icon: "file", onSelect: () => setSaveAs(true) }]}
        />
      </ButtonGroup>
      <SaveAsDialog open={saveAs} onClose={() => setSaveAs(false)} />
    </>
  );
}

/** write the world anywhere as USD (.usda with its files beside it, or one .usdz); from then on its saves go there too */
function SaveAsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const name = useEditor((s) => s.project.name);
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    const fallback = `~/dimos_worlds/${name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_")}.usda`;
    setPath(fallback);
    api.linkedFiles().then((links) => {
      const linked = links[name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_")];
      if (linked) setPath(linked);
    }).catch(() => {});
  }, [open, name]);
  const save = async () => {
    setBusy(true);
    try {
      const result = await api.saveAs(getState().project, path);
      toast({
        title: "Saved",
        message: `${name} → ${result.saved} (later saves go there too)`,
        tone: "ok",
      });
      onClose();
    } catch (error) {
      toast({ title: "Save failed", message: String(error), tone: "danger" });
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Save as file"
      footer={
        <Button variant="primary" loading={busy} onClick={save} data-testid="save-as-go">
          Save
        </Button>
      }
    >
      <Field
        label="File"
        hint="a .usda (its meshes and layers go beside it) or a .usdz path on this machine (a folder: <name>.usda in it)"
      >
        <TextInput value={path} onChange={setPath} mono data-testid="save-as-path" />
      </Field>
    </Modal>
  );
}

/** a new world holding one imported USD file: its prims as items, no ground slab of its own */
function worldFromImport(name: string, id: string, meta: ImportMeta): Project {
  const base = emptyProject(packageName(name));
  const project: Project = {
    ...base,
    floors: [{ id: "ground", name: "Ground floor", elevation: 0 }],
    items: base.items.filter((i) => i.kind !== "spawn"),
  };
  const { record, items } = importItems(id, meta, "ground", 0, newItemId);
  return { ...project, usdImports: [record], items: [...project.items, ...items] };
}

const newItemId = () => randomHex(12);

const isUsd = (name: string) => /\.usd[acz]?$/i.test(name);

function ImportDialog(
  { open, onClose, onCooked, onUsd }: {
    open: boolean;
    onClose: () => void;
    onCooked: (a: MeshAsset) => void;
    onUsd: (id: string, meta: ImportMeta) => void;
  },
) {
  const [usdPath, setUsdPath] = useState("");
  const [usdJob, setUsdJob] = useState<api.UsdImportJob | null>(null);
  useEffect(() => {
    if (!usdJob || usdJob.state !== "running") return;
    let current = true;
    api.usdImportStatus(usdJob.id, usdJob.seen).then((next) => current && setUsdJob(next)).catch(
      () => {},
    );
    return () => {
      current = false;
    };
  }, [usdJob]);
  useEffect(() => {
    if (usdJob?.state === "done" && usdJob.result) {
      onUsd(usdJob.id, usdJob.result.import);
      toast({
        title: "Imported",
        message: `${usdJob.result.import.prims.length} prims`,
        tone: "ok",
      });
    }
  }, [usdJob?.state]);
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [height, setHeight] = useState<number | null>(null);
  const [job, setJob] = useState<api.CookJob | null>(null);
  useEffect(() => {
    if (!job || job.state !== "running") return;
    let current = true;
    api.importStatus(job.id, job.seen).then((next) => current && setJob(next)).catch(() => {});
    return () => {
      current = false;
    };
  }, [job]);
  useEffect(() => {
    if (job?.state === "done" && job.asset) {
      onCooked(job.asset);
      toast({
        title: "Cooked",
        message: `${job.name}: ${job.asset.hulls.length} convex collision pieces`,
        tone: "ok",
      });
    }
  }, [job?.state]);
  const close = () => {
    setJob(null);
    setUsdJob(null);
    setFile(null);
    onClose();
  };
  const startUsd = async () => {
    const { job: id } = file && isUsd(file.name)
      ? await api.startUsdImportUpload(file)
      : await api.startUsdImportPath(usdPath);
    setUsdJob({ id, state: "running", stage: "copying and reading the file" });
  };
  const usdChosen = (file && isUsd(file.name)) || (!file && usdPath.trim() !== "");
  return (
    <Modal
      open={open}
      onClose={close}
      title="Import a 3D model"
      footer={job?.state === "done" || usdJob?.state === "done"
        ? <Button variant="primary" onClick={close}>Done</Button>
        : usdChosen
        ? (
          <Button
            variant="primary"
            icon="download"
            loading={usdJob?.state === "running"}
            data-testid="import-usd"
            onClick={() =>
              startUsd().catch((error) =>
                toast({ title: "Import", message: String(error), tone: "danger" })
              )}
          >
            Import USD
          </Button>
        )
        : (
          <Button
            variant="primary"
            icon="zap"
            disabled={!file || job?.state === "running"}
            loading={job?.state === "running"}
            data-testid="cook"
            onClick={async () => {
              if (!file) return;
              const { job: id } = await api.startImport(
                file,
                name || file.name.replace(/\.[^.]+$/, ""),
                height,
              );
              setJob({ id, name, state: "running", stage: "uploading", progress: 0, log: [] });
            }}
          >
            Cook it
          </Button>
        )}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <Text small muted>
          A .glb, .gltf or .obj. Cooking turns it Z-up, sits it on the floor, splits its look by
          color for MuJoCo, and breaks it into convex pieces (CoACD) so the robot collides with its
          real shape. A USD file (.usdz, or a .usda/.usdc that references nothing) comes in as it
          is: each top prim becomes an item, its physics and materials kept.
        </Text>
        <input
          type="file"
          accept=".glb,.gltf,.obj,.usd,.usda,.usdc,.usdz"
          data-testid="import-file"
          onChange={(e) => {
            const chosen = e.target.files?.[0] ?? null;
            setFile(chosen);
            if (chosen && !name) setName(chosen.name.replace(/\.[^.]+$/, ""));
          }}
        />
        <Field
          label="Or a USD file on this machine"
          hint="a path: the layers, meshes and textures it references come along"
        >
          <TextInput
            value={usdPath}
            onChange={setUsdPath}
            mono
            placeholder="~/scenes/office/scene.usda"
            data-testid="import-usd-path"
          />
        </Field>
        {usdJob && (
          <Text
            small
            tone={usdJob.state === "failed" ? "danger" : undefined}
            data-testid="usd-progress"
          >
            {usdJob.state === "running" ? `${usdJob.stage}…` : usdJob.stage}
          </Text>
        )}
        <Field label="Name">
          <TextInput value={name} onChange={setName} data-testid="import-name" />
        </Field>
        <Field label="Height" hint="leave empty to keep the model's own size">
          <NumberInput
            nullable
            value={height}
            step={0.1}
            unit="m"
            placeholder="as authored"
            onChange={setHeight}
          />
        </Field>
        {job && (
          <div
            style={{ display: "flex", flexDirection: "column", gap: 6 }}
            data-testid="cook-progress"
          >
            <Progress value={job.progress} />
            <Text small tone={job.state === "failed" ? "danger" : undefined}>{job.stage}</Text>
            {job.state !== "done" && job.log.length > 0 && (
              <CodeBlock code={job.log.slice(-6).join("\n")} language="sh" />
            )}
          </div>
        )}
      </div>
    </Modal>
  );
}

const MODEL_FILE = /\.(glb|gltf|obj)$/i;
const USD_FILE = /\.(usd|usda|usdc|usdz)$/i;

/** files dropped on the page come in where they're dropped: a .glb/.gltf/.obj cooked into an asset, a USD file imported */
function useFileDrop(refreshAssets: () => Promise<unknown>): boolean {
  const [dropping, setDropping] = useState(false);
  useEffect(() => {
    const hasFiles = (event: DragEvent) => [...(event.dataTransfer?.types ?? [])].includes("Files");
    const over = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      setDropping(true);
    };
    const leave = (event: DragEvent) => {
      if (event.relatedTarget === null) setDropping(false);
    };
    const drop = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      setDropping(false);
      const at = view.pointAt(event.clientX, event.clientY) ?? view.center;
      for (const file of [...(event.dataTransfer?.files ?? [])]) {
        importDropped(file, at, refreshAssets).catch((error) =>
          toast({ title: "Import", message: `${file.name}: ${error}`, tone: "danger" })
        );
      }
    };
    addEventListener("dragover", over);
    addEventListener("dragleave", leave);
    addEventListener("drop", drop);
    return () => {
      removeEventListener("dragover", over);
      removeEventListener("dragleave", leave);
      removeEventListener("drop", drop);
    };
  }, [refreshAssets]);
  return dropping;
}

async function importDropped(file: File, at: Vec3, refreshAssets: () => Promise<unknown>) {
  const name = file.name.replace(/\.[^.]+$/, "");
  const { project } = getState();
  const floor = project.floors.find((f) => f.id === project.activeFloor) ?? project.floors[0];
  if (MODEL_FILE.test(file.name)) {
    toast({ id: `drop-${file.name}`, title: "Importing", message: `${file.name}: cooking…` });
    let job = await api.importStatus((await api.startImport(file, name, null)).job);
    while (job.state === "running") job = await api.importStatus(job.id, job.seen);
    if (job.state !== "done" || !job.asset) throw new Error(job.stage);
    await refreshAssets();
    addItem(makeItem("mesh", { source: "import", asset: job.asset.id }, {
      name: job.asset.name,
      floor: floor.id,
      position: [at[0], at[1], at[2] - floor.elevation],
    }));
    toast({ id: `drop-${file.name}`, title: "Imported", message: file.name, tone: "ok" });
    return;
  }
  if (!USD_FILE.test(file.name)) {
    throw new Error("drop a .glb, .gltf, .obj or a USD file (.usd, .usda, .usdc, .usdz)");
  }
  toast({ id: `drop-${file.name}`, title: "Importing", message: `${file.name}: reading…` });
  let job = await api.usdImportStatus((await api.startUsdImportUpload(file)).job);
  while (job.state === "running") job = await api.usdImportStatus(job.id, job.seen);
  if (job.state !== "done" || !job.result) throw new Error(job.stage);
  const { record, items } = importItems(
    job.id,
    job.result.import,
    floor.id,
    floor.elevation,
    newItemId,
  );
  // its footprint's center lands where it was dropped; heights stay the file's
  const xs = items.map((i) => i.position[0]), ys = items.map((i) => i.position[1]);
  const dx = at[0] - (Math.min(...xs) + Math.max(...xs)) / 2;
  const dy = at[1] - (Math.min(...ys) + Math.max(...ys)) / 2;
  const moved = items.map((i) => ({
    ...i,
    position: [i.position[0] + dx, i.position[1] + dy, i.position[2]] as Vec3,
  }));
  edit((p) => ({
    ...p,
    usdImports: [...(p.usdImports ?? []), record],
    items: [...p.items, ...moved],
  }));
  toast({
    id: `drop-${file.name}`,
    title: "Imported",
    message: `${file.name}: ${items.length} prims`,
    tone: "ok",
  });
}

/** reports the world and selection to the backend (GET api/selection) when either changes or this page comes to the front */
function useSelectionReport() {
  useEffect(() => {
    let last = "";
    let always = false;
    // one report in flight; a drag's many changes meanwhile go out as one, the newest
    const report = oneAtATime(async () => {
      // a page in the background (another tab, a hidden Desktop window) isn't the one the user is selecting in
      if (document.visibilityState !== "visible") return;
      const { project, selection } = getState();
      const items = project.items.filter((i) => selection.includes(i.id));
      const sent = JSON.stringify([project.name, selection, items]);
      if (sent === last && !always) return;
      last = sent;
      always = false;
      await api.reportSelection(project.name, selection, items);
    });
    const unsubscribe = subscribe(report);
    const front = () => {
      always = true;
      report();
    };
    addEventListener("focus", front);
    document.addEventListener("visibilitychange", front);
    front();
    return () => {
      unsubscribe();
      removeEventListener("focus", front);
      document.removeEventListener("visibilitychange", front);
    };
  }, []);
}

/** reports this page's view to the backend (GET api/camera) as it moves; one report in flight, the latest wins */
function useCameraReport() {
  useEffect(() => {
    let busy = false;
    let again = false;
    const report = () => {
      if (document.visibilityState !== "visible" || !view.camera) return;
      if (busy) {
        again = true;
        return;
      }
      busy = true;
      const { eye, target, fov } = view.camera.get();
      saveCamera(getState().project.name, { eye, target, fov });
      api.reportCamera(getState().project.name, eye, target, fov).catch(() => {}).finally(() => {
        busy = false;
        if (again) {
          again = false;
          report();
        }
      });
    };
    cameraListeners.add(report);
    addEventListener("focus", report);
    document.addEventListener("visibilitychange", report);
    return () => {
      cameraListeners.delete(report);
      removeEventListener("focus", report);
      document.removeEventListener("visibilitychange", report);
    };
  }, []);
}

function ExportDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const project = useEditor((s) => s.project);
  const [parent, setParent] = useState("~/dimos_worlds");
  const [format, setFormat] = useState<"dir" | "usdz">("dir");
  const [listing, setListing] = useState<api.DirListing | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<api.ExportResult | null>(null);
  const name = packageName(project.name);
  const spawn = project.items.find((i) => i.kind === "spawn")?.name ?? "start";
  useEffect(() => {
    if (open) api.listDirs(parent).then(setListing).catch(() => setListing(null));
  }, [open, parent]);
  const close = () => {
    setResult(null);
    onClose();
  };
  const python = result
    ? `from pathlib import Path\nfrom dimos.packages.sim2.protocols.scene import Environment\n\n` +
      `${name.toUpperCase()} = Environment(Path("${result.path}"), "${name}/spawns/${spawn}")\n` +
      `# a sim2 blueprint on it, e.g. MujocoSim.blueprint(env=${name.toUpperCase()})`
    : "";
  return (
    <Modal
      open={open}
      onClose={close}
      title="Export as USD"
      size="lg"
      footer={result ? <Button variant="primary" onClick={close}>Done</Button> : (
        <Button
          variant="primary"
          icon="download"
          loading={busy}
          data-testid="export-go"
          onClick={async () => {
            setBusy(true);
            try {
              setResult(await api.exportWorld(project, parent, format));
            } catch (error) {
              toast({ title: "Export failed", message: String(error), tone: "danger" });
            } finally {
              setBusy(false);
            }
          }}
        >
          Export {format === "usdz" ? `${name}.usdz` : `${name}/`}
        </Button>
      )}
    >
      {result
        ? (
          <div
            style={{ display: "flex", flexDirection: "column", gap: 10 }}
            data-testid="export-result"
          >
            <Text>
              Wrote <b>{result.path}</b>
              {result.format === "dir" ? ` and ${result.files.length - 1} files beside it` : ""}.
            </Text>
            {result.unresolved.length > 0 && (
              <Text tone="danger">Unresolved asset paths: {result.unresolved.join(", ")}</Text>
            )}
            {result.format === "dir" && (
              <Field label="Use it in sim2 (dimos)">
                <CodeBlock code={python} language="py" />
              </Field>
            )}
            {result.format === "dir" && (
              <List divided>
                {result.files.slice(0, 12).map((f) => <ListRow key={f} icon="file" title={f} />)}
                {result.files.length > 12 && (
                  <ListRow icon="folder" title={`… ${result.files.length - 12} more`} />
                )}
              </List>
            )}
          </div>
        )
        : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <Field label="Name" hint={`the root prim and the file's name: ${name}`}>
              <TextInput value={project.name} onChange={renameProject} data-testid="export-name" />
            </Field>
            <Field label="As">
              <Segmented
                size="sm"
                value={format}
                items={[
                  { value: "dir", label: "A folder of USD files" },
                  { value: "usdz", label: "One .usdz" },
                ]}
                onChange={(value: string) => setFormat(value as "dir" | "usdz")}
                data-testid="export-format"
              />
            </Field>
            <Field label="Into the folder">
              <TextInput value={parent} onChange={setParent} mono data-testid="export-parent" />
            </Field>
            {listing && (
              <div
                style={{
                  maxHeight: 220,
                  overflow: "auto",
                  border: "1px solid var(--dimos-desktop--line--normal)",
                  borderRadius: "var(--dimos-desktop--effect--radius-sm)",
                }}
              >
                <List divided>
                  <ListRow icon="arrow-up" title=".." onClick={() => setParent(listing.parent)} />
                  {listing.dirs.map((d) => (
                    <ListRow
                      key={d}
                      icon="folder"
                      title={d}
                      onClick={() => setParent(`${listing.path.replace(/\/$/, "")}/${d}`)}
                    />
                  ))}
                </List>
              </div>
            )}
            <Text small muted>
              {format === "dir"
                ? `Writes ${name}/scene.usda, the layers it references (mesh assets, hills, imported files) and their textures, with relative paths: what sim2 loads.`
                : `Writes ${name}.usdz: the scene and everything it uses in one package, for other USD tools.`}
              {" "}
              Spawn points are DimosSpawnAPI prims under {name}/spawns.
            </Text>
          </div>
        )}
    </Modal>
  );
}

/** viewer mode: how to start a run, and what's on */
function ViewerOverlay() {
  const showLidar = useEditor((s) => s.showLidar);
  const name = useEditor((s) => s.project.name);
  // folded away by default so the view is clear; a small button opens it
  const [open, setOpen] = useState(false);
  if (!open) {
    return (
      <div style={{ position: "absolute", left: 12, top: 12 }}>
        <IconButton icon="more-horizontal" label="How to run and what's shown" onClick={() => setOpen(true)} data-testid="viewer-overlay-open" />
      </div>
    );
  }
  return (
    <div
      style={{
        position: "absolute",
        left: 12,
        top: 12,
        maxWidth: 420,
        display: "flex",
        flexDirection: "column",
        gap: 8,
        padding: 10,
        borderRadius: "var(--dimos-desktop--effect--radius-lg)",
        background:
          "var(--dimos-desktop--overlay--panel, var(--dimos-desktop--primary--bg--raised))",
        boxShadow: "var(--dimos-desktop--effect--shadow)",
      }}
      data-testid="viewer-overlay"
    >
      <div style={{ alignSelf: "flex-end" }}>
        <IconButton icon="close" label="Close" size="sm" onClick={() => setOpen(false)} data-testid="viewer-overlay-close" />
      </div>
      <Text small>
        Live view of a running simulation of this world: the robot and the moving objects follow the
        blueprint's TF.
      </Text>
      <Text small muted>
        Export it (a folder of USD files), then run a sim2 blueprint on it:
      </Text>
      <CodeBlock
        code={`Environment(Path("~/dimos_worlds/${packageName(name)}/scene.usda").expanduser(), "${
          packageName(name)
        }/spawns/<spawn>")`}
        language="py"
      />
      <Toggle
        size="sm"
        value={showLidar}
        onChange={setShowLidar}
        label="Show the robot's lidar"
      />
      <FancyToggle />
    </div>
  );
}

/** right-click on an item: its readable id (renamable), and focus / duplicate / remove */
function ItemMenu() {
  const menu = useMenu();
  const item = useEditor((s) => s.project.items.find((i) => i.id === menu?.itemId) ?? null);
  const selection = useEditor((s) => s.selection);
  const items = useEditor((s) => s.project.items);
  const [draft, setDraft] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    setDraft(item?.key ?? "");
    setProblem(null);
  }, [menu?.itemId]);
  useEffect(() => {
    if (!menu) return;
    const close = (e: MouseEvent) => {
      if (!(e.target as HTMLElement).closest("[data-testid=item-menu]")) openMenu(null);
    };
    addEventListener("pointerdown", close, true);
    return () => removeEventListener("pointerdown", close, true);
  }, [menu]);
  if (!menu || !item) return null;
  const rename = () => {
    const error = renameKey(item.id, draft);
    setProblem(error);
    if (!error) openMenu(null);
  };
  return (
    <div
      data-testid="item-menu"
      style={{
        position: "fixed",
        left: Math.min(menu.x, innerWidth - 260),
        top: Math.min(menu.y, innerHeight - 220),
        width: 240,
        zIndex: 50,
        display: "flex",
        flexDirection: "column",
        gap: 8,
        padding: 10,
        borderRadius: "var(--dimos-desktop--effect--radius-lg)",
        background: "var(--dimos-desktop--primary--bg--raised)",
        border: "1px solid var(--dimos-desktop--line--normal)",
        boxShadow: "var(--dimos-desktop--effect--shadow-lg)",
      }}
    >
      <Text small muted>
        {selection.length > 1 ? `${selection.length} items selected` : item.name}
      </Text>
      {(selection.length > 1 || item.group) && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {selection.length > 1 && !selection.every((id) => {
            const member = items.find((i) =>
              i.id === id
            );
            return member?.group && member.group === item.group;
          }) && (
            <Button
              size="sm"
              icon="layers"
              variant="primary"
              data-testid="menu-group"
              onClick={() => (groupSelection(), openMenu(null))}
            >
              Group
            </Button>
          )}
          {item.group && (
            <Button
              size="sm"
              icon="layers"
              data-testid="menu-ungroup"
              onClick={() => (ungroup(item.group!), openMenu(null))}
            >
              Ungroup
            </Button>
          )}
        </div>
      )}
      <Field label="Id (the entity name in the exported scene)">
        <TextInput
          value={draft}
          onChange={setDraft}
          onEnter={rename}
          mono
          autoFocus
          data-testid="item-key"
          invalid={Boolean(problem)}
        />
      </Field>
      {problem && <Text small tone="danger">{problem}</Text>}
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
        <Button size="sm" variant="primary" onClick={rename}>Rename</Button>
        <Button
          size="sm"
          icon="target"
          onClick={() => {
            (globalThis as unknown as { dimWorldBuilder: { focus(k: string): void } })
              .dimWorldBuilder.focus(
                item.key ?? "",
              );
            openMenu(null);
          }}
        >
          Focus
        </Button>
        <Button size="sm" icon="copy" onClick={() => (duplicateItem(item.id), openMenu(null))}>
          Duplicate
        </Button>
        <Button
          size="sm"
          icon="trash"
          variant="danger"
          onClick={() => (removeItem(item.id), openMenu(null))}
        >
          Remove
        </Button>
      </div>
    </div>
  );
}
