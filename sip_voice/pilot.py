"""Run the optional local speech pilot; never has access to a microphone."""
import argparse
import configparser
import fcntl
import io
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import time
import wave
from briefing_delivery import available_voice, finalize, reserve

ROOT = Path(__file__).resolve().parent
HOME = Path.home()
APP = HOME / "Applications/Linphone.app"
GUARD = ROOT / "sonia-linphone-call"
GREETING = ROOT / "greeting.wav"
CA = APP / "Contents/Resources/share/linphone/rootca.pem"

def config():
    local = configparser.ConfigParser(interpolation=None, strict=False)
    if not local.read(HOME / "Library/Preferences/linphone/linphonerc"):
        raise ValueError("Account unavailable")
    accounts = [s for s in local.sections() if s.startswith("auth_info_")
                and local.get(s, "username", fallback="").lower() == "caller"
                and local.get(s, "domain", fallback="").lower() == "sip.linphone.org"]
    if len(accounts) != 1:
        raise ValueError("Sonia’s existing Linphone authentication isn’t available")
    approved = ("username", "ha1", "realm", "domain", "algorithm", "available_algorithms")
    auth = {k: local[accounts[0]][k] for k in approved if k in local[accounts[0]]}
    if not auth.get("ha1") or auth.get("realm") != "sip.linphone.org":
        raise ValueError("No supported local digest credential for Sonia")
    out = configparser.ConfigParser(interpolation=None)
    out["sip"] = {"default_proxy": "0", "sip_port": "0", "sip_tcp_port": "0", "sip_tls_port": "-1"}
    link = "<sip:sip.linphone.org;transport=tls>"
    out["proxy_0"] = {"reg_proxy": link, "reg_route": link,
                      "reg_identity": "<sip:caller@example.invalid>",
                      "reg_sendregister": "1", "reg_expires": "180",
                      "publish": "0", "unregister_at_stop": "1",
                      "push_notification_allowed": "0", "remote_push_notification_allowed": "0"}
    out["auth_info_0"] = auth
    buf = io.StringIO()
    out.write(buf, space_around_delimiters=False)
    return buf.getvalue()

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser()
    m=p.add_mutually_exclusive_group(required=True)
    m.add_argument("--check",action="store_true")
    m.add_argument("--greet",action="store_true")
    m.add_argument("--check-briefing", type=Path)
    m.add_argument("--briefing", type=Path)
    p.add_argument("--attempt-id")
    p.add_argument("--approve-single-call", action="store_true")
    args=p.parse_args()
    if args.briefing and (not args.approve_single_call or not args.attempt_id):
        p.error("A single approved call and an attempt ID are required.")
    if not args.briefing and (args.approve_single_call or args.attempt_id):
        p.error("Call approval and attempt ID are for --briefing only.")
    try:
        guard = runpy.run_path(str(GUARD))
        guard["preflight"]()
        wav = args.briefing or args.check_briefing or GREETING
        is_briefing = args.briefing is not None or args.check_briefing is not None
        if is_briefing and (not wav.is_file() or wav.is_symlink() or wav.stat().st_mode & 0o077 or wav.stat().st_size > 12_000_000):
            raise ValueError("Use a private local PCM WAV file.")
        frozen = None
        if is_briefing:
            with wav.open("rb") as file:
                frozen = file.read(12_000_001)
            if len(frozen)>12_000_000:
                raise ValueError("Briefing WAV exceeds the permitted size.")
        with wave.open(io.BytesIO(frozen) if frozen is not None else str(wav), "rb") as a:
            if a.getnchannels()!=1 or a.getsampwidth()!=2 or a.getframerate()!=16000:
                raise ValueError("Expected mono PCM16 at 16 kHz.")
            if not 0 < a.getnframes() <= (120 if is_briefing else 8) * a.getframerate():
                raise ValueError("Invalid WAV length.")
            if len(a.readframes(a.getnframes()))!=2*a.getnframes():
                raise ValueError("Incomplete WAV data.")
        cfg = config()
        if args.check or args.check_briefing:
            subprocess.run([str(ROOT/"greeting"),"--check"],check=True,timeout=15,
                           stderr=subprocess.DEVNULL)
            print("Offline check passed. No SIP traffic, call, microphone or model access.")
            return
        with available_voice(guard["STATE"]):
            with guard["STATE"].open("a+",encoding="ascii") as marker:
                fcntl.flock(marker,fcntl.LOCK_EX)
                marker.seek(0)
                last=marker.read().strip()
                now=int(time.time())
                if last and (not last.isdigit() or now-int(last)<120):
                    p.exit(1,"A call was attempted in the last two minutes or the call guard needs attention.\n")
                entry = reserve(guard["STATE"], args.attempt_id) if args.briefing else None
                marker.seek(0)
                marker.truncate()
                marker.write(str(now))
                marker.flush()
                os.fsync(marker.fileno())
            with tempfile.TemporaryDirectory(prefix="sonia-sip-") as scratch:
                audio_path=Path(scratch)/"briefing.wav" if frozen is not None else wav
                if frozen is not None:
                    audio_path.write_bytes(frozen)
                result=subprocess.run([str(ROOT/"greeting"),"--greet",str(audio_path),str(CA),scratch],
                                      input=cfg,text=True,stderr=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE,timeout=180 if args.briefing else 60)
            if entry:
                print("Briefing outcome: " + finalize(entry, returncode=result.returncode, stdout=result.stdout), flush=True)
        for line in result.stdout.splitlines():
            if line.startswith(("Playback started expected_ms=", "Playback result=", "Playback RTP ")):
                print(line, flush=True)
        if result.returncode or not any(line.startswith("Playback result=complete ") and " eof=1 " in line
                                        for line in result.stdout.splitlines()):
            p.exit(1,"The greeting could not be verified. No automatic retry.\n")
        print("The call was answered and the local player confirmed end of the prepared greeting.")
    except ValueError as exc:
        safe={"Sonia is already listening or on a call. Nothing was dialed.",
              "Briefing attempt already exists. No automatic retry.", "Use a valid briefing attempt ID."}
        p.exit(1,(str(exc) if str(exc) in safe else "The greeting pilot isn’t ready. No automatic retry.")+"\n")
    except (RuntimeError,OSError,AssertionError,configparser.Error,
            subprocess.SubprocessError,wave.Error):
        p.exit(1,"The greeting pilot isn’t ready. No automatic retry.\n")

if __name__=="__main__":
    main()
