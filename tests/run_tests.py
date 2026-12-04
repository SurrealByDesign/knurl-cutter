"""Knurl Cutter tests outside SculptForge: runs the built .sfplugin in wasmtime 51.0.0 (the runtime SculptForge links)
the way the host does (one sf_alloc for the input, one sf_run, fresh instance, fuel budget) and checks the result.

    pip install wasmtime==51.0.0
    python tests/run_tests.py
(Or put wasmtime 51.0.0 in a folder and point WASMTIME_PKG at it.)

Checks per generated mesh:
  indices in range, no repeated index in a triangle; closed 2-manifold (every directed edge once, its reverse once);
  outward (positive signed volume); radius from the fit within 0.5%; depth exact; pitch and helix angle as rounded;
  Cutter + Solid = the outer prism (exact identity); Solid volume within 1% of an independent estimate.
Error paths: no mask, too few masked vertices, a band that isn't round, a groove deeper than the radius.
"""
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.environ.get("WASMTIME_PKG")
if TOOLS and TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import wasmtime  # noqa: E402

PLUGIN = os.path.join(HERE, "..", "build", "Knurl Cutter.sfplugin")
PARAMS = ["make", "fit_to_mask", "axis", "pattern", "pitch_mm", "depth_mm", "angle_deg", "peak_mm", "margin_mm",
          "trim_mm", "radius_mm", "length_mm", "centre_x_mm", "centre_y_mm", "centre_z_mm", "units_per_mm",
          "roundness_share"]
# Geometry tests use peak 0 and trim 0 so peaks sit on the true surface; the shipped defaults are checked in the app.
DEFAULTS = dict(make=0, fit_to_mask=1, axis=1, pattern=0, pitch_mm=0.6, depth_mm=0.15, angle_deg=30, peak_mm=0,
                margin_mm=0.5, trim_mm=0, radius_mm=5, length_mm=20, centre_x_mm=0, centre_y_mm=0, centre_z_mm=0,
                units_per_mm=0.001, roundness_share=0.5)
MM = 0.001  # SculptForge scene units are metres

# The manifest's ranges: SculptForge clamps every setting to min..max before the plugin sees it, and so does run().
with open(os.path.join(HERE, "..", "knurl_cutter.json"), encoding="utf-8") as _f:
    MANIFEST = json.load(_f)
RANGES = {q["id"]: (q.get("min"), q.get("max")) for q in MANIFEST["params"]}

ENGINE = None
MODULE = None


def load():
    global ENGINE, MODULE
    cfg = wasmtime.Config()
    cfg.consume_fuel = True
    ENGINE = wasmtime.Engine(cfg)
    MODULE = wasmtime.Module(ENGINE, open(PLUGIN, "rb").read())
    assert not MODULE.imports, "plugin imports something"
    names = {e.name for e in MODULE.exports}
    assert {"memory", "sf_alloc", "sf_run"} <= names, names


def run(positions, triangles, mask, **kw):
    """positions: list of (x, y, z) in scene units; mask: list of floats or None. Returns (status, msg, verts, tris, fuel)."""
    p = dict(DEFAULTS, **kw)
    vals = []
    for k in PARAMS:
        v, (lo, hi) = float(p[k]), RANGES[k]
        if lo is not None:
            v = max(float(lo), v)
        if hi is not None:
            v = min(float(hi), v)
        vals.append(v)
    n, t = len(positions), len(triangles)
    store = wasmtime.Store(ENGINE)
    budget = 2_000_000_000 + 20_000 * (n + t)
    store.set_fuel(budget)
    inst = wasmtime.Instance(store, MODULE, [])
    ex = inst.exports(store)
    mem, alloc, srun = ex["memory"], ex["sf_alloc"], ex["sf_run"]

    def align(x):
        return (x + 7) & ~7

    off_pos = 48
    off_nrm = align(off_pos + 12 * n)
    off_msk = align(off_nrm + 12 * n)
    off_tri = align(off_msk + (4 * n if mask is not None else 0))
    off_prm = align(off_tri + 12 * t)
    total = off_prm + 8 * len(vals)
    base = alloc(store, total)
    assert base and base % 8 == 0, "sf_alloc failed"
    buf = bytearray(total)
    struct.pack_into("<12I", buf, 0, 1, 1, n, t, len(vals), base + off_pos, base + off_nrm,
                     base + off_msk if mask is not None else 0, base + off_tri, base + off_prm, 0, 0)
    for i, (x, y, z) in enumerate(positions):
        struct.pack_into("<3f", buf, off_pos + 12 * i, x, y, z)
        struct.pack_into("<3f", buf, off_nrm + 12 * i, 0.0, 0.0, 1.0)  # not read by this plugin
    if mask is not None:
        struct.pack_into(f"<{n}f", buf, off_msk, *mask)
    for i, tri in enumerate(triangles):
        struct.pack_into("<3I", buf, off_tri + 12 * i, *tri)
    struct.pack_into(f"<{len(vals)}d", buf, off_prm, *vals)
    mem.write(store, buf, base)
    out = srun(store, base)
    fuel = budget - store.get_fuel()
    abi, status, vc, tc, pp, tp, mp, ml = struct.unpack("<8I", mem.read(store, out, out + 32))
    assert abi == 1, abi
    if status:
        return status, bytes(mem.read(store, mp, mp + ml)).decode("utf-8"), None, None, fuel
    raw = mem.read(store, pp, pp + 12 * vc)
    verts = [struct.unpack_from("<3f", raw, 12 * i) for i in range(vc)]
    raw = mem.read(store, tp, tp + 12 * tc)
    tris = [struct.unpack_from("<3I", raw, 12 * i) for i in range(tc)]
    return 0, "", verts, tris, fuel


