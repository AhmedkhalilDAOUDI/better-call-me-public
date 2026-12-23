import SwiftUI
import CallKit
import PushKit
import AVFoundation
import WebKit
import UIKit
import Security

struct Connection {
    var endpoint: URL
    var bearer: String

    init(_ base: String, bearer: String) throws {
        guard let u = URLComponents(string: base), u.scheme?.lowercased() == "https",
              u.host != nil, u.user == nil, u.password == nil, u.query == nil, u.fragment == nil,
              u.path.isEmpty || u.path == "/", let url = u.url else { throw Failure.invalidEndpoint }
        guard !bearer.isEmpty else { throw Failure.missingBearer }
        self.endpoint = url
        self.bearer = bearer
    }

    func url(_ path: String) -> URL {
        var c = URLComponents(url: endpoint, resolvingAgainstBaseURL: false)!
        c.path = path
        return c.url!
    }

    func sameOrigin(_ other: URL) -> Bool {
        other.scheme?.lowercased() == "https" && other.host?.lowercased() == endpoint.host?.lowercased()
            && (other.port ?? 443) == (endpoint.port ?? 443) && other.user == nil && other.password == nil
    }

    struct Reply: Decodable { let id: UUID; let voice_token: String; let voice_url: String }

    func post(_ path: String, body: [String: String] = [:]) async throws -> Data {
        var request = URLRequest(url: url(path), timeoutInterval: 10)
        request.httpMethod = "POST"
        request.httpBody = try JSONEncoder().encode(body)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer " + bearer, forHTTPHeaderField: "Authorization")
        let (data, response) = try await URLSession(configuration: .ephemeral, delegate: NoRedirects(), delegateQueue: nil).data(for: request)
        guard let result = response as? HTTPURLResponse, (200..<300).contains(result.statusCode) else {
            throw Failure.http((response as? HTTPURLResponse)?.statusCode ?? 0)
        }
        return data
    }

    func openVoice(for id: UUID) async throws -> URL {
        let data = try await post("/v1/calls/\(id.uuidString.lowercased())/answer")
        let reply = try JSONDecoder().decode(Reply.self, from: data)
        guard reply.id == id, !reply.voice_token.isEmpty,
              let target = URL(string: reply.voice_url, relativeTo: endpoint)?.absoluteURL,
              sameOrigin(target), target.query == nil, target.fragment == nil,
              target.path.lowercased() == "/voice/\(id.uuidString.lowercased())",
              let fragment = reply.voice_token.addingPercentEncoding(withAllowedCharacters: .alphanumerics),
              var components = URLComponents(url: target, resolvingAgainstBaseURL: false) else { throw Failure.invalidVoice }
        components.percentEncodedFragment = "token=" + fragment
        guard let url = components.url else { throw Failure.invalidVoice }
        return url
    }
}

final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

enum Failure: LocalizedError {
    case invalidEndpoint, missingBearer, invalidVoice, keychain, http(Int)
    var errorDescription: String? {
        switch self {
        case .invalidEndpoint: return "Enter an HTTPS server origin, e.g. https://calls.example.com."
        case .missingBearer: return "Enter the device bearer supplied by your Hermes server."
        case .invalidVoice: return "The server returned an invalid or mismatched voice session."
        case .keychain: return "Couldn’t update the device bearer in Keychain."
        case .http(let code): return "Hermes server rejected the request (HTTP \(code))."
        }
    }
}

enum Secrets {
    static let key: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "hermes-calls",
        kSecAttrAccount as String: "device-bearer"
    ]
    static func read() -> String {
        var query = key
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let bytes = result as? Data else { return "" }
        return String(data: bytes, encoding: .utf8) ?? ""
    }
    static func write(_ value: String) throws {
        let bytes = Data(value.utf8)
        var status = SecItemUpdate(key as CFDictionary, [kSecValueData as String: bytes] as CFDictionary)
        if status == errSecItemNotFound {
            var item = key
            item[kSecValueData as String] = bytes
            item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            status = SecItemAdd(item as CFDictionary, nil)
        }
        if status != errSecSuccess { throw Failure.keychain }
    }
}

