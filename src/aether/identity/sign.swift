// aether-sign: Ed25519 keys and signatures with Apple's built-in CryptoKit (M14).
//
// One JSON request per stdin line, one JSON reply per stdout line:
//   {"op": "keygen"}                                  -> {"private": b64, "public": b64}
//   {"op": "public", "private": b64}                  -> {"public": b64}
//   {"op": "sign", "private": b64, "data": b64}       -> {"signature": b64}
//   {"op": "verify", "public": b64, "data": b64, "signature": b64} -> {"valid": bool}
//   {"op": "seal", "key": b64(32), "data": b64}    -> {"sealed": b64}   (ChaChaPoly, M19)
//   {"op": "open", "key": b64(32), "sealed": b64}  -> {"data": b64} or {"error": ...}
// Keys are raw 32-byte Curve25519 representations; nothing is stored here.

import CryptoKit
import Foundation

func b64(_ data: Data) -> String { data.base64EncodedString() }
func unb64(_ any: Any?) -> Data? { (any as? String).flatMap { Data(base64Encoded: $0) } }

print("{\"ready\":true}")
fflush(stdout)

while let line = readLine() {
    var reply: [String: Any] = [:]
    do {
        guard let request = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
              let op = request["op"] as? String else { throw NSError(domain: "aether", code: 1) }
        switch op {
        case "keygen":
            let key = Curve25519.Signing.PrivateKey()
            reply = ["private": b64(key.rawRepresentation), "public": b64(key.publicKey.rawRepresentation)]
        case "public":
            let key = try Curve25519.Signing.PrivateKey(rawRepresentation: unb64(request["private"]) ?? Data())
            reply = ["public": b64(key.publicKey.rawRepresentation)]
        case "sign":
            let key = try Curve25519.Signing.PrivateKey(rawRepresentation: unb64(request["private"]) ?? Data())
            reply = ["signature": b64(try key.signature(for: unb64(request["data"]) ?? Data()))]
        case "verify":
            let key = try Curve25519.Signing.PublicKey(rawRepresentation: unb64(request["public"]) ?? Data())
            reply = ["valid": key.isValidSignature(unb64(request["signature"]) ?? Data(),
                                                   for: unb64(request["data"]) ?? Data())]
        case "seal":
            let key = SymmetricKey(data: unb64(request["key"]) ?? Data())
            reply = ["sealed": b64(try ChaChaPoly.seal(unb64(request["data"]) ?? Data(), using: key).combined)]
        case "open":
            let key = SymmetricKey(data: unb64(request["key"]) ?? Data())
            let box = try ChaChaPoly.SealedBox(combined: unb64(request["sealed"]) ?? Data())
            reply = ["data": b64(try ChaChaPoly.open(box, using: key))]
        default:
            reply = ["error": "unknown op"]
        }
    } catch {
        reply = ["error": "bad request"]
    }
    print(String(data: try! JSONSerialization.data(withJSONObject: reply), encoding: .utf8)!)
    fflush(stdout)
}
