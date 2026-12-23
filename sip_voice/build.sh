#!/bin/sh
set -eu
cd "$(dirname "$0")"
fw="$HOME/Applications/Linphone.app/Contents/Frameworks"
test -d "$fw/linphone.framework"
for target in greeting duplex loopback chat_bridge; do
  /usr/bin/clang -std=c11 -Wall -Wextra -Werror -F"$fw" -Wl,-rpath,"$fw" -framework linphone -framework bctoolbox "$target.c" -o "$target"
done
/usr/bin/swiftc -parse-as-library TranscribeLocal.swift -o transcribe-local
if [ ! -f greeting.wav ]; then
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  /usr/bin/say -v Samantha -o "$tmp/greeting.aiff" 'Hello, I can hear you now.'
  /usr/bin/afconvert -f WAVE -d LEI16@16000 -c 1 "$tmp/greeting.aiff" greeting.wav
fi
./duplex --check
if [ ! -f recovery.wav ]; then
  recovery_tmp="$(mktemp -d)"
  trap 'rm -rf "$recovery_tmp"' EXIT
  /usr/bin/say -v Samantha -o "$recovery_tmp/recovery.aiff" 'My reply did not go through. Could you say that again?'
  /usr/bin/afconvert -f WAVE -d LEI16@16000 -c 1 "$recovery_tmp/recovery.aiff" recovery.wav
fi
