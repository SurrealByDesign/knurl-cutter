# Knurl Cutter

A [SculptForge](https://sculptforge.app) generator plugin that makes **real knurling geometry**, sized in
millimetres, for 3D prints: diamond or straight knurl on a round (or evenly tapered) handle, as a closed solid you
can subtract with the exact Boolean.

- Plugin ABI 1 (unchanged since SculptForge 0.15.0). Tested in SculptForge 0.15.4.
- WebAssembly, no imports, and it asks for **no permissions** (the pack review screen shows "Permissions: none").
- MIT licence (see `LICENSE`). `src/sculptforge_plugin.h` is SculptForge's plugin ABI header, which SculptForge
  releases under CC0-1.0.

## Install

1. Download `Knurl Cutter.sfpack` from the releases page.
2. In SculptForge: **File > Install Pack...**, or drop the file on the window (or the console:
   `pack_install path="…/Knurl Cutter.sfpack"`).
3. Review what's inside and press Install.

To remove it: `pack_remove id=knurl-cutter`.

## Use

1. Mask the grip band of a round handle.
2. Tool > Reshape > Plugins > **Knurl Cutter**, set Pitch and Depth, press **Add Part**.
   It fits the band's axis, radius and any even taper from the masked vertices and adds a "Knurl Cutter" Part.
3. Subtract it from the handle with the exact Boolean:
   `boolean_parts op=subtract a=<handle> b="Knurl Cutter"`.
4. Check the result: `mesh_check`.

Plugins run from the panel, the console, `sculptforge-cli` or Python. SculptForge doesn't offer `plugin_*` tools to
MCP or AI clients.

## Settings

| Setting | Default | Range | What it does |
|---|---|---|---|
| Make | 0 | 0–1 | 0: a ring whose inner wall is the knurl, to subtract. 1: a closed knurled cylinder. |
| Fit to mask | on | | Fit axis position, radius, length and taper from the mask. Off: use Radius, Length and Centre. |
| Axis | 1 (Y) | 0–2 | The handle's long axis: 0 X, 1 Y, 2 Z (see Limits). |
| Pattern | 0 | 0–1 | 0: diamond (two crossing helical groove sets). 1: straight (grooves along the axis). |
| Pitch (mm) | 0.6 | 0.05–5 | Groove spacing round the handle; rounded so a whole number fits. |
| Depth (mm) | 0.15 | 0.01–3 | Peak to valley. The depth stays the same along a taper. |
| Helix angle (deg) | 30 | 5–60 | Diamond only: each groove set's angle from the axis. |
| Peak offset (mm) | −0.01 | −1–1 | Where the peaks sit relative to the fitted surface (see below). |
| Cutter clearance (mm) | 0.5 | 0.01–10 | Cutter only: how far the ring's outer wall stands off the surface. |
| End trim (mm) | 0.1 | 0–50 | Shortens the band at each end (see below). |
| Radius (mm) | 5 | 0.05–100 | Fit to mask off: the handle radius. |
| Length (mm) | 20 | 0.05–500 | Fit to mask off: the band length. |
| Centre X/Y/Z (mm) | 0 | ±1000 | Fit to mask off: the band's centre. |
| Scene units per mm | 0.001 | | SculptForge works in metres (1 unit = 1 m). Change only for a scene in other units. |
| Roundness limit (× Depth) | 0.5 | 0.05–10 | Refuses a band whose vertices stray from the fitted surface by more than this × Depth (flutes, flats, collars would be cut away). |

SculptForge keeps every setting inside its range. To set an exact value, double-click the slider and type it.

## Limits

- **The handle must lie along X, Y or Z.** The plugin fits the band's position, radius and taper, but not its
  direction. Rotate a tilted handle onto a scene axis first, knurl it, then rotate it back. A handle a couple of
  degrees off its axis is refused, because it no longer looks round about that axis.
- **Round or evenly tapered grips only.** Flutes, flats, collars or a clearly bulging grip are refused rather than
  cut badly. Raise the Roundness limit only if you're happy for the knurl to cut into those.
- **Mask one band at a time.** The band runs from the first masked ring to the last, so two separate masked bands
  become one long one. For several bands, mask and run once per band.
- **Sizes are in mm at print size.** Whether a given pitch and depth print well depends on your printer and
  material; try a test piece first.

## Defaults that matter

The exact Boolean leaves zero-area triangles wherever the two inputs line up exactly. Three defaults avoid that:

- **End trim 0.1 mm:** with 0, the cutter's ends sit exactly on the mask's last vertex ring.
- **Peak offset −0.01 mm:** with 0, the peak tips touch the grip surface exactly at grip vertices. The grooves end
  up 0.01 mm deeper than Depth.
- **Column phase:** the knurl's columns start a fraction of a column past 0°, so they don't land on a cylinder's
  0° and 90° vertex lines.

## Tests

**Outside SculptForge:** `tests/run_tests.py` runs the built plugin in wasmtime 51.0.0 (the runtime SculptForge
uses) the way the host does, and checks every mesh: indices, closed 2-manifold, outward, fitted radius within 0.5%,
exact depth, pitch and helix angle, Cutter + Solid = the outer prism, and Solid volume against an independent
estimate. Cases include off-centre and X/Z axes, a 1.2 mm ornament-scale grip, a noisy scan, slight and steep
tapers, and the error paths (no mask, too few vertices, a square or fluted band, too deep, wrong axis).

```powershell
pip install wasmtime==51.0.0
python tests/run_tests.py
```

**In SculptForge (headless):** a 12 mm test grip (`tests/data/handle_12mm.stl`, made by `tests/make_handle_stl.py`)
was masked, cut and checked with `tests/check_stl.py`: closed, volume as expected, valleys 0.150 mm deep, and
`mesh_check` "No problems found". Also at 2.4 mm grip, pitch 0.3, depth 0.08.

**Panel test:** `tests/knurl_panel.sfui` installs the pack through the review screen and uses the real panel. Run
it with your settings kept apart from your normal SculptForge data:

```powershell
$env:SF_USER_DATA_DIR = "$PWD\knurltest\data"; $env:APPDATA = "$PWD\knurltest\data"
sculptforge.exe --ui-test tests\knurl_panel.sfui --ui-out knurltest\out
```

Not covered: printing, and sculpted grips that aren't close to round (the plugin refuses those).

## Changes

- **0.2.1:** first public release. Slider ranges narrowed so the sliders can be dragged (Radius up to 100 mm, Length
  up to 500 mm, Centre ±1000 mm, Depth up to 3 mm, Pitch up to 5 mm). The README now has a Limits section. The
  plugin code is the same as 0.2.0.
- **0.2.0:** fits an even taper, roundness check in mm (× Depth), and a column phase offset. Earlier private builds
  are not published.

## Build

Needs zig 0.17.1 (as the C compiler) and `sfplugin.py` from the SculptForge repository (`tools/plugin/sfplugin.py`,
GPL-3.0, not included here).

```powershell
./build.ps1 -Zig C:\path\to\zig.exe -SfPlugin C:\path\to\sfplugin.py
```

The build writes `build/knurl_cutter.wasm`, `build/Knurl Cutter.sfplugin` and `build/Knurl Cutter.sfpack`, and
prints their SHA-256. The module is built without debug info and stripped.

| File | What |
|---|---|
| `src/knurl_cutter.c` | The plugin (C, wasm32, no libc, no imports) |
| `src/sculptforge_plugin.h` | SculptForge's plugin ABI header (CC0-1.0) |
| `knurl_cutter.json` | Plugin manifest: 17 settings, in the order the C code reads them |
| `pack.json` | Pack manifest (id `knurl-cutter`) |
| `tests/` | The checks above |
