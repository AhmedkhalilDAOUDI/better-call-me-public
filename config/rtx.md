# Mac → Windows reply-model adapter

## Plan

The Mac still owns Linphone, iPhone ringing, audio, transcription, the conversational style, and the existing voice. It can hand only the conversation text to a Windows-hosted OpenAI-compatible chat API. No audio, call credentials, or model weight files go through this adapter. The normal hosted reply path is unchanged; RTX mode does not fall back to it.

## Mac side (implemented)

- Calls in RTX mode require an endpoint bound to Mac loopback, default example `http://127.0.0.1:18880/v1`. The client rejects non-loopback addresses, ignores proxy variables, and does not follow redirects.
- Copy `config/rtx.env.example` into `~/.config/better-call-me/rtx.env` and set mode `600`. Configure the exact served model ID after it is checked on the Windows machine. If the serving application requires a key, save it here rather than in Git or shell history.
- There is no running tunnel or startup task until the Windows runtime is identified. An authenticated private tunnel is required. If Windows already has a verified SSH service and key-based access on a private LAN/overlay address, `python3 scripts/mac_rtx_tunnel.py --help` shows a foreground tunnel helper. Verify the Windows host key independently before starting. The helper binds only to 127.0.0.1 on the Mac and targets Windows loopback; it neither installs SSH nor modifies firewalls.
- In the generated Mac runtime, `python3 conversation.py --rtx-check` validates the exact model on `/v1/models` and sends a generic text probe to `/v1/chat/completions`. It never dials an iPhone. Then, only when requested, run `python3 conversation.py --live --provider-consent --stt local --reply-model rtx --until-hangup`. This preserves the configured speech voice; that synthesis remains external. Local transcription does not send raw speech to ElevenLabs.
- To roll back, use the pre-existing call model option rather than `--reply-model rtx`.

## Acceptance before making RTX the default

1. Identify the Windows app and the exact existing model; do not download another one by default.
2. Confirm the private API is listening only where expected and the Mac endpoint cannot reach a public host.
3. Verify a synthetic multi-turn reply, including retained context, and measure latency against the hosted baseline.
4. Place one iPhone smoke test through RTX mode, and verify at least two spoken replies. Test failure behavior without sending any private input to a cloud model.