struct LiveCall: Identifiable { let id: UUID; let name: String; let url: URL? }

final class Calls: NSObject, ObservableObject, PKPushRegistryDelegate, CXProviderDelegate {
    @Published var status = "Set up your Hermes server to receive calls."
    @Published var live: LiveCall?
    @Published var sample: LiveCall?
    @Published var audioReady = false
    @Published var mic = AVAudioSession.sharedInstance().recordPermission

    private let provider: CXProvider = {
        let config = CXProviderConfiguration()
        config.maximumCallGroups = 1
        config.maximumCallsPerCallGroup = 1
        config.supportedHandleTypes = [.generic]
        return CXProvider(configuration: config)
    }()
    private let controller = CXCallController()
    private var registry: PKPushRegistry?
    private var pushToken: String?
    private var calls = [UUID: String]()
    private var connections = [UUID: Connection]()
    private var reported = [UUID: Date]()
    private var answered = Set<UUID>()
    private var registration: Task<Void, Never>?
    private var nativeVoice: NativeVoice?
    private var webCalls = Set<UUID>()

    func usesWeb(_ id: UUID) -> Bool { webCalls.contains(id) }

    private func startNativeIfReady() {
        guard audioReady, let live, let url = live.url,
              !usesWeb(live.id), nativeVoice == nil else { return }
        let id = live.id
        nativeVoice = NativeVoice(url: url, id: id) { [weak self] event in
            guard let self, self.live?.id == id else { return }
            switch event {
            case "connected": self.status = "Connected to Hermes."
            case "ended": self.finishNative(id, .remoteEnded, "Hermes ended the call.")
            case "interrupted": self.finishNative(id, .failed, "iOS interrupted the call audio.")
            default: self.finishNative(id, .failed, "Couldn’t connect native voice to Hermes.")
            }
        }
        guard let nativeVoice else {
            finishNative(id, .failed, "Hermes returned invalid voice connection details.")
            return
        }
        status = "Starting live audio…"
        nativeVoice.start()
    }

    private func finishNative(_ id: UUID, _ reason: CXCallEndedReason, _ message: String) {
        guard live?.id == id else { return }
        nativeVoice?.stop(); nativeVoice = nil
        live = nil; audioReady = false
        calls.removeValue(forKey: id)
        provider.reportCall(with: id, endedAt: Date(), reason: reason)
        notifyEnd(id)
        status = message
    }

    override init() {
        super.init()
        provider.setDelegate(self, queue: .main)
        #if !targetEnvironment(simulator)
        let registry = PKPushRegistry(queue: .main)
        registry.delegate = self
        registry.desiredPushTypes = [.voIP]
        self.registry = registry
        #endif
    }

    func connection() throws -> Connection { try Connection(UserDefaults.standard.string(forKey: "endpoint") ?? "", bearer: Secrets.read()) }

    func save(_ endpoint: String, _ bearer: String) throws {
        let target = try Connection(endpoint.trimmingCharacters(in: .whitespacesAndNewlines),
                                    bearer: bearer.trimmingCharacters(in: .whitespacesAndNewlines))
        try Secrets.write(target.bearer)
        UserDefaults.standard.set(target.endpoint.absoluteString, forKey: "endpoint")
        status = "Settings saved. Waiting for VoIP registration."
        register()
    }

    func requestMic() {
        AVAudioSession.sharedInstance().requestRecordPermission { allowed in
            DispatchQueue.main.async { self.mic = allowed ? .granted : .denied }
        }
    }

