// aether-eyes: the measuring half of Aether's general eyes (M40, 12-13), on-device, nothing leaves the machine.
//
//   aether-eyes parse <png> [--prev <png>] [--langs en-US,zh-Hant] [--edge auto|N] [--skip <file>] [--prints 16]
//   aether-eyes diff <a.png> <b.png>
//   aether-eyes crop <png> x y w h <out.png> [--pad 12] [--side 128]
//   aether-eyes dist <png> x y w h x y w h
//   aether-eyes print <png> x y w h
//
// It only MEASURES; Python (aether.perception.eyes) interprets. One parse is one process and one pass over a
// frame of any kind (a GTK desktop, a board game, a map), with nothing specific to a toolkit:
//
// - an edge map (largest channel difference to a neighbour above a threshold, marked on both sides);
// - "edges": 8-connected components of edge pixels (glyphs, icons, outlines, arrows);
// - "flats": 4-connected regions of non-edge pixels (buttons, fields, panels, board squares, pieces), with
//   their mean fill and the colour of the ring just outside (a border, or the background);
// - "rules": long straight runs (separators, splits, borders) and "rects" closed from adjacent pairs of them;
// - OCR (Vision, .accurate, as M39 reads), run concurrently with the pixel work, with word boxes tightened to
//   their ink and each word's contrast against its own background;
// - "cands": compact non-text blobs, each with a 64-bit dHash and (for at most --prints of them, skipping the
//   dHashes listed in --skip) a Vision feature print as float16, base64;
// - "diff" against --prev: changed pixels grouped into boxes, a translation when much of it moved and the moved
//   pixels bear it out ("held"), and how many of the changed area's edges stayed where they were ("same").
//
// Coordinates are pixels, origin top-left. Output is one JSON object on stdout; errors go to stderr, exit 1.
// The pixel loops use raw pointers: with Swift arrays the edge map alone took 20 ms instead of ~1.5 ms.

import CoreGraphics
import CoreText
import Foundation
import ImageIO
import Vision

let VERSION = 1
let MAX_EDGES = 400, MAX_FLATS = 300, MAX_RULES = 120, MAX_CANDS = 64, MAX_RECTS = 120
let MAX_STROKES = 40, MAX_STROKES_SEEN = 4096   // 12-14 (review): sent, and looked at before the choice

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

