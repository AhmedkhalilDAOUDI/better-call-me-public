#!/usr/bin/env python3
"""Open a user-authorized SSH forward; does not install a service on either computer."""
import argparse
import ipaddress
import os
import re

PRIVATE=[ipaddress.ip_network(c) for c in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","100.64.0.0/10")]

def private_ipv4(raw):
    try: addr=ipaddress.IPv4Address(raw)
    except ipaddress.AddressValueError as e: raise argparse.ArgumentTypeError("Use the verified private IPv4 address.") from e
    if not any(addr in net for net in PRIVATE):
        raise argparse.ArgumentTypeError("Only private LAN or overlay addresses are supported.")
    return str(addr)

def unprivileged_port(raw):
    try: n=int(raw)
    except ValueError as e: raise argparse.ArgumentTypeError("Port is not a number.") from e
    if not 1024<=n<=65535: raise argparse.ArgumentTypeError("Use a port from 1024 to 65535.")
    return n

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host",required=True,type=private_ipv4)
    p.add_argument("--user",required=True)
    p.add_argument("--remote-port",required=True,type=unprivileged_port)
    p.add_argument("--local-port",default=18880,type=unprivileged_port)
    a=p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}",a.user):
        p.error("Invalid SSH username.")
    forward=f"127.0.0.1:{a.local_port}:127.0.0.1:{a.remote_port}"
    os.execv("/usr/bin/ssh",["ssh","-F","/dev/null","-N","-T","-o","BatchMode=yes",
                            "-o","StrictHostKeyChecking=yes","-o","ExitOnForwardFailure=yes",
                            "-o","ForwardAgent=no","-o","ServerAliveInterval=15",
                            "-o","ServerAliveCountMax=3","-L",forward,f"{a.user}@{a.host}"])
if __name__=="__main__":
    main()
