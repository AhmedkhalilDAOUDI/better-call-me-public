# Sonia outbound playback acceptance

This patch does not redial, change provider settings, queue an outbound call, or
deploy a replacement listener. Test the patched checkout offline with:

    python3 -B -m unittest discover -s sip_voice -p 'test_briefing_playback.py'

Before any approved phone test, compile the patched greeting tool with the same
Linphone SDK as the private Mac runtime. Call only the enrolled iPhone account,
with the existing private credentials and a validated length-known PCM16 mono WAV
in Sonia's agreed voice. Use a synthetic demonstration with a recognizable
last phrase; do not use private briefing content merely to test transport. In
a normal call, answer and stay on the line until the final phrase is heard.
Require exit 0, line `Playback result=complete`, `eof=1`, duration consistent
with the source WAV, and confirmation that the final phrase was audible on the
iPhone. Mac EOF is not proof that remote audio was heard. For a separately
approved negative test, hang up before the final phrase; expect nonzero with a
terminal marker and partial elapsed duration, never completion.

The previous call started playing and then stopped after about 26.2 s of a
45.235 s asset. The previous helper returned 0 on playback start alone and did
not capture a terminal SIP reason. The observed partial run does not establish
who or what ended it. The new terminal marker includes local expected/elapsed
time, sampled position, EOF, and numeric SIP state/reason/code; it excludes
remote addresses, credentials, and response text.

## Distinguish the four outcomes

- Source check: the synthetic final phrase actually exists and is audible in
  the file before dialing. For the repeatable offline test, distinct energy
  at 440 Hz marks the start and 997 Hz marks the end.
- Sender check: require local EOF and the terminal record. The optional
  `Playback RTP` line is a sample of **local** audio counters from player start
  through EOF and the drain window; traffic might include silence or other
  packets. It cannot establish what the phone heard. Unavailable counters or
  a stream reset are reported separately, not misreported as zero.
- Receiver check: run the no-provider SDK regression
  `python3 -B -m unittest discover -s sip_voice -p test_briefing_rtp.py -v`
  on Mac with the installed Linphone app. It verifies the waveform captured
  by a second localhost SIP endpoint near both the beginning and the end.
  The paired early-hangup case must capture the first tone but not the final
  tone and must report a sender-observed termination without EOF. This is an
  integration test of the local media path, not proof of Internet delivery.
- Phone listening check: on the next separately approved iPhone test, hear
  the recognizable final phrase with the chosen output route and volume.
  Compare with the SDK evidence. EOF with an absent final phrase remains
  a failed acceptance test, not successful delivery.

## Test speaking over Sonia separately

In an approved **two-way** enrolled call, first let one complete example reach
the phone. For the second case, start talking while Sonia is audibly speaking
well before the end, and continue with a short unique phrase. Pass only if
her old audio stops before its known ending, the new phrase is understood
including the first word, and she answers it without mixing in the abandoned
reply. Record approximate onset-to-stop latency; compare with natural playback
without user speech and, separately, a background-audio/echo negative control.
Repeat twice if appropriate. Use ordinary speech and no private text when
verifying. The local VAD fixture checks overlap and preserved onset
(`test_barge.py`); ending a call and losing the final tone is a separate negative
transport control, not verification of actual barge-in.

## Stage without changing the deployed listener

Build/render the approved source into a **new private runtime** with the enrolled
single account and the fixed iPhone recipient, using setup_mac.py per the project
instructions. Use the same existing opt-in provider scopes, which this runner does
not need for local WAV playback. Do not pass an address or API key on the command
line. Run `python3 -B pilot.py --check-briefing /path/to/private.wav`; this loads
the SDK and validates bytes, but does not register, dial, or request TTS.

For one separately authorized real attempt, use
`python3 -B pilot.py --briefing /path/to/private.wav --attempt-id <stable-id> --approve-single-call`.
A current call or the persistent inbound supervisor owns the shared call lock:
the runner refuses without stopping the listener. If an outbound attempt is
ever explicitly arranged while inbound is enabled, deliberately coordinate a
short maintenance window to transfer that one identity, verify registration
after restoration, and never run a second listener concurrently. Don't suspend
production merely to stage or run offline tests.

The attempt marker is created and synced before any dial can start. It contains
only the outcome class; it does not contain credentials, audio, text, or recipient.
Reusing the stable ID cannot redial, including after process failure or an
uncertain outcome. Don't clear the marker or generate a new ID as a retry. The
runner can report only local EOF or failed/unconfirmed; remote listening never
becomes verified automatically.

Run `test_barge_rtp.py` for the separate real SDK localhost barge-in test.
It uses a scaled echo control and an independent synthetic speech surrogate:
only the latter may cut the original tail, capture its onset in the audio
returned for the next turn, and produce an audible synthetic next turn at the
receiver. It exercises the shared C transition and Python gate; no language model,
speech synthesis/transcription provider, or physical phone is involved.

## Optional interactive project update (no call by default)

The default one-way helper is unchanged. To stage the opt-in two-way mode in a
new **private** checkout runtime, prepare three owner-readable-only (mode 600)
files: the usual-voice update (mono 16 kHz PCM16 WAV, at most 110 seconds);
**one** short invitation recorded in the same chosen voice (at most 8 seconds,
for example “What would you like to do next?”); and a small approved UTF-8
summary containing only information okay to include in the selected reply
model's context. The runner concatenates the prepared audio and inserts a
300 ms gap. Check the language, actual final phrase, voice consistency and
absence of duplicate invitations by listening to the source beforehand. The
mode itself never generates or sends an opening to a provider.

On a separately approved future attempt only, in the build with the fixed
recipient:

    python3 -B conversation.py --interactive-briefing /private/update.wav \
      --invitation-wav /private/invitation.wav --briefing-context /private/summary.txt \
      --attempt-id APPROVED_STABLE_ID --approve-single-call --provider-consent

Use the same logical attempt ID as a one-way briefing for a given authorized
attempt: the shared durable reservation prevents cross-mode redial. The
persistent listener owns the same lock while waiting for incoming calls; do
not stop it to stage or test offline. A live outbound slot, if approved later,
must be coordinated so it doesn't contend with the inbound registration.
The interactive mode stays on the same call, waits without doing anything for
45 seconds of idle time by default (configurable 10–90 seconds), supports
barge-in, and caps the connected session at five minutes or 16 replies. It
never calls again automatically.

Local device transcription is default. With the default hosted reply model,
only the transcript, approved summary, and in-call dialogue context go to
the text provider after speech is detected. Only the generated reply text
goes to the configured TTS provider. Do not add `--stt elevenlabs` unless
sending the caller's audio excerpts to that provider was expressly approved.
The mode has no action tools. Treat caller suggestions as discussion, not
authority to make changes, send messages, publish, or deploy. No transcript
or recording is retained by the app; provider policies may differ.

Offline acceptance: `python3 -B -m unittest discover -s sip_voice -p 'test_*.py'`
includes mocked interactive controller/consent/idle/context and true localhost
RTP receiver tests for full playback and interruption. On the next approved
physical iPhone call: (1) hear the usual-voice final update phrase and exactly
one invitation; (2) pause a few seconds and confirm Sonia neither hangs up nor
talks unprompted; (3) ask a follow-up referring to a fact from the update,
hear a grounded reply on the same call and propose a change without having it
executed; (4) speak mid-reply, confirm old speech stops and the first words of
the new question are understood; (5) let silence end the call or hang up and
confirm no callback. Local EOF or a locally prepared reply is not proof that
it played on the iPhone speaker.