func emit(_ object: Any) {
    let data = try! JSONSerialization.data(withJSONObject: object, options: [])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

func msNow() -> Double { CFAbsoluteTimeGetCurrent() * 1000 }

@inline(__always) func luma(_ r: Int, _ g: Int, _ b: Int) -> Int { (299 * r + 587 * g + 114 * b) / 1000 }

// ---------------------------------------------------------------- the frame as RGBA bytes

final class Bitmap {
    let w: Int, h: Int
    let px: UnsafeMutablePointer<UInt8>
    let image: CGImage

    // ImageIO, not NSImage: a faster start, and a PNG's pHYs (DPI) chunk cannot rescale the image
    init?(path: String) {
        guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { return nil }
        self.image = image
        w = image.width; h = image.height
        px = .allocate(capacity: max(1, w * h * 4))
        px.initialize(repeating: 0, count: max(1, w * h * 4))
        let space = image.colorSpace.flatMap { $0.model == .rgb ? $0 : nil } ?? CGColorSpace(name: CGColorSpace.sRGB)!
        guard let ctx = CGContext(data: px, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: space,
                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    }

    deinit { px.deallocate() }

    @inline(__always) func rgb(_ i: Int) -> (Int, Int, Int) { (Int(px[i * 4]), Int(px[i * 4 + 1]), Int(px[i * 4 + 2])) }
}

func load(_ path: String) -> Bitmap {
    guard let bitmap = Bitmap(path: path) else { fail("cannot read \(path)") }
    return bitmap
}

// ---------------------------------------------------------------- the edge map

// bits: 1 horizontal-gradient edge, 2 vertical-gradient edge (threshold t); 4 and 8 the same at the rule
// threshold (half of t), for faint separators. 12-13: marked on ONE side only (the pixel left of or above the
// change): marked on both, a window's buttons 1 px under the title bar's highlight joined the frame's outline.
// So an outline's box starts 1 px early (left, top) and a flat region's ends 1 px early (right, bottom);
// both are corrected where they are emitted.
func edgeThreshold(_ bm: Bitmap, _ asked: String) -> Int {
    if let fixed = Int(asked) { return max(4, fixed) }
    // auto: 24 on flat UI; on a noisy or textured frame (photos, games) 3x the median gradient
    var hist = [Int](repeating: 0, count: 256)
    var n = 0
    let p = bm.px, w = bm.w
    var y = 0
    while y < bm.h - 1 {
        var x = 0
        while x < w - 1 {
            let i = (y * w + x) * 4, j = i + 4, k = i + w * 4
            let dh = max(abs(Int(p[i]) - Int(p[j])), abs(Int(p[i + 1]) - Int(p[j + 1])), abs(Int(p[i + 2]) - Int(p[j + 2])))
            let dv = max(abs(Int(p[i]) - Int(p[k])), abs(Int(p[i + 1]) - Int(p[k + 1])), abs(Int(p[i + 2]) - Int(p[k + 2])))
            hist[max(dh, dv)] += 1
            n += 1
            x += 2
        }
        y += 2
    }
    var seen = 0, median = 0
    for v in 0..<256 { seen += hist[v]; if seen * 2 >= n { median = v; break } }
    return median > 8 ? min(96, 3 * median) : 24
}

func edgeMap(_ bm: Bitmap, _ t: Int) -> UnsafeMutablePointer<UInt8> {
    let w = bm.w, h = bm.h, p = bm.px
    let tr = max(6, t / 2)
    let e = UnsafeMutablePointer<UInt8>.allocate(capacity: w * h)
    e.initialize(repeating: 0, count: w * h)
    for y in 0..<h {
        let row = y * w
        for x in 0..<(w - 1) {
            let i = (row + x) * 4, j = i + 4
            let d = max(abs(Int(p[i]) - Int(p[j])), abs(Int(p[i + 1]) - Int(p[j + 1])), abs(Int(p[i + 2]) - Int(p[j + 2])))
            if d > tr {
                let bits: UInt8 = d > t ? 5 : 4
                e[row + x] |= bits
            }
        }
    }
    for y in 0..<(h - 1) {
        let row = y * w
        for x in 0..<w {
            let i = (row + x) * 4, j = i + w * 4
            let d = max(abs(Int(p[i]) - Int(p[j])), abs(Int(p[i + 1]) - Int(p[j + 1])), abs(Int(p[i + 2]) - Int(p[j + 2])))
            if d > tr {
                let bits: UInt8 = d > t ? 10 : 8
                e[row + x] |= bits
            }
        }
    }
    return e
}

// ---------------------------------------------------------------- connected components (two-pass union-find)

final class Labels {
    let labels: UnsafeMutablePointer<Int32>   // 0 = none, else 1 + component index after compaction
    var count = 0
    let size: Int

    init(size: Int) {
        self.size = size
        labels = .allocate(capacity: size)
        labels.initialize(repeating: 0, count: size)
    }

    deinit { labels.deallocate() }
}

@inline(__always) func find(_ parent: UnsafeMutablePointer<Int32>, _ x: Int32) -> Int32 {
    var x = x
    while parent[Int(x)] != x {
        parent[Int(x)] = parent[Int(parent[Int(x)])]
        x = parent[Int(x)]
    }
    return x
}

@inline(__always) func union(_ parent: UnsafeMutablePointer<Int32>, _ a: Int32, _ b: Int32) -> Int32 {
    let ra = find(parent, a), rb = find(parent, b)
    if ra == rb { return ra }
    if ra < rb { parent[Int(rb)] = ra; return ra }
    parent[Int(ra)] = rb
    return rb
}

// edge pixels 8-connected (eight: true) or non-edge pixels 4-connected
func components(_ e: UnsafeMutablePointer<UInt8>, _ w: Int, _ h: Int, edges: Bool) -> Labels {
    let out = Labels(size: w * h)
    let lab = out.labels
    let parent = UnsafeMutablePointer<Int32>.allocate(capacity: w * h + 1)
    defer { parent.deallocate() }
    var next: Int32 = 1
    for y in 0..<h {
        let row = y * w
        for x in 0..<w {
            let i = row + x
            let isEdge = e[i] & 3 != 0
            if isEdge != edges { continue }
            var l: Int32 = 0
            if x > 0, lab[i - 1] != 0 { l = lab[i - 1] }
            if y > 0 {
                if lab[i - w] != 0 { l = l == 0 ? lab[i - w] : union(parent, l, lab[i - w]) }
                if edges {
                    if x > 0, lab[i - w - 1] != 0 { l = l == 0 ? lab[i - w - 1] : union(parent, l, lab[i - w - 1]) }
                    if x < w - 1, lab[i - w + 1] != 0 { l = l == 0 ? lab[i - w + 1] : union(parent, l, lab[i - w + 1]) }
                }
            }
            if l == 0 {
                l = next
                parent[Int(next)] = next
                next += 1
            }
            lab[i] = l
        }
    }
    // compact the roots to 1..count
    let map = UnsafeMutablePointer<Int32>.allocate(capacity: Int(next))
    defer { map.deallocate() }
    map.initialize(repeating: 0, count: Int(next))
    var count: Int32 = 0
    for k in 1..<Int(next) {
        let r = find(parent, Int32(k))
        if map[Int(r)] == 0 { count += 1; map[Int(r)] = count }
        map[k] = map[Int(r)]
    }
    for i in 0..<(w * h) where lab[i] != 0 { lab[i] = map[Int(lab[i])] }
    out.count = Int(count)
    return out
}

struct Box {
    var x0 = Int.max, y0 = Int.max, x1 = -1, y1 = -1
    @inline(__always) mutating func add(_ x: Int, _ y: Int) {
        if x < x0 { x0 = x }; if x > x1 { x1 = x }; if y < y0 { y0 = y }; if y > y1 { y1 = y }
    }
    var w: Int { x1 - x0 + 1 }
    var h: Int { y1 - y0 + 1 }
    func contains(_ x: Double, _ y: Double) -> Bool { x >= Double(x0) && x <= Double(x1) + 1 && y >= Double(y0) && y <= Double(y1) + 1 }
    func json() -> [String: Any] { ["x": x0, "y": y0, "w": w, "h": h] }
}

struct Blob {   // an edge component
    var box = Box()
    var px = 0
    var lo = (999, 0, 0, 0), hi = (-1, 0, 0, 0), ch = (-1, 0, 0, 0)  // (luma or chroma, r, g, b)
    var text = false
    var around: Int32 = 0   // the flat region just left of it: glyphs of one line share it, icons in buttons do not
}

struct Region {  // a flat region
    var box = Box()
    var area = 0
    var r = 0, g = 0, b = 0
}

func blobs(_ bm: Bitmap, _ lab: Labels) -> [Blob] {
    var out = [Blob](repeating: Blob(), count: lab.count)
    out.withUnsafeMutableBufferPointer { o in
        for y in 0..<bm.h {
            for x in 0..<bm.w {
                let i = y * bm.w + x
                let l = Int(lab.labels[i])
                if l == 0 { continue }
                let (r, g, b) = bm.rgb(i)
                let k = l - 1
                o[k].box.add(x, y)
                o[k].px += 1
                let lu = luma(r, g, b), c = max(r, g, b) - min(r, g, b)
                if lu < o[k].lo.0 { o[k].lo = (lu, r, g, b) }
                if lu > o[k].hi.0 { o[k].hi = (lu, r, g, b) }
                if c > o[k].ch.0 { o[k].ch = (c, r, g, b) }
            }
        }
        // one-sided marks: the outline's left and top marks lie on the pixel before the change
        for k in 0..<o.count {
            if o[k].box.x0 < o[k].box.x1 { o[k].box.x0 += 1 }
            if o[k].box.y0 < o[k].box.y1 { o[k].box.y0 += 1 }
        }
    }
    return out
}

// 12-13: how an outline fills its box, row by row (from its first to its last pixel in each row): about 1 for a
// square, pi/4 for a disc, 1/2 for a triangle, and the same at 25/50/75% of the rows and columns. A thin gap in
// an outline lets the flat inside leak into the background, so the flat's own fill ratio is lost; this is not.
func outlineFill(_ lab: Labels, _ w: Int, _ k: Int, _ b: Box) -> (Double, [Double], [Double]) {
    let x0 = max(0, b.x0 - 1), y0 = max(0, b.y0 - 1), bw = b.x1 - x0 + 1, bh = b.y1 - y0 + 1
    var rowLo = [Int](repeating: Int.max, count: bh), rowHi = [Int](repeating: -1, count: bh)
    var colLo = [Int](repeating: Int.max, count: bw), colHi = [Int](repeating: -1, count: bw)
    let want = Int32(k + 1)
    for y in 0..<bh {
        let base = (y0 + y) * w + x0
        for x in 0..<bw where lab.labels[base + x] == want {
            if x < rowLo[y] { rowLo[y] = x }
            if x > rowHi[y] { rowHi[y] = x }
            if y < colLo[x] { colLo[x] = y }
            if y > colHi[x] { colHi[x] = y }
        }
    }
    var filled = 0
    for y in 0..<bh where rowHi[y] >= 0 { filled += rowHi[y] - rowLo[y] + 1 }
    func at(_ lo: [Int], _ hi: [Int], _ f: Double, _ span: Int) -> Double {
        let i = min(lo.count - 1, Int(Double(lo.count) * f))
        return hi[i] < 0 ? 0 : (Double(hi[i] - lo[i] + 1) / Double(span) * 100).rounded() / 100
    }
    let fr = (Double(filled) / Double(bw * bh) * 1000).rounded() / 1000
    return (fr, [0.25, 0.5, 0.75].map { at(rowLo, rowHi, $0, bw) }, [0.25, 0.5, 0.75].map { at(colLo, colHi, $0, bh) })
}

func regions(_ bm: Bitmap, _ lab: Labels) -> [Region] {
    var out = [Region](repeating: Region(), count: lab.count)
    out.withUnsafeMutableBufferPointer { o in
        for y in 0..<bm.h {
            for x in 0..<bm.w {
                let i = y * bm.w + x
                let l = Int(lab.labels[i])
                if l == 0 { continue }
                let k = l - 1
                o[k].box.add(x, y)
                o[k].area += 1
                o[k].r += Int(bm.px[i * 4]); o[k].g += Int(bm.px[i * 4 + 1]); o[k].b += Int(bm.px[i * 4 + 2])
            }
        }
    }
    return out
}

// the commonest colour (4 bits a channel) on the outline of a box, its mean, and the share it has
func ringMode(_ bm: Bitmap, _ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int) -> ([Int], Double)? {
    if x0 < 0 || y0 < 0 || x1 >= bm.w || y1 >= bm.h || x1 <= x0 || y1 <= y0 { return nil }
    var counts = [Int: (Int, Int, Int, Int)]()
    var n = 0
    func add(_ x: Int, _ y: Int) {
        let (r, g, b) = bm.rgb(y * bm.w + x)
        let key = (r >> 4) << 8 | (g >> 4) << 4 | (b >> 4)
        let old = counts[key] ?? (0, 0, 0, 0)
        counts[key] = (old.0 + 1, old.1 + r, old.2 + g, old.3 + b)
        n += 1
    }
    for x in x0...x1 { add(x, y0); add(x, y1) }
    if y1 - y0 > 1 { for y in (y0 + 1)...(y1 - 1) { add(x0, y); add(x1, y) } }
    guard let best = counts.values.max(by: { $0.0 < $1.0 }), n > 0 else { return nil }
    return ([best.1 / best.0, best.2 / best.0, best.3 / best.0], Double(best.0) / Double(n))
}

// a flat region as emitted: its box grown by 1 px right and down (the edge marks there are its own last
// pixels), the border (the ring just outside, when 60% of it is one colour) and its width in rings (3 = the
// surroundings, not a drawn border), and its shape profile: the share of its box's width it fills at 25, 50 and
// 75% of the height, and of the height at 25, 50, 75% of the width (a triangle 0.25 0.5 0.75, a disc 0.87 1 0.87)
struct FlatInfo { var box: Box; var border: [Int]?; var width: Int; var rows: [Double]; var cols: [Double] }

func flatInfo(_ bm: Bitmap, _ lab: Labels, _ index: Int, _ r: Region) -> FlatInfo {
    var g = r.box
    g.x1 = min(bm.w - 1, g.x1 + 1); g.y1 = min(bm.h - 1, g.y1 + 1)
    var border: [Int]? = nil
    var width = 0
    if let (c1, s1) = ringMode(bm, g.x0 - 1, g.y0 - 1, g.x1 + 1, g.y1 + 1), s1 >= 0.6 {
        border = c1
        width = 1
        for k in 2...3 {
            guard let (ck, sk) = ringMode(bm, g.x0 - k, g.y0 - k, g.x1 + k, g.y1 + k), sk >= 0.6,
                  zip(ck, c1).map({ abs($0 - $1) }).max()! <= 24 else { break }
            width = k
        }
    }
    let label = Int32(index + 1)
    var rows: [Double] = [], cols: [Double] = []
    for q in [0.25, 0.5, 0.75] {
        let y = r.box.y0 + Int(Double(r.box.h - 1) * q), x = r.box.x0 + Int(Double(r.box.w - 1) * q)
        var n = 0
        for xx in r.box.x0...r.box.x1 where lab.labels[y * bm.w + xx] == label { n += 1 }
        rows.append((Double(n) / Double(r.box.w) * 100).rounded() / 100)
        n = 0
        for yy in r.box.y0...r.box.y1 where lab.labels[yy * bm.w + x] == label { n += 1 }
        cols.append((Double(n) / Double(r.box.h) * 100).rounded() / 100)
    }
    return FlatInfo(box: g, border: border, width: width, rows: rows, cols: cols)
}

// ---------------------------------------------------------------- rules and rects

struct Rule { var horizontal: Bool; var pos: Int; var start: Int; var len: Int; var thick: Int }

func findRules(_ e: UnsafeMutablePointer<UInt8>, _ w: Int, _ h: Int) -> [Rule] {
    let minimum = 40
    var done: [Rule] = []
    // horizontal: runs of the vertical-gradient bit (8) along rows, stacked rows merged
    func scan(_ horizontal: Bool) {
        let outer = horizontal ? h : w, inner = horizontal ? w : h
        let bit: UInt8 = horizontal ? 8 : 4
        var open: [(start: Int, end: Int, first: Int, last: Int)] = []
        for o in 0..<outer {
            var runs: [(Int, Int)] = []
            var s = -1
            for k in 0...inner {
                let on = k < inner && e[horizontal ? o * w + k : k * w + o] & bit != 0
                if on && s < 0 { s = k }
                if !on && s >= 0 { if k - s >= minimum { runs.append((s, k - 1)) }; s = -1 }
            }
            var still: [(start: Int, end: Int, first: Int, last: Int)] = []
            var used = [Bool](repeating: false, count: runs.count)
            for r in open {
                var merged = false
                for (j, run) in runs.enumerated() where !used[j] {
                    let overlap = min(r.end, run.1) - max(r.start, run.0) + 1
                    let shorter = min(r.end - r.start, run.1 - run.0) + 1
                    if overlap * 5 >= shorter * 4 && o - r.first < 4 {
                        still.append((min(r.start, run.0), max(r.end, run.1), r.first, o))
                        used[j] = true
                        merged = true
                        break
                    }
                }
                if !merged {
                    done.append(Rule(horizontal: horizontal, pos: (r.first + r.last) / 2, start: r.start,
                                     len: r.end - r.start + 1, thick: r.last - r.first + 1))
                }
            }
            for (j, run) in runs.enumerated() where !used[j] { still.append((run.0, run.1, o, o)) }
            open = still
        }
        for r in open {
            done.append(Rule(horizontal: horizontal, pos: (r.first + r.last) / 2, start: r.start,
                             len: r.end - r.start + 1, thick: r.last - r.first + 1))
        }
    }
    scan(true)
    scan(false)
    return done
}

// a rect closes between two ADJACENT parallel rules whose ends align within 3 px
func rects(_ all: [Rule]) -> [Box] {
    var out: [Box] = []
    for horizontal in [true, false] {
        let rs = all.filter { $0.horizontal == horizontal }.sorted { $0.pos < $1.pos }
        for (i, a) in rs.enumerated() {
            for b in rs[(i + 1)...] {
                if b.pos - a.pos < 6 { continue }
                if abs(a.start - b.start) > 3 || abs(a.start + a.len - b.start - b.len) > 3 { continue }
                // adjacent: no rule between them covering most of the same span
                let between = rs.contains { c in
                    c.pos > a.pos && c.pos < b.pos
                        && min(c.start + c.len, a.start + a.len) - max(c.start, a.start) > a.len / 2
                }
                if between { break }
                var box = Box()
                if horizontal {
                    box.add(min(a.start, b.start), a.pos); box.add(max(a.start + a.len, b.start + b.len) - 1, b.pos)
                } else {
                    box.add(a.pos, min(a.start, b.start)); box.add(b.pos, max(a.start + a.len, b.start + b.len) - 1)
                }
                out.append(box)
                break
            }
        }
    }
    return out
}

// ---------------------------------------------------------------- text-like blobs, candidates, hashes, prints

// glyphs (or whole words, whose letters touch) of a line of text: blobs of similar height, overlapping
// vertically, at most 1.5 heights apart, alike in colour; three or more such in a row are text unless all of
// one size (a row of window buttons, a toolbar)
func markText(_ bs: inout [Blob]) {
    let idx = bs.indices.filter { bs[$0].box.h >= 4 && bs[$0].box.h <= 40 && bs[$0].box.w <= 60 }
        .sorted { bs[$0].box.x0 < bs[$1].box.x0 }
    let parent = UnsafeMutablePointer<Int32>.allocate(capacity: idx.count + 1)
    defer { parent.deallocate() }
    for k in 0..<idx.count { parent[k] = Int32(k) }
    for (ai, a) in idx.enumerated() {
        let A = bs[a].box
        let aColour = bs[a].ch.0 > 60
        for bi in (ai + 1)..<idx.count {
            let B = bs[idx[bi]].box
            let gap = B.x0 - A.x1 - 1
            if gap * 2 > max(A.h, B.h) * 3 { break }
            let ratio = Double(A.h) / Double(B.h)
            if ratio < 0.5 || ratio > 2.0 { continue }
            if (bs[idx[bi]].ch.0 > 60) != aColour { continue }
            if bs[a].around != bs[idx[bi]].around { continue }
            let overlap = min(A.y1, B.y1) - max(A.y0, B.y0) + 1
            if overlap * 5 < min(A.h, B.h) * 3 { continue }
            if gap < -2 { continue }
            _ = union(parent, Int32(ai), Int32(bi))
        }
    }
    var groups = [Int32: [Int]]()
    for k in 0..<idx.count { groups[find(parent, Int32(k)), default: []].append(idx[k]) }
    for members in groups.values where members.count >= 3 {
        let ws = members.map { bs[$0].box.w }, hs = members.map { bs[$0].box.h }
        let uniform = ws.max()! - ws.min()! <= 1 && hs.max()! - hs.min()! <= 1
        if !uniform { for m in members { bs[m].text = true } }
    }
}

func dhash(_ bm: Bitmap, _ b: Box) -> (String, Double) {
    var grey = [Double](repeating: 0, count: 72)
    for r in 0..<8 {
        for c in 0..<9 {
            let xa = b.x0 + c * b.w / 9, xb = max(xa + 1, b.x0 + (c + 1) * b.w / 9)
            let ya = b.y0 + r * b.h / 8, yb = max(ya + 1, b.y0 + (r + 1) * b.h / 8)
            var s = 0, n = 0
            for y in ya..<min(yb, bm.h) {
                for x in xa..<min(xb, bm.w) {
                    let (rr, gg, bb) = bm.rgb(y * bm.w + x)
                    s += luma(rr, gg, bb); n += 1
                }
            }
            grey[r * 9 + c] = n > 0 ? Double(s) / Double(n) : 0
        }
    }
    var bits: UInt64 = 0
    for r in 0..<8 { for c in 0..<8 { bits = bits << 1 | (grey[r * 9 + c] > grey[r * 9 + c + 1] ? 1 : 0) } }
    let mean = grey.reduce(0, +) / 72
    let sd = (grey.map { ($0 - mean) * ($0 - mean) }.reduce(0, +) / 72).squareRoot()
    return (String(format: "%016llx", bits), sd)
}

func padded(_ bm: Bitmap, _ b: Box, _ pad: Int) -> CGRect {
    let x0 = max(0, b.x0 - pad), y0 = max(0, b.y0 - pad)
    let x1 = min(bm.w - 1, b.x1 + pad), y1 = min(bm.h - 1, b.y1 + pad)
    return CGRect(x: x0, y: y0, width: x1 - x0 + 1, height: y1 - y0 + 1)
}

// a crop scaled so its longer side is `side` (nearest neighbour when `sharp`, for a model to look at)
func scaled(_ bm: Bitmap, _ rect: CGRect, side: Int, sharp: Bool) -> CGImage? {
    guard let crop = bm.image.cropping(to: rect) else { return nil }
    let scale = Double(side) / Double(max(crop.width, crop.height))
    let w = max(1, Int((Double(crop.width) * scale).rounded())), h = max(1, Int((Double(crop.height) * scale).rounded()))
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpace(name: CGColorSpace.sRGB)!,
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    ctx.interpolationQuality = sharp ? .none : .medium
    ctx.draw(crop, in: CGRect(x: 0, y: 0, width: w, height: h))
    return ctx.makeImage()
}

// the print recipe (pad 4, longer side 64) is part of eyes.json's "rev": prints of another recipe never compare
let PRINT_PAD = 4, PRINT_SIDE = 64

func featurePrint(_ bm: Bitmap, _ b: Box) -> VNFeaturePrintObservation? {
    guard let image = scaled(bm, padded(bm, b, PRINT_PAD), side: PRINT_SIDE, sharp: false) else { return nil }
    let request = VNGenerateImageFeaturePrintRequest()
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    do { try handler.perform([request]) } catch { return nil }
    return request.results?.first as? VNFeaturePrintObservation
}

func float16(_ print: VNFeaturePrintObservation) -> String {
    var halves: [Float16] = []
    print.data.withUnsafeBytes { raw in
        if print.elementType == .double {
            halves = raw.bindMemory(to: Double.self).map { Float16(Float($0)) }
        } else {
            halves = raw.bindMemory(to: Float.self).map { Float16($0) }
        }
    }
    let bytes = halves.withUnsafeBufferPointer { Data(buffer: $0) }  // little-endian on Apple silicon and Intel
    return bytes.base64EncodedString()
}

// 12-13 (field test, look-words): how a small picture is drawn, so Python can say "x-mark" or "triangle pointing
// right" of an icon no word names yet. Ink is what is unlike the background. A box whose own outermost ring is one
// colour unlike the ring just outside it (a button's plate, a filled square) is "framed": the frame is stripped (up
// to 3 rings of its colour) and the inside measured, so a white x on a blue plate is the x, not the plate. The
// background is taken row by row from the two sides (outside the box, or just inside the frame) when they agree:
// title bars and buttons are shaded top to bottom (a window button's plate runs from #adc7e9 to #7ca4d3); else the
// commonest colour of the ring (its mean when no colour has 60%). The cut-off is a third of the largest difference
// found (at least 16), so a grey x with a light core counts as a black one does.
// Out: "m" an 8x8 grid over the ink's own box, row by row, of the share of ink in each cell (0-9; "" with no ink);
// "mb" that box; "mc" the ink's mean colour; "pl" the frame's colour and "pf" its inside's (null when not framed).
func colourDiff(_ a: (Int, Int, Int), _ b: [Int]) -> Int { max(abs(a.0 - b[0]), abs(a.1 - b[1]), abs(a.2 - b[2])) }

func ringColour(_ bm: Bitmap, _ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int) -> [Int]? {
    if x0 < 0 || y0 < 0 || x1 >= bm.w || y1 >= bm.h || x1 <= x0 || y1 <= y0 { return nil }
    if let (mode, share) = ringMode(bm, x0, y0, x1, y1), share >= 0.6 { return mode }
    var sum = [0, 0, 0], n = 0
    func add(_ x: Int, _ y: Int) {
        let (r, g, b) = bm.rgb(y * bm.w + x)
        sum[0] += r; sum[1] += g; sum[2] += b; n += 1
    }
    for x in x0...x1 { add(x, y0); add(x, y1) }
    if y1 - y0 > 1 { for y in (y0 + 1)...(y1 - 1) { add(x0, y); add(x1, y) } }
    return sum.map { $0 / n }
}

func inkMask(_ bm: Bitmap, _ box: Box) -> [String: Any] {
    var b = box, side = 1   // the background columns: just outside the box, or (framed) its inside's own edge
    var plate: Any = NSNull(), inside: Any = NSNull()
    var bg = ringColour(bm, b.x0 - 1, b.y0 - 1, b.x1 + 1, b.y1 + 1) ?? ringColour(bm, b.x0, b.y0, b.x1, b.y1) ?? [0, 0, 0]
    if b.w >= 6 && b.h >= 6, let (own, share) = ringMode(bm, b.x0, b.y0, b.x1, b.y1), share >= 0.7,
       zip(own, bg).map({ abs($0 - $1) }).max()! > 40 {
        var k = 1
        while k < 3 && b.w - 2 * k > 4 && b.h - 2 * k > 4,
              let (next, s) = ringMode(bm, b.x0 + k, b.y0 + k, b.x1 - k, b.y1 - k), s >= 0.7,
              zip(next, own).map({ abs($0 - $1) }).max()! <= 24 { k += 1 }
        b.x0 += k; b.y0 += k; b.x1 -= k; b.y1 -= k
        bg = ringColour(bm, b.x0, b.y0, b.x1, b.y1) ?? own
        plate = own; inside = bg; side = 0
    }
    var rows: [[Int]] = []
    for y in b.y0...b.y1 {
        let xl = max(0, b.x0 - side), xr = min(bm.w - 1, b.x1 + side)
        let l = bm.rgb(y * bm.w + xl), r = bm.rgb(y * bm.w + xr)
        rows.append(colourDiff(l, [r.0, r.1, r.2]) <= 24 ? [(l.0 + r.0) / 2, (l.1 + r.1) / 2, (l.2 + r.2) / 2] : bg)
    }
    var far = 0
    for y in b.y0...b.y1 { for x in b.x0...b.x1 { far = max(far, colourDiff(bm.rgb(y * bm.w + x), rows[y - b.y0])) } }
    let cut = max(16, far / 3)
    @inline(__always) func ink(_ x: Int, _ y: Int) -> Bool { colourDiff(bm.rgb(y * bm.w + x), rows[y - b.y0]) > cut }
    var box = Box()
    var sum = (0, 0, 0), n = 0
    for y in b.y0...b.y1 {
        for x in b.x0...b.x1 where ink(x, y) {
            let c = bm.rgb(y * bm.w + x)
            box.add(x, y); sum = (sum.0 + c.0, sum.1 + c.1, sum.2 + c.2); n += 1
        }
    }
    var out: [String: Any] = ["pl": plate, "pf": inside, "m": "", "mb": NSNull(), "mc": NSNull()]
    if n == 0 { return out }
    var grid = ""
    for r in 0..<8 {
        for c in 0..<8 {
            let xa = box.x0 + c * box.w / 8, xb = max(xa + 1, box.x0 + (c + 1) * box.w / 8)
            let ya = box.y0 + r * box.h / 8, yb = max(ya + 1, box.y0 + (r + 1) * box.h / 8)
            var on = 0, all = 0
            for y in ya..<min(yb, box.y1 + 1) {
                for x in xa..<min(xb, box.x1 + 1) {
                    all += 1
                    if ink(x, y) { on += 1 }
                }
            }
            grid += String(all > 0 ? min(9, on * 10 / all) : 0)
        }
    }
    out["m"] = grid
    out["mb"] = [box.x0, box.y0, box.w, box.h]
    out["mc"] = [sum.0 / n, sum.1 / n, sum.2 / n]
    return out
}

// ---------------------------------------------------------------- OCR

struct Word { var text: String; var box: Box; var ink = 0 }
struct Line { var text: String; var confidence: Double; var frac: [Double]; var words: [Word] }

// 12-14 (field test, terminals): `at` reads only that part of the frame (a monospaced region's second reading, with
// en-US only and no language correction); boxes and fractions stay the whole frame's
func recognise(_ image: CGImage, _ languages: [String], _ w: Int, _ h: Int, correct: Bool = true,
               at: CGRect? = nil) -> [Line] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = correct
    request.recognitionLanguages = languages
    var source = image
    if let rect = at {
        guard let crop = image.cropping(to: rect) else { return [] }
        source = crop
    }
    let ox = Double(at?.minX ?? 0), oy = Double(at?.minY ?? 0)
    let cw = Double(source.width), chh = Double(source.height)
    let handler = VNImageRequestHandler(cgImage: source, options: [:])
    // 12-13 (review): a failed OCR is a failed parse, as in vision.swift, so the desk falls back to M39's reader
    // and counts it; an empty list would pass for a screen with no text on it
    // (a second reading that fails only leaves the region with its first)
    do { try handler.perform([request]) } catch { if at != nil { return [] }; fail("ocr failed: \(error)") }
    var out: [Line] = []
    for observation in request.results ?? [] {
        guard let best = observation.topCandidates(1).first else { continue }
        let b = observation.boundingBox
        var words: [Word] = []
        let text = best.string
        var start = text.startIndex
        while start < text.endIndex {
            while start < text.endIndex && text[start].isWhitespace { start = text.index(after: start) }
            if start >= text.endIndex { break }
            var end = start
            while end < text.endIndex && !text[end].isWhitespace { end = text.index(after: end) }
            if let wb = try? best.boundingBox(for: start..<end)?.boundingBox {
                var box = Box()
                box.add(Int((ox + wb.minX * cw).rounded(.down)), Int((oy + (1 - wb.maxY) * chh).rounded(.down)))
                box.add(Int((ox + wb.maxX * cw).rounded(.up)) - 1, Int((oy + (1 - wb.minY) * chh).rounded(.up)) - 1)
                box.x0 = max(0, box.x0); box.y0 = max(0, box.y0); box.x1 = min(w - 1, box.x1); box.y1 = min(h - 1, box.y1)
                if box.x1 >= box.x0 && box.y1 >= box.y0 { words.append(Word(text: String(text[start..<end]), box: box)) }
            }
            start = end
        }
        let frac = at == nil ? [Double(b.minX), Double(1 - b.maxY), Double(b.width), Double(b.height)]
            : [(ox + b.minX * cw) / Double(w), (oy + (1 - b.maxY) * chh) / Double(h), b.width * cw / Double(w),
               b.height * chh / Double(h)]
        out.append(Line(text: text, confidence: Double(best.confidence), frac: frac, words: words))
    }
    return out
}

// a word's box tightened to its glyphs: the edge blobs whose centre lies in Vision's box (which is padded by
// ~5 px and may take in a neighbour's last letter or a caret), no taller than 1.3x that box. Its contrast: the
// luma distance between the pixel farthest from the box's commonest colour and that colour (white on blue and
// grey on white alike).
func tighten(_ word: inout Word, _ bm: Bitmap, _ bs: [Blob]) {
    let b = word.box
    var t = Box()
    var lost = false   // a blob of the word too large to be a glyph: its letters joined an outline
    for blob in bs {
        let cx = Double(blob.box.x0 + blob.box.x1 + 1) / 2, cy = Double(blob.box.y0 + blob.box.y1 + 1) / 2
        let large = blob.box.h * 10 > b.h * 13 || blob.box.w > b.w + 4
        if large && blob.box.x0 <= b.x1 && blob.box.x1 >= b.x0 && blob.box.y0 <= b.y1 && blob.box.y1 >= b.y0 { lost = true }
        if !b.contains(cx, cy) || large { continue }
        t.add(blob.box.x0, blob.box.y0); t.add(blob.box.x1, blob.box.y1)
    }
    var counts = [Int: Int]()
    for y in b.y0...b.y1 {
        for x in b.x0...b.x1 {
            let (r, g, bb) = bm.rgb(y * bm.w + x)
            counts[(r >> 4) << 8 | (g >> 4) << 4 | (bb >> 4), default: 0] += 1
        }
    }
    guard let mode = counts.max(by: { $0.value < $1.value })?.key else { if t.x1 >= 0 { word.box = t }; return }
    let ml = luma((mode >> 8 & 15) * 16 + 8, (mode >> 4 & 15) * 16 + 8, (mode & 15) * 16 + 8)
    // 12-14 (live trial): selected text's first letters join the selection's edge (one outline, too large to be a
    // glyph), so the box began at the third letter ("hazel" 8 px right, "yogurt" 24). Then the box grows back over
    // the columns of ink in Vision's box, up to 2 blank columns apart, stopping at a column inked from above the
    // letters to below them (the selection's or a field's edge: no letter)
    if lost && t.x1 >= 0 {
        func column(_ x: Int) -> (Bool, Bool) {
            var any = false, all = true
            for y in max(0, t.y0 - 2)...min(bm.h - 1, t.y1 + 2) {
                let (r, g, bb) = bm.rgb(y * bm.w + x)
                let on = abs(luma(r, g, bb) - ml) >= 60
                if on && y >= t.y0 && y <= t.y1 { any = true }
                if !on { all = false }
            }
            return (any, all)
        }
        for dir in [-1, 1] {
            var x = dir < 0 ? t.x0 - 1 : t.x1 + 1, blank = 0
            while x >= b.x0 && x <= b.x1 {
                let (any, all) = column(x)
                if all { break }
                if any {
                    if dir < 0 { t.x0 = x } else { t.x1 = x }
                    blank = 0
                } else {
                    blank += 1
                    if blank > 2 { break }
                }
                x += dir
            }
        }
        // and up and down over rows of ink next to it (a "g"'s tail in the edge's outline), not across all of it
        for dir in [-1, 1] {
            var y = dir < 0 ? t.y0 - 1 : t.y1 + 1
            while y >= b.y0 && y <= b.y1 {
                var n = 0
                for x in t.x0...t.x1 {
                    let (r, g, bb) = bm.rgb(y * bm.w + x)
                    if abs(luma(r, g, bb) - ml) >= 60 { n += 1 }
                }
                if n == 0 || n == t.w { break }
                if dir < 0 { t.y0 = y } else { t.y1 = y }
                y += dir
            }
        }
    }
    if t.x1 >= 0 { word.box = t }
    var far = 0
    let tb = word.box
    for y in tb.y0...tb.y1 {
        for x in tb.x0...tb.x1 {
            let (r, g, bb) = bm.rgb(y * bm.w + x)
            far = max(far, abs(luma(r, g, bb) - ml))
        }
    }
    word.ink = far
}

// 12-13 (field test): thin upright strokes in large plain areas (a text area, a terminal), for the caret. It is an
// edge of the frame when it touches a rule (Mousepad's caret sits right under the menu bar's line), and OCR reads it
// as a letter ("lapple 12"), so neither the edges nor the words show it. A stroke: 8-48 px of pixels >= 100 in luma
// from the area's fill, 1-2 px wide, with nothing beside its two ends and nothing just above or below it. Each comes
// with the extent of the ink beside it (12 px either way, along its own rows, inside the area, so not the
// window's frame; -1 with none): Python tells a caret (alone, or reaching above and below the letters beside it)
// from a letter's stem (l, I, 1), which stops at the baseline or the x-height of its neighbours. 12-14 (live
// trial): the extent took 2 px above and below too, and a caret as tall as the line pitch met the descender of the
// line above ("ivory" over "eagle|") and was taken for a stem. 12-14 (review): the scan ran left to right and
// stopped at 40, and since the trial's looser test lets more stems through, 16 lines of prose filled it before a
// caret on the right was reached. Now every stroke is found (up to MAX_STROKES_SEEN), and the 40 sent are the
// caret-shaped ones first (alone, or reaching above and below the ink beside them), then the stems just right of
// one (Python's uncaret looks for a real l, I or 1 there), then the other stems in scan order.
// Out: [x, y, w, h, top, bottom], at most MAX_STROKES.
func strokes(_ bm: Bitmap, _ lab: Labels, _ rs: [Region]) -> [[Int]] {
    var out: [[Int]] = []
    for (k, r) in rs.enumerated() where r.area >= 150 * 60 && r.box.w >= 150 && r.box.h >= 60 {
        let mine = Int32(k + 1)
        let bg = luma(r.r / r.area, r.g / r.area, r.b / r.area)
        let b = r.box
        @inline(__always) func ink(_ x: Int, _ y: Int) -> Bool {
            if x < 0 || y < 0 || x >= bm.w || y >= bm.h { return false }
            let (rr, gg, bb) = bm.rgb(y * bm.w + x)
            return abs(luma(rr, gg, bb) - bg) >= 100
        }
        for x in max(2, b.x0)...b.x1 {
            var y = b.y0
            while y <= b.y1 {
                guard ink(x, y) else { y += 1; continue }
                var e = y
                while e + 1 <= b.y1 && ink(x, e + 1) { e += 1 }
                let t = y, bo = e
                y = e + 1
                let len = bo - t + 1
                if len < 8 || len > 48 || ink(x - 1, (t + bo) / 2) { continue }
                // 1 or 2 columns wide: the next column inked along most of it, then a clean one
                var xe = x
                if (t...bo).filter({ ink(x + 1, $0) }).count * 5 >= len * 4 { xe = x + 1 }
                // in this area: the pixel two to its left is the area's own (its fill, not an edge). 12-14 (live
                // trial): on its middle row only, a caret right after a letter ("eagle|") was never one, as that
                // pixel was the letter's ink; so on its top or bottom quarter row too, where letters seldom reach
                if ![(t + bo) / 2, t + len / 4, bo - len / 4].contains(where: { lab.labels[$0 * bm.w + x - 2] == mine }) {
                    continue
                }
                if (t...bo).contains(where: { ink(xe + 1, $0) && ink(x - 1, $0) }) { continue }
                let bare = !ink(x - 1, t) && !ink(xe + 1, t) && !ink(x - 1, bo) && !ink(xe + 1, bo)
                    && !(x...xe).contains(where: { ink($0, t - 1) || ink($0, bo + 1) })
                if !bare { continue }
                var top = Int.max, bottom = -1
                for xx in max(b.x0, x - 12)...min(b.x1, xe + 12) where xx < x - 1 || xx > xe + 1 {
                    for yy in max(b.y0, t)...min(b.y1, bo) where ink(xx, yy) {
                        top = min(top, yy); bottom = max(bottom, yy)
                    }
                }
                out.append([x, t, xe - x + 1, len, bottom < 0 ? -1 : top, bottom])
                if out.count >= MAX_STROKES_SEEN { return chooseStrokes(out) }
            }
        }
    }
    return chooseStrokes(out)
}

func chooseStrokes(_ all: [[Int]]) -> [[Int]] {
    if all.count <= MAX_STROKES { return all }
    let caretLike = { (s: [Int]) -> Bool in s[4] < 0 || (s[4] > s[1] && s[5] < s[1] + s[3] - 1) }
    let carets = all.filter(caretLike)
    let beside = all.filter { st in
        !caretLike(st) && carets.contains { c in
            let end = c[0] + c[2] - 1
            return st[0] > end && Double(st[0]) <= Double(end) + 0.6 * Double(c[3])
                && st[1] < c[1] + c[3] && st[1] + st[3] > c[1]
        }
    }
    let rest = all.filter { st in !caretLike(st) && !beside.contains { $0 == st } }
    return Array((carets + beside + rest).prefix(MAX_STROKES))
}

// ---------------------------------------------------------------- frame difference

func difference(_ a: Bitmap, _ b: Bitmap) -> [String: Any] {
    if a.w != b.w || a.h != b.h { return ["resized": true, "frac": 1.0, "boxes": [], "shift": NSNull(),
                                                      "pane": NSNull(), "held": 0, "same": 0] }
    let w = a.w, h = a.h, cw = (w + 7) / 8, ch = (h + 7) / 8
    let n = cw * ch
    let cells = UnsafeMutablePointer<UInt8>.allocate(capacity: n); cells.initialize(repeating: 0, count: n)
    var cellBox = [Box](repeating: Box(), count: n)
    var cellCount = [Int](repeating: 0, count: n)
    var changed = 0
    let p = a.px, q = b.px
    for y in 0..<h {
        for x in 0..<w {
            let i = (y * w + x) * 4
            let d = abs(Int(p[i]) - Int(q[i])) + abs(Int(p[i + 1]) - Int(q[i + 1])) + abs(Int(p[i + 2]) - Int(q[i + 2]))
            if d > 30 {
                let c = (y >> 3) * cw + (x >> 3)
                cells[c] = 1
                cellBox[c].add(x, y)
                cellCount[c] += 1
                changed += 1
            }
        }
    }
    // 8-connected groups of changed cells, each box tightened to its changed pixels
    var group = [Int](repeating: -1, count: n)
    var boxes: [(Box, Int)] = []
    for start in 0..<n where cells[start] == 1 && group[start] < 0 {
        var stack = [start]
        group[start] = boxes.count
        var box = Box(), count = 0
        while let c = stack.popLast() {
            let cb = cellBox[c]
            box.add(cb.x0, cb.y0); box.add(cb.x1, cb.y1)
            count += cellCount[c]
            let cx = c % cw, cy = c / cw
            for dy in -1...1 {
                for dx in -1...1 {
                    let nx = cx + dx, ny = cy + dy
                    if nx < 0 || ny < 0 || nx >= cw || ny >= ch { continue }
                    let k = ny * cw + nx
                    if cells[k] == 1 && group[k] < 0 { group[k] = boxes.count; stack.append(k) }
                }
            }
        }
        boxes.append((box, count))
    }
    boxes.sort { $0.1 > $1.1 }
    let frac = Double(changed) / Double(w * h)
    // 12-13 (field test): Vision's registration always answers with some translation, also for a dialog that
    // opened over a window ("scrolled down 34px") or a theme that changed colour ("scrolled left 302px"), and it
    // answers 0 for a pane that scrolled inside a still window. So a shift is searched for and tested: the one
    // under which at least half of the changed edges (sampled) are found again where they came from.
    var shift: Any = NSNull(), pane: Any = NSNull()   // the box that moved
    var held = 0.0
    if let big = boxes.first?.0, big.w >= 48, big.h >= 48 {
        var tried: [(Int, Int)] = []
        if frac > 0.25 {
            let request = VNTranslationalImageRegistrationRequest(targetedCGImage: b.image, options: [:])
            let handler = VNImageRequestHandler(cgImage: a.image, options: [:])
            if (try? handler.perform([request])) != nil,
               let t = (request.results?.first as? VNImageTranslationAlignmentObservation)?.alignmentTransform {
                let dx = Int(t.tx.rounded()), dy = Int((-t.ty).rounded())
                tried += [(dx, dy), (-dx, -dy)]
            }
        }
        let found = bestShift(a, b, big, tried, search: true)
        held = found.2
        if held >= SHIFT_HELD {
            // the pane: the largest box and every other box of 48 px or more that the same move holds in (a list's
            // second column, apart from the first by more than a cell)
            var moved = big
            for (other, _) in boxes.dropFirst().prefix(16) where other.w >= 48 || other.h >= 48 {
                if bestShift(a, b, other, [(found.0, found.1)], search: false).2 >= SHIFT_HELD {
                    moved.add(other.x0, other.y0); moved.add(other.x1, other.y1)
                }
            }
            shift = [found.0, found.1]
            pane = [moved.x0, moved.y0, moved.w, moved.h]
        }
    }
    let same = sameEdges(a, b, cells, cw, ch)
    cells.deallocate()
    return ["resized": false, "frac": (frac * 10000).rounded() / 10000,
            "boxes": boxes.prefix(64).map { [$0.0.x0, $0.0.y0, $0.0.w, $0.0.h, $0.1] }, "shift": shift, "pane": pane,
            "held": (held * 1000).rounded() / 1000, "same": (same * 1000).rounded() / 1000]
}

let SHIFT_HELD = 0.5
let SHIFT_SAMPLES = 1200
let SHIFT_LEAST = 8   // 12-13: a border drawn twice 2 px apart "held" a 2 px move; no scroll moves less than half a line

@inline(__always) func near(_ p: UnsafeMutablePointer<UInt8>, _ i: Int, _ q: UnsafeMutablePointer<UInt8>, _ j: Int) -> Bool {
    abs(Int(p[i]) - Int(q[j])) + abs(Int(p[i + 1]) - Int(q[j + 1])) + abs(Int(p[i + 2]) - Int(q[j + 2])) <= 30
}

@inline(__always) func step(_ p: UnsafeMutablePointer<UInt8>, _ i: Int, _ j: Int) -> Bool {
    max(abs(Int(p[i]) - Int(p[j])), abs(Int(p[i + 1]) - Int(p[j + 1])), abs(Int(p[i + 2]) - Int(p[j + 2]))) > 24
}

// The view's move (dx, dy) inside the largest changed box, so that b(x, y) = a(x + dx, y + dy): dy > 0 is
// content come up from below (scrolled down). Tested on edges of b that changed, each as a pair of pixels across
// its step (a flat colour that happens to match elsewhere proves nothing; a step of two colours rarely does by
// chance), and only on edges across the move: a vertical move is tested on the steps between a pixel and the one
// below it, a sideways one on those to the right (12-13: a vertical line moved along itself matches itself, and
// a menu's sides "held" 48% of a 2 px move). The moves tried: the registration's answers (``extra``, on both
// kinds of edge unless the move is straight), then, with ``search``, every vertical and horizontal move of 8 px
// or more within the box. Returns the move under which the most samples are found again inside the box, as a
// share of ALL the samples of that kind (row by row, below): a share of only those that stay inside let a pane's
// border pushed down 37 px by a new tab bar (a few samples, all found) pass for a scroll; content that only came
// into view counts against a scroll.
func bestShift(_ a: Bitmap, _ b: Bitmap, _ box: Box, _ extra: [(Int, Int)], search: Bool) -> (Int, Int, Double) {
    let w = a.w, p = a.px, q = b.px
    var across: [[(Int, Int)]] = [[], []]   // [0]: steps to the right (for sideways moves), [1]: steps below
    for y in box.y0..<min(box.y1, a.h - 1) {
        for x in box.x0..<min(box.x1, w - 1) {
            let i = (y * w + x) * 4
            if near(p, i, q, i) { continue }
            if step(q, i, i + 4) { across[0].append((x, y)) }
            if step(q, i, i + w * 4) { across[1].append((x, y)) }
        }
    }
    for k in 0..<2 where across[k].count > SHIFT_SAMPLES {
        let every = Double(across[k].count) / Double(SHIFT_SAMPLES)
        across[k] = (0..<SHIFT_SAMPLES).map { across[k][Int(Double($0) * every)] }
    }
    // each row (for a vertical move; each column for a sideways one) weighs the same, however many samples it
    // has: 12-13, a long border that moved with a pane (a new tab bar pushed it down 37 px) is one row, not half
    // the samples, and the text in the pane that did not move outweighs it
    var weight: [[Double]] = [[], []]
    var lines = [0.0, 0.0]
    for k in 0..<2 {
        var count = [Int: Int]()
        for (x, y) in across[k] { count[k == 1 ? y : x, default: 0] += 1 }
        weight[k] = across[k].map { 1.0 / Double(count[k == 1 ? $0.1 : $0.0]!) }
        lines[k] = Double(count.count)
    }
    func share(_ dx: Int, _ dy: Int, _ k: Int) -> Double {
        let samples = across[k], n = k == 0 ? 1 : w
        if samples.count < 64 || lines[k] < 4 { return 0 }
        var found = 0.0
        for (s, (x, y)) in samples.enumerated() {
            let sx = x + dx, sy = y + dy
            if sx < box.x0 || sy < box.y0 || sx + (k == 0 ? 1 : 0) > box.x1 || sy + k > box.y1 { continue }
            let i = (y * w + x) * 4, j = (sy * w + sx) * 4
            if near(q, i, p, j) && near(q, i + n * 4, p, j + n * 4) { found += weight[k][s] }
        }
        return found / lines[k]
    }
    var best = (0, 0, 0.0)
    func consider(_ dx: Int, _ dy: Int, _ held: Double) {
        if held > best.2 { best = (dx, dy, held) }   // the first best: the registration's, then the nearest
    }
    for (dx, dy) in extra where abs(dx) + abs(dy) >= SHIFT_LEAST {
        consider(dx, dy, dx == 0 ? share(0, dy, 1) : dy == 0 ? share(dx, 0, 0) : min(share(dx, dy, 0), share(dx, dy, 1)))
    }
    if !search { return best }
    if box.h > SHIFT_LEAST + 8 {
        for d in SHIFT_LEAST..<(box.h - 8) { consider(0, d, share(0, d, 1)); consider(0, -d, share(0, -d, 1)) }
    }
    if box.w > SHIFT_LEAST + 8 {
        for d in SHIFT_LEAST..<(box.w - 8) { consider(d, 0, share(d, 0, 0)); consider(-d, 0, share(-d, 0, 0)) }
    }
    return best
}

// Over the changed 8x8 cells, the edge pixels (largest channel step to the right or below > 24) of a and of b:
// the share of them that are edges in both. A recolour (a light theme turned dark, a row highlighted) keeps its
// outlines and letters where they were (high); a new dialog or a scroll puts its edges elsewhere (low).
func sameEdges(_ a: Bitmap, _ b: Bitmap, _ cells: UnsafeMutablePointer<UInt8>, _ cw: Int, _ ch: Int) -> Double {
    let w = a.w, h = a.h
    @inline(__always) func edge(_ p: UnsafeMutablePointer<UInt8>, _ x: Int, _ y: Int) -> Bool {
        let i = (y * w + x) * 4
        if x + 1 < w {
            let j = i + 4
            if max(abs(Int(p[i]) - Int(p[j])), abs(Int(p[i + 1]) - Int(p[j + 1])), abs(Int(p[i + 2]) - Int(p[j + 2]))) > 24 { return true }
        }
        if y + 1 < h {
            let j = i + w * 4
            if max(abs(Int(p[i]) - Int(p[j])), abs(Int(p[i + 1]) - Int(p[j + 1])), abs(Int(p[i + 2]) - Int(p[j + 2]))) > 24 { return true }
        }
        return false
    }
    var both = 0, either = 0
    for cy in 0..<ch {
        for cx in 0..<cw where cells[cy * cw + cx] == 1 {
            for y in (cy * 8)..<min(h, cy * 8 + 8) {
                for x in (cx * 8)..<min(w, cx * 8 + 8) {
                    let ea = edge(a.px, x, y), eb = edge(b.px, x, y)
                    if ea || eb { either += 1 }
                    if ea && eb { both += 1 }
                }
            }
        }
    }
    return either > 0 ? Double(both) / Double(either) : 0
}

// ---------------------------------------------------------------- verbs

// ---------------------------------------------------------------- monospaced text (12-14, field test: terminals)

// A terminal, or a game drawn in characters, puts every character in a cell of one width (the pitch) on rows of
// one height, and one character is always the same picture there. OCR reads such text as prose: its language
// correction made "ls -la" "1s -la" and "notes.txt" "notes,txt", read "|" as "1" and "@" as "e", and dropped whole
// rows of a map ("|........|"). So the lines whose ink stands on a lattice of one pitch (checked on the pixels:
// the cells' edges fall in the gaps between letters, where a proportional font's do not) make a region; it is
// read a second time with en-US only and no language correction; and it is cut into its cells. Each cell's ink
// is a glyph: one class per picture, with a guess from the shapes of the monospaced fonts macOS ships. Python
// (eyes/mono.py) votes each class's character from every reading of every cell it stands in, so a letter OCR
// misread once is read right from the other places it stands, and a row OCR dropped is read from its cells.

struct InkModel { let bg: (Int, Int, Int); let cut: Int }

// the background (commonest colour) of a box and the cut-off for ink: 45% of the strong contrast found, at least 40
func inkModel(_ bm: Bitmap, _ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int) -> InkModel {
    var counts = [Int: Int]()
    let step = max(1, (x1 - x0 + 1) * (y1 - y0 + 1) / 40000)
    var i = 0
    for y in y0...y1 {
        for x in x0...x1 {
            i += 1
            if i % step != 0 { continue }
            let (r, g, b) = bm.rgb(y * bm.w + x)
            counts[(r >> 3) << 10 | (g >> 3) << 5 | (b >> 3), default: 0] += 1
        }
    }
    let mode = counts.max(by: { $0.value < $1.value })?.key ?? 0
    let bg = ((mode >> 10 & 31) * 8 + 4, (mode >> 5 & 31) * 8 + 4, (mode & 31) * 8 + 4)
    var far = [Int](repeating: 0, count: 256)
    for y in y0...y1 {
        for x in x0...x1 {
            let (r, g, b) = bm.rgb(y * bm.w + x)
            let d = max(abs(r - bg.0), abs(g - bg.1), abs(b - bg.2))   // 12-14 (review): no array made per pixel
            if d > 24 { far[min(255, d)] += 1 }
        }
    }
    let total = far.reduce(0, +)
    var seen = 0, strong = 0
    for d in stride(from: 255, through: 0, by: -1) {   // the 90th percentile of the ink's contrast
        seen += far[d]
        if seen * 10 >= total { strong = d; break }
    }
    return InkModel(bg: bg, cut: max(40, strong * 45 / 100))
}

@inline(__always) func isInk(_ bm: Bitmap, _ m: InkModel, _ x: Int, _ y: Int) -> Bool {
    let (r, g, b) = bm.rgb(y * bm.w + x)
    return max(abs(r - m.bg.0), abs(g - m.bg.1), abs(b - m.bg.2)) > m.cut
}

// columns of a box: how many ink pixels each holds
func columnInk(_ bm: Bitmap, _ m: InkModel, _ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int) -> [Int] {
    var hist = [Int](repeating: 0, count: x1 - x0 + 1)
    for y in y0...y1 { for x in x0...x1 where isInk(bm, m, x, y) { hist[x - x0] += 1 } }
    return hist
}

// the lattice (pitch, the x of one cell edge) whose edges cross the least ink, as a share of the mean column's:
// ~0-0.3 for monospaced text, which leaves a gap between cells; 0.6-1 for a proportional font
// (rows: `spread` adds a quarter of the ink just above and below, so the edges keep to the middle of the blank rows
// between lines; a pitch 2% short also finds blank rows, for a while, and drifts into the text over 20 rows)
func fitLattice(_ raw: [Int], _ start: Int, _ lo: Double, _ hi: Double, _ step: Double,
                spread: Bool = false, room: Bool = true, prior: Bool = false) -> (Double, Double, Double) {
    let n = raw.count
    let hist = !spread ? raw : (0..<n).map { raw[$0] * 4 + ($0 > 0 ? raw[$0 - 1] : 0) + ($0 + 1 < n ? raw[$0 + 1] : 0) }
    let mean = Double(hist.reduce(0, +)) / Double(max(1, n))
    if mean <= 0 || hi < lo { return (0, 0, 9) }
    // `room`: each phase is judged with its neighbours within half a pixel: the true pitch keeps to the gaps with
    // room to spare, a pitch a little off only at one lucky phase (the gaps narrow as it drifts). A line alone is
    // judged without (a bitmap font's gap is one pixel wide)
    var best = (0.0, 0.0, 9.0)
    var p = lo
    while p <= hi + 1e-9 {
        var rs: [Double] = []
        var phase = 0.0
        while phase < p {
            var sum = 0, k = 0
            var x = phase
            while x < Double(n) {
                sum += hist[Int(x)]; k += 1
                x += p
            }
            rs.append(k >= 2 ? Double(sum) / Double(k) / mean : 9)
            phase += 0.25
        }
        for i in rs.indices {
            var r = 0.0
            let w = room ? 2 : 0
            for d in -w...w { r += rs[(i + d + rs.count) % rs.count] }
            r /= Double(2 * w + 1)
            // `prior`: the middle of the range was measured (the span of the rows): ties go to it
            let cost = r + (prior ? 2 * abs(p - (lo + hi) / 2) / ((lo + hi) / 2) : 0)
            if cost < best.2 + (prior ? 2 * abs(best.0 - (lo + hi) / 2) / ((lo + hi) / 2) : 0) {
                best = (p, Double(start) + Double(i) * 0.25, r)
            }
        }
        p += step
    }
    return best
}

let MONO_CELLS = 24
struct MonoLine { var box: Box; var p: Double; var edge: Double; var r: Double; var model: InkModel; var chars: Int }

// a line of OCR as monospaced text: its words' widths per character give the pitch to try (a word of n characters
// is n cells less the bearings at its two ends), and the lattice must fit its ink
func monoLine(_ bm: Bitmap, _ line: Line) -> MonoLine? {
    let words = line.words.filter { $0.text.count >= 2 }
    let chars = words.reduce(0) { $0 + $1.text.count }
    if words.isEmpty || chars < 5 { return nil }
    var b = Box()
    for wd in line.words { b.add(wd.box.x0, wd.box.y0); b.add(wd.box.x1, wd.box.y1) }
    if b.h < 6 || b.w < 20 { return nil }
    let each = words.filter { $0.text.count >= 3 }.map { Double($0.box.w) / (Double($0.text.count) - 0.4) }
    guard !each.isEmpty else { return nil }
    let est = each.sorted()[each.count / 2]
    if est < 3.5 || est > 40 { return nil }
    let model = inkModel(bm, b.x0, b.y0, b.x1, b.y1)
    let hist = columnInk(bm, model, b.x0, b.y0, b.x1, b.y1)
    // 12-14 (review): coarse to fine, as 0.02 px steps over the whole +-15% cost 0.6-1.5 s on a frame of dense text.
    // The line's first ~16 cells are fitted in 0.1 px steps (over so few cells a pitch 0.05 px off drifts under a
    // pixel), then the whole line in 0.02 px steps within 0.12 px of that: the same pitches as before near the
    // answer, ~10x fewer in all. A line whose start fits no lattice is not cells.
    let lo = est * 0.85, hi = est * 1.15
    let coarse = fitLattice(Array(hist.prefix(max(120, Int(16 * est)))), b.x0, lo, hi, 0.1, room: false)
    if coarse.2 > 0.45 { return nil }
    let near = (max(0, ((coarse.0 - 0.12 - lo) / 0.02).rounded(.down)), ((coarse.0 + 0.12 - lo) / 0.02).rounded(.up))
    let fit = fitLattice(hist, b.x0, lo + near.0 * 0.02, min(hi, lo + near.1 * 0.02), 0.02, room: false)
    if fit.2 > 0.3 { return nil }
    let (share, cells) = centred(hist, b.x0, fit.0, fit.1)
    if share < 0.85 { return nil }
    return MonoLine(box: b, p: fit.0, edge: fit.1, r: fit.2, model: model, chars: cells)
}

// the share of a line's inked cells whose ink is one piece in the middle of the cell: a monospaced font centres
// every glyph in its cell (an "i" too); a proportional line that happens to leave the lattice's edges blank puts
// two narrow letters in one cell, or one off to a side (12-14: a menu's shortcuts "Shift+Ctrl+N" fitted a lattice)
// (`least`: the inked cells needed for a share at all)
func centred(_ hist: [Int], _ start: Int, _ p: Double, _ edge: Double, least: Int = 5) -> (Double, Int) {
    var good = 0, inked = 0
    var x = edge + 0.5 - ceil((edge + 0.5 - Double(start)) / p) * p
    while x < Double(start + hist.count) {
        let a = max(0, Int(x.rounded()) - start), b = min(hist.count, Int((x + p).rounded()) - start)
        x += p
        if a >= b { continue }
        let cols = (a..<b).filter { hist[$0] > 0 }
        guard let first = cols.first, let last = cols.last else { continue }
        inked += 1
        let middle = Double(first + last + 1) / 2 - Double(a + b) / 2
        if abs(middle) <= 0.2 * p && cols.count == last - first + 1 { good += 1 }
    }
    return (inked >= least ? Double(good) / Double(inked) : 0, inked)
}

struct Glyph { var mask: [UInt8]; var ink: Int; var n: Int; var box: Box }

// the reference glyphs: printable ASCII in monospaced fonts macOS ships, drawn large; each as its shape over its
// own ink box (5x7 shares) and where that box lies against the baseline (in cap heights) and the cell (in pitches)
struct RefGlyph { let ch: Character; let shape: [Double]; let top: Double; let bottom: Double; let width: Double }

let REF_FONTS = ["Menlo-Regular", "Monaco", "CourierNewPSMT", "AndaleMono", "PTMono-Regular"]
let GX = 5, GY = 7

func shapeOf(_ w: Int, _ h: Int, _ box: Box, _ on: (Int, Int) -> Bool) -> [Double] {
    var out = [Double](repeating: 0, count: GX * GY)
    for gy in 0..<GY {
        for gx in 0..<GX {
            var hit = 0
            for sy in 0..<3 {
                for sx in 0..<3 {
                    let x = box.x0 + Int((Double(gx) + (Double(sx) + 0.5) / 3) * Double(box.w) / Double(GX))
                    let y = box.y0 + Int((Double(gy) + (Double(sy) + 0.5) / 3) * Double(box.h) / Double(GY))
                    if on(min(box.x1, x), min(box.y1, y)) { hit += 1 }
                }
            }
            out[gy * GX + gx] = Double(hit) / 9
        }
    }
    return out
}

func referenceGlyphs() -> [RefGlyph] {
    var out: [RefGlyph] = []
    let side = 96, size: CGFloat = 48, base = 28
    let space = CGColorSpaceCreateDeviceGray()
    for name in REF_FONTS {
        let font = CTFontCreateWithName(name as CFString, size, nil)
        if (CTFontCopyPostScriptName(font) as String) != name { continue }   // not on this Mac
        let cap = Double(CTFontGetCapHeight(font))
        var advance = CGSize.zero
        var mGlyph: CGGlyph = 0
        var m: UniChar = 77
        CTFontGetGlyphsForCharacters(font, &m, &mGlyph, 1)
        CTFontGetAdvancesForGlyphs(font, .horizontal, &mGlyph, &advance, 1)
        for code in 33...126 {
            let ch = Character(UnicodeScalar(UInt8(code)))
            guard let ctx = CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: side,
                                      space: space, bitmapInfo: CGImageAlphaInfo.none.rawValue) else { continue }
            ctx.setFillColor(gray: 0, alpha: 1); ctx.fill(CGRect(x: 0, y: 0, width: side, height: side))
            ctx.setFillColor(gray: 1, alpha: 1)
            let text = NSAttributedString(string: String(ch), attributes: [
                NSAttributedString.Key(kCTFontAttributeName as String): font,
                NSAttributedString.Key(kCTForegroundColorFromContextAttributeName as String): true])
            let line = CTLineCreateWithAttributedString(text)
            ctx.textPosition = CGPoint(x: 16, y: base)
            CTLineDraw(line, ctx)
            guard let data = ctx.data?.assumingMemoryBound(to: UInt8.self) else { continue }
            // rows of the context's memory run top-down: the baseline is at row side - base
            var b = Box()
            for y in 0..<side { for x in 0..<side where data[y * side + x] > 127 { b.add(x, y) } }
            if b.x1 < 0 { continue }
            let bl = Double(side - base)
            out.append(RefGlyph(ch: ch, shape: shapeOf(side, side, b) { data[$1 * side + $0] > 127 },
                                top: (bl - Double(b.y0)) / cap, bottom: (bl - Double(b.y1 + 1)) / cap,
                                width: Double(b.w) / Double(advance.width)))
        }
    }
    return out
}

