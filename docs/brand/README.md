# Visual identity

Brand kit for Virtual Path AI-Fab. The emblem is **the Workflow Cube**: a chamfered isometric solid
whose three visible faces show the AI-Fab pipeline — a neural wireframe on the left, a faceted CAD
solid on top, and a dimensioned engineering drawing on the right. Every asset is rendered through
Sigilgen's scene renderer as an editable `.scene.json` document. Every SVG is flat vector geometry and
every PNG is a 1024 px preview.

## The mark

AI-Fab turns a sentence into a manufacturable part: an LLM writes a build123d CAD script, the solid is
recognised and dimensioned as an MBD-driven GB engineering drawing, a process plan is routed and a
discrete-event simulation proves the line before anything is cut. The Workflow Cube states that chain
on one machined block:

- **Left face — AI generation.** A triangular wireframe mesh with paper nodes and a highlighted
  generative path rising to the top face: the model turning language into a structural graph.
- **Top face — CAD solid.** A faceted hexagonal part sits on the gridded top face, surrounded by a
  dashed datum ring: the generated model, its datum reference and the machine-ready solid.
- **Right face — engineering drawing.** A section-hatched band, concentric bore rings, centre lines
  and a dimension line with arrowheads: the MBD drawing and QA-checked specification.
- **Chamfered frame.** Every cube edge is cut into a bevel facet — lit paper on the upper-left edge,
  steel mid-tones on the flanks, ink in the shadows — with a three-facet centre point where the faces
  meet. The solid is outlined in ink on light surfaces and inverted to paper/beige facets with ink
  linework on dark surfaces, matching the Virtual Path family's faceted greyscale language: no
  chromatic accent, only Ink, Paper, warm stone and steel greys.

The icon places the dark-surface (paper) cube on a full-bleed square Ink tile with no rounded corners.
The wordmark pairs a square ink tile carrying the cube with `VIRTUAL PATH` in Archivo Expanded Black
and a steel-node `AI-FAB` descriptor in Inter SemiBold. The posters follow the Virtual Path
method-sheet system: corner labels (`VPA SERIES` / `GENERATIVE MANUFACTURING`), a faint 45° diamond
drafting grid, registration crosses, the full cube above the wordmark, and a steel-node capability
footer (`GENERATIVE CAD  PROCESS PLANNING  LINE SIMULATION`) in IBM Plex Mono.

## Files

| File | Use |
| --- | --- |
| `logo-dark.svg` / `logo-dark.png` | Primary poster on dark surfaces: ink field, paper/stone Workflow Cube with ink linework |
| `logo.svg` / `logo.png` | Inverted light-surface poster: paper field, graphite Workflow Cube with paper linework |
| `icon.svg` / `icon.png` | Full-bleed square app tile: ink tile carrying the paper cube |
| `mark.svg` / `mark.png` | Transparent dark-surface emblem (paper/stone cube) for ink backgrounds |
| `mark-light.svg` / `mark-light.png` | Transparent light-surface emblem (graphite cube) for paper backgrounds |
| `wordmark.svg` / `wordmark.png` | Horizontal lockup on light surfaces: square ink tile, `VIRTUAL PATH`, steel node and `AI-FAB` |
| `wordmark-dark.svg` / `wordmark-dark.png` | Horizontal lockup on dark surfaces: paper type over the same tile |
| `favicon.ico` | Multi-size browser icon rebuilt from `icon.svg` at 16, 24, 32, 48, 64, 128 and 256 px |
| `*.scene.json` | Editable Sigilgen scene document for each asset (open in the studio or pass to `render_scene`) |

The README uses the square poster logo (`logo.png` / `logo-dark.png`) as its theme-aware hero image.
Runtime copies live in:

| File | Use |
| --- | --- |
| `frontend/public/favicon.svg` / `frontend/public/favicon.ico` | Browser tab icon served by Vite and nginx |
| `frontend/public/brand-mark.svg` | Sidebar brand tile emblem (cloned from `mark.svg`) |
| `scripts/launcher/Launcher.cs` | Startup popup brand tile, drawn from the exported app icon |

## Colours

| Role | Hex | Where |
| --- | --- | --- |
| Ink | `#0A0B0D` | Dark field, light-theme cube faces, drawing linework, light-theme type, app tile |
| Paper | `#F2F0E9` | Light field, dark-theme cube faces, highlights, spark facets, dark-theme type |
| Warm stone | `#D6D0C3` / `#A19B8F` | Dark-theme top / right faces, faceted solid highlights |
| Steel | `#9A9EA6` | Highlight facets, datum nodes, accent nodes, annotation on dark |
| Graphite | `#383C42` / `#34373D` / `#181A1D` | Light-theme cube faces, bevels, recessed facets |
| Annotation | `#6F747C` / `#9A9EA6` | Corner labels, capability footer, registration marks on light / dark posters |

## Typography

The posters and lockups use outlines compiled from Sigilgen's brain: Archivo Expanded Black for
`VIRTUAL PATH`, Inter SemiBold for the `AI-FAB` descriptor and IBM Plex Mono for the corner and
capability labels. The emblem itself is pure polygon and line geometry, so nothing here relies on a
system font.

## License

All brand assets in this directory are original works created for Virtual Path AI-Fab and are released
under the repository's [MIT License](../../LICENSE). The font outlines baked into the logo artwork
remain subject to their respective font licenses (Archivo, Inter and IBM Plex Mono under the SIL Open
Font License 1.1) — no font files are distributed with the brand kit.

## Regenerating

The scenes are plain JSON. Change a fill, layout or title in any `*.scene.json` and render it through
Sigilgen's scene renderer (`renderScene` / `render_scene`) to rewrite the matching `.svg` and `.png`
(1024 px preview). Rebuild `favicon.ico` from `icon.svg` whenever the tile changes.
