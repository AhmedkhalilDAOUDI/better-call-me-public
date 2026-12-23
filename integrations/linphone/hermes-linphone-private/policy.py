"""Transport-independent limits and group addressing policy."""
import re
from collections import OrderedDict

URI = re.compile(r"sip:[a-zA-Z0-9._~!+\-]{1,150}@sip\.linphone\.org(?::5061)?",re.ASCII)
HEX = re.compile(rb"[0-9a-f]+",re.ASCII)
LIMIT = 4096

def identity(value):
    if not isinstance(value,str) or not URI.fullmatch(value):
        raise ValueError("Expected an enrolled Linphone SIP identity")
    return value.lower().removesuffix(":5061")

def decode(line):
    fields=line.rstrip(b"\n").split(b" ")
    if len(fields)!=4 or fields[0]!=b"BCM_MSG" or fields[1] not in (b"0",b"1"):
        return None
    if not all(0<len(v)<=n and len(v)%2==0 and HEX.fullmatch(v)
               for v,n in zip(fields[2:],(512,2*LIMIT))):
        return None
    try:
        event_id,body=(bytes.fromhex(v.decode("ascii")).decode("utf-8") for v in fields[2:])
    except UnicodeError:
        return None
    if "\x00" in event_id or "\x00" in body:
        return None
    return int(fields[1]),event_id,body

def inbound(index,body,agent):
    body=body.strip()
    if index==1:
        match=re.match(r"@?(sonia|alfred)(?:\s*[:,]\s*|\s+)(.*)",body,flags=re.I|re.S)
        if not match or match[1].lower()!=agent:
            return None
        body=match[2].strip()
    return body if body and not body.startswith("/") else None

class Seen:
    def __init__(self):
        self.ids=OrderedDict()
    def add(self,index,event_id):
        key=index,event_id
        if key in self.ids: return False
        self.ids[key]=None
        if len(self.ids)>512: self.ids.popitem(last=False)
        return True