// the best references for a glyph: [[character, similarity]], the best first, one per character
func guesses(_ g: Glyph, _ cw: Int, _ base: Double, _ cap: Double, _ pitch: Double, _ refs: [RefGlyph]) -> [[Any]] {
    let shape = shapeOf(cw, 0, g.box) { g.mask[$1 * cw + $0] != 0 }
    let top = (base - Double(g.box.y0)) / cap, bottom = (base - Double(g.box.y1 + 1)) / cap
    let width = Double(g.box.w) / pitch
    var best = [Character: Double]()
    for r in refs {
        var d = 0.0
        for k in 0..<(GX * GY) { d += abs(shape[k] - r.shape[k]) }
        let sim = 1 - d / Double(GX * GY) - 0.35 * (abs(top - r.top) + abs(bottom - r.bottom)) - 0.25 * abs(width - r.width)
        if sim > best[r.ch] ?? -9 { best[r.ch] = sim }
    }
    return best.sorted { $0.value > $1.value }.prefix(5).map { [String($0.key), ($0.value * 1000).rounded() / 1000] }
}

struct MonoFit { var b: Box; let lines: Box; let p: Double; let edge: Double; let model: InkModel; let tall: Double }

// a region's column lattice refitted on all its lines' ink, and its box grown over the rows of cells OCR did not
// pass as lines (``grow``)
func monoFit(_ bm: Bitmap, _ group: [MonoLine]) -> MonoFit? {
    var b = Box()
    for l in group { b.add(l.box.x0, l.box.y0); b.add(l.box.x1, l.box.y1) }
    let model = group.max(by: { $0.chars < $1.chars })!.model
    let pitch0 = group.max(by: { $0.chars < $1.chars })!.p
    let hist = columnInk(bm, model, b.x0, b.y0, b.x1, b.y1)
    var fit = fitLattice(hist, b.x0, pitch0 * 0.98, pitch0 * 1.02, 0.005)
    if fit.2 > 0.5 { return nil }
    if abs(fit.0 - fit.0.rounded()) <= 0.03 {   // a terminal's cells are whole pixels: 5.99 drifts half a cell in 80
        fit = fitLattice(hist, b.x0, fit.0.rounded(), fit.0.rounded(), 1)
    }
    let tall = Double(group.map { $0.box.h }.sorted()[group.count / 2])
    let grown = grow(bm, b, model, fit.0, fit.1, Int(30 * tall))
    return MonoFit(b: grown, lines: b, p: fit.0, edge: fit.1, model: model, tall: tall)
}

