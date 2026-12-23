"""Text-only adapter to a model behind an authenticated Mac loopback tunnel."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import stat
import urllib.error
import urllib.parse
import urllib.request

KEYS={"BCM_RTX_BASE_URL","BCM_RTX_MODEL","BCM_RTX_API_KEY"}
LIMIT=262144

class RTXError(RuntimeError):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def validate_base(raw):
    try:
        x=urllib.parse.urlsplit(raw)
        port=x.port
    except ValueError as e:
        raise RTXError("Invalid localhost RTX adapter URL.") from e
    if (x.scheme!="http" or x.hostname!="127.0.0.1" or x.username is not None
            or x.password is not None or x.query or x.fragment or port is None
            or not 1024<=port<=65535 or x.path not in ("","/","/v1","/v1/")):
        raise RTXError("RTX base URL must be http://127.0.0.1:<port>/v1.")
    return f"http://127.0.0.1:{port}/v1"

def settings(path=None,environ=None):
    path=path or Path.home()/".config/better-call-me/rtx.env"
    environ=os.environ if environ is None else environ
    values={}
    if path.exists() or path.is_symlink():
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,encoding="utf8") as f:
                mode=os.fstat(f.fileno())
                if not stat.S_ISREG(mode.st_mode) or mode.st_uid!=os.getuid() or mode.st_mode&0o077 or mode.st_size>4096:
                    raise RTXError("RTX config must be a private regular file owned by the current user.")
                contents=f.read(4097)
            for line in contents.splitlines():
                line=line.strip()
                if not line or line.startswith("#"): continue
                name,sep,value=line.partition("=")
                if not sep or name not in KEYS or name in values:
                    raise RTXError("Unexpected or duplicate RTX setting.")
                parts=shlex.split(value,comments=True)
                if len(parts)!=1: raise RTXError("Invalid RTX setting value.")
                values[name]=parts[0]
        except (OSError,ValueError) as e:
            raise RTXError("Could not read the private RTX configuration.") from e
    values.update({key:environ[key] for key in KEYS if environ.get(key)})
    if not values.get("BCM_RTX_BASE_URL") or not values.get("BCM_RTX_MODEL"):
        raise RTXError("RTX endpoint and model ID are not configured. No call was placed.")
    return RTXClient(values["BCM_RTX_BASE_URL"],values["BCM_RTX_MODEL"],values.get("BCM_RTX_API_KEY"))

@dataclass(frozen=True,repr=False)
class RTXClient:
    base:str
    model:str
    token:str|None=None

    def __post_init__(self):
        object.__setattr__(self,"base",validate_base(self.base))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}",self.model):
            raise RTXError("Invalid RTX model ID.")
        if self.token and (len(self.token)>4096 or any(not 33<=ord(c)<=126 for c in self.token)):
            raise RTXError("Invalid RTX endpoint credential.")

    def _get_json(self,route,body=None):
        h={"Accept":"application/json"}
        if self.token: h["Authorization"]="Bearer "+self.token
        if body is not None: h["Content-Type"]="application/json"
        request=urllib.request.Request(self.base+route,headers=h,data=None if body is None else json.dumps(body).encode())
        try:
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
            with opener.open(request,timeout=12) as response:
                data=response.read(LIMIT+1)
            if len(data)>LIMIT: raise RTXError("RTX response exceeded the size limit.")
            obj=json.loads(data)
            if not isinstance(obj,dict): raise RTXError("RTX returned an unexpected response.")
            return obj
        except urllib.error.HTTPError as e:
            raise RTXError(f"RTX model endpoint returned HTTP {e.code}. No hosted fallback.") from None
        except (OSError,ValueError) as e:
            raise RTXError("The private RTX endpoint is unavailable. No hosted fallback.") from None

    def verify(self):
        result=self._get_json("/models")
        entries=result.get("data")
        if not isinstance(entries,list) or not any(isinstance(x,dict) and x.get("id")==self.model for x in entries):
            raise RTXError("The configured model ID is not listed by the private RTX endpoint.")

    def reply(self,messages):
        if len(messages)>33 or any(m.get("role") not in ("system","user","assistant") or
           not isinstance(m.get("content"),str) or len(m["content"])>1600 for m in messages):
            raise RTXError("Conversation exceeds the private RTX request limit.")
        obj=self._get_json("/chat/completions",{"model":self.model,"messages":messages,
                           "max_tokens":160,"temperature":0.5,"stream":False})
        try: text=obj["choices"][0]["message"]["content"]
        except (KeyError,IndexError,TypeError): raise RTXError("RTX returned no reply text.") from None
        if not isinstance(text,str) or not text.strip():
            raise RTXError("RTX returned no reply text.")
        return text.strip()
