"""Opt-in Linphone adapter for the Hermes gateway, per enrolled profile."""
import asyncio
import os
import re
import stat
import time
import secrets
from pathlib import Path

from gateway.config import Platform
from gateway.platforms.base import BasePlatformAdapter, MessageEvent, MessageType, SendResult
from .policy import LIMIT, Seen, decode, identity, inbound
from .style import SONIA_LINPHONE_STYLE
from .voice_note import make_wave, requested, revision_prompt, spoken_reply, strip_request, target_seconds, voice_revision

PLATFORM="linphone_private"

def private_file(path,limit):
    with path.open("rb") as stream:
        s=os.fstat(stream.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.getuid():
            raise ValueError("Linphone settings must be a private file owned by this user")
        raw=stream.read(limit+1)
        if not raw or len(raw)>limit:
            raise ValueError("Invalid Linphone settings size")
        return raw

class LinphoneAdapter(BasePlatformAdapter):
    def __init__(self,config):
        super().__init__(config,Platform(PLATFORM))
        self.extra=config.extra or {}
        self.proc=None
        self.reader=None
        self.worker=None
        self.ready=asyncio.Event()
        self.events=asyncio.Queue(maxsize=8)
        self.seen=Seen()
        self.routes=set()
        self.receipts={}
        self.sequence=0
        self.voice_next=None
        self.last_voice_until=0

    async def connect(self,*,is_reconnect=False):
        self.agent=str(self.extra.get("agent","")).lower()
        if self.agent not in ("sonia","alfred"): return False
        try:
            self.owner=identity(self.extra.get("owner"))
            account=identity(self.extra.get("account"))
            configured_group=self.extra.get("group")
            group=identity(configured_group) if configured_group else "-"
            peer=identity(self.extra.get("other_agent")) if configured_group else "-"
            if group!="-" and len({self.owner,account,group,peer})!=4: return False
            if account==self.owner: return False
            root=Path(self.extra["private_dir"]).expanduser().resolve(strict=True)
            s=root.stat()
            if not root.is_dir() or s.st_mode&0o077 or s.st_uid!=os.getuid():
                return False
            self.voice_dir=root
            cfg=private_file(root/"linphonerc",32767)
            flags=["--owner-dm"] if self.extra.get("pin_encrypted_dm") is True else []
            self.proc=await asyncio.create_subprocess_exec(
                str(root/"chat_bridge"),account,self.owner,str(root),
                str(Path(self.extra["ca_file"]).expanduser()),group,peer,*flags,
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,limit=18000)
            self.proc.stdin.write(cfg.hex().encode()+b"\n")
            await self.proc.stdin.drain()
            self.reader=asyncio.create_task(self._read())
            await asyncio.wait_for(self.ready.wait(),20)
            self.worker=asyncio.create_task(self._consume())
            return True
        except (KeyError,ValueError,OSError,TimeoutError):
            await self.disconnect()
            return False

    async def _read(self):
        try:
            while line:=await self.proc.stdout.readline():
                if line==b"BCM_READY\n":
                    self.ready.set()
                    continue
                if line==b"BCM_WAIT\n":
                    self.ready.clear()
                    self.routes.clear()
                    continue
                ack=re.fullmatch(rb"BCM_ACK ([0-9]{1,18}) (accepted|failed|uncertain)\n",line)
                if ack:
                    pending=self.receipts.get(int(ack[1]))
                    if pending and not pending.done(): pending.set_result(ack[2])
                    continue
                event=decode(line)
                if not event or not self.ready.is_set(): continue
                index,event_id,body=event
                body=inbound(index,body,self.agent)
                if not body or self.events.full() or not self.seen.add(index,event_id): continue
                self.routes.add(index)
                self.events.put_nowait((index,event_id,body))
        finally:
            self.ready.clear()
            self.routes.clear()

    async def _consume(self):
        while True:
            index,event_id,body=await self.events.get()
            if not self.ready.is_set() or index not in self.routes: continue
            if not index and self.agent=="sonia":
                revision=voice_revision(body,time.monotonic()<self.last_voice_until)
                if requested(body) or revision:
                    self.voice_next=(event_id,time.monotonic()+75,target_seconds(body))
                    body=revision_prompt(body) if revision else strip_request(body)
                else:
                    self.voice_next=None
            source=self.build_source(chat_id=str(index),chat_name="Linphone private room" if index else "Linphone direct",
                                     chat_type="group" if index else "dm",user_id=self.owner,message_id=event_id)
            await self.handle_message(MessageEvent(text=body,message_type=MessageType.TEXT,
                                                   source=source,message_id=event_id))

    async def send(self,chat_id,content,reply_to=None,metadata=None):
        if chat_id not in ("0","1") or int(chat_id) not in self.routes or not self.ready.is_set():
            return SendResult(success=False,error="No verified Linphone conversation is active")
        data=content.encode("utf-8")
        if not data or len(data)>LIMIT or b"\x00" in data:
            return SendResult(success=False,error="Message exceeds Linphone bridge limits")
        if chat_id=="0" and self.voice_next:
            event_id,deadline,duration_target=self.voice_next
            if time.monotonic()<deadline and (not reply_to or reply_to==event_id):
                self.voice_next=None
                content=spoken_reply(content)
                data=content.encode("utf-8")
                location=None
                try:
                    wav,duration=await asyncio.to_thread(make_wave,content,seconds=duration_target)
                    name=secrets.token_hex(8)
                    location=self.voice_dir/f"voice-{name}.wav"
                    fd=os.open(location,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                    with os.fdopen(fd,"wb") as file: file.write(wav)
                except (OSError,ValueError):
                    if location: location.unlink(missing_ok=True)
                else:
                    try:
                        receipt=await self._submit(chat_id,f"V {name} {duration}".encode())
                    finally:
                        location.unlink(missing_ok=True)
                    if receipt==b"accepted":
                        self.last_voice_until=time.monotonic()+300
                        return SendResult(success=True)
                    if receipt!=b"failed":
                        return SendResult(success=False,error="Voice-note delivery unconfirmed",retryable=False)
            elif time.monotonic()>=deadline:
                self.voice_next=None
        receipt=await self._submit(chat_id,data.hex().encode())
        if receipt==b"accepted": return SendResult(success=True)
        return SendResult(success=False,error="Linphone did not confirm the reply",retryable=False)

    async def _submit(self,chat_id,payload):
        self.sequence+=1
        ticket=self.sequence
        future=asyncio.get_running_loop().create_future()
        self.receipts[ticket]=future
        try:
            self.proc.stdin.write(f"{chat_id} {ticket} ".encode()+payload+b"\n")
            await self.proc.stdin.drain()
            return await asyncio.wait_for(future,27)
        except (OSError,AttributeError,TimeoutError):
            return b"uncertain"
        finally:
            self.receipts.pop(ticket,None)

    async def get_chat_info(self,chat_id):
        return {"name":"Linphone private room" if chat_id=="1" else "Linphone direct",
                "type":"group" if chat_id=="1" else "dm"}

    def toolsets_for_source(self,source):
        return []   # Phone chat begins as conversation only, without action tools.

    async def disconnect(self):
        for task in (self.reader,self.worker):
            if task:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
        self.reader=self.worker=None
        self.ready.clear()
        self.routes.clear()
        self.events=asyncio.Queue(maxsize=8)
        self.voice_next=None
        if self.proc:
            if self.proc.stdin: self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(),3)
            except TimeoutError:
                if self.proc.returncode is None: self.proc.kill()
                await self.proc.wait()
            self.proc=None

def register(ctx):
    ctx.register_platform(name=PLATFORM,label="Linphone Private",adapter_factory=LinphoneAdapter,
                          check_fn=lambda: True,allowed_users_env="LINPHONE_PRIVATE_ALLOWED_USERS",
                          allowlist_suppresses_pairing=True,allow_update_command=False,
                          max_message_length=900,display_tier="minimal",
                          platform_hint=SONIA_LINPHONE_STYLE)