    func register() {
        registration?.cancel()
        #if targetEnvironment(simulator)
        status = "Simulator: foreground demo only. PushKit needs an iPhone."
        #else
        guard let pushToken else { return }
        guard let target = try? connection() else { status = "VoIP token ready. Configure the server to register this device."; return }
        let signingEnvironment = Bundle.main.object(forInfoDictionaryKey: "APNSEnvironment") as? String
        let environment = signingEnvironment == "production" ? "production" : "sandbox"
        registration = Task { @MainActor in
            do {
                _ = try await target.post("/v1/devices/register", body: ["token": pushToken, "environment": environment])
                if !Task.isCancelled { status = "Registered with Hermes." }
            } catch {
                if !Task.isCancelled { status = "Registration failed. \(error.localizedDescription)" }
            }
        }
        #endif
    }

    func pushRegistry(_ registry: PKPushRegistry, didUpdate pushCredentials: PKPushCredentials, for type: PKPushType) {
        guard type == .voIP else { return }
        pushToken = pushCredentials.token.map { String(format: "%02x", $0) }.joined()
        register()
    }

    func pushRegistry(_ registry: PKPushRegistry, didInvalidatePushTokenFor type: PKPushType) {
        registration?.cancel(); pushToken = nil; status = "VoIP registration expired."
    }

    func pushRegistry(_ registry: PKPushRegistry, didReceiveIncomingPushWith payload: PKPushPayload,
                      for type: PKPushType, completion: @escaping () -> Void) {
        guard type == .voIP else { completion(); return }
        let contents = payload.dictionaryPayload
        let parsedID = (contents["call_id"] as? String).flatMap(UUID.init(uuidString:))
        let id = parsedID ?? UUID()
        let now = Date()
        reported = reported.filter { now.timeIntervalSince($0.value) < 3_600 }
        guard reported[id] == nil else { completion(); return }
        reported[id] = now
        let name = String((contents["caller_name"] as? String ?? "Hermes").prefix(80))
        let update = CXCallUpdate()
        update.localizedCallerName = name
        update.remoteHandle = CXHandle(type: .generic, value: name)
        update.hasVideo = false
        if parsedID != nil { calls[id] = name }
        // Do not wait for network, settings, or audio before reporting a PushKit call.
        provider.reportNewIncomingCall(with: id, update: update) { error in
            DispatchQueue.main.async {
                if parsedID == nil && error == nil {
                    self.provider.reportCall(with: id, endedAt: Date(), reason: .failed)
                }
                if let error {
                    self.calls.removeValue(forKey: id)
                    self.reported.removeValue(forKey: id)
                    self.status = "Couldn’t show incoming call: \(error.localizedDescription)"
                }
                completion()
            }
        }
    }

    func providerDidReset(_ provider: CXProvider) {
        let snapshot = calls
        nativeVoice?.stop(); nativeVoice = nil
        live = nil; audioReady = false; calls.removeAll(); webCalls.removeAll()
        for id in snapshot.keys { notifyEnd(id) }
    }

    func provider(_ provider: CXProvider, perform action: CXAnswerCallAction) {
        let id = action.callUUID
        guard let name = calls[id], let target = try? connection(),
              AVAudioSession.sharedInstance().recordPermission == .granted else {
            status = "Open Hermes Calls, configure the server, and enable microphone access before answering."
            calls.removeValue(forKey: id)
            notifyEnd(id)
            action.fail()
            provider.reportCall(with: id, endedAt: Date(), reason: .failed)
            return
        }
        do { try AVAudioSession.sharedInstance().setCategory(.playAndRecord, mode: .voiceChat, options: [.allowBluetooth, .defaultToSpeaker]) }
        catch {
            status = "Couldn’t configure call audio."
            calls.removeValue(forKey: id)
            notifyEnd(id)
            action.fail()
            provider.reportCall(with: id, endedAt: Date(), reason: .failed)
            return
        }
        connections[id] = target
        action.fulfill()
        guard answered.insert(id).inserted else { return }
        if UserDefaults.standard.bool(forKey: "webVoiceFallback") { webCalls.insert(id) }
        status = "Connecting to Hermes…"
        live = LiveCall(id: id, name: name, url: nil)
        Task { @MainActor in
            do {
                let url = try await target.openVoice(for: id)
                guard calls[id] != nil else { return }
                live = LiveCall(id: id, name: name, url: url)
                if usesWeb(id) {
                    status = "Web voice selected. Open the app and tap Start for call audio."
                } else {
                    status = "Waiting for iOS call audio…"
                    startNativeIfReady()
                }
            } catch {
                guard calls.removeValue(forKey: id) != nil else { return }
                live = nil; audioReady = false
                status = "Couldn’t connect to Hermes. \(error.localizedDescription)"
                provider.reportCall(with: id, endedAt: Date(), reason: .failed)
                notifyEnd(id)
            }
        }
    }

