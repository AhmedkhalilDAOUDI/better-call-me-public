"""Stage Sonia's Linphone chat transport from the existing Mac account."""
import argparse
import configparser
import io
import os
from pathlib import Path
import re
import subprocess
import sys

HOME=Path.home()
SDK=HOME/"Applications/Linphone.app/Contents"
ROOT=Path(__file__).resolve().parents[2]
SOURCE=HOME/"Library/Preferences/linphone/linphonerc"
DEST=HOME/".config/better-call-me/sonia-linphone"
HOST="sip.linphone.org"
CONF={
    "conference_factory_uri": "sip:conference-service@example.invalid",
    "audio_video_conference_factory_uri": "sip:conference-service@example.invalid",
    "lime_server_url": "https://lime.linphone.org/lime-server/lime-server.php",
    "lime_algo": "c25519",
}
SIP=re.compile(r"sip:[a-z0-9._+-]+@sip\.linphone\.org",re.ASCII)

def settings(path):
    c=configparser.ConfigParser(interpolation=None,strict=False)
    if not c.read(path): raise ValueError("Linphone account could not be read")
    active=[c[s] for s in c.sections() if re.fullmatch(r"proxy_\d+",s)
            and c[s].get("reg_sendregister")=="1"]
    if len(active)!=1: raise ValueError("Expected only Sonia's Mac account enabled")
    proxy=active[0]
    raw=proxy.get("reg_identity","").strip().lower()
    match=re.fullmatch(r"(?:[^<]*<)?(sip:[^<>;\s]+)(?:>)?",raw)
    account=match[1] if match else ""
    if not SIP.fullmatch(account): raise ValueError("Unexpected Linphone account identity")
    if any(proxy.get(k)!=v for k,v in CONF.items()):
        raise ValueError("Unsupported Linphone conferencing or encryption endpoint")
    auth=[c[s] for s in c.sections() if re.fullmatch(r"auth_info_\d+",s)
          and c[s].get("domain")==HOST and c[s].get("username","").lower()==account[4:].split("@")[0]
          and c[s].get("realm")==HOST]
    if len(auth)!=1 or not re.fullmatch(r"[a-fA-F0-9]{32}|[a-fA-F0-9]{64}",auth[0].get("ha1","")):
        raise ValueError("No compatible local Linphone authentication")
    out=configparser.ConfigParser(interpolation=None)
    out["sip"]={"default_proxy":"0","sip_port":"0","sip_tcp_port":"0","sip_tls_port":"-1",
                "verify_server_certs":"1","verify_server_cn":"1","use_cpim":"1","linphone_specs":"conference/2.0,ephemeral/1.1,groupchat/1.2,lime",
                "supported":"replaces, outbound, gruu, path, record-aware"}
    out["lime"]={"enabled":"1"}
    out["misc"]={"file_transfer_server_url":"https://files.linphone.org:443/http-file-transfer-server/hft.php"}
    link=f"<sip:{HOST};transport=tls>"
    out["proxy_0"]={"reg_proxy":link,"reg_route":link,"reg_identity":f"<{account}>",
                    "reg_sendregister":"1","reg_expires":"180","publish":"0","unregister_at_stop":"1",
                    "push_notification_allowed":"0","remote_push_notification_allowed":"0",
                    "cpim_in_basic_chat_rooms_enabled":"1","im_encryption_mandatory":"1",**CONF}
    out["auth_info_0"]={k:auth[0][k] for k in ("ha1","username","realm","domain","algorithm","available_algorithms") if k in auth[0]}
    buf=io.StringIO()
    out.write(buf,space_around_delimiters=False)
    return account,buf.getvalue()