// 12-14 (review): a map's rows come out of OCR as one garbled token, or not at all, so they never pass as lines of
// cells, and a region was only the lines that did: a map with no message line above it was left out, its "@" read
// as "c". So the box grows up and down from its lines, band by band of ink (rows between blank rows), while the
// rows stay on the region's background (a title bar, a pane's edge or a solid bar ends it), within the gap lines
// may be joined over (`reach`), and while each band's ink stands centred in the fitted cells. From the pixels, not
// from OCR: a row OCR dropped is still cut into its cells.
func grow(_ bm: Bitmap, _ b: Box, _ m: InkModel, _ p: Double, _ edge: Double, _ reach: Int) -> Box {
    var out = b
    let bg = [m.bg.0, m.bg.1, m.bg.2]
    for dir in [-1, 1] {
        var y = dir < 0 ? b.y0 - 1 : b.y1 + 1
        var band: (Int, Int)? = nil
        var far = dir < 0 ? b.y0 : b.y1   // the farthest row kept
        while true {
            let within = y >= 0 && y < bm.h && abs(y - (dir < 0 ? b.y0 : b.y1)) <= reach
            var ink = 0, plain = 0
            if within {
                for x in b.x0...b.x1 {
                    if isInk(bm, m, x, y) { ink += 1 } else if colourDiff(bm.rgb(y * bm.w + x), bg) <= 24 { plain += 1 }
                }
            }
            let open = within && ink * 2 < b.w && plain * 3 >= b.w   // the region's own background, a third or more
            if open && ink > 0 {
                band = band.map { (min($0.0, y), max($0.1, y)) } ?? (y, y)
            } else {
                if let (ya, yb) = band {
                    // a band is kept only when a blank row of the background closes it
                    let hist = columnInk(bm, m, b.x0, ya, b.x1, yb)
                    let (share, cells) = centred(hist, b.x0, p, edge, least: 1)
                    if !open || cells == 0 || share < 0.85 { break }
                    far = dir < 0 ? ya : yb
                    band = nil
                }
                if !open { break }
            }
            y += dir
        }
        if dir < 0 { out.y0 = far } else { out.y1 = far }
    }
    return out
}

