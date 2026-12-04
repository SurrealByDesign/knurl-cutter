"""Independent check of a knurled-handle STL exported from SculptForge (mm, Y up: export_stl z_up=false).

    python -I tests/check_stl.py RESULT.stl --radius 6 --length 40 --segments 96 --band 20 --depth 0.15

Welds vertices by exact position, then checks: closed 2-manifold (each directed edge once, its reverse once),
outward (volume > 0), volume against the expected value (handle minus the cut band), and the knurl's realised
depth and peak radius in the middle of the band. Prints PASS/FAIL lines; exit code 1 on any FAIL.
"""
import argparse
import math
import struct
import sys


def read_stl(path):
    data = open(path, "rb").read()
    n = struct.unpack_from("<I", data, 80)[0]
    idx, verts, tris = {}, [], []
    for i in range(n):
        o = 84 + 50 * i + 12
        t = []
        for j in range(3):
            p = struct.unpack_from("<3f", data, o + 12 * j)
            if p not in idx:
                idx[p] = len(verts)
                verts.append(p)
            t.append(idx[p])
        tris.append(tuple(t))
    return verts, tris


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stl")
    ap.add_argument("--radius", type=float, default=6)
    ap.add_argument("--length", type=float, default=40)
    ap.add_argument("--segments", type=int, default=96)
    ap.add_argument("--band", type=float, default=20)
    ap.add_argument("--depth", type=float, default=0.15)
    ap.add_argument("--peak", type=float, default=0.0)
    ap.add_argument("--solid-volume", type=float, required=True, help="knurl Solid volume over the band, mm^3")
    a = ap.parse_args()
    verts, tris = read_stl(a.stl)
    bad = []

    def check(name, ok, detail):
        print(("PASS " if ok else "FAIL ") + name + f"  [{detail}]")
        if not ok:
            bad.append(name)

    directed = {}
    degenerate = 0
    for t in tris:
        if len(set(t)) != 3:
            degenerate += 1
            continue
        for e in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            directed[e] = directed.get(e, 0) + 1
    open_or_bad = sum(1 for (x, y), c in directed.items() if c != 1 or directed.get((y, x)) != 1)
    check("closed 2-manifold after welding", open_or_bad == 0 and degenerate == 0,
          f"{len(verts)} verts, {len(tris)} tris, {open_or_bad} bad edges, {degenerate} collapsed tris")

    vol = 0.0
    for x, y, z in tris:
        ax, ay, az = verts[x]; bx, by, bz = verts[y]; cx, cy, cz = verts[z]
        vol += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
    vol /= 6
    S, R = a.segments, a.radius
    area = S / 2 * R * R * math.sin(2 * math.pi / S)
    expect = area * a.length - (area * a.band - a.solid_volume)
    check("outward (volume > 0)", vol > 0, f"{vol:.3f} mm^3")
    check("volume within 1% of handle minus cut band", abs(vol - expect) / expect < 0.01,
          f"{vol:.3f} vs {expect:.3f} mm^3 ({(vol / expect - 1) * 100:+.3f}%)")

    mid = [math.hypot(x, z) for x, y, z in verts if abs(y) < a.band / 4]
    r_hi, r_lo = max(mid), min(mid)
    check("knurl valleys at the requested depth (0.005 mm)", abs((R + a.peak - r_lo) - a.depth) < 0.005,
          f"valley radius {r_lo:.4f} mm, depth from {R + a.peak:.3f} mm = {R + a.peak - r_lo:.4f} mm")
    check("nothing outside the original grip radius", r_hi <= R + 1e-3, f"max radius {r_hi:.4f} mm")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
