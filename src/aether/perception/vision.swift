// aether-vision: macOS Vision framework from the command line (M10).
//
//   aether-vision ocr <image> [lang,lang]   -> {"lines": [{"text", "confidence", "x", "y", "w", "h"}]}
//   aether-vision classify <image> [n]      -> {"labels": [{"label", "confidence"}]}
//   aether-vision render <textfile> <png> [width] [height] [fontsize]
//                                           -> draws monospaced text (and simple shapes) into a PNG
//   aether-vision look <image>              -> the reflex layer (M28), one pass: size, labels, where the
//                                              eye goes (attention and objects), a feature print for
//                                              familiar/new, faces, a quick read of any text, brightness
//   aether-vision crop <image> <png> x y w h [maxside]
//                                           -> a region (fractions, origin top-left), scaled down so
//                                              its longer side is at most maxside (default 768);
//                                              JPEG if <png> ends in .jpg, else PNG
//
// Coordinates are fractions of the image, origin top-left. Output is one JSON
// object on stdout; errors go to stderr with exit code 1. Nothing leaves the
// machine: Vision runs on-device.

import AppKit
import Foundation
import Vision

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

func emit(_ object: Any) {
    let data = try! JSONSerialization.data(withJSONObject: object, options: [])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

func loadImage(_ path: String) -> CGImage {
    guard let image = NSImage(contentsOfFile: path),
          let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        fail("cannot read image \(path)")
    }
    return cg
}

func ocr(_ path: String, languages: [String]) {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    request.recognitionLanguages = languages
    let handler = VNImageRequestHandler(cgImage: loadImage(path), options: [:])
    do { try handler.perform([request]) } catch { fail("ocr failed: \(error)") }
    var lines: [[String: Any]] = []
    for observation in request.results ?? [] {
        guard let best = observation.topCandidates(1).first else { continue }
        let box = observation.boundingBox  // origin bottom-left
        lines.append([
            "text": best.string,
            "confidence": Double(best.confidence),
            "x": Double(box.minX), "y": Double(1 - box.maxY),
            "w": Double(box.width), "h": Double(box.height),
        ])
    }
    emit(["lines": lines])
}

func classify(_ path: String, top: Int) {
    let request = VNClassifyImageRequest()
    let handler = VNImageRequestHandler(cgImage: loadImage(path), options: [:])
    do { try handler.perform([request]) } catch { fail("classify failed: \(error)") }
    let labels = (request.results ?? [])
        .sorted { $0.confidence > $1.confidence }
        .prefix(top)
        .map { ["label": $0.identifier, "confidence": Double($0.confidence)] as [String: Any] }
    emit(["labels": Array(labels)])
}

