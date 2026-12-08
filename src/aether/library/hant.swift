import Foundation
// reads NUL-separated texts on stdin, writes them in Traditional Chinese, NUL-separated
let input = FileHandle.standardInput.readDataToEndOfFile()
var out = Data()
for chunk in input.split(separator: 0, omittingEmptySubsequences: false) {
    let s = String(decoding: chunk, as: UTF8.self)
    let t = s.applyingTransform(StringTransform("Hans-Hant"), reverse: false) ?? s
    out.append(t.data(using: .utf8)!); out.append(0)
}
FileHandle.standardOutput.write(out)