// one region of monospaced lines: its lattice (``monoFit``), its rows, its cells as glyph classes
func monoRegion(_ bm: Bitmap, _ group: [MonoLine], _ f: MonoFit, _ refs: () -> [RefGlyph]) -> [String: Any]? {
    let b = f.b, model = f.model, fit = (f.p, f.edge)
    let p = fit.0
    // the edge found is the blank column between two cells: a cell starts just after it (a block cursor, a bold
    // letter's extra column, fill the cell up to the next blank), so half a pixel on, rounded
    var x0 = fit.1 + 0.5
    x0 -= ceil((x0 - Double(b.x0) - 0.5) / p) * p   // the first cell holds the leftmost ink
    let cols = Int(ceil((Double(b.x1 + 1) - x0) / p))
    // rows: the line pitch from where the bands of ink between blank rows start (a whole number of rows apart),
    // else from the lines' centres; its phase where the rows' edges cross the least ink. 12-14 (review): the pitch
    // from the lines that passed only: a grown row's band (a map's wall "----", ink in the middle of its cell)
    // starts nowhere near its cell's top; the phase from all the rows
    var rowInk = [Int](repeating: 0, count: b.h)
    for y in b.y0...b.y1 { for x in b.x0...b.x1 where isInk(bm, model, x, y) { rowInk[y - b.y0] += 1 } }
    let tall = f.tall
    var lh = tall * 1.3
    var starts: [Int] = []
    var y = f.lines.y0 - b.y0
    while y <= f.lines.y1 - b.y0 {
        if rowInk[y] > 0 {
            starts.append(y)
            while y <= f.lines.y1 - b.y0 && rowInk[y] > 0 { y += 1 }
        } else { y += 1 }
    }
    var marks = starts.map(Double.init)
    if marks.count < 3 {   // lines that touch: their centres
        marks = group.filter { Double($0.box.h) <= 1.5 * tall }.map { Double($0.box.y0 + $0.box.y1 + 1) / 2 }.sorted()
    }
    var steps: [Double] = []
    for k in 1..<max(1, marks.count) where marks[k] - marks[k - 1] > 0.6 * tall { steps.append(marks[k] - marks[k - 1]) }
    if !steps.isEmpty {   // most lines follow the one before: the median step is one row; the whole span refines it
        let one = steps.sorted()[steps.count / 2]
        let span = marks.last! - marks.first!
        lh = span / max(1, (span / one).rounded())
    }
    // 12-14 (review): a pitch from one step (two lines) is a guess within a pixel: grown rows may need it wider
    let room = steps.count >= 2 || b.h <= f.lines.h ? 0.02 : 0.04
    var rfit = fitLattice(rowInk, b.y0, lh * (1 - room), lh * (1 + room), 0.01, spread: true, prior: true)
    if rfit.0 > 0 && abs(rfit.0 - rfit.0.rounded()) <= 0.1 {   // whole pixels, as the columns
        rfit = fitLattice(rowInk, b.y0, rfit.0.rounded(), rfit.0.rounded(), 1, spread: true)
    }
    let L = rfit.0 > 0 ? rfit.0 : lh
    var y0 = rfit.0 > 0 ? rfit.1 + 0.5 : Double(b.y0) - 1
    y0 -= ceil((y0 - Double(b.y0) - 0.5) / L) * L
    let rows = Int(ceil((Double(b.y1 + 1) - y0) / L))
    if cols < 1 || rows < 1 || cols * rows > 8000 { return nil }
    let cw = Int(ceil(p)) + 1, ch = Int(ceil(L)) + 1
    // 12-14 (live trial): a cell takes ink only within the region's box (a pixel either side). The first cell is
    // put back one pitch to hold the leftmost ink, and there it took a window's frame and a text view's border
    // beside the text: one class on every row, read "|", so an editor's lines read "|hazel" ... "|yogurt" and
    // she typed the bars back into the file; and the first row of selected text took the light edge above the
    // selection. Ink outside the text's own columns and rows is never its characters
    let inkLo = b.x0 - 1, inkHi = b.x1 + 1, inkTop = b.y0, inkLow = b.y1
    var classes: [Glyph] = []
    var dense = false
    var exact = [[UInt8]: Int]()
    var grid: [[Int]] = []
    var rowsOut: [[String: Any]] = []
    for j in 0..<rows {
        let ya = max(0, Int((y0 + Double(j) * L).rounded())), yb = min(bm.h, Int((y0 + Double(j + 1) * L).rounded()))
        var line: [Int] = []
        var any = false
        for k in 0..<cols {
            let xa = max(0, Int((x0 + Double(k) * p).rounded())), xb = min(bm.w, Int((x0 + Double(k + 1) * p).rounded()))
            var mask = [UInt8](repeating: 0, count: cw * ch)
            var ink = 0
            var gb = Box()
            if ya < yb && xa < xb {
                for y in ya..<yb { for x in xa..<xb where x >= inkLo && x <= inkHi && y >= inkTop && y <= inkLow
                                                && isInk(bm, model, x, y) {
                    mask[(y - ya) * cw + (x - xa)] = 1; ink += 1; gb.add(x - xa, y - ya)
                } }
            }
            // blank: no ink, or only a sliver down one side (a neighbour's edge on a lattice of fractional pitch)
            if ink < 2 || (gb.w == 1 && (gb.x0 == 0 || gb.x1 == xb - xa - 1) && Double(ink) * 2 <= L) {
                line.append(0); continue
            }
            any = true
            if let id = exact[mask] { classes[id - 1].n += 1; line.append(id); continue }
            var found = 0
            for (i, c) in classes.enumerated() where !dense && abs(c.ink - ink) * 4 <= max(c.ink, ink) {
                var least = Int.max
                for dy in -1...1 { for dx in -1...1 {
                    var d = 0
                    for y in 0..<ch { for x in 0..<cw {
                        let sx = x + dx, sy = y + dy
                        let other: UInt8 = sx >= 0 && sy >= 0 && sx < cw && sy < ch ? c.mask[sy * cw + sx] : 0
                        if mask[y * cw + x] != other { d += 1 }
                    } }
                    least = min(least, d)
                } }
                if least <= max(1, max(c.ink, ink) / 10) { found = i + 1; break }
            }
            if found == 0 {
                // 12-14 (field test, dense terminals): past 160 shapes (rows on a fractional line pitch draw each
                // letter a few ways) the region is dense: a new picture is matched exactly only, as the fuzzy match
                // against every class would cost seconds, and the votes still read each exact picture (mono.py).
                // It was dropped, and a full terminal left to the first reading ("Is" for ls, "goc" for gcc).
                // Past 1500 it is no text: a picture that happened to fit
                if classes.count >= 160 { dense = true }
                if classes.count >= 1500 { return nil }
                classes.append(Glyph(mask: mask, ink: ink, n: 0, box: gb))
                found = classes.count
            }
            classes[found - 1].n += 1
            exact[mask] = found
            line.append(found)
        }
        grid.append(line)
        if any { rowsOut.append(["r": j, "y": ya, "h": yb - ya, "c": line]) }
    }
    if classes.isEmpty { return nil }
    // the baseline: the commonest bottom of the glyphs' ink; the cap height: from it to the highest tops of the
    // glyphs standing on it
    var bottoms = [Int: Int]()
    for c in classes { bottoms[c.box.y1 + 1, default: 0] += c.n }
    let base = Double(bottoms.max(by: { $0.value < $1.value })!.key)
    let tops = classes.filter { Double($0.box.y1 + 1) == base }.flatMap { c in [Int](repeating: c.box.y0, count: min(c.n, 50)) }.sorted()
    let cap = max(3, base - Double(tops.isEmpty ? 0 : tops[tops.count / 10]))
    let all = refs()
    var glyphs: [[String: Any]] = []
    for (i, c) in classes.enumerated() {
        let solid = c.ink * 10 >= Int(p * L) * 7   // a block cursor, or a character drawn inverted
        glyphs.append(["id": i + 1, "n": c.n, "b": [c.box.x0, c.box.y0, c.box.w, c.box.h], "solid": solid,
                       "t": solid ? [] : guesses(c, cw, base, cap, p, all)])
    }
    return ["x": b.x0, "y": b.y0, "w": b.w, "h": b.h, "p": (p * 1000).rounded() / 1000, "lh": (L * 1000).rounded() / 1000,
            "x0": (x0 * 100).rounded() / 100, "y0": (y0 * 100).rounded() / 100, "cols": cols, "rows": rowsOut,
            "base": base, "cap": cap, "bg": [model.bg.0, model.bg.1, model.bg.2], "glyphs": glyphs, "dense": dense]
}

