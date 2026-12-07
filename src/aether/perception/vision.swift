// aether-vision: macOS Vision framework from the command line (M10).
//
//   aether-vision ocr <image> [lang,lang]   -> {"lines": [{"text", "confidence", "x", "y", "w", "h"}]}
//   aether-vision classify <image> [n]      -> {"labels": [{"label", "confidence"}]}
//   aether-vision render <textfile> <png> [width] [height] [fontsize]
//                                           -> draws monospaced text (and simple shapes) into a PNG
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
// every other line is text, drawn top to bottom.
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
    for line in text.components(separatedBy: "\n") {
        let parts = line.split(separator: " ").map(String.init)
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
default:
    fail("unknown command \(args[1])")
}
