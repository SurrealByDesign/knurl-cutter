"""Writes a closed test handle (binary STL, millimetres, axis along Z = the STL's up) for the in-app test.

    python -I tests/make_handle_stl.py OUT.stl [radius_mm=6] [length_mm=40] [segments=96] [rings=81]
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_tests import cylinder  # noqa: E402

out = sys.argv[1]
r, L, seg, rings = (float(sys.argv[2]) if len(sys.argv) > 2 else 6.0, float(sys.argv[3]) if len(sys.argv) > 3 else 40.0,
                    int(sys.argv[4]) if len(sys.argv) > 4 else 96, int(sys.argv[5]) if len(sys.argv) > 5 else 81)
pos, tris, _ = cylinder(r, L, 2, (0.0, 0.0, 0.0), segments=seg, rings=rings)
pos = [(x * 1000, y * 1000, z * 1000) for x, y, z in pos]
with open(out, "wb") as f:
    f.write(b"knurl-cutter test handle".ljust(80, b" "))
    f.write(struct.pack("<I", len(tris)))
    for a, b, c in tris:
        f.write(struct.pack("<3f", 0, 0, 0))
        for i in (a, b, c):
            f.write(struct.pack("<3f", *pos[i]))
        f.write(b"\0\0")
print(f"wrote {out}: {len(pos)} vertices, {len(tris)} triangles, radius {r} mm, length {L} mm")