// the monospaced regions of a frame: its lines that fit a lattice, joined when they share its pitch and its cell
// edges, their background and their columns (one terminal; two side by side stay two)
func monoRegions(_ bm: Bitmap, _ lines: [Line]) -> [[MonoLine]] {
    // 12-14 (review): each line fitted on its own thread (they only read the frame)
    var fitted = [MonoLine?](repeating: nil, count: lines.count)
    let lock = NSLock()
    DispatchQueue.concurrentPerform(iterations: lines.count) { i in
        let one = monoLine(bm, lines[i])
        lock.lock(); fitted[i] = one; lock.unlock()
    }
    let found = fitted.compactMap { $0 }
    var parent = Array(found.indices)
    func root(_ i: Int) -> Int { var i = i; while parent[i] != i { i = parent[i] }; return i }
    for i in found.indices {
        for j in found.indices where j > i {
            let a = found[i], b = found[j]
            let d = (a.edge - b.edge) / b.p
            let gap = max(a.box.y0, b.box.y0) - min(a.box.y1, b.box.y1)
            if abs(a.p - b.p) <= 0.03 * b.p && colourDiff(a.model.bg, [b.model.bg.0, b.model.bg.1, b.model.bg.2]) <= 40
                && abs(d - d.rounded()) <= 0.25 && min(a.box.x1, b.box.x1) > max(a.box.x0, b.box.x0)
                && Double(gap) <= 30 * Double(max(a.box.h, b.box.h)) {
                parent[root(j)] = root(i)
            }
        }
    }
    var groups = [Int: [MonoLine]]()
    for i in found.indices { groups[root(i), default: []].append(found[i]) }
    // a few short words fit a lattice by chance ("stone 10", "rose 12" in a proportional font; "+ Other
    // Locations"): a region needs 24 inked cells (a prompt alone in an empty terminal has 28)
    return groups.values.filter { $0.reduce(0) { $0 + $1.chars } >= MONO_CELLS }.sorted { $0[0].box.y0 < $1[0].box.y0 }
}

