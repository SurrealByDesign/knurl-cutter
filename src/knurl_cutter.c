/* Knurl Cutter: a SculptForge generator plugin (plugin ABI 1, sdk/plugin/sculptforge_plugin.h).
 *
 * Makes real knurling geometry for resin prints. Mask the grip band of a round handle, run the plugin, and it fits
 * the band's axis, radius and any even taper (radius changing along the axis) from the masked vertices, keeps the
 * groove depth the same all along a taper, and adds a new Part:
 *   Make = 0 (Cutter): a closed ring whose inner wall is the knurl surface and whose outer wall clears the grip.
 *                      Subtract it from the handle with the exact Boolean (boolean_parts op=subtract).
 *   Make = 1 (Solid):  a closed knurled cylinder (for new parts, or to union onto a thinner core).
 * Diamond knurl = two crossing helical groove sets at +/- the helix angle; straight knurl = axial grooves.
 * The mesh puts a vertex on every groove line and every pyramid tip, so ridges are crisp (no aliasing).
 *
 * Sizes are in millimetres and converted with "Scene units per mm" (SculptForge: 1 unit = 1 m, so 0.001).
 * No libc: wasm32, no imports. Build with clang/zig: see ../build.ps1.
 */
#include "sculptforge_plugin.h"

extern unsigned char __heap_base;
static uint32_t heap = 0;

/* A bump allocator: SculptForge calls sf_alloc once per run, on a fresh instance. */
uint32_t sf_alloc(uint32_t bytes) {
    if (!heap) heap = SF_ADDR(&__heap_base);
    uint32_t p = (heap + 7u) & ~7u;
    uint64_t end = (uint64_t)p + bytes;
    uint64_t have = (uint64_t)__builtin_wasm_memory_size(0) << 16;
    if (end > have && __builtin_wasm_memory_grow(0, (uint32_t)((end - have + 65535u) >> 16)) == (__SIZE_TYPE__)-1)
        return 0;
    heap = (uint32_t)end;
    return p;
}

/* ---- parameters, in manifest order (knurl_cutter.json) ---- */
enum {
    P_MODE, P_FIT, P_AXIS, P_PATTERN, P_PITCH, P_DEPTH, P_ANGLE, P_PEAK, P_MARGIN, P_TRIM,
    P_RADIUS, P_LENGTH, P_CX, P_CY, P_CZ, P_UNITS, P_SPREAD, P_COUNT
};

/* ---- small maths (no libm) ---- */
#define PI 3.14159265358979323846

static double dsin(double x) {
    x -= __builtin_floor(x / (2.0 * PI) + 0.5) * (2.0 * PI); /* now in [-pi, pi] */
    double x2 = x * x, term = x, sum = x;
    for (int n = 1; n < 13; ++n) {
        term *= -x2 / (double)((2 * n) * (2 * n + 1));
        sum += term;
    }
    return sum;
}
static double dcos(double x) { return dsin(x + 0.5 * PI); }
static double dabs(double x) { return x < 0 ? -x : x; }
static long lround_pos(double x) { return (long)(x + 0.5); }

/* ---- messages ---- */
static char msg[512];
static uint32_t msg_len = 0;

static void say(const char* s) {
    while (*s && msg_len < sizeof msg - 1) msg[msg_len++] = *s++;
}
static void say_num(double v, int decimals) {
    if (v != v) { say("nan"); return; }
    if (v < 0) { say("-"); v = -v; }
    double scale = 1;
    for (int i = 0; i < decimals; ++i) scale *= 10;
    if (v > 1e12) v = 1e12;
    unsigned long long n = (unsigned long long)(v * scale + 0.5);
    char buf[32];
    int len = 0;
    do { buf[len++] = (char)('0' + n % 10); n /= 10; } while (n || len <= decimals);
    for (int i = len - 1; i >= 0; --i) {
        char c[2] = {buf[i], 0};
        say(c);
        if (i == decimals && decimals > 0) say(".");
    }
}

static sf_output out;

static uint32_t fail(void) {
    out = (sf_output){SF_PLUGIN_ABI, 1u, 0, 0, 0, 0, SF_ADDR(msg), msg_len};
    return SF_ADDR(&out);
}

static void* take(uint32_t bytes) {
    uint32_t a = sf_alloc(bytes);
    return a ? SF_PTR(void, a) : 0;
}