// Lines starting with "@circle x y r #rrggbb" or "@rect x y w h #rrggbb" draw shapes;
// every other line is text, drawn top to bottom. M28 adds, for drawings (pixels, origin top-left):
//   @bg #rrggbb                       the whole canvas
//   @line x1 y1 x2 y2 width #rrggbb
//   @ellipse x y rx ry #rrggbb         filled
//   @ring x y r width #rrggbb          a circle's outline
//   @poly x1 y1 x2 y2 x3 y3 ... #rrggbb filled polygon
//   @text x y size #rrggbb words...
func render(_ textPath: String, _ out: String, width: Int, height: Int, fontSize: CGFloat) {
    guard let text = try? String(contentsOfFile: textPath, encoding: .utf8) else { fail("cannot read \(textPath)") }
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    NSColor.white.setFill()
    NSRect(x: 0, y: 0, width: width, height: height).fill()
    let font = NSFont.monospacedSystemFont(ofSize: fontSize, weight: .regular)
    let attributes: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.black]
    let lineHeight = fontSize * 1.4
    var y = CGFloat(height) - lineHeight - 4
    let H = CGFloat(height)
    func color(_ token: String) -> NSColor {
        let value = Int(token.drop(while: { $0 == "#" }), radix: 16) ?? 0
        return NSColor(red: CGFloat((value >> 16) & 255) / 255, green: CGFloat((value >> 8) & 255) / 255,
                       blue: CGFloat(value & 255) / 255, alpha: 1)
    }
    for line in text.components(separatedBy: "\n") {
        let parts = line.split(separator: " ").map(String.init)
        if let head = parts.first, ["@bg", "@line", "@ellipse", "@ring", "@poly", "@text"].contains(head) {
            if head == "@text", parts.count >= 6, let x = Double(parts[1]), let ty = Double(parts[2]),
               let size = Double(parts[3]) {
                let words = parts[5...].joined(separator: " ")
                let attrs: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: CGFloat(size)),
                                                            .foregroundColor: color(parts[4])]
                (words as NSString).draw(at: NSPoint(x: CGFloat(x), y: H - CGFloat(ty) - CGFloat(size)),
                                         withAttributes: attrs)
                continue
            }
            guard let hex = parts.last, hex.hasPrefix("#") else { continue }
            let n = parts.dropFirst().dropLast().compactMap { Double($0) }.map { CGFloat($0) }
            let c = color(hex)
            switch head {
            case "@bg":
                c.setFill(); NSRect(x: 0, y: 0, width: width, height: height).fill()
            case "@line" where n.count >= 5:
                c.setStroke()
                let path = NSBezierPath()
                path.move(to: NSPoint(x: n[0], y: H - n[1])); path.line(to: NSPoint(x: n[2], y: H - n[3]))
                path.lineWidth = n[4]; path.lineCapStyle = .round; path.stroke()
            case "@ellipse" where n.count >= 4:
                c.setFill()
                NSBezierPath(ovalIn: NSRect(x: n[0] - n[2], y: H - n[1] - n[3], width: n[2] * 2, height: n[3] * 2)).fill()
            case "@ring" where n.count >= 4:
                c.setStroke()
                let path = NSBezierPath(ovalIn: NSRect(x: n[0] - n[2], y: H - n[1] - n[2], width: n[2] * 2, height: n[2] * 2))
                path.lineWidth = n[3]; path.stroke()
            case "@poly" where n.count >= 6:
                c.setFill()
                let path = NSBezierPath()
                path.move(to: NSPoint(x: n[0], y: H - n[1]))
                var i = 2
                while i + 1 < n.count { path.line(to: NSPoint(x: n[i], y: H - n[i + 1])); i += 2 }
                path.close(); path.fill()
            default:
                break
            }
            continue
        }
        if parts.first == "@circle" || parts.first == "@rect", parts.count >= 5 {
            let numbers = parts[1..<(parts.count - 1)].compactMap { Double($0) }.map { CGFloat($0) }
            let hex = parts.last!.dropFirst()
            let value = Int(hex, radix: 16) ?? 0
            NSColor(red: CGFloat((value >> 16) & 255) / 255, green: CGFloat((value >> 8) & 255) / 255,
                    blue: CGFloat(value & 255) / 255, alpha: 1).setFill()
            if parts[0] == "@circle", numbers.count >= 3 {
                NSBezierPath(ovalIn: NSRect(x: numbers[0] - numbers[2], y: CGFloat(height) - numbers[1] - numbers[2],
                                            width: numbers[2] * 2, height: numbers[2] * 2)).fill()
            } else if numbers.count >= 4 {
                NSRect(x: numbers[0], y: CGFloat(height) - numbers[1] - numbers[3], width: numbers[2],
                       height: numbers[3]).fill()
            }
            continue
        }
        (line as NSString).draw(at: NSPoint(x: 6, y: y), withAttributes: attributes)
        y -= lineHeight
    }
    NSGraphicsContext.restoreGraphicsState()
    guard let png = rep.representation(using: .png, properties: [:]) else { fail("cannot encode png") }
    do { try png.write(to: URL(fileURLWithPath: out)) } catch { fail("cannot write \(out): \(error)") }
    emit(["png": out, "width": width, "height": height])
}

func boxes(_ observations: [VNSaliencyImageObservation]?) -> [[String: Double]] {
    var out: [[String: Double]] = []
    for observation in observations ?? [] {
        for object in observation.salientObjects ?? [] {
            let b = object.boundingBox
            out.append(["x": Double(b.minX), "y": Double(1 - b.maxY), "w": Double(b.width), "h": Double(b.height),
                        "confidence": Double(object.confidence)])
        }
    }
    return out
}