    func provider(_ provider: CXProvider, perform action: CXEndCallAction) {
        let id = action.callUUID
        calls.removeValue(forKey: id)
        if live?.id == id {
            nativeVoice?.stop(); nativeVoice = nil
            live = nil; audioReady = false
        }
        action.fulfill()
        notifyEnd(id)
    }

    private func notifyEnd(_ id: UUID) {
        answered.remove(id)
        webCalls.remove(id)
        guard let target = connections.removeValue(forKey: id) ?? (try? connection()) else { return }
        Task { @MainActor in
            do { _ = try await target.post("/v1/calls/\(id.uuidString.lowercased())/end") }
            catch { status = "Call ended on this device. Hermes didn’t acknowledge hang-up." }
        }
    }

    func provider(_ provider: CXProvider, didActivate audioSession: AVAudioSession) {
        audioReady = true
        startNativeIfReady()
    }
    // Keep the voice page mounted through temporary audio interruptions: reloading
    // an already opened session would discard its connection and in-memory state.
    func provider(_ provider: CXProvider, didDeactivate audioSession: AVAudioSession) {
        if let live, !usesWeb(live.id), nativeVoice != nil {
            finishNative(live.id, .failed, "iOS deactivated the call audio.")
        } else if let live, usesWeb(live.id) {
            return
        } else {
            audioReady = false
        }
    }

    func hangUp(_ call: LiveCall) {
        if call.url == nil && calls[call.id] == nil { live = nil; audioReady = false; return }
        controller.request(CXTransaction(action: CXEndCallAction(call: call.id))) { error in
            if error != nil { DispatchQueue.main.async { self.status = "Couldn’t send the end-call action to iOS." } }
        }
    }
    func mock() { sample = LiveCall(id: UUID(), name: "Hermes (demo)", url: nil) }
    func answerSample() { live = sample; sample = nil; audioReady = true; status = "Demo only. No network or microphone used." }
}

/// CallKit owns AVAudioSession activation. This transport never activates it itself.
/// All socket and playback state is serialized on the main queue; the input tap
/// converts PCM inline and may enqueue only a fixed number of captured chunks.
final class NativeVoice {
    private let session: URLSession
    private let socket: URLSessionWebSocketTask
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let wire = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    private let playback = AVAudioFormat(standardFormatWithSampleRate: 24_000, channels: 1)!
    private let micSlots = DispatchSemaphore(value: 8)
    private let onEvent: (String) -> Void
    private var running = false
    private var tapInstalled = false
    private var closed = false
    private var timeout: DispatchWorkItem?
    private var interruption: NSObjectProtocol?
    private var playGeneration = 0
    private var playFrames = 0
    private let maxPlayFrames = 72_000

    init?(url: URL, id: UUID, onEvent: @escaping (String) -> Void) {
        guard var target = URLComponents(url: url, resolvingAgainstBaseURL: false),
              target.scheme == "https", let fragment = target.percentEncodedFragment,
              fragment.hasPrefix("token="), let bearer = fragment.dropFirst(6).removingPercentEncoding,
              !bearer.isEmpty, bearer.rangeOfCharacter(from: .controlCharacters) == nil else { return nil }
        target.scheme = "wss"
        target.path = "/v1/voice/\(id.uuidString.lowercased())/socket"
        target.fragment = nil
        target.query = nil
        guard let socketURL = target.url else { return nil }
        var request = URLRequest(url: socketURL)
        request.setValue("Bearer " + bearer, forHTTPHeaderField: "Authorization")
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        let transport = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        let socket = transport.webSocketTask(with: request)
        socket.maximumMessageSize = 256_000
        self.session = transport
        self.socket = socket
        self.onEvent = onEvent
    }