/* Solve a 3x3 system by Cramer's rule; returns 0 when singular. */
static int solve3(const double A[9], const double b[3], double x[3]) {
#define DET3(a, b, c, d, e, f, g, h, i) ((a) * ((e) * (i) - (f) * (h)) - (b) * ((d) * (i) - (f) * (g)) + (c) * ((d) * (h) - (e) * (g)))
    double det = DET3(A[0], A[1], A[2], A[3], A[4], A[5], A[6], A[7], A[8]);
    double scale = dabs(A[0]) + dabs(A[4]) + dabs(A[8]);
    if (!(dabs(det) > 1e-18 * scale * scale * scale) || det != det) return 0;
    x[0] = DET3(b[0], A[1], A[2], b[1], A[4], A[5], b[2], A[7], A[8]) / det;
    x[1] = DET3(A[0], b[0], A[2], A[3], b[1], A[5], A[6], b[2], A[8]) / det;
    x[2] = DET3(A[0], A[1], b[0], A[3], A[4], b[1], A[6], A[7], b[2]) / det;
#undef DET3
    return 1;
}

uint32_t sf_run(uint32_t address) {
    const sf_input* in = SF_PTR(const sf_input, address);
    msg_len = 0;
    if (in->abi != SF_PLUGIN_ABI || in->param_count < P_COUNT) {
        say("Knurl Cutter: unexpected plugin input (ABI or settings count).");
        return fail();
    }
    const double* prm = SF_PTR(const double, in->params);
    const int solid = prm[P_MODE] > 0.5;
    const int fit = prm[P_FIT] > 0.5;
    const int axis = (int)(prm[P_AXIS] + 0.5);
    const int straight = prm[P_PATTERN] > 0.5;
    const double mm = prm[P_UNITS];
    const double pitch = prm[P_PITCH] * mm, depth = prm[P_DEPTH] * mm;
    const double angle = prm[P_ANGLE] * PI / 180.0;
    const double peak_off = prm[P_PEAK] * mm, margin = prm[P_MARGIN] * mm, trim = prm[P_TRIM] * mm;

    /* Local frame: a = axis, (u, v, a) right-handed. */
    const int ia = axis < 0 ? 0 : axis > 2 ? 2 : axis;
    const int iu = (ia + 1) % 3, iv = (ia + 2) % 3;

    /* The surface radius along the axis: r(z) = radius + slope * (z - z_mid) (a taper; slope 0 = a cylinder). */
    double cu, cv, radius, z_lo, z_hi, slope = 0.0, z_mid;
    if (fit) {
        const float* pos = SF_PTR(const float, in->positions);
        const float* mask = in->mask ? SF_PTR(const float, in->mask) : 0;
        if (!mask) {
            say("Knurl Cutter: mask the grip band first (the active Part has no mask), or turn Fit to mask off.");
            return fail();
        }
        /* Pass 1: mean of masked vertices (for conditioning) and axial extent. */
        double mu = 0, mv = 0;
        uint32_t n = 0;
        z_lo = 1e300; z_hi = -1e300;
        for (uint32_t i = 0; i < in->vertex_count; ++i) {
            if (mask[i] < 0.5f) continue;
            const float* p = pos + 3 * i;
            mu += p[iu]; mv += p[iv]; ++n;
            if (p[ia] < z_lo) z_lo = p[ia];
            if (p[ia] > z_hi) z_hi = p[ia];
        }
        if (n < 6) {
            say("Knurl Cutter: fewer than 6 masked vertices. Mask the grip band of the active Part first.");
            return fail();
        }
        mu /= n; mv /= n;
        /* Pass 2: least-squares circle (Kasa fit) of the masked vertices projected along the axis. */
        double Sxx = 0, Sxy = 0, Syy = 0, Sx = 0, Sy = 0, Sxw = 0, Syw = 0, Sw = 0;
        for (uint32_t i = 0; i < in->vertex_count; ++i) {
            if (mask[i] < 0.5f) continue;
            const float* p = pos + 3 * i;
            double x = p[iu] - mu, y = p[iv] - mv, w = x * x + y * y;
            Sxx += x * x; Sxy += x * y; Syy += y * y; Sx += x; Sy += y;
            Sxw += x * w; Syw += y * w; Sw += w;
        }
        double A[9] = {Sxx, Sxy, Sx, Sxy, Syy, Sy, Sx, Sy, (double)n}, b[3] = {-Sxw, -Syw, -Sw}, s[3];
        if (!solve3(A, b, s)) {
            say("Knurl Cutter: the masked vertices don't go round the chosen axis. Check Axis, or mask a round band.");
            return fail();
        }
        double r2 = 0.25 * (s[0] * s[0] + s[1] * s[1]) - s[2];
        if (!(r2 > 0)) {
            say("Knurl Cutter: no circle fits the masked vertices about the chosen axis. Check Axis.");
            return fail();
        }
        cu = mu - 0.5 * s[0];
        cv = mv - 0.5 * s[1];
        /* Pass 3: the radius along the axis, a straight line r(z) fitted by least squares (an even taper). */
        double zm = 0, dm = 0;
        for (uint32_t i = 0; i < in->vertex_count; ++i) {
            if (mask[i] < 0.5f) continue;
            const float* p = pos + 3 * i;
            double x = p[iu] - cu, y = p[iv] - cv;
            zm += p[ia];
            dm += __builtin_sqrt(x * x + y * y);
        }
        zm /= n; dm /= n;
        double Szz = 0, Szd = 0;
        for (uint32_t i = 0; i < in->vertex_count; ++i) {
            if (mask[i] < 0.5f) continue;
            const float* p = pos + 3 * i;
            double x = p[iu] - cu, y = p[iv] - cv, dz = p[ia] - zm;
            Szz += dz * dz;
            Szd += dz * (__builtin_sqrt(x * x + y * y) - dm);
        }
        z_mid = 0.5 * (z_lo + z_hi);
        slope = Szz > 1e-30 ? Szd / Szz : 0.0;
        radius = dm + slope * (z_mid - zm);
        /* Roundness check, in mm against the knurl depth: the furthest any masked vertex strays from the fitted
         * round (or evenly tapered) surface. Flutes, flats or a mask that runs onto a collar stray further than
         * a groove is deep, and knurling would cut them away. */
        double worst = 0;
        for (uint32_t i = 0; i < in->vertex_count; ++i) {
            if (mask[i] < 0.5f) continue;
            const float* p = pos + 3 * i;
            double x = p[iu] - cu, y = p[iv] - cv;
            double d = dabs(__builtin_sqrt(x * x + y * y) - (radius + slope * (p[ia] - z_mid)));
            if (d > worst) worst = d;
        }
        const double limit = prm[P_SPREAD] * depth;
        if (worst > limit) {
            say("Knurl Cutter: the masked band isn't round (or evenly tapered) about the chosen axis: it strays up to ");
            say_num(worst / mm, 3);
            say(" mm from the fitted shape (radius ");
            say_num(radius / mm, 3);
            say(" mm); limit ");
            say_num(limit / mm, 3);
            say(" mm (Roundness limit x Depth). Mask only the round grip, check Axis, or raise Roundness limit.");
            return fail();
        }
    } else {
        const double c[3] = {prm[P_CX] * mm, prm[P_CY] * mm, prm[P_CZ] * mm};
        cu = c[iu]; cv = c[iv];
        radius = prm[P_RADIUS] * mm;
        z_lo = c[ia] - 0.5 * prm[P_LENGTH] * mm;
        z_hi = c[ia] + 0.5 * prm[P_LENGTH] * mm;
        z_mid = c[ia];
    }

    const double z0 = z_lo + trim, length = (z_hi - z_lo) - 2.0 * trim;
    /* Surface radius at the knurled band's two ends; the knurl follows it, so depth is the same all along. */
    const double r_end0 = radius + slope * (z0 - z_mid), r_end1 = radius + slope * (z0 + length - z_mid);
    const double r_thin = r_end0 < r_end1 ? r_end0 : r_end1, r_thick = r_end0 < r_end1 ? r_end1 : r_end0;
    const double r_peak = radius + peak_off; /* at the middle of the band: sets the groove count */
    const double r_valley = r_thin + peak_off - depth;
    const double r_outer = r_thick + (peak_off > 0 ? peak_off : 0) + margin;
    if (!(r_valley > 0)) {
        say("Knurl Cutter: Depth is deeper than the radius allows (radius ");
        say_num(r_thin / mm, 3);
        say(" mm).");
        return fail();
    }
    if (!(length > 0.5 * pitch)) {
        say("Knurl Cutter: the band is too short for this Pitch after End trim (length ");
        say_num(length / mm, 3);
        say(" mm).");
        return fail();
    }

    /* Grid: M columns round (even, so the checkerboard closes), K rows along the axis. */
    long N = lround_pos(2.0 * PI * r_peak / pitch);
    if (N < 3) N = 3;
    const long M = 2 * N;
    long K = 1;
    if (!straight) {
        const double p_eff = 2.0 * PI * r_peak / (double)N;
        const double t = dsin(angle) / dcos(angle);
        K = lround_pos(length / (p_eff / (2.0 * t)));
        if (K < 1) K = 1;
    }
    if (M > 40000 || K > 40000 || (double)M * (double)(K + 1) > 8e6) {
        say("Knurl Cutter: that would make over 8 million vertices. Use a larger Pitch or a shorter band.");
        return fail();
    }

    const uint32_t grid = (uint32_t)(M * (K + 1));
    const uint32_t extra = solid ? 2u : (uint32_t)(2 * M);
    const uint32_t vcount = grid + extra;
    const uint32_t tcount = (uint32_t)(2 * M * K) + (solid ? (uint32_t)(2 * M) : (uint32_t)(6 * M));
    float* P = (float*)take(vcount * 12u);
    uint32_t* T = (uint32_t*)take(tcount * 12u);
    double* cs = (double*)take((uint32_t)M * 16u);
    if (!P || !T || !cs) {
        say("Knurl Cutter: out of plugin memory. Use a larger Pitch.");
        return fail();
    }
    /* Columns start 0.371 of a column past 0 degrees: most meshes (primitives, lathed shafts) have vertex lines at
     * 0 and 90 degrees, and a cutter column exactly on one leaves zero-area slivers after the Boolean. */
    for (long m = 0; m < M; ++m) {
        double th = 2.0 * PI * ((double)m + 0.371) / (double)M;
        cs[2 * m] = dcos(th);
        cs[2 * m + 1] = dsin(th);
    }

#define PUT(index, r, z, m)                                                   \
    do {                                                                      \
        float* q = P + 3u * (index);                                          \
        q[iu] = (float)(cu + (r) * cs[2 * (m)]);                              \
        q[iv] = (float)(cv + (r) * cs[2 * (m) + 1]);                          \
        q[ia] = (float)(z);                                                   \
    } while (0)

    /* Knurl surface: valleys on a checkerboard (diamond) or every other column (straight). */
    for (long k = 0; k <= K; ++k) {
        const double z = z0 + length * (double)k / (double)K;
        const double rp = radius + slope * (z - z_mid) + peak_off, rv = rp - depth;
        for (long m = 0; m < M; ++m) {
            const int valley = straight ? !(m & 1) : !((m + k) & 1);
            PUT((uint32_t)(k * M + m), valley ? rv : rp, z, m);
        }
    }
    const uint32_t base = grid;
    if (solid) {
        float* c0 = P + 3u * base;
        c0[iu] = (float)cu; c0[iv] = (float)cv; c0[ia] = (float)z0;
        float* c1 = P + 3u * (base + 1);
        c1[iu] = (float)cu; c1[iv] = (float)cv; c1[ia] = (float)(z0 + length);
    } else {
        for (long m = 0; m < M; ++m) {
            PUT(base + (uint32_t)m, r_outer, z0, m);
            PUT(base + (uint32_t)(M + m), r_outer, z0 + length, m);
        }
    }
#undef PUT

    uint32_t* t = T;
#define TRI(a, b, c) do { t[0] = (a); t[1] = (b); t[2] = (c); t += 3; } while (0)
    /* Knurl surface triangles, split along the groove (valley) diagonal; outward for Solid, inward for Cutter. */
    for (long k = 0; k < K; ++k) {
        for (long m = 0; m < M; ++m) {
            const long m1 = (m + 1) % M;
            const uint32_t v00 = (uint32_t)(k * M + m), v10 = (uint32_t)(k * M + m1);
            const uint32_t v01 = (uint32_t)((k + 1) * M + m), v11 = (uint32_t)((k + 1) * M + m1);
            const int diag00 = straight ? 1 : !((m + k) & 1);
            if (diag00) {
                if (solid) { TRI(v00, v10, v11); TRI(v00, v11, v01); }
                else       { TRI(v00, v11, v10); TRI(v00, v01, v11); }
            } else {
                if (solid) { TRI(v00, v10, v01); TRI(v10, v11, v01); }
                else       { TRI(v00, v01, v10); TRI(v10, v01, v11); }
            }
        }
    }
    const uint32_t top = (uint32_t)(K * M);
    for (long m = 0; m < M; ++m) {
        const uint32_t a = (uint32_t)m, b = (uint32_t)((m + 1) % M);
        if (solid) {
            TRI(base, b, a);                         /* end at z0, facing -axis */
            TRI(base + 1, top + a, top + b);         /* end at z0 + length, facing +axis */
        } else {
            const uint32_t o0a = base + a, o0b = base + b, o1a = base + (uint32_t)M + a, o1b = base + (uint32_t)M + b;
            TRI(o0a, o0b, o1b); TRI(o0a, o1b, o1a);  /* outer wall, facing out */
            TRI(o0a, a, b);     TRI(o0a, b, o0b);    /* ring at z0, facing -axis */
            TRI(o1a, o1b, top + b); TRI(o1a, top + b, top + a); /* ring at z0 + length, facing +axis */
        }
    }
#undef TRI

    out = (sf_output){SF_PLUGIN_ABI, 0u, vcount, (uint32_t)((t - T) / 3), SF_ADDR(P), SF_ADDR(T), 0, 0};
    return SF_ADDR(&out);
}
