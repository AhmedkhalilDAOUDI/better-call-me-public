import AVFoundation
import Foundation
import Speech

@main
struct TranscribeLocal {
    static func main() async {
        do {
            let flags = Array(CommandLine.arguments.dropFirst())
            guard let mode = flags.first, flags.count >= 2,
                  let locale = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: flags[1])) else {
                throw NSError(domain: "Unsupported on-device speech locale", code: 2)
            }
            let module = SpeechTranscriber(locale: locale, preset: .transcription)
            if let request = try await AssetInventory.assetInstallationRequest(supporting: [module]) {
                guard mode == "--prepare" else {
                    throw NSError(domain: "On-device speech model needs preparation", code: 3)
                }
                try await request.downloadAndInstall()
            }
            if mode == "--prepare" {
                print("On-device speech asset is ready.")
                return
            }
            guard mode == "--file", flags.count == 3 else {
                throw NSError(domain: "Invalid command", code: 1)
            }
            let audio = try AVAudioFile(forReading: URL(fileURLWithPath: flags[2]))
            let analyzer = SpeechAnalyzer(modules: [module])
            let collect = Task {
                var final: [String] = []
                for try await item in module.results where item.isFinal {
                    final.append(String(item.text.characters))
                }
                return final.joined(separator: " ")
            }
            try await analyzer.start(inputAudioFile: audio, finishAfterFile: true)
            let text = try await collect.value
            print(text)
        } catch {
            let ns = error as NSError
            FileHandle.standardError.write(Data("On-device speech failed (\(ns.domain) \(ns.code)).\n".utf8))
            exit(1)
        }
    }
}
