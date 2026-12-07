// aether-embed: sentence vectors from Apple's on-device NaturalLanguage models (M12).
//
// A long-running helper: one JSON request per stdin line, {"text": "..."},
// one JSON reply per stdout line, {"en": [512 floats] | null, "cjk": [512 floats] | null}.
//
// - "en": NLEmbedding.sentenceEmbedding(for: .english), built into macOS.
// - "cjk": NLContextualEmbedding for Chinese (its assets ship with macOS here),
//   mean-pooled over tokens. Used only when its assets are already on disk:
//   this helper never asks the system to download anything.
//
// Both vectors are L2-normalised. The two spaces are different: callers compare
// a query with a memory only within one space.

import Foundation
import NaturalLanguage

let english = NLEmbedding.sentenceEmbedding(for: .english)
let englishWords = NLEmbedding.wordEmbedding(for: .english)
var chinese: NLContextualEmbedding? = nil
if let model = NLContextualEmbedding(language: .traditionalChinese), model.hasAvailableAssets {
    do { try model.load(); chinese = model } catch { chinese = nil }
}

func normalised(_ v: [Double]) -> [Double] {
    let norm = sqrt(v.reduce(0) { $0 + $1 * $1 })
    return norm > 0 ? v.map { $0 / norm } : v
}

func englishVector(_ text: String) -> [Double]? {
    guard let e = english, let v = e.vector(for: text) else { return nil }
    return normalised(v)
}

func cjkVector(_ text: String) -> [Double]? {
    guard let model = chinese, text.unicodeScalars.contains(where: { $0.value >= 0x3400 && $0.value <= 0x9FFF }) else {
        return nil
    }
    guard let result = try? model.embeddingResult(for: text, language: .traditionalChinese) else { return nil }
    var sum = [Double](repeating: 0, count: model.dimension)
    var count = 0.0
    result.enumerateTokenVectors(in: text.startIndex..<text.endIndex) { vector, _ in
        for i in 0..<min(vector.count, sum.count) { sum[i] += vector[i] }
        count += 1
        return true
    }
    return count > 0 ? normalised(sum.map { $0 / count }) : nil
}

func round4(_ v: [Double]?) -> Any {
    guard let v = v else { return NSNull() }
    return v.map { (($0 * 10000).rounded()) / 10000 }
}

let ready: [String: Any] = ["ready": true, "en": english != nil, "cjk": chinese != nil]
print(String(data: try! JSONSerialization.data(withJSONObject: ready), encoding: .utf8)!)
fflush(stdout)

while let line = readLine() {
    var reply: [String: Any] = [:]
    if let data = line.data(using: .utf8),
       let request = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
       let words = request["neighbors"] as? [String] {
        // {"neighbors": ["boss", ...], "k": 6}: nearest English words, for query expansion
        let k = request["k"] as? Int ?? 6
        var out: [String: Any] = [:]
        for word in words.prefix(32) {
            let lowered = word.lowercased()
            out[lowered] = (englishWords?.neighbors(for: lowered, maximumCount: k) ?? []).map { [$0.0, $0.1] as [Any] }
        }
        reply["neighbors"] = out
    } else if let data = line.data(using: .utf8),
       let request = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
       let text = request["text"] as? String {
        let clipped = String(text.prefix(2000))
        reply["en"] = round4(englishVector(clipped))
        reply["cjk"] = round4(cjkVector(clipped))
    } else {
        reply["error"] = "bad request"
    }
    print(String(data: try! JSONSerialization.data(withJSONObject: reply), encoding: .utf8)!)
    fflush(stdout)
}