    func start() {
        interruption = NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification,
            object: nil, queue: .main) { [weak self] note in
            if note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.began.rawValue {
                self?.finish("interrupted")
            }
        }
        socket.resume()
        receive()
        let item = DispatchWorkItem { [weak self] in self?.finish("error") }
        timeout = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 15, execute: item)
    }

    private func startAudio() throws {
        guard !running else { return }
        let input = engine.inputNode
        // Enable the platform's voice processing (including echo cancellation).
        try input.setVoiceProcessingEnabled(true)
        let hardware = input.outputFormat(forBus: 0)
        guard hardware.sampleRate > 0, hardware.channelCount > 0,
              let converter = AVAudioConverter(from: hardware, to: wire) else { throw Failure.invalidVoice }
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: playback)
        let wire = self.wire
        let slots = micSlots
        input.installTap(onBus: 0, bufferSize: 960, format: hardware) { [weak self] buffer, _ in
            guard slots.wait(timeout: .now()) == .success else { return }
            let frames = AVAudioFrameCount(ceil(Double(buffer.frameLength) * wire.sampleRate / hardware.sampleRate) + 32)
            guard let converted = AVAudioPCMBuffer(pcmFormat: wire, frameCapacity: frames) else { slots.signal(); return }
            var supplied = false
            var error: NSError?
            let result = converter.convert(to: converted, error: &error) { _, status in
                if supplied { status.pointee = .noDataNow; return nil }
                supplied = true
                status.pointee = .haveData
                return buffer
            }
            guard result != .error, converted.frameLength > 0,
                  let pcm = converted.int16ChannelData?[0] else { slots.signal(); return }
            let bytes = Data(bytes: pcm, count: Int(converted.frameLength) * MemoryLayout<Int16>.size)
            DispatchQueue.main.async { [weak self] in
                guard let self, self.running, !self.closed else { slots.signal(); return }
                self.socket.send(.data(bytes)) { [weak self] error in
                    slots.signal()
                    if error != nil { DispatchQueue.main.async { self?.finish("error") } }
                }
            }
        }
        tapInstalled = true
        engine.prepare()
        try engine.start()
        player.play()
        running = true
    }

    private func receive() {
        socket.receive { [weak self] result in
            DispatchQueue.main.async {
                guard let self, !self.closed else { return }
                switch result {
                case .failure: self.finish("error")
                case .success(.data(let data)): self.enqueuePlayback(data)
                case .success(.string(let msg)): self.control(msg)
                @unknown default: self.finish("error")
                }
                if !self.closed { self.receive() }
            }
        }
    }

    private func control(_ message: String) {
        struct Event: Decodable { let type: String }
        guard let event = try? JSONDecoder().decode(Event.self, from: Data(message.utf8)) else { return }
        switch event.type {
        case "ready":
            timeout?.cancel()
            do { try startAudio(); onEvent("connected") }
            catch { finish("error") }
        case "clear": clearPlayback()
        case "ended", "error": finish(event.type)
        default: break
        }
    }

    private func enqueuePlayback(_ bytes: Data) {
        let count = bytes.count / 2
        guard running, !bytes.isEmpty, bytes.count % 2 == 0, count <= maxPlayFrames else { return }
        if playFrames + count > maxPlayFrames { clearPlayback() }
        guard let buffer = AVAudioPCMBuffer(pcmFormat: playback, frameCapacity: AVAudioFrameCount(count)),
              let dst = buffer.floatChannelData?[0] else { return }
        buffer.frameLength = AVAudioFrameCount(count)
        bytes.withUnsafeBytes { (src: UnsafeRawBufferPointer) in
            for i in 0..<count {
                let word = UInt16(src[i * 2]) | (UInt16(src[i * 2 + 1]) << 8)
                dst[i] = Float(Int16(bitPattern: word)) / 32_768
            }
        }
        let generation = playGeneration
        playFrames += count
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            DispatchQueue.main.async {
                guard let self, self.playGeneration == generation else { return }
                self.playFrames = max(0, self.playFrames - count)
            }
        }
    }

    private func clearPlayback() {
        playGeneration += 1
        playFrames = 0
        guard running else { return }
        player.stop()
        player.play()
    }

    private func finish(_ reason: String) {
        guard !closed else { return }
        stop()
        onEvent(reason)
    }

    func stop() {
        guard !closed else { return }
        closed = true
        timeout?.cancel()
        if let interruption { NotificationCenter.default.removeObserver(interruption) }
        if tapInstalled { engine.inputNode.removeTap(onBus: 0); tapInstalled = false }
        if running { player.stop() }
        running = false
        playGeneration += 1
        engine.stop()
        socket.cancel(with: .normalClosure, reason: nil)
        session.invalidateAndCancel()
    }
}

