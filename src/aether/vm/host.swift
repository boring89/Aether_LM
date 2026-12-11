// aether-vm: run a Linux VM with macOS's Virtualization.framework (M8 VM).
//
//   aether-vm --disk disk.raw --efi efi.vars --socket /path/vm.sock [--cpus 2] [--memory-mb 2048] [--net]
//
// - The guest's virtio console is this process's stdin/stdout (used once, to provision).
// - The guest's vsock port 5000 is bridged to the Unix socket at --socket: every
//   connection there is a fresh connection to the guest agent.
// - Network only with --net (NAT, for provisioning). Without it the guest has
//   no network device at all: a closed world.
// - SIGTERM asks the guest to stop, then forces it after 20 s.
//
// Needs the com.apple.security.virtualization entitlement (ad-hoc signed by the
// Python side after compiling).

import Foundation
import Virtualization

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(("aether-vm: " + message + "\n").data(using: .utf8)!)
    exit(1)
}

func note(_ message: String) {
    FileHandle.standardError.write(("aether-vm: " + message + "\n").data(using: .utf8)!)
}

var options: [String: String] = [:]
var flags: Set<String> = []
var arguments = Array(CommandLine.arguments.dropFirst())
while !arguments.isEmpty {
    let key = arguments.removeFirst()
    if key == "--net" { flags.insert("net"); continue }
    guard key.hasPrefix("--"), !arguments.isEmpty else { fail("bad argument \(key)") }
    options[String(key.dropFirst(2))] = arguments.removeFirst()
}
guard let diskPath = options["disk"], let efiPath = options["efi"], let socketPath = options["socket"] else {
    fail("usage: aether-vm --disk disk.raw --efi efi.vars --socket vm.sock [--cpus N] [--memory-mb N] [--net]")
}

let config = VZVirtualMachineConfiguration()
config.cpuCount = Int(options["cpus"] ?? "2") ?? 2
config.memorySize = UInt64(Int(options["memory-mb"] ?? "2048") ?? 2048) * 1024 * 1024

let loader = VZEFIBootLoader()
let efiURL = URL(fileURLWithPath: efiPath)
do {
    loader.variableStore = FileManager.default.fileExists(atPath: efiPath)
        ? VZEFIVariableStore(url: efiURL)
        : try VZEFIVariableStore(creatingVariableStoreAt: efiURL)
} catch { fail("efi variable store: \(error)") }
config.bootLoader = loader
config.platform = VZGenericPlatformConfiguration()

do {
    // 12-11: with the default (automatic) caching, about one boot in three of a freshly cloned disk read zeros
    // and the guest kernel panicked ("undefined instruction", code 00000000). Cached reads, full syncs.
    let disk = try VZDiskImageStorageDeviceAttachment(url: URL(fileURLWithPath: diskPath), readOnly: false,
                                                      cachingMode: .cached, synchronizationMode: .full)
    config.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: disk)]
} catch { fail("disk: \(error)") }

let console = VZVirtioConsoleDeviceSerialPortConfiguration()
console.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: FileHandle.standardInput,
                                                       fileHandleForWriting: FileHandle.standardOutput)
config.serialPorts = [console]
config.socketDevices = [VZVirtioSocketDeviceConfiguration()]
config.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
config.memoryBalloonDevices = [VZVirtioTraditionalMemoryBalloonDeviceConfiguration()]
if flags.contains("net") {
    let network = VZVirtioNetworkDeviceConfiguration()
    network.attachment = VZNATNetworkDeviceAttachment()
    config.networkDevices = [network]
}

do { try config.validate() } catch { fail("invalid configuration: \(error)") }

let vm = VZVirtualMachine(configuration: config)

// --- vsock bridge: Unix socket on the host <-> guest port 5000 ---------------

func pump(_ from: Int32, _ to: Int32) {
    var buffer = [UInt8](repeating: 0, count: 65536)
    while true {
        let n = read(from, &buffer, buffer.count)
        if n <= 0 { break }
        var sent = 0
        while sent < n {
            let m = buffer.withUnsafeBufferPointer { write(to, $0.baseAddress! + sent, n - sent) }
            if m <= 0 { return }
            sent += m
        }
    }
    shutdown(to, SHUT_WR)
}

func listenUnix(_ path: String) -> Int32 {
    unlink(path)
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    var address = sockaddr_un()
    address.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(path.utf8)
    guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { fail("socket path too long") }
    withUnsafeMutableBytes(of: &address.sun_path) { raw in
        for (i, b) in bytes.enumerated() { raw[i] = b }
        raw[bytes.count] = 0
    }
    let size = socklen_t(MemoryLayout<sockaddr_un>.size)
    let bound = withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, size) } }
    guard bound == 0, listen(fd, 8) == 0 else { fail("cannot listen on \(path)") }
    chmod(path, 0o600)
    return fd
}

func serveBridge(_ listener: Int32) {
    Thread.detachNewThread {
        while true {
            let client = accept(listener, nil, nil)
            if client < 0 { continue }
            DispatchQueue.main.async {
                guard let device = vm.socketDevices.first as? VZVirtioSocketDevice else { close(client); return }
                device.connect(toPort: 5000) { result in
                    switch result {
                    case .success(let connection):
                        let guest = dup(connection.fileDescriptor)
                        Thread.detachNewThread { pump(client, guest); close(client) }
                        Thread.detachNewThread { pump(guest, client); close(guest) }
                        _ = connection  // keep alive until both pumps finished
                        DispatchQueue.global().asyncAfter(deadline: .now() + 3600) { _ = connection }
                    case .failure(let error):
                        let message = "{\"ok\":false,\"code\":\"AGENT_UNAVAILABLE\",\"message\":\"\(error.localizedDescription)\"}\n"
                        _ = message.withCString { write(client, $0, strlen($0)) }
                        close(client)
                    }
                }
            }
        }
    }
}

// --- lifecycle -----------------------------------------------------------------

class Delegate: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ virtualMachine: VZVirtualMachine) { note("guest stopped"); exit(0) }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        fail("guest stopped with error: \(error)")
    }
}
let delegate = Delegate()
vm.delegate = delegate

signal(SIGTERM, SIG_IGN)
let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
term.setEventHandler {
    if vm.canRequestStop { try? vm.requestStop() }
    DispatchQueue.main.asyncAfter(deadline: .now() + 20) {
        vm.stop { _ in exit(0) }
    }
}
term.resume()
signal(SIGPIPE, SIG_IGN)

// A parent that dies (killed, crashed) leaves this VM orphaned on its disk; a second VM on the same disk
// corrupts its filesystem. So when the parent is gone, shut the guest down as for SIGTERM.
let parent = getppid()
var orphaned = false
let watchParent = DispatchSource.makeTimerSource(queue: .main)
watchParent.schedule(deadline: .now() + 2, repeating: 2)
watchParent.setEventHandler {
    if !orphaned && getppid() != parent {
        orphaned = true
        note("parent \(parent) is gone; stopping the guest")
        if vm.canRequestStop { try? vm.requestStop() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 20) {
            vm.stop { _ in exit(0) }
        }
    }
}
watchParent.resume()

let listener = listenUnix(socketPath)
vm.start { result in
    switch result {
    case .success:
        note("guest started (network: \(flags.contains("net") ? "NAT" : "none"))")
        serveBridge(listener)
    case .failure(let error):
        fail("cannot start: \(error)")
    }
}
dispatchMain()