# ---------------------------------------------------------------- test meshes

def frame(axis):
    ia = axis
    return (ia + 1) % 3, (ia + 2) % 3, ia


def cylinder(radius_mm, length_mm, axis, centre_mm, segments=96, rings=41, band=(0.25, 0.75), noise_mm=0.0, seed=1,
             taper_mm=0.0, flutes=0, flute_mm=0.0):
    """A closed capped cylinder in metres; the mask covers the middle band of rings. Returns positions, tris, mask.
    taper_mm: radius change from one end to the other (r grows along +axis); flutes: count and depth of flutes."""
    iu, iv, ia = frame(axis)
    pos, mask = [], []
    rnd = seed
    for k in range(rings):
        s = k / (rings - 1)
        z = (s - 0.5) * length_mm
        inband = band[0] <= s <= band[1]
        for m in range(segments):
            th = 2 * math.pi * m / segments
            r = radius_mm + taper_mm * (s - 0.5) + flute_mm * math.cos(flutes * th)
            if noise_mm:
                rnd = (rnd * 1103515245 + 12345) & 0x7FFFFFFF
                r += noise_mm * (rnd / 0x7FFFFFFF * 2 - 1)
            q = [0.0, 0.0, 0.0]
            q[iu] = (centre_mm[iu] + r * math.cos(th)) * MM
            q[iv] = (centre_mm[iv] + r * math.sin(th)) * MM
            q[ia] = (centre_mm[ia] + z) * MM
            pos.append(tuple(q))
            mask.append(1.0 if inband else 0.0)
    tris = []
    for k in range(rings - 1):
        for m in range(segments):
            a, b = k * segments + m, k * segments + (m + 1) % segments
            c, d = a + segments, b + segments
            tris += [(a, b, d), (a, d, c)]
    c0 = len(pos)
    q = [0.0, 0.0, 0.0]
    q[iu], q[iv], q[ia] = centre_mm[iu] * MM, centre_mm[iv] * MM, (centre_mm[ia] - length_mm / 2) * MM
    pos.append(tuple(q)); mask.append(0.0)
    q = list(q); q[ia] = (centre_mm[ia] + length_mm / 2) * MM
    pos.append(tuple(q)); mask.append(0.0)
    top = (rings - 1) * segments
    for m in range(segments):
        tris.append((c0, (m + 1) % segments, m))
        tris.append((c0 + 1, top + m, top + (m + 1) % segments))
    return pos, tris, mask


def square_band(size_mm, per_side=10, rings=5):
    """Points along a square's perimeter (about the Y axis), several rings: a band that is not round.
    (A plain box's 8 corners would not do: a rectangle's corners always lie on a circle.)"""
    s = size_mm / 2
    ring = []
    for side in range(4):
        for i in range(per_side):
            t = -s + 2 * s * i / per_side
            ring.append([(t, -s), (s, t), (-t, s), (-s, -t)][side])
    pos = [(x * MM, (k - rings / 2) * MM, z * MM) for k in range(rings) for (x, z) in ring]
    tris = [(0, 1, 2)]  # not read by the fit
    return pos, tris


