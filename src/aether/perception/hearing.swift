// aether-hearing: macOS's SoundAnalysis and AVFoundation from the command line (M31).
//
//   aether-hearing info <audio>              -> {"duration", "sample_rate", "channels", "frames"}
//   aether-hearing listen <audio>            -> the reflex layer for sound, one pass: what it sounds like
//                                               (labels averaged over the file), when (a timeline of the
//                                               top label per window, merged while it stays the same),
//                                               how loud over time, the peak, and a small label vector
//                                               for familiar/new
//   aether-hearing cut <audio> <out> <secs>  -> the first <secs> seconds as 16-bit PCM (.caf, .wav or
//                                               .aiff by the extension), so afconvert can encode it;
//                                               afconvert itself has a start offset but no length
//
// The classifier is Apple's built-in one (SNClassifierIdentifier.version1, about 300 sound classes:
// speech, music, instruments, birds, rain, engines...). It ships with the OS; nothing is downloaded and
// nothing leaves the machine. Output is one JSON object on stdout; errors go to stderr with exit code 1.
// Anything AVAudioFile can open works (WAV, AIFF, CAF, MP3, AAC/M4A, FLAC); Ogg Vorbis does not.

import AVFoundation
import Foundation
import SoundAnalysis

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

func emit(_ object: Any) {
    let data = try! JSONSerialization.data(withJSONObject: object, options: [])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

func open(_ path: String) -> AVAudioFile {
    do { return try AVAudioFile(forReading: URL(fileURLWithPath: path)) } catch { fail("cannot read audio \(path): \(error)") }
}

func r3(_ x: Double) -> Double { (x * 1000).rounded() / 1000 }

func info(_ path: String) {
    let file = open(path)
    let format = file.fileFormat
    emit(["duration": r3(Double(file.length) / format.sampleRate), "sample_rate": format.sampleRate,
          "channels": Int(format.channelCount), "frames": Int(file.length)])
}

// Collects every window's classification. SNAudioFileAnalyzer.analyze() is synchronous, so the
// observer is filled by the time it returns.
final class Collector: NSObject, SNResultsObserving {
    var windows: [(start: Double, end: Double, scores: [String: Double])] = []
    var failure: Error?

    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let result = result as? SNClassificationResult else { return }
        var scores: [String: Double] = [:]
        for c in result.classifications { scores[c.identifier] = c.confidence }
        let start = result.timeRange.start.seconds
        windows.append((start, start + result.timeRange.duration.seconds, scores))
    }

    func request(_ request: SNRequest, didFailWithError error: Error) { failure = error }
}

// RMS in `bins` equal slices of the file, and the peak sample, reading in blocks so long files stay cheap.
func loudness(_ file: AVAudioFile, bins: Int) -> ([Double], Double) {
    let total = Int(file.length)
    guard total > 0 else { return ([], 0) }
    let format = file.processingFormat  // deinterleaved float32
    let channels = Int(format.channelCount)
    let block: AVAudioFrameCount = 65536
    guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: block) else { return ([], 0) }
    var sums = [Double](repeating: 0, count: bins), counts = [Int](repeating: 0, count: bins)
    var peak = 0.0, position = 0
    file.framePosition = 0
    while position < total {
        do { try file.read(into: buffer, frameCount: block) } catch { break }
        let n = Int(buffer.frameLength)
        if n == 0 { break }
        guard let data = buffer.floatChannelData else { break }
        for i in 0..<n {
            var s = 0.0
            for c in 0..<channels { s += Double(data[c][i]) }
            s /= Double(channels)
            let bin = min(bins - 1, (position + i) * bins / total)
            sums[bin] += s * s
            counts[bin] += 1
            peak = max(peak, abs(s))
        }
        position += n
    }
    let rms = (0..<bins).map { counts[$0] > 0 ? r3(min(1, (sums[$0] / Double(counts[$0])).squareRoot())) : 0 }
    return (rms, r3(min(1, peak)))
}

func windowLength(_ duration: Double, _ constraint: SNTimeDurationConstraint) -> Double {
    var want = duration >= 1.0 ? 1.0 : max(0.5, duration)
    switch constraint {
    case .enumeratedDurations(let durations):
        let allowed = durations.map { $0.seconds }.sorted()
        want = allowed.last(where: { $0 <= want }) ?? allowed.first ?? want
    case .durationRange(let range):
        want = min(max(want, range.start.seconds), range.end.seconds)
    @unknown default:
        break
    }
    return want
}

