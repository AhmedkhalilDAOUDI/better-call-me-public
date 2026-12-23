# Better Call Me — public source edition

This is a sanitized source snapshot of the Linphone-focused development branch. It contains no private call endpoints or original Git history. The original personal installation remains separate.

Before running any real call, configure your own authorized SIP caller and recipient identities. The source uses non-routable `example.invalid` placeholders, including in the native helper and staging scripts. Never commit actual credentials or account addresses. The older experimental iOS/push/live relay sources are included on the `archive/ios-push-live` branch for reference; they have not been verified for live use.

## Original project documentation

# Better Call Me!

Call a locked iPhone and talk to an AI assistant over Linphone. The current implementation runs on a Mac with a private SIP caller, a separate iPhone SIP account, and a configurable speech/model pipeline. It does not need a paid Apple Developer account for the Linphone route.

## What works and what is experimental

- A private Telegram command can place a one-recipient Linphone call. iPhone lock-screen ringing and multi-turn spoken replies were verified on-device.
- The Mac call pilot supports on-device or optional ElevenLabs transcription, an NVIDIA-hosted model, and ElevenLabs-generated replies. Local transcription is the default. Only text goes to the model.
- Until-hang-up and speech-triggered interruption are built and tested locally; they have not yet been verified on a real iPhone call. This is a turn-based pilot with playback interruption, not a full streaming voice stack.
- The earlier SwiftUI CallKit app, APNs push server and OpenAI WebSocket relay were never verified on a device. They are kept on the `archive/ios-push-live` branch and are not part of this branch. The Windows/RTX port is not included.

## macOS quick start

1. Install the official Linphone app in your user Applications folder. Sign in to a separate caller account on the Mac and a recipient account on the iPhone. Keep only the caller enabled on the Mac.
2. Install Xcode and run `python3 setup_mac.py --caller YOUR_CALLER_USERNAME --recipient YOUR_IPHONE_USERNAME --build`. The private runtime is generated outside this checkout by default. It contains your local routing configuration; don't commit it. The build generates a local generic greeting.
3. For replies, configure an ElevenLabs TTS voice and NVIDIA model in your local Hermes Sonia profile. Keep keys in the profile’s local environment, not in source. The call pilot expects the existing Linphone SIP digest authentication and verifies that the configured caller is the only enabled account. Optional transcription credentials can be set separately with `SONIA_ELEVENLABS_STT_API_KEY`. Keep each key narrowly scoped and capped.
4. In the generated runtime, run `./transcribe-local --prepare en-US` for on-device English transcription. Run `python3 conversation.py --check` for a no-call check. Start one approved live call with `python3 conversation.py --live --provider-consent --reply-model lightning --until-hangup`. Add `--stt elevenlabs` only when the recipient explicitly agrees to send short speech clips to ElevenLabs. Shorter modes are available by omitting `--until-hangup` or using `--long`.

The optional `integrations/linphone/` example exposes an owner-only Telegram `/ringme` action for basic dialing. Install it into your local Hermes profile only after making a rendered copy of the caller script and verifying your configured direct-chat ID. That command does not enable terminal access or start a cloud voice session.

## Data and tests

Raw call audio is written to a private temporary directory and removed when the controller exits normally. No recordings or transcripts are committed. The locally transcribed text and recent in-call text go to the configured NVIDIA model; generated text goes to ElevenLabs for speech. If expressly enabled, ElevenLabs also receives short clips for transcription. Provider retention and credit policies apply. There is no automatic redial, recurring calling, or tools exposed to the conversational model.

Run `cd sip_voice && python3 -m unittest -v test_conversation test_barge` for offline tests. Linphone and its SDK are separate dependencies with their own licenses and are not redistributed here.

A failed reply uses the cached offline recovery line and waits for a fresh request rather than redialing or treating a failed reply as delivered.

### Conversation style and language
Each live call rotates through 64 curated opening combinations per language, rendered in the configured voice. Only an opening counter is saved locally, not prompts or call transcripts. English is the default; set `--language fr` for French or `--language ar` for Moroccan Darija. The explicit choice guides transcription and replies, rather than changing language based on background audio. The French/Darija paths are selectable but are not yet verified on an iPhone; Darija uses ElevenLabs transcription. If live speech synthesis fails in English, the app uses a cached opening. Other languages fail closed unless a matching local opening is available.

### RTX migration plan
Keep the proven Mac-to-iPhone SIP and voice path in place. Move one component at a time, starting with a text-only model endpoint on the RTX. Verify model quality and time-to-first-reply alongside the current hosted baseline, use an authenticated private link, and retain a rollback to the current model. This repository does not deploy or expose an RTX endpoint.

The [Mac-to-RTX adapter guide](config/rtx.md) explains the optional, local-only reply model path. The existing Mac call route stays unchanged until the private Windows endpoint passes preflight.

### Linphone-first migration

Sonia’s private text integration is under `integrations/linphone/hermes-linphone-private/`. It routes the enrolled owner’s messages to the existing Hermes profile rather than to a separate chatbot. Direct and group sessions are separate; Telegram history is not imported. Slash commands and action tools are disabled for this first rollout. No new server or externally listening API is required.

- `python3 integrations/linphone/stage_mac_chat.py` builds the SDK bridge using the already installed Mac app. With `--probe --owner <enrolled SIP address>` it tests registration without calling or texting. The optional `--text-test` responds only to one encrypted test phrase. Do not run these test modes against the live bridge using the same private data directory.
- To enable the Hermes plugin, supply the enrolled owner, the local profile’s distinct Linphone account, private SDK data/credential directory, and the installed Linphone CA bundle. The allowed-users list must contain only the enrolled owner. Keep account digests and the SDK databases out of Git. The DM pilot can opt in to a server-pinned encrypted one-to-one room; group chat always requires verified encryption, the configured room address, and precisely the other two enrolled members.
- In the generated voice runtime, `conversation.py --incoming --provider-consent --until-hangup` waits up to five minutes for one incoming call from the enrolled account; it does not dial. Local tests exercise the real SIP/media path and unknown-caller rejection. `conversation.py --serve-incoming --provider-consent` repeats that wait after each hangup until you stop it (Ctrl-C or SIGTERM). Nothing starts it at login, and it has not been verified on the iPhone.
- `conversation.py --interactive-briefing` plays one prepared, approved recording on a single outbound call and then answers follow-up questions in the same call. Each `--attempt-id` can dial only once; the outcome is recorded locally without audio or text. It has local tests only. See [the briefing acceptance notes](sip_voice/briefing-acceptance.md) for the full command and the on-device checks still to run.
- Group addressing and floor control have offline tests. A real group room, audio conference, and on-device notifications are separate acceptance tests. Keep Telegram available until direct and group functionality passes on the actual phone.

Run `python3 -B -m unittest discover -s sip_voice -p 'test_*.py'` and `python3 -B -m unittest discover -s integrations/linphone -p 'test_*.py'`.

### Sonia voice notes in Linphone

In Sonia’s encrypted direct chat, write `voice: say hello` (or ask explicitly for a voice note). Only that reply is spoken with the voice already set in Sonia’s ElevenLabs profile; ordinary messages remain text. Generated speech is capped at 32 seconds, transfer is restricted to the enrolled encrypted direct chat, and any local WAV is removed after the transfer attempt. A definite failure falls back to text. An unconfirmed upload is not resubmitted automatically. This does not add incoming voice-message transcription or switch live calls on.
