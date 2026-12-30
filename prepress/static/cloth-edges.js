/* Where a flag's cloth is held and how its edges are drawn (model3d.html). Paths are lists of [x, y]. */

/* The path with no gap longer than `step`. An outline gives a straight 3.7 m edge its two ends only, and
   whatever is drawn along it then stays straight while the cloth waves (Shyeline 2026-12-30). */
export function withoutLongGaps(path, step) {
    return path.flatMap(([x, y], i) => {
        if (!i) return [[x, y]];
        const [px, py] = path[i - 1];
        const parts = Math.max(1, Math.ceil(Math.hypot(x - px, y - py) / step));
        return Array.from({ length: parts }, (_, k) =>
            [px + (x - px) * (k + 1) / parts, py + (y - py) * (k + 1) / parts]);
    });
}

const SAMPLES = 512;

/* The mast as a lookup, asked for every cloth vertex in every frame: `xAt(y)` is the mast beside a point,
   `yAt(x)` the mast above it. `path` climbs from the foot to the tip. */
export function mastLine(path, box) {
    const table = (from, to, valueAt) => {
        const values = Float32Array.from({ length: SAMPLES + 1 }, (_, i) => valueAt(from + (to - from) * i / SAMPLES));
        return (at) => {
            const place = Math.min(Math.max((at - from) / (to - from), 0), 1) * SAMPLES;
            const low = Math.min(Math.floor(place), SAMPLES - 1);
            return values[low] + (values[low + 1] - values[low]) * (place - low);
        };
    };
    // The LAST crossing: a real edge bows a few millimetres back, and the mast above a point is the highest one.
    const crossing = (known, wanted) => (value) => {
        for (let i = path.length - 1; i > 0; i--) {
            const low = path[i - 1], high = path[i];
            if (value >= high[known]) return high[wanted];
            if (value >= low[known]) {
                return low[wanted] + (high[wanted] - low[wanted]) * (value - low[known]) / (high[known] - low[known]);
            }
        }
        return path[0][wanted];
    };
    return { xAt: table(box.y0, box.y1, crossing(1, 0)), yAt: table(box.x0, box.x1, crossing(0, 1)) };
}