func look(_ path: String) {
    let image = loadImage(path)
    let classify = VNClassifyImageRequest()
    let attention = VNGenerateAttentionBasedSaliencyImageRequest()
    let objects = VNGenerateObjectnessBasedSaliencyImageRequest()
    let print = VNGenerateImageFeaturePrintRequest()
    let faces = VNDetectFaceRectanglesRequest()
    let text = VNRecognizeTextRequest()
    text.recognitionLevel = .fast
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    do { try handler.perform([classify, attention, objects, print, faces, text]) } catch { fail("look failed: \(error)") }
    let labels = (classify.results ?? []).sorted { $0.confidence > $1.confidence }.prefix(8)
        .filter { $0.confidence >= 0.05 }
        .map { ["label": $0.identifier, "confidence": Double($0.confidence)] as [String: Any] }
    var vector: [Double] = []
    if let fp = print.results?.first, fp.elementType == .float {
        fp.data.withUnsafeBytes { raw in vector = raw.bindMemory(to: Float.self).map { Double($0) } }
    }
    let words = (text.results ?? []).compactMap { $0.topCandidates(1).first?.string }
    // brightness and colourfulness from a 16x16 thumbnail
    var bright = 0.0, colourful = 0.0
    let side = 16
    if let ctx = CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: side * 4,
                           space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) {
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: side, height: side))
        if let data = ctx.data {
            let px = data.bindMemory(to: UInt8.self, capacity: side * side * 4)
            for i in 0..<(side * side) {
                let r = Double(px[i * 4]), g = Double(px[i * 4 + 1]), b = Double(px[i * 4 + 2])
                bright += (r + g + b) / 3 / 255
                colourful += (max(r, g, b) - min(r, g, b)) / 255
            }
            bright /= Double(side * side); colourful /= Double(side * side)
        }
    }
    emit(["width": image.width, "height": image.height, "labels": Array(labels),
          "attention": boxes(attention.results), "objects": boxes(objects.results),
          "faces": (faces.results ?? []).count, "text": Array(words.prefix(20)),
          "featureprint": vector, "brightness": bright, "colourfulness": colourful])
}

func crop(_ path: String, _ out: String, x: Double, y: Double, w: Double, h: Double, maxSide: Int) {
    let image = loadImage(path)
    let W = Double(image.width), H = Double(image.height)
    let rect = CGRect(x: max(0, x) * W, y: max(0, y) * H, width: min(1, w) * W, height: min(1, h) * H).integral
    guard let part = image.cropping(to: rect) else { fail("cannot crop") }
    let scale = min(1.0, Double(maxSide) / Double(max(part.width, part.height)))
    let ow = max(1, Int(Double(part.width) * scale)), oh = max(1, Int(Double(part.height) * scale))
    guard let ctx = CGContext(data: nil, width: ow, height: oh, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { fail("no context") }
    ctx.interpolationQuality = .high
    ctx.draw(part, in: CGRect(x: 0, y: 0, width: ow, height: oh))
    guard let scaled = ctx.makeImage() else { fail("cannot scale") }
    let rep = NSBitmapImageRep(cgImage: scaled)
    let jpeg = out.lowercased().hasSuffix(".jpg") || out.lowercased().hasSuffix(".jpeg")
    guard let png = jpeg ? rep.representation(using: .jpeg, properties: [.compressionFactor: 0.82])
                         : rep.representation(using: .png, properties: [:]) else { fail("cannot encode image") }
    do { try png.write(to: URL(fileURLWithPath: out)) } catch { fail("cannot write \(out): \(error)") }
    emit(["png": out, "width": ow, "height": oh])
}

let args = CommandLine.arguments
guard args.count >= 3 else { fail("usage: aether-vision ocr|classify|render ...") }
switch args[1] {
case "ocr":
    let languages = args.count > 3 ? args[3].split(separator: ",").map(String.init) : ["zh-Hant", "zh-Hans", "en-US"]
    ocr(args[2], languages: languages)
case "classify":
    classify(args[2], top: args.count > 3 ? Int(args[3]) ?? 5 : 5)
case "render":
    guard args.count >= 4 else { fail("usage: aether-vision render <textfile> <png> [w] [h] [fontsize]") }
    render(args[2], args[3], width: args.count > 4 ? Int(args[4]) ?? 800 : 800,
           height: args.count > 5 ? Int(args[5]) ?? 400 : 400,
           fontSize: args.count > 6 ? CGFloat(Double(args[6]) ?? 14) : 14)
case "look":
    look(args[2])
case "crop":
    guard args.count >= 8, let x = Double(args[4]), let y = Double(args[5]), let w = Double(args[6]),
          let h = Double(args[7]) else { fail("usage: aether-vision crop <image> <png> x y w h [maxside]") }
    crop(args[2], args[3], x: x, y: y, w: w, h: h, maxSide: args.count > 8 ? Int(args[8]) ?? 768 : 768)
default:
    fail("unknown command \(args[1])")
}