# ---------------------------------------------------------------- checks

def closed_and_outward(verts, tris):
    n = len(verts)
    directed = {}
    for t in tris:
        if not all(0 <= i < n for i in t):
            return "index out of range"
        if len(set(t)) != 3:
            return "repeated index in a triangle"
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            directed[(a, b)] = directed.get((a, b), 0) + 1
    for (a, b), c in directed.items():
        if c != 1:
            return f"edge {a}-{b} used {c} times the same way"
        if directed.get((b, a)) != 1:
            return f"edge {a}-{b} has no opposite (open or flipped)"
    return None


def volume(verts, tris):
    v = 0.0
    for a, b, c in tris:
        ax, ay, az = verts[a]; bx, by, bz = verts[b]; cx, cy, cz = verts[c]
        v += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
    return v / 6.0


def grid_stats(verts, axis, centre_mm, M):
    """Peak/valley radii (mm) and axial extent of the knurl grid (vertices before the extra ones)."""
    iu, iv, ia = frame(axis)
    radii, zs = [], []
    for q in verts:
        du, dv = q[iu] / MM - centre_mm[iu], q[iv] / MM - centre_mm[iv]
        radii.append(math.hypot(du, dv))
        zs.append(q[ia] / MM)
    return radii, zs


RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def knurl_case(label, radius_mm, length_mm, axis, centre_mm, pattern, pitch, depth, angle=30, margin=0.5,
               fit=1, noise=0.0, segments=96, taper=0.0):
    pos, tris, mask = cylinder(radius_mm, length_mm, axis, centre_mm, segments=segments, noise_mm=noise, taper_mm=taper)
    band_len = length_mm * 0.5  # mask covers s in [0.25, 0.75]
    common = dict(fit_to_mask=fit, axis=axis, pattern=pattern, pitch_mm=pitch, depth_mm=depth, angle_deg=angle,
                  margin_mm=margin, radius_mm=radius_mm, length_mm=band_len,
                  centre_x_mm=centre_mm[0], centre_y_mm=centre_mm[1], centre_z_mm=centre_mm[2])
    st_c, msg_c, vc, tc, fuel_c = run(pos, tris, mask, make=0, **common)
    st_s, msg_s, vs, ts, fuel_s = run(pos, tris, mask, make=1, **common)
    check(f"{label}: both runs succeed", st_c == 0 and st_s == 0, msg_c or msg_s)
    if st_c or st_s:
        return
    for kind, v, t in (("Cutter", vc, tc), ("Solid", vs, ts)):
        err = closed_and_outward(v, t)
        check(f"{label}: {kind} closed 2-manifold, valid indices", err is None, err or f"{len(v)} verts, {len(t)} tris")
        vol = volume(v, t)
        check(f"{label}: {kind} faces outward (volume > 0)", vol > 0, f"{vol / MM ** 3:.3f} mm^3")

    # Grid geometry from the Solid (its grid = the Cutter's knurl surface).
    grid_n = len(vs) - 2
    # Measure about the Solid's own axis line (its end-cap centre vertex): the fitted centre, which noise can move.
    iu, iv, _ = frame(axis)
    fitted = list(centre_mm)
    fitted[iu], fitted[iv] = vs[grid_n][iu] / MM, vs[grid_n][iv] / MM
    off = math.hypot(fitted[iu] - centre_mm[iu], fitted[iv] - centre_mm[iv])
    check(f"{label}: fitted axis within 0.5% of radius of the true axis", off / radius_mm < 0.005, f"{off:.4f} mm off")
    radii, zs = grid_stats(vs[:grid_n], axis, fitted, None)
    r_peak = max(radii)
    # Row by row along the band: peaks on the true (possibly tapered) surface, depth the same everywhere.
    rows = {}
    for r_, z_ in zip(radii, zs):
        rows.setdefault(round(z_, 5), []).append(r_)
    worst_r = worst_d = 0.0
    row_p, row_v = [], []
    for z_, rr in sorted(rows.items()):
        true_r = radius_mm + taper * ((z_ - centre_mm[axis]) / length_mm)
        rp, rv = max(rr), min(rr)
        row_p.append(rp); row_v.append(rv)
        worst_r = max(worst_r, abs(rp - true_r) / true_r)
        worst_d = max(worst_d, abs((rp - rv) - depth) / depth)
    check(f"{label}: peaks on the true surface in every row (0.5%)", worst_r < 0.005, f"worst {worst_r * 100:.3f}%")
    check(f"{label}: depth exact in every row (0.1%)", worst_d < 0.001,
          f"worst {worst_d * 100:.4f}% off {depth} mm; rows {len(rows)}")
    z_lo, z_hi = min(zs), max(zs)
    true_lo = centre_mm[axis] - band_len / 2
    check(f"{label}: band ends match the mask (0.5 mm)", abs(z_lo - true_lo) < 0.5 and abs((z_hi - z_lo) - band_len) < 0.5,
          f"{z_lo:.3f}..{z_hi:.3f} mm, length {z_hi - z_lo:.3f} vs {band_len}")
    M = sum(1 for z in zs if abs(z - z_lo) < 1e-4)  # vertices on the first ring
    K = round(grid_n / M) - 1
    N = M // 2
    r_mid = (max(row_p) + min(row_p)) / 2
    p_eff = 2 * math.pi * r_mid / N
    check(f"{label}: groove count is the nearest whole number to circumference / pitch",
          abs(N - 2 * math.pi * r_mid / pitch) <= 0.5 + 1e-6,
          f"{N} grooves round, actual pitch {p_eff:.4f} mm vs {pitch}")
    if pattern == 0:
        cell_z = (z_hi - z_lo) / K
        ang = math.degrees(math.atan((p_eff / 2) / cell_z))
        check(f"{label}: helix angle within 2 deg", abs(ang - angle) < 2.0, f"{ang:.2f} deg vs {angle}")

    # Cutter + Solid = outer prism (exact identity: they share the knurl surface).
    r_outer = r_peak + margin
    L = (z_hi - z_lo) * MM
    prism = M / 2 * (r_outer * MM) ** 2 * math.sin(2 * math.pi / M) * L
    vc_, vs_ = volume(vc, tc), volume(vs, ts)
    check(f"{label}: Cutter + Solid = outer prism (0.01%)", abs(vc_ + vs_ - prism) / prism < 1e-4,
          f"{(vc_ + vs_) / MM ** 3:.3f} vs {prism / MM ** 3:.3f} mm^3")

    # Solid volume vs an independent estimate, averaged over the rows (trapezoid rule along the band).
    wedge = M / 2 * math.sin(2 * math.pi / M)  # polygon factor
    per_row = []
    for p, v in zip(row_p, row_v):
        if pattern == 1:  # star polygon cross-section, exact
            per_row.append(M / 2 * p * v * math.sin(2 * math.pi / M))
        else:  # each triangle has two valleys and one peak; mean r^2 of a linear r over it
            per_row.append(wedge * (3 * v * v + p * p + 2 * v * p) / 6)
    mean_area = (sum(per_row) - 0.5 * (per_row[0] + per_row[-1])) / (len(per_row) - 1) if len(per_row) > 1 else per_row[0]
    expect = mean_area * (z_hi - z_lo)
    got = vs_ / MM ** 3
    check(f"{label}: Solid volume within 1% of independent estimate", abs(got - expect) / expect < 0.01,
          f"{got:.3f} vs {expect:.3f} mm^3 ({(got / expect - 1) * 100:+.3f}%)")
    check(f"{label}: fuel well under SculptForge's budget", fuel_c < 2_000_000_000, f"{fuel_c:,} / {fuel_s:,} fuel")