struct VoiceView: UIViewRepresentable {
    let url: URL
    let onEvent: (String) -> Void

    func makeCoordinator() -> Bridge { Bridge(url, onEvent) }
    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.allowsInlineMediaPlayback = true
        config.mediaTypesRequiringUserActionForPlayback = []
        config.userContentController.add(context.coordinator, name: "hermesCall")
        let w = WKWebView(frame: .zero, configuration: config)
        w.navigationDelegate = context.coordinator
        w.uiDelegate = context.coordinator
        w.load(URLRequest(url: url))
        return w
    }
    func updateUIView(_ uiView: WKWebView, context: Context) {}
    static func dismantleUIView(_ view: WKWebView, coordinator: Bridge) {
        view.stopLoading()
        view.configuration.userContentController.removeScriptMessageHandler(forName: "hermesCall")
        view.setMicrophoneCaptureState(.none, completionHandler: nil)
        view.loadHTMLString("", baseURL: nil)
    }

    final class Bridge: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        let url: URL
        let onEvent: (String) -> Void
        init(_ url: URL, _ onEvent: @escaping (String) -> Void) { self.url = url; self.onEvent = onEvent }

        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.name == "hermesCall", message.frameInfo.isMainFrame,
                  matches(message.frameInfo.securityOrigin),
                  let body = message.body as? [String: Any], let event = body["type"] as? String else { return }
            onEvent(event)
        }

        private func matches(_ origin: WKSecurityOrigin) -> Bool {
            origin.protocol == "https" && origin.host.lowercased() == url.host?.lowercased()
                && (origin.port == 0 ? 443 : origin.port) == (url.port ?? 443)
        }

        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            let u = action.request.url
            let allowed = action.targetFrame?.isMainFrame == true && u?.scheme == "https"
                && u?.host?.lowercased() == url.host?.lowercased() && (u?.port ?? 443) == (url.port ?? 443)
                && u?.path == url.path && u?.user == nil && u?.password == nil && u?.query == nil
            decisionHandler(allowed ? .allow : .cancel)
        }

        func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                     initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                     decisionHandler: @escaping (WKPermissionDecision) -> Void) {
            let allow = frame.isMainFrame && type == .microphone && matches(origin)
                && AVAudioSession.sharedInstance().recordPermission == .granted
            decisionHandler(allow ? .grant : .deny)
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            guard (error as NSError).code != NSURLErrorCancelled else { return }
            onEvent("load-failed")
        }
    }
}