func linesJSON(_ lines: [Line]) -> [[String: Any]] {
    lines.map { line in
        ["t": line.text, "c": (line.confidence * 1000).rounded() / 1000, "f": line.frac,
         "words": line.words.map { wd in
             ["t": wd.text, "x": wd.box.x0, "y": wd.box.y0, "w": wd.box.w, "h": wd.box.h, "ink": wd.ink] as [String: Any] }]
    }
}

// every monospaced region (at most 4): the second reading of each runs on its own queue while its cells are cut
func monospaced(_ bm: Bitmap, _ lines: [Line], _ bs: [Blob]) -> [[String: Any]] {
    let groups = Array(monoRegions(bm, lines).prefix(4))
    if groups.isEmpty { return [] }
    let fits = groups.map { monoFit(bm, $0) }
    var second = [[Line]](repeating: [], count: groups.count)
    // 12-14 (review): one signal per region, so a region whose cells fail (a picture) is not waited for: its
    // reading was waited out and thrown away. 12-14 (field test): a dense terminal's cells no longer fail (past 160
    // shapes they are matched exactly), so it pays for its second reading (~0.5 s) and is read by its cells
    let read = groups.map { _ in DispatchSemaphore(value: 0) }, lock = NSLock()
    for (k, f) in fits.enumerated() {
        guard let f = f else { continue }
        let rect = padded(bm, f.b, 6)   // the grown box: the rows OCR dropped are read a second time too
        DispatchQueue.global(qos: .userInitiated).async {
            let lines = recognise(bm.image, ["en-US"], bm.w, bm.h, correct: false, at: rect)
            lock.lock(); second[k] = lines; lock.unlock()
            read[k].signal()
        }
    }
    var refs: [RefGlyph]? = nil
    let regions = groups.indices.map { k in fits[k].flatMap { f in monoRegion(bm, groups[k], f) {
        if refs == nil { refs = referenceGlyphs() }   // ~20 ms, only for a frame that has such a region
        return refs!
    } } }
    var out: [[String: Any]] = []
    for (k, region) in regions.enumerated() {
        guard var r = region else { continue }
        read[k].wait()
        lock.lock(); var lines = second[k]; lock.unlock()
        for i in lines.indices { for j in lines[i].words.indices { tighten(&lines[i].words[j], bm, bs) } }
        r["lines"] = linesJSON(lines)
        out.append(r)
    }
    return out
}

func option(_ args: [String], _ name: String) -> String? {
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    return args[i + 1]
}