def error_cases():
    pos, tris, mask = cylinder(6, 40, 1, (0, 0, 0))
    st, msg, *_ = run(pos, tris, None)
    check("error: no mask is refused with a message", st != 0 and "mask" in msg.lower(), msg)
    few = [1.0 if i < 4 else 0.0 for i in range(len(pos))]
    st, msg, *_ = run(pos, tris, few)
    check("error: fewer than 6 masked vertices refused", st != 0 and "6" in msg, msg)
    bpos, btris = square_band(20)
    st, msg, *_ = run(bpos, btris, [1.0] * len(bpos))
    check("error: a non-round band is refused", st != 0 and "round" in msg.lower(), msg)
    check("manifest settings are in the order the plugin reads them", [q["id"] for q in MANIFEST["params"]] == PARAMS,
          ", ".join(q["id"] for q in MANIFEST["params"]))
    st, msg, *_ = run(pos, tris, mask, depth_mm=7, peak_mm=0)
    check("Depth past its 3 mm maximum is clamped like the app does (6 mm grip, so it runs)", st == 0, msg or "ran")
    spos, stris, smask = cylinder(2, 20, 1, (0, 0, 0))
    st, msg, *_ = run(spos, stris, smask, depth_mm=2.5, peak_mm=0)
    check("error: depth deeper than the radius refused", st != 0 and "deeper" in msg.lower(), msg)
    st, msg, *_ = run(pos, tris, mask, axis=0)
    check("error: wrong axis refused (band not round about X)", st != 0, msg)
    # README Limits: a handle tilted 2 degrees off its axis is refused ...
    a = math.radians(2.0)
    tilted = [(x, y * math.cos(a) - z * math.sin(a), y * math.sin(a) + z * math.cos(a)) for x, y, z in pos]
    st, msg, *_ = run(tilted, tris, mask)
    check("limit: a handle tilted 2 deg off its axis is refused", st != 0, msg)
    # ... and two separate masked bands become one band from the first masked ring to the last.
    two = [0.0] * len(pos)
    for i, (x, y, z) in enumerate(pos[:-2]):
        s = y / MM / 40 + 0.5
        if 0.2 - 1e-9 <= s <= 0.35 + 1e-9 or 0.65 - 1e-9 <= s <= 0.8 + 1e-9:
            two[i] = 1.0
    st, msg, verts, *_ = run(pos, tris, two)
    ys = [v[1] / MM for v in verts] if st == 0 else [0.0]
    check("limit: two masked bands are cut as one band spanning both", st == 0 and min(ys) < -11.9 and max(ys) > 11.9,
          msg or f"band {min(ys):.2f} .. {max(ys):.2f} mm (masks at -12..-6 and 6..12)")
    # A fluted grip (radius 3.5, flutes +/-0.1 mm): refused for a 0.08 mm knurl ...
    fpos, ftris, fmask = cylinder(3.5, 40, 1, (0, 0, 0), segments=192, flutes=16, flute_mm=0.1)
    st, msg, *_ = run(fpos, ftris, fmask, pitch_mm=0.3, depth_mm=0.08, margin_mm=0.2)
    check("error: fluted grip (+/-0.1 mm) refused for a 0.08 mm knurl", st != 0 and "strays" in msg, msg)
    # ... and accepted when the knurl is deep enough to cut through the flutes (limit 0.5 x 0.3 = 0.15 mm).
    st, msg, *_ = run(fpos, ftris, fmask, pitch_mm=0.6, depth_mm=0.3, margin_mm=0.2)
    check("fluted grip accepted when Depth x limit exceeds the flutes", st == 0, msg or "accepted")
    # A smooth taper is not a roundness failure.
    tpos, ttris, tmask = cylinder(6, 40, 1, (0, 0, 0), taper_mm=2.0)
    st, msg, *_ = run(tpos, ttris, tmask, depth_mm=0.05)
    check("a steep smooth taper is accepted even with a shallow knurl", st == 0, msg or "accepted")


