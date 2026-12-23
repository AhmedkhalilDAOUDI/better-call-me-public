#!/usr/bin/env python3
"""Render a private, per-user runtime from this credential-free checkout."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parent

def sip_user(s):
    if not re.fullmatch("[a-z0-9][a-z0-9._-]{1,39}",s): raise argparse.ArgumentTypeError("Use only a Linphone username, not an address.")
    return s

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--caller",required=True,type=sip_user)
    p.add_argument("--recipient",required=True,type=sip_user)
    p.add_argument("--destination",type=Path,default=Path.home()/".local/share/better-call-me")
    p.add_argument("--build",action="store_true")
    args=p.parse_args()
    if args.caller==args.recipient: p.error("Use separate caller and recipient accounts.")
    os.umask(0o077)
    dst=args.destination.expanduser().resolve()
    if dst.exists(): p.error("Destination already exists; choose a fresh private directory.")
    dst.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".better-call-me-",dir=dst.parent) as d:
        stage=Path(d)/"stage";stage.mkdir()
        files={item.name:item for item in (ROOT/"sip_voice").iterdir() if item.is_file()}
        files["sonia-linphone-call"]=ROOT/"integrations/linphone/sonia-linphone-call"
        for name,source in files.items():
            text=source.read_text().replace("caller",args.caller).replace("recipient",args.recipient)
            (stage/name).write_text(text)
        (stage/"sonia-linphone-call").chmod(0o700)
        if args.build:
            subprocess.run(["/bin/sh",str(stage/"build.sh")],check=True,cwd=stage)
        stage.rename(dst)
    print("Private runtime generated. No call placed.")

if __name__=="__main__": main()