def build(destination):
    os.umask(0o077)
    destination.mkdir(mode=0o700,parents=True,exist_ok=True)
    if destination.is_symlink() or destination.stat().st_mode&0o077:
        raise ValueError("The Linphone work folder must be private and owned by this user")
    fw=SDK/"Frameworks"
    b=destination/"chat_bridge.pending"
    subprocess.run(["/usr/bin/clang","-std=c11","-Wall","-Wextra","-Werror",f"-F{fw}",f"-Wl,-rpath,{fw}",
                    "-framework","linphone","-framework","bctoolbox",str(ROOT/"sip_voice/chat_bridge.c"),"-o",str(b)],check=True)
    subprocess.run([str(b),"--check"],check=True)
    b.replace(destination/"chat_bridge")

def probe(destination,account,owner,config,nonce=None,opener=False):
    # Start and stop one isolated registration; do not send messages, do not dial.
    import selectors
    import time
    args=[str(destination/"chat_bridge"),account,owner,str(destination),
          str(SDK/"Resources/share/linphone/rootca.pem"),"-","-"]
    if nonce: args.append("--opener" if opener else "--probe")
    proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0)
    try:
        setup=config.encode().hex().encode()+b"\n"
        if nonce: setup+=nonce.encode("ascii")+b"\n"
        proc.stdin.write(setup)
        proc.stdin.flush()
        deadline=time.monotonic()+16
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout,selectors.EVENT_READ)
            data=b""
            while time.monotonic()<deadline and sel.select(max(0,deadline-time.monotonic())):
                piece=os.read(proc.stdout.fileno(),4096)
                if not piece: break
                data+=piece
                if b"\nBCM_READY\n" in b"\n"+data:
                    if not nonce: return True
                    print(f"READY: {nonce}",flush=True)
                    break
                if len(data)>32768: break
            else:
                return False
            if not nonce or b"\nBCM_READY\n" not in b"\n"+data: return False
            deadline=time.monotonic()+300
            reported=set()
            while time.monotonic()<deadline and sel.select(max(0,deadline-time.monotonic())):
                piece=os.read(proc.stdout.fileno(),4096)
                if not piece: break
                data=(data+piece)[-32768:]
                for status in (b"BCM_OPENER_SUBMITTED",b"BCM_OPENER_SERVER_ACK",b"BCM_OPENER_FAILED"):
                    if b"\n"+status+b"\n" in b"\n"+data and status not in reported:
                        print(status.decode("ascii"),flush=True)
                        reported.add(status)
                if b"BCM_OPENER_FAILED" in reported: return False
                if b"\nBCM_PROBE_RECEIVED\n" in b"\n"+data:
                    time.sleep(5)
                    return True
        return False
    finally:
        proc.stdin.close()
        try: proc.wait(4)
        except subprocess.TimeoutExpired: proc.kill();proc.wait()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--probe",action="store_true")
    p.add_argument("--owner",help="Your enrolled private Linphone SIP address")
    p.add_argument("--text-test",action="store_true",help="Open a five-minute canned encrypted round-trip test")
    p.add_argument("--opener",action="store_true",help="Send one private introduction over the encrypted room")
    a=p.parse_args()
    if a.opener: a.text_test=True
    try:
        account,cfg=settings(SOURCE)
        if (a.probe or a.text_test) and (not a.owner or not SIP.fullmatch(a.owner) or a.owner==account):
            raise ValueError("A distinct enrolled owner address is required for the probe")
        build(DEST)
        if a.text_test:
            import secrets
            if not probe(DEST,account,a.owner,cfg,"Sonia test "+secrets.token_hex(5),a.opener):
                p.exit(1,"The encrypted phone message was not verified in the test window.\n")
            print("Verified the encrypted owner text reached Sonia, and submitted a canned reply.")
        elif a.probe:
            if not probe(DEST,account,a.owner,cfg):
                p.exit(1,"The isolated chat client did not confirm registration.\n")
            print("Sonia’s chat transport registered and signed out; no messages or calls sent.")
        else:
            print("Sonia’s private chat executable compiled and passed its offline check.")
    except (OSError,ValueError,configparser.Error,subprocess.SubprocessError) as e:
        p.exit(1,f"Linphone chat staging failed ({type(e).__name__}).\n")

if __name__=="__main__":
    main()