func parse(_ args: [String]) {
    let t0 = msNow()
    let bm = load(args[0])
    let langs = (option(args, "--langs") ?? "en-US,zh-Hant").split(separator: ",").map(String.init)
    let printsMax = Int(option(args, "--prints") ?? "16") ?? 16
    var skip = Set<String>()
    if let path = option(args, "--skip"), let text = try? String(contentsOfFile: path, encoding: .utf8) {
        skip = Set(text.split(whereSeparator: \.isNewline).map { String($0).trimmingCharacters(in: .whitespaces) })
    }
    let tDecode = msNow()
    // OCR on its own queue, concurrently with the pixel stages and the prints
    var lines: [Line] = []
    var tOCR = 0.0
    let group = DispatchGroup()
    group.enter()
    DispatchQueue.global(qos: .userInitiated).async {
        let s = msNow()
        lines = recognise(bm.image, langs, bm.w, bm.h)
        tOCR = msNow() - s
        group.leave()
    }
    let threshold = edgeThreshold(bm, option(args, "--edge") ?? "auto")
    let e = edgeMap(bm, threshold)
    defer { e.deallocate() }
    let edgeLabels = components(e, bm.w, bm.h, edges: true)
    var bs = blobs(bm, edgeLabels)
    let flatLabels = components(e, bm.w, bm.h, edges: false)
    let rs = regions(bm, flatLabels)
    let ruleList = findRules(e, bm.w, bm.h)
    let closed = rects(ruleList)
    let thin = strokes(bm, flatLabels, rs)
    for k in bs.indices {
        let b = bs[k].box, y = (b.y0 + b.y1) / 2
        var x = b.x0 - 1
        while x >= 0 && x > b.x0 - 6 && flatLabels.labels[y * bm.w + x] == 0 { x -= 1 }
        bs[k].around = x >= 0 ? flatLabels.labels[y * bm.w + x] : 0
    }
    markText(&bs)
    let tPixels = msNow()

    // candidates: compact non-text blobs, colourful and square ones first; text inside one makes it a button
    // with a label, not a nameless thing
    var textCentres: [(Double, Double)] = []
    for b in bs where b.text { textCentres.append((Double(b.box.x0 + b.box.x1) / 2, Double(b.box.y0 + b.box.y1) / 2)) }
    var cands: [Int] = []
    for (k, b) in bs.enumerated() where !b.text {
        let bw = b.box.w, bh = b.box.h
        if bw < 6 || bh < 6 || bw > 120 || bh > 120 { continue }
        let aspect = Double(bw) / Double(bh)
        if aspect < 0.25 || aspect > 4 { continue }
        if textCentres.filter({ b.box.contains($0.0, $0.1) }).count >= 3 { continue }
        cands.append(k)
    }
    // prints for the likeliest icons first: colourful, then square (a lone word is wide), then large
    func squareness(_ k: Int) -> Double { abs(log(Double(bs[k].box.w) / Double(bs[k].box.h))) }
    cands.sort { a, b in
        let ca = bs[a].ch.0 > 60, cb = bs[b].ch.0 > 60
        if ca != cb { return ca }
        let sa = squareness(a) < 0.45, sb = squareness(b) < 0.45
        if sa != sb { return sa }
        return bs[a].box.w * bs[a].box.h > bs[b].box.w * bs[b].box.h
    }
    var candBoxes: [(String, Box)] = cands.prefix(MAX_CANDS).map { ("e", bs[$0].box) }
    // small bordered flats too (a window button whose outline joined its frame's): after the blobs
    let infos = rs.indices.filter { rs[$0].area >= 24 }.sorted { rs[$0].area > rs[$1].area }.prefix(MAX_FLATS)
        .map { ($0, flatInfo(bm, flatLabels, $0, rs[$0])) }
    for (_, info) in infos where candBoxes.count < MAX_CANDS {
        let b = info.box
        guard info.border != nil, info.width <= 2, b.w >= 6, b.h >= 6, b.w <= 60, b.h <= 60 else { continue }
        let aspect = Double(b.w) / Double(b.h)
        if aspect < 0.25 || aspect > 4 { continue }
        let cx = Double(b.x0 + b.x1 + 1) / 2, cy = Double(b.y0 + b.y1 + 1) / 2
        if candBoxes.contains(where: { $0.1.contains(cx, cy) && $0.1.w >= b.w }) { continue }
        candBoxes.append(("f", b))
    }
    var candOut: [[String: Any]] = []
    var printed = 0
    for (source, box) in candBoxes {
        let (dh, sd) = dhash(bm, box)
        var item: [String: Any] = ["src": source, "x": box.x0, "y": box.y0, "w": box.w, "h": box.h,
                                   "dh": dh, "sd": (sd * 10).rounded() / 10, "fp": NSNull()]
        item.merge(inkMask(bm, box)) { $1 }
        if printed < printsMax && !skip.contains(dh), let fp = featurePrint(bm, box) {
            item["fp"] = float16(fp)
            printed += 1
        }
        candOut.append(item)
    }
    let tPrints = msNow()
    group.wait()
    let tJoin = msNow()

    // words tightened to their ink; edge blobs that are a multi-character word's glyphs are not listed
    var wordBoxes: [(Box, Int)] = []
    for k in lines.indices {
        for j in lines[k].words.indices { tighten(&lines[k].words[j], bm, bs) }
        for wd in lines[k].words where wd.text.count > 1 { wordBoxes.append((wd.box, wd.box.h)) }
    }
    let lineOut = linesJSON(lines)
    // 12-14 (field test, terminals): monospaced regions, read a second time and cut into cells
    let tMono = msNow()
    let monoOut = option(args, "--mono") == "0" ? [] : monospaced(bm, lines, bs)
    let msMono = msNow() - tMono
    var edgeOut: [[String: Any]] = []
    for k in bs.indices.sorted(by: { bs[$0].box.w * bs[$0].box.h > bs[$1].box.w * bs[$1].box.h }) {
        let b = bs[k]
        if b.box.w < 3 && b.box.h < 3 { continue }
        let inWord = wordBoxes.contains { wb, hgt in
            b.box.x0 >= wb.x0 - 1 && b.box.x1 <= wb.x1 + 1 && b.box.y0 >= wb.y0 - 1 && b.box.y1 <= wb.y1 + 1
                && b.box.h <= hgt + 2
        }
        if inWord { continue }
        var item = b.box.json()
        item["px"] = b.px
        item["lo"] = [b.lo.1, b.lo.2, b.lo.3]
        item["hi"] = [b.hi.1, b.hi.2, b.hi.3]
        item["ch"] = b.ch.0
        item["cc"] = [b.ch.1, b.ch.2, b.ch.3]
        item["text"] = b.text
        if !b.text && b.box.w <= 160 && b.box.h <= 160 && edgeOut.count < MAX_EDGES {
            let (fr, pr, pc) = outlineFill(edgeLabels, bm.w, k, b.box)
            item["fr"] = fr; item["pr"] = pr; item["pc"] = pc
        }
        edgeOut.append(item)
    }
    var flatOut: [[String: Any]] = []
    for (index, info) in infos {
        let r = rs[index]
        var item = info.box.json()
        item["area"] = r.area
        item["fill"] = [r.r / r.area, r.g / r.area, r.b / r.area]
        item["fr"] = (Double(r.area) / Double(r.box.w * r.box.h) * 1000).rounded() / 1000
        item["border"] = info.border ?? NSNull()
        item["bw"] = info.width
        item["pr"] = info.rows
        item["pc"] = info.cols
        flatOut.append(item)
        if flatOut.count >= MAX_FLATS { break }
    }
    let ruleOut = ruleList.sorted { $0.len > $1.len }.prefix(MAX_RULES).map { r -> [String: Any] in
        r.horizontal ? ["o": "h", "x": r.start, "y": r.pos, "len": r.len, "t": r.thick]
                     : ["o": "v", "x": r.pos, "y": r.start, "len": r.len, "t": r.thick]
    }
    var out: [String: Any] = [
        "v": VERSION, "w": bm.w, "h": bm.h, "edge": threshold,
        "lines": lineOut, "edges": Array(edgeOut.prefix(MAX_EDGES)), "flats": flatOut,
        "rules": Array(ruleOut), "rects": closed.prefix(MAX_RECTS).map { $0.json() }, "cands": candOut, "strokes": thin,
        "mono": monoOut,
        "cut": edgeOut.count > MAX_EDGES || rs.filter({ $0.area >= 24 }).count > MAX_FLATS
            || ruleList.count > MAX_RULES || cands.count >= MAX_CANDS,
    ]
    var tDiff = msNow()
    if let prev = option(args, "--prev") {
        out["diff"] = difference(load(prev), bm)
    }
    tDiff = msNow() - tDiff
    let total = msNow() - t0
    out["ms"] = ["decode": Int(tDecode - t0), "pixels": Int(tPixels - tDecode), "prints": Int(tPrints - tPixels),
                 "ocr": Int(tOCR), "wait": Int(tJoin - tPrints), "mono": Int(msMono), "diff": Int(tDiff),
                 "total": Int(total)]
    emit(out)
}

func argBox(_ args: [String], _ at: Int) -> Box {
    guard args.count >= at + 4, let x = Int(args[at]), let y = Int(args[at + 1]), let w = Int(args[at + 2]),
          let h = Int(args[at + 3]), w > 0, h > 0 else { fail("a box is x y w h in pixels") }
    var b = Box()
    b.add(x, y); b.add(x + w - 1, y + h - 1)
    return b
}

func clamp(_ b: Box, _ bm: Bitmap) -> Box {
    var c = b
    c.x0 = max(0, c.x0); c.y0 = max(0, c.y0); c.x1 = min(bm.w - 1, c.x1); c.y1 = min(bm.h - 1, c.y1)
    if c.x1 < c.x0 || c.y1 < c.y0 { fail("the box is outside the image") }
    return c
}

func write(_ image: CGImage, _ out: String) {
    guard let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: out) as CFURL, "public.png" as CFString, 1, nil)
    else { fail("cannot write \(out)") }
    CGImageDestinationAddImage(dest, image, nil)
    if !CGImageDestinationFinalize(dest) { fail("cannot write \(out)") }
}

let args = Array(CommandLine.arguments.dropFirst())
guard let verb = args.first else { fail("usage: aether-eyes parse|diff|crop|dist ...") }
let rest = Array(args.dropFirst())
switch verb {
case "parse" where rest.count >= 1:
    parse(rest)
case "diff" where rest.count >= 2:
    let t0 = msNow()
    let d = difference(load(rest[0]), load(rest[1]))
    emit(["v": VERSION, "diff": d, "ms": ["total": Int(msNow() - t0)]])
case "crop" where rest.count >= 6:
    let bm = load(rest[0])
    let b = clamp(argBox(rest, 1), bm)
    let pad = Int(option(rest, "--pad") ?? "12") ?? 12, side = Int(option(rest, "--side") ?? "128") ?? 128
    guard let image = scaled(bm, padded(bm, b, pad), side: side, sharp: true) else { fail("cannot crop") }
    write(image, rest[5])
    emit(["png": rest[5], "w": image.width, "h": image.height])
case "dist" where rest.count >= 9:
    let bm = load(rest[0])
    guard let a = featurePrint(bm, clamp(argBox(rest, 1), bm)), let b = featurePrint(bm, clamp(argBox(rest, 5), bm))
    else { fail("no feature print") }
    var d: Float = 0
    do { try a.computeDistance(&d, to: b) } catch { fail("cannot compare: \(error)") }
    emit(["d": Double(d), "a": float16(a), "b": float16(b)])
case "print" where rest.count >= 5:
    // 12-13 (review): one box's dHash and print, for a picture a parse left unprinted (past --prints) that she
    // names or her sight is asked about: a word with no print could never be recognised again
    let bm = load(rest[0])
    let b = clamp(argBox(rest, 1), bm)
    let (dh, sd) = dhash(bm, b)
    guard let fp = featurePrint(bm, b) else { fail("no feature print") }
    emit(["v": VERSION, "dh": dh, "sd": (sd * 10).rounded() / 10, "fp": float16(fp)])
default:
    fail("usage: aether-eyes parse <png> [--prev <png>] | diff <a> <b> | crop <png> x y w h <out> | dist <png> x y w h x y w h | print <png> x y w h")
}