func listen(_ path: String) {
    let url = URL(fileURLWithPath: path)
    let file = open(path)
    let duration = Double(file.length) / file.fileFormat.sampleRate
    let collector = Collector()
    do {
        let request = try SNClassifySoundRequest(classifierIdentifier: .version1)
        // ~1 s windows (the default is 3 s, which hears nothing in a short clip and blurs a timeline);
        // shorter still for clips under a second, within what the classifier accepts
        request.windowDuration = CMTime(seconds: windowLength(duration, request.windowDurationConstraint),
                                        preferredTimescale: 48000)
        request.overlapFactor = 0.5
        let analyzer = try SNAudioFileAnalyzer(url: url)
        try analyzer.add(request, withObserver: collector)
        analyzer.analyze()
    } catch { fail("listen failed: \(error)") }
    if let failure = collector.failure { fail("listen failed: \(failure)") }

    // average over all windows: the whole file's character, and the vector for familiar/new
    var mean: [String: Double] = [:]
    for w in collector.windows { for (k, v) in w.scores { mean[k, default: 0] += v } }
    let count = Double(max(1, collector.windows.count))
    for k in mean.keys { mean[k]! /= count }
    let ranked = mean.sorted { $0.value > $1.value }
    let labels = ranked.prefix(6).map { ["label": $0.key, "confidence": r3($0.value)] as [String: Any] }
    // The classifier scores each class on its own (they do not sum to 1), so an unsure window leaves
    // hundreds of classes at 0.01..0.05. Above 0.02 and at most the top 48 keeps the vector to a few
    // hundred bytes while holding everything that tells one sound from another.
    var vector: [String: Double] = [:]
    for (k, v) in ranked.prefix(48) where v > 0.02 { vector[k] = r3(v) }

    // the top label per window, merged while consecutive windows agree; when that still leaves more than
    // 20 runs, the same over groups of windows (their scores averaged), so the timeline covers the whole
    // file without gaps, just more coarsely
    var runs: [(start: Double, end: Double, label: String, sum: Double, n: Int)] = []
    var group = 1
    repeat {
        runs = []
        var i = 0
        let windows = collector.windows
        while i < windows.count {
            let slice = windows[i..<min(windows.count, i + group)]
            var scores: [String: Double] = [:]
            for w in slice { for (k, v) in w.scores { scores[k, default: 0] += v / Double(slice.count) } }
            i += group
            guard let best = scores.max(by: { $0.value < $1.value }) else { continue }
            let start = slice.first!.start, end = slice.last!.end
            if var last = runs.last, last.label == best.key {
                last.end = end; last.sum += best.value; last.n += 1
                runs[runs.count - 1] = last
            } else {
                // windows overlap by half: a new label starts where the last run hands over
                if !runs.isEmpty { runs[runs.count - 1].end = start }
                runs.append((start, end, best.key, best.value, 1))
            }
        }
        group += max(1, group / 2)
    } while runs.count > 20
    var timeline: [[String: Any]] = []
    for r in runs {
        timeline.append(["start": r3(r.start), "end": r3(min(r.end, max(duration, r.start))), "label": r.label,
                         "confidence": r3(r.sum / Double(r.n))])
    }
    let (rms, peak) = loudness(file, bins: 20)
    emit(["duration": r3(duration), "labels": Array(labels), "timeline": timeline, "loudness": rms, "peak": peak,
          "vector": vector, "windows": collector.windows.count])
}

func cut(_ path: String, _ out: String, seconds: Double) {
    let file = open(path)
    let format = file.processingFormat
    let frames = AVAudioFramePosition(min(Double(file.length), max(0, seconds) * format.sampleRate))
    let lower = out.lowercased()
    let settings: [String: Any] = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: format.sampleRate,
                                   AVNumberOfChannelsKey: format.channelCount, AVLinearPCMBitDepthKey: 16,
                                   AVLinearPCMIsFloatKey: false,
                                   AVLinearPCMIsBigEndianKey: lower.hasSuffix(".aiff") || lower.hasSuffix(".aif")]
    let target: AVAudioFile
    do {
        try? FileManager.default.removeItem(atPath: out)
        target = try AVAudioFile(forWriting: URL(fileURLWithPath: out), settings: settings,
                                 commonFormat: .pcmFormatFloat32, interleaved: false)
    } catch { fail("cannot write \(out): \(error)") }
    let block: AVAudioFrameCount = 65536
    guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: block) else { fail("no buffer") }
    var written: AVAudioFramePosition = 0
    while written < frames {
        let want = AVAudioFrameCount(min(AVAudioFramePosition(block), frames - written))
        do { try file.read(into: buffer, frameCount: want) } catch { break }
        if buffer.frameLength == 0 { break }
        do { try target.write(from: buffer) } catch { fail("cannot write \(out): \(error)") }
        written += AVAudioFramePosition(buffer.frameLength)
    }
    emit(["out": out, "duration": r3(Double(written) / format.sampleRate)])
}

let args = CommandLine.arguments
guard args.count >= 3 else { fail("usage: aether-hearing info|listen|cut <audio> ...") }
switch args[1] {
case "info":
    info(args[2])
case "listen":
    listen(args[2])
case "cut":
    guard args.count >= 5, let seconds = Double(args[4]) else { fail("usage: aether-hearing cut <audio> <out> <secs>") }
    cut(args[2], args[3], seconds: seconds)
default:
    fail("unknown command \(args[1])")
}
