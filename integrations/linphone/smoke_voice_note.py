"""Opt-in: send one fixed synthetic voice note to the enrolled owner."""
import argparse
import os
from pathlib import Path
import re
import runpy
import secrets
import selectors
import subprocess
import tempfile
import time

def main():
    args=argparse.ArgumentParser()
    args.add_argument("--owner",required=True)
    args.add_argument("--diagnostic",action="store_true")
    a=args.parse_args()
    os.umask(0o077)
    here=Path(__file__).resolve().parent
    stage=runpy.run_path(str(here/"stage_mac_chat.py"))
    voice=runpy.run_path(str(here/"hermes-linphone-private/voice_note.py"))
    account,cfg=stage["settings"](stage["SOURCE"])
    if not stage["SIP"].fullmatch(a.owner) or a.owner==account:
        args.error("Provide the enrolled recipient, not Sonia’s caller address")
    wav,ms=voice["make_wave"]("Hey, it’s Sonia. Here’s a quick voice note for you.")
    print(f"Rendered a {ms/1000:.1f}-second note in Sonia’s existing voice.",flush=True)
    dest=stage["DEST"]
    sdk=stage["SDK"]
    with tempfile.TemporaryDirectory(prefix="sonia-note-",dir=dest) as td:
        td=Path(td)
        name=secrets.token_hex(8)
        (td/f"voice-{name}.wav").write_bytes(wav)
        command=[str(dest/"chat_bridge"),account,a.owner,str(td),str(sdk/"Resources/share/linphone/rootca.pem"),
                 "-","-","--owner-dm"]
        with (td/"sdk.log").open("w+b") as log:
            p=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log,bufsize=0)
            state=None
            try:
                p.stdin.write(cfg.encode().hex().encode()+b"\n")
                deadline=time.monotonic()+50
                data=b""
                submitted=False
                with selectors.DefaultSelector() as sel:
                    sel.register(p.stdout,selectors.EVENT_READ)
                    while time.monotonic()<deadline and sel.select(max(0,deadline-time.monotonic())):
                        chunk=os.read(p.stdout.fileno(),4096)
                        if not chunk: break
                        data=(data+chunk)[-32768:]
                        if not submitted and b"\nBCM_READY\n" in b"\n"+data:
                            p.stdin.write(f"0 1 V {name} {ms}\n".encode());submitted=True
                        result=re.search(rb"(?:^|\n)BCM_ACK 1 (accepted|failed|uncertain)\n",data)
                        if result:
                            state=result[1].decode()
                            print("Linphone voice-note send:",state,flush=True)
                            if state=="accepted": time.sleep(5)
                            break
                print("Submitted once:",submitted,flush=True)
            finally:
                p.stdin.close()
                try: p.wait(4)
                except subprocess.TimeoutExpired: p.kill();p.wait()
            if a.diagnostic:
                for line in data.splitlines():
                    if line.startswith(b"BCM_MEDIA "): print(line.decode("ascii"),flush=True)
            if state!="accepted":
                log.seek(0)
                for raw in log.readlines()[-100:]:
                    line=raw.decode(errors="replace").strip()
                    if re.search(r"(?i)(file.transfer|upload|HTTP [45]|cannot connect to [A-Z]+://files|unable to create chat room|LIME.*error|HTTP.*auth)",line):
                        print(re.sub(r"(?i)(sips?:|https?://)[^ ]+",r"\1[redacted]",line)[:200])
                raise SystemExit(2)
if __name__=="__main__": main()