struct Home: View {
    @ObservedObject var calls: Calls
    @AppStorage("endpoint") var endpoint = ""
    @AppStorage("webVoiceFallback") private var webVoiceFallback = false
    @State private var draftEndpoint = ""
    @State private var bearer = ""
    @State private var showingSettings = false
    @State private var settingsError: String?
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        NavigationStack {
            if let call = calls.live {
                VStack(spacing: 12) {
                    Text(call.name).font(.title2)
                    Text(calls.status).font(.footnote)
                    if let url = call.url, calls.audioReady, calls.usesWeb(call.id) {
                        VoiceView(url: url) { event in
                            switch event {
                            case "ready": calls.status = "Tap Start below to begin live voice."
                            case "connected": calls.status = "Connected to Hermes."
                            case "error": calls.status = "Voice session error. Details are shown below."
                            case "load-failed": calls.status = "Couldn’t load the voice page. Check the server connection."
                            case "ended": calls.hangUp(call)
                            default: break
                            }
                        }.id(call.id)
                    } else if call.url != nil, !calls.audioReady {
                        Text("Waiting for iOS to activate call audio.").font(.footnote)
                        Spacer()
                    } else { Spacer() }
                    Button("End call", role: .destructive) { calls.hangUp(call) }.buttonStyle(.borderedProminent)
                }.padding()
            } else {
                Form {
                    Section("Device") {
                        Text(calls.status)
                        Button("Connection settings") {
                            draftEndpoint = endpoint; bearer = ""; settingsError = nil; showingSettings = true
                        }
                        Button("Retry device registration") { calls.register() }
                    }
                    Section("Audio") {
                        Toggle("Use web audio next call", isOn: $webVoiceFallback)
                        Text("Native audio starts after you answer. Web audio requires opening the app and tapping Start.").font(.footnote)
                    }
                    Section("Microphone") {
                        if calls.mic == .denied {
                            Text("Microphone access is off. Enable it in Settings before answering.")
                            Button("Open iOS Settings") { if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) } }
                        } else if calls.mic == .undetermined {
                            Button("Enable microphone for calls") { calls.requestMic() }
                        } else { Text("Microphone access enabled.") }
                    }
                    #if targetEnvironment(simulator)
                    Section("Simulator") {
                        Button("Try incoming call (demo)") { calls.mock() }
                        Text("No push, server connection, or audio. Use an iPhone for a real call.").font(.footnote)
                    }
                    #endif
                }.navigationTitle("Hermes Calls")
            }
        }
        .sheet(isPresented: $showingSettings) {
            NavigationStack {
                Form {
                    TextField("https://calls.example.com", text: $draftEndpoint)
                        .textInputAutocapitalization(.never).autocorrectionDisabled().keyboardType(.URL)
                    SecureField("Device bearer", text: $bearer)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                    Text("Leave the bearer blank to keep the existing one for the same server. A new server requires its own bearer.").font(.footnote)
                    if let settingsError { Text(settingsError).foregroundStyle(.red) }
                }
                .navigationTitle("Connection")
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Cancel") { showingSettings = false } }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Save") {
                            do {
                                if bearer.isEmpty {
                                    guard let current = try? calls.connection(),
                                          let candidate = try? Connection(draftEndpoint.trimmingCharacters(in: .whitespacesAndNewlines), bearer: current.bearer),
                                          current.sameOrigin(candidate.endpoint) else { throw Failure.missingBearer }
                                    try calls.save(draftEndpoint, current.bearer)
                                } else { try calls.save(draftEndpoint, bearer) }
                                bearer = ""; showingSettings = false
                            } catch { settingsError = error.localizedDescription }
                        }
                    }
                }
            }
        }
        .sheet(item: $calls.sample) { call in
            VStack(spacing: 24) {
                Text(call.name).font(.title)
                Text("Simulated incoming call")
                Button("Answer") { calls.answerSample() }.buttonStyle(.borderedProminent)
                Button("Decline", role: .destructive) { calls.sample = nil }
            }.presentationDetents([.medium])
        }
        .onChange(of: scenePhase) { phase in
            if phase == .active { calls.mic = AVAudioSession.sharedInstance().recordPermission }
        }
    }
}

@main struct HermesCallsApp: App {
    @StateObject private var calls = Calls()
    var body: some Scene { WindowGroup { Home(calls: calls) } }
}
