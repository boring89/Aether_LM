// aether-motion: the reflex layer for video (M35), macOS Vision over a sequence of frames.
//
//   aether-motion frames <frame1> <frame2> ...
//       -> {"frames": [{"labels": [{"label", "confidence"}], "change": d|null, "motion": m|null,
//                       "faces": n, "people": n}]}
//
// The frames are still images (PNG or JPEG) in time order, as ffmpeg extracts them. For each: the top
// five labels of Vision's image classifier (confidence >= 0.1); "change", the feature-print distance to
// the previous frame (large at a cut); "motion", the mean optical-flow magnitude between the previous
// frame and this one, divided by the image diagonal so it does not depend on resolution; and how many
// faces and people are in view. The first frame has no previous one: change and motion are null. A frame
// that cannot be read or analysed gets empty labels and nulls instead of stopping the run.
//
// Output is one JSON object on stdout; errors go to stderr with exit code 1. Nothing leaves the machine:
// Vision runs on-device.

import AppKit
import CoreImage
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

func loadImage(_ path: String) -> CGImage? {
    guard let image = NSImage(contentsOfFile: path) else { return nil }
    return image.cgImage(forProposedRect: nil, context: nil, hints: nil)
}

// optical flow is the slow part: it runs on a small copy, longer side FLOW_SIDE
let FLOW_SIDE = 192

func small(_ image: CGImage) -> CGImage? {
    let scale = min(1.0, Double(FLOW_SIDE) / Double(max(image.width, image.height)))
    let w = max(8, Int(Double(image.width) * scale)), h = max(8, Int(Double(image.height) * scale))
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    ctx.interpolationQuality = .medium
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    return ctx.makeImage()
}

// mean flow magnitude (pixels of the small copy) divided by the small copy's diagonal
func flow(from previous: CGImage, to current: CGImage) -> Double? {
    let request = VNGenerateOpticalFlowRequest(targetedCGImage: current, options: [:])
    request.computationAccuracy = .medium
    request.outputPixelFormat = kCVPixelFormatType_TwoComponent32Float
    let handler = VNImageRequestHandler(cgImage: previous, options: [:])
    do { try handler.perform([request]) } catch { return nil }
    guard let buffer = request.results?.first?.pixelBuffer else { return nil }
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    guard let base = CVPixelBufferGetBaseAddress(buffer) else { return nil }
    let w = CVPixelBufferGetWidth(buffer), h = CVPixelBufferGetHeight(buffer)
    let row = CVPixelBufferGetBytesPerRow(buffer)
    guard w > 0, h > 0 else { return nil }
    // the flow field may come back at another resolution than its input: scale to the input's pixels
    let sx = Double(previous.width) / Double(w), sy = Double(previous.height) / Double(h)
    var total = 0.0
    for y in 0..<h {
        let line = (base + y * row).bindMemory(to: Float.self, capacity: w * 2)
        for x in 0..<w {
            let dx = Double(line[x * 2]) * sx, dy = Double(line[x * 2 + 1]) * sy
            if dx.isFinite && dy.isFinite { total += (dx * dx + dy * dy).squareRoot() }
        }
    }
    let diagonal = (Double(previous.width * previous.width + previous.height * previous.height)).squareRoot()
    return total / Double(w * h) / diagonal
}

func frames(_ paths: [String]) {
    var out: [[String: Any]] = []
    var previousPrint: VNFeaturePrintObservation? = nil
    var previousSmall: CGImage? = nil
    for path in paths {
        var entry: [String: Any] = ["labels": [], "change": NSNull(), "motion": NSNull(), "faces": 0, "people": 0]
        guard let image = loadImage(path) else {
            previousPrint = nil; previousSmall = nil
            out.append(entry); continue
        }
        autoreleasepool {
            let classify = VNClassifyImageRequest()
            let print = VNGenerateImageFeaturePrintRequest()
            let faces = VNDetectFaceRectanglesRequest()
            let people = VNDetectHumanRectanglesRequest()
            let handler = VNImageRequestHandler(cgImage: image, options: [:])
            // one at a time, so one failing request does not take the others with it
            for request in [classify, print, faces, people] as [VNRequest] { try? handler.perform([request]) }
            entry["labels"] = Array((classify.results ?? []).sorted { $0.confidence > $1.confidence }.prefix(5)
                .filter { $0.confidence >= 0.1 }
                .map { ["label": $0.identifier, "confidence": Double($0.confidence)] as [String: Any] })
            entry["faces"] = (faces.results ?? []).count
            entry["people"] = (people.results ?? []).count
            let fp = print.results?.first
            if let fp = fp, let prev = previousPrint {
                var distance: Float = 0
                if (try? prev.computeDistance(&distance, to: fp)) != nil, distance.isFinite {
                    entry["change"] = Double(distance)
                }
            }
            previousPrint = fp
            let reduced = small(image)
            if let reduced = reduced, let prev = previousSmall,
               reduced.width == prev.width, reduced.height == prev.height,
               let m = flow(from: prev, to: reduced) {
                entry["motion"] = m
            }
            previousSmall = reduced
        }
        out.append(entry)
    }
    emit(["frames": out])
}

let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: aether-motion frames <frame> ...") }
switch args[1] {
case "frames":
    frames(Array(args.dropFirst(2)))
default:
    fail("unknown command \(args[1])")
}