def main():
    load()
    knurl_case("A diamond Y-axis off-centre", 6.0, 40, 1, (3.0, -2.0, 10.0), 0, 0.6, 0.15)
    knurl_case("B straight Y-axis", 6.0, 40, 1, (0.0, 0.0, 0.0), 1, 0.6, 0.15)
    knurl_case("C diamond X-axis, fit off", 4.0, 30, 0, (-5.0, 1.0, 2.0), 0, 0.5, 0.12, fit=0)
    knurl_case("D ornament scale Z-axis", 1.2, 10, 2, (0.0, 0.0, 0.0), 0, 0.3, 0.08, margin=0.2, segments=64)
    knurl_case("E diamond, noisy scan (0.02 mm)", 6.0, 40, 1, (0.0, 0.0, 0.0), 0, 0.6, 0.15, noise=0.02)
    knurl_case("F slight taper (3.567 mm, -0.07 over band)", 3.567, 114, 1, (0.0, 80.0, 0.0), 0, 0.3, 0.08,
               margin=0.2, segments=128, taper=-0.139)
    knurl_case("G steep taper (6 mm, +1 mm over band)", 6.0, 40, 1, (2.0, 0.0, -3.0), 0, 0.6, 0.15, taper=2.0)
    knurl_case("H straight knurl on a taper, Z-axis", 5.0, 40, 2, (0.0, 0.0, 0.0), 1, 0.5, 0.12, taper=-1.0)
    error_cases()
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)} passed, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
