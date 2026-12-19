# Theme inventory (dim-world-builder)

Where the World Builder's page uses colors and other themed values, before Desktop's theme overhaul.
Classes:

- **a**: already reads a Desktop theme token (named).
- **b**: hardcoded, should come from the theme (proposed token).
- **c**: legitimately fixed (the world's own paint and light, data colors, images).

Most of the page is [dimos-react](https://github.com/dimensionalOS/dimos-react) (v0.3.7) components
(Tabs, Segmented, Button, IconButton, Toggle, Checkbox, Field, TextInput, NumberInput, List,
ListRow, Menu, Modal, Tile, toasts, the 3D view): they read Desktop's tokens inside dimos-react and
are inventoried there, not here. Below are the app's own values, plus the `tone`/`variant` choices
it passes to dimos-react. The 3D view turns tokens into three.js colors with
`themeColor("var(--x)")` (src/editor/theme_color.ts), read when a layer is built.

Found along the way: `index.html` has no first-paint theme block (the page's first frame is unthemed
until dimos-react's AppProvider links `/theme.css`); theme-test.html uses dim-app's standard block.
`--dr-control-h` / `--dr-control-h-sm` (Layout.tsx:11) are dimos-react sizing vars, not theme
tokens.

## Page shell and header (App.tsx)

| Value                                                                               | Where                                     | Class | Token                    |
| ----------------------------------------------------------------------------------- | ----------------------------------------- | ----- | ------------------------ |
| page `background: var(--bg)`, `color: var(--fg)`                                    | src/App.tsx:213-214                       | a     | `--bg`, `--fg`           |
| header `borderBottom: 1px solid var(--border)`, `background: var(--surface)`        | src/App.tsx:224-225                       | a     | `--border`, `--surface`  |
| Export button `variant="primary"`                                                   | src/App.tsx:252-262                       | a     | `--primary`              |
| ClipBadge button `variant` danger when problems, else ghost                         | src/editor/ClipBadge.tsx:62               | a     | `--danger`               |
| clip list `background: var(--surface)`, `border: 1px solid var(--border)`           | src/editor/ClipBadge.tsx:74-75            | a     | `--surface`, `--border`  |
| clip list `borderRadius: 6`                                                         | src/editor/ClipBadge.tsx:76               | b     | `--radius`               |
| clip rows `color: var(--muted-fg)`, problem `var(--danger)`, keys `var(--muted-fg)` | src/editor/ClipBadge.tsx:81, 104, 109-110 | a     | `--muted-fg`, `--danger` |
| clip row `background: transparent`, `font: inherit`                                 | src/editor/ClipBadge.tsx:102, 106         | c     | reset, not a color       |

## Side panels and phone sheets (App.tsx, editor/Layout.tsx)

| Value                                                                        | Where                         | Class                  | Token                                     |
| ---------------------------------------------------------------------------- | ----------------------------- | ---------------------- | ----------------------------------------- |
| left / right panel `background: var(--surface)`                              | src/App.tsx:272, 305          | a                      | `--surface`                               |
| panel edge `1px solid var(--border)`                                         | src/editor/Layout.tsx:67      | a                      | `--border`                                |
| resize edge hover `var(--ring, var(--accent, #6af))`                         | src/editor/Layout.tsx:16      | a                      | `--ring`                                  |
| phone bar `borderTop: 1px solid var(--border)`, `background: var(--surface)` | src/App.tsx:349-350           | a                      | `--border`, `--surface`                   |
| sheet `background: var(--surface)`, `borderTop: var(--border)`               | src/editor/Layout.tsx:143-144 | a                      | `--surface`, `--border`                   |
| sheet `borderRadius: "14px 14px 0 0"`                                        | src/editor/Layout.tsx:145     | b                      | `--radius-xl` (top corners)               |
| sheet `boxShadow: 0 -8px 28px rgba(0,0,0,.35)`                               | src/editor/Layout.tsx:146     | b                      | `--shadow-lg` (upward)                    |
| sheet title `font: 600 14px system-ui`                                       | src/editor/Layout.tsx:181     | b                      | `--sans` (and `--heading-weight`)         |
| sheet grabber `borderRadius: 2`, `var(--border-strong, var(--border))`       | src/editor/Layout.tsx:197-198 | a (color) / b (radius) | `--border-strong`; radius `--radius-pill` |

## Viewport overlays (App.tsx)

| Value                                                                                                                     | Where                 | Class | Token                                                |
| ------------------------------------------------------------------------------------------------------------------------- | --------------------- | ----- | ---------------------------------------------------- |
| edit toolbar card `borderRadius: var(--radius-lg)`, `background: var(--panel, var(--raised))`, `boxShadow: var(--shadow)` | src/App.tsx:603-605   | a     | `--radius-lg`, `--panel`, `--shadow`                 |
| floor picker card (same three)                                                                                            | src/App.tsx:676-678   | a     | same                                                 |
| fancy-rendering popover `var(--radius-lg)`, `var(--raised)`, `1px solid var(--border)`, `var(--shadow-lg)`                | src/App.tsx:764-767   | a     | `--radius-lg`, `--raised`, `--border`, `--shadow-lg` |
| hint line `color: var(--muted, #aaa)`, `opacity: 0.7`                                                                     | src/App.tsx:289-291   | a     | `--muted`                                            |
| hint line `font: 12px system-ui`                                                                                          | src/App.tsx:290       | b     | `--sans`                                             |
| hint line `textShadow: 0 1px 2px rgba(0,0,0,.6)`                                                                          | src/App.tsx:292       | b     | `--text-glow` (or a shadow token)                    |
| export dialog file list `1px solid var(--border)`, `var(--radius-sm)`                                                     | src/App.tsx:1343-1344 | a     | `--border`, `--radius-sm`                            |
| viewer overlay card `var(--radius-lg)`, `var(--panel, var(--raised))`, `var(--shadow)`                                    | src/App.tsx:1386-1388 | a     | same                                                 |
| item right-click menu `var(--radius-lg)`, `var(--raised)`, `1px solid var(--border)`, `var(--shadow-lg)`                  | src/App.tsx:1450-1453 | a     | same                                                 |
| Save menu, Open / Save as / Import / Export dialogs (`Modal`, `Menu`, `Button variant="primary"`)                         | src/App.tsx:812-1370  | a     | dimos-react, `--primary`                             |

## Panels (editor/Panels.tsx)

| Value                                                                                                              | Where                                                  | Class | Token                                         |
| ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------ | ----- | --------------------------------------------- |
| section headings `textTransform: var(--label-case)`, `letterSpacing: var(--track-label)`, `color: var(--muted-fg)` | src/editor/Panels.tsx:88-90                            | a     | `--label-case`, `--track-label`, `--muted-fg` |
| section headings `fontSize: 11`                                                                                    | src/editor/Panels.tsx:87                               | b     | a label size token (none today)               |
| paint swatches: the world's paint (`PAINT`) as itself                                                              | src/editor/Panels.tsx:513, src/world/defaults.ts:17-31 | c     | the world's paint                             |
| swatch `borderRadius: var(--radius-sm)`, chosen `2px solid var(--primary)`, else `1px solid var(--border)`         | src/editor/Panels.tsx:511-516                          | a     | `--radius-sm`, `--primary`, `--border`        |
| labels list rule `1px solid var(--hair)`                                                                           | src/editor/Panels.tsx:906                              | a     | `--hair`                                      |
| floor slab color default `[0.26, 0.27, 0.29]`                                                                      | src/editor/Panels.tsx:324, src/world/geometry.ts:1233  | c     | the world's paint                             |
| library tiles' thumbnails (PNG)                                                                                    | src/editor/palette.ts:206                              | c     | images                                        |

## 3D view (editor/Viewport.tsx, three_world.ts, nature.ts, pose_gizmo.ts; on dimos-react's Scene3D)

| Value                                                                                                                                 | Where                                                     | Class                 | Token                                                |
| ------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- | --------------------- | ---------------------------------------------------- |
| scene background, grid, view cube, scene controls                                                                                     | dimos-react Scene3D (grid faded by nature.ts:213)         | a                     | `--scene-bg`, `--scene-grid`, `--scene-grid-major`   |
| sky zenith (0.24,0.47,0.82), horizon (0.72,0.82,0.92), ground (0.5,0.52,0.5), sun (1,0.93,0.8); sun disc and clouds in the sky shader | src/editor/nature.ts:15-20, 193-198                       | c                     | the world's light (it's what the simulation renders) |
| hemisphere fill sky (0.62,0.75,0.95) / ground (0.42,0.4,0.3), fog = horizon                                                           | src/editor/Viewport.tsx:344-352                           | c                     | the world's light                                    |
| viewer's ground checker, two grays 0.36 / 0.335                                                                                       | src/editor/Viewport.tsx:427-434                           | c                     | the world's ground                                   |
| items: each body's own rgba; terrain shades; grass tint; `emissive = color × 0.18`                                                    | src/editor/three_world.ts:323, 439-450, 538, 698          | c                     | the world's paint                                    |
| lights (MuJoCo light rgb)                                                                                                             | src/editor/three_world.ts:710                             | c                     | the world's light                                    |
| collision hulls wireframe `themeColor("var(--danger)")` at opacity 0.8                                                                | src/editor/Viewport.tsx:571, three_world.ts:581, 660, 674 | a                     | `--danger`                                           |
| selection outline `0xffffff`                                                                                                          | src/editor/Viewport.tsx:1016                              | b                     | `--fg` (or a selection token)                        |
| pose gizmo axes `0xe5484d`, `0x30a46c`, `0x3e63dd`; hover outline `0xffffff`                                                          | src/editor/pose_gizmo.ts:9, 119                           | b                     | `--axis-x`, `--axis-y`, `--axis-z`; outline `--fg`   |
| agent "highlight" blink `themeColor("var(--warn)", "orange")`                                                                         | src/editor/Viewport.tsx:170                               | a                     | `--warn`                                             |
| mover paths `var(--primary)`, being drawn `var(--warn)`                                                                               | src/editor/Viewport.tsx:1399                              | a                     | `--primary`, `--warn`                                |
| floor outlines: active `var(--primary)`, others `var(--muted, #888)` dashed                                                           | src/editor/Viewport.tsx:1431-1432, 1481                   | a                     | `--primary`, `--muted`                               |
| floor tags `font: 500 11px system-ui`, `border-radius: 4px`, `color: white`, active `var(--primary)`, else `rgba(40,44,52,.7)`        | src/editor/Viewport.tsx:1491-1492                         | a (active) / b (rest) | `--sans`, `--radius-sm`, `--primary-fg`, `--hud`     |
| spawn arrows `var(--info)`                                                                                                            | src/editor/Viewport.tsx:1519                              | a                     | `--info`                                             |
| labels: chosen `var(--warn)`, nav goals `var(--ok)`, others `var(--primary)`                                                          | src/editor/Viewport.tsx:1540-1541                         | a                     | `--warn`, `--ok`, `--primary`                        |
| label tags `font: 500 11px system-ui`, `border-radius: 4px`, `color: white`, chosen `var(--warn, #c80)`, else `rgba(40,44,52,.75)`    | src/editor/Viewport.tsx:1613-1614                         | a (chosen) / b (rest) | `--sans`, `--radius-sm`, `--fg` on `--hud`           |
| floor AO bake clear `0xff0000` (an offscreen mask)                                                                                    | src/editor/floor_ao.ts:102                                | c                     | not shown                                            |

## Counts

Counted per row above (a row = one value or one tight group of the same value; a row marked "a / b"
counts once in each).

| Class                                          | Rows |
| ---------------------------------------------- | ---- |
| a (reads a token)                              | 32   |
| b (hardcoded, should be a token)               | 12   |
| c (fixed: the world's paint and light, images) | 10   |

## theme-test.html

`theme-test.html` (built to `dist/theme-test.html`, served at
`/apps/dim-world-builder/theme-test.html`) is the real page (`App`) over a fixed world
(`src/theme_test/`): the bundled Office 555 example plus a labeled goal, a mapping path and an area;
the test course for `course`. The models the sample worlds use are copied into the build
(`dist/theme-test-library/`, ~5 MB, `src/theme_test/library_plugin.ts`), since there's no server.
`fetch` and zenoh are stubbed (no backend, robot or network), the clock, `Math.random` and ids are
fixed, the app's own localStorage (saved camera, panel widths, rendering choices) is the page's own
(Desktop's skin choice stays real), grass holds still, and animations and transitions are off.
Desktop shows apps framed, so the page frames itself (`?framed` skips that). `?skin=<id>` picks the
skin; `?section=<name>` picks the view (default `edit`):

| Section           | Shows                                                                                                                                                                         |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `edit`            | the editor: header, Items tab (library tiles), the 3D office with labels, spawns, floor tags, gizmo on a selected item, the inspector, edit toolbar, floor picker, clip badge |
| `tab-shapes`      | Shapes tab                                                                                                                                                                    |
| `tab-builders`    | Builders tab                                                                                                                                                                  |
| `tab-scene`       | Scene tab (floors, slab settings)                                                                                                                                             |
| `tab-labels`      | Labels tab, the mapping path chosen (warn color in the view)                                                                                                                  |
| `tab-views`       | Views tab                                                                                                                                                                     |
| `course`          | the test course (colored primitives, ramp selected)                                                                                                                           |
| `viewer`          | Viewer mode and its overlay                                                                                                                                                   |
| `collision`       | collision hulls shown                                                                                                                                                         |
| `fancy-parts`     | the fancy-rendering popover                                                                                                                                                   |
| `item-menu`       | an item's right-click menu                                                                                                                                                    |
| `clips`           | the clipping list                                                                                                                                                             |
| `open`            | Open dialog                                                                                                                                                                   |
| `save-menu`       | Save's menu                                                                                                                                                                   |
| `save-as`         | Save as file dialog                                                                                                                                                           |
| `export`          | Export dialog                                                                                                                                                                 |
| `import`          | Import a GLB dialog                                                                                                                                                           |
| `sheet-tools`     | phone: the "Add to the world" sheet (desktop: same as `edit`)                                                                                                                 |
| `sheet-inspector` | phone: the inspector sheet (desktop: same as `edit`)                                                                                                                          |
| `toasts`          | ok, info and danger toasts                                                                                                                                                    |
| `empty`           | a new, empty world                                                                                                                                                            |
