# Hermes Calls for iPhone

Open `HermesCalls.xcodeproj` in Xcode. There are no third-party Swift packages. Use the `HermesCalls` scheme and an iOS 16+ Simulator or device:

```sh
xcodebuild -project HermesCalls.xcodeproj -scheme HermesCalls \
    -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
```

On a simulator, tap **Try incoming call (demo)**, **Answer**, and **End call**. This only tests the foreground interface, not APNs, CallKit's system UI, or the microphone.

For an iPhone, select your Apple Developer team in Signing & Capabilities and set a unique bundle ID that matches your server's APNs topic (append `.voip` for the push). Enable Push Notifications for its App ID with a development provisioning profile for the Debug build, production for distribution. Install and open on the iPhone at least once. Add the HTTPS server origin and device bearer in **Connection settings**. Wait for **Registered with Hermes**, then pre-grant microphone access. Signing/APNs credentials are not included in this repo.

When a valid VoIP push arrives, the app reports to CallKit before consulting the network. Answer using the system incoming-call UI. Native audio attempts to connect without any other tap once CallKit activates the microphone and the server authenticates the answer. A successful ring is not proof live audio is connected. If needed, choose **Use web audio next call** in the app before answering; that fallback requires opening the app and tapping Start. Test locked-screen audio on a signed physical iPhone. End from either system call UI or the app. For a physical test, confirm ring, answer, mic, replies, and hang-up on a signed iPhone. APNs normally cannot wake an app that the user force-quit; reopen it before testing.

The registration bearer lives in device-only Keychain and is sent only over HTTPS; the voice session uses a separate short-lived secret in the HTTPS page fragment. Native requests forbid redirects, and the embedded voice view grants microphone capture only to the matching origin and its main frame.
