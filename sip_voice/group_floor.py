"""Deterministic group-call floor control. One coordinator owns audio routing."""
from dataclasses import dataclass
from enum import Enum
import re

class Speaker(str,Enum):
    SONIA="sonia"
    ALFRED="alfred"

@dataclass(frozen=True)
class Turn:
    epoch: int
    speaker: Speaker

_ADDRESS=re.compile(r"^\s*(?:(?:hey|okay|ok)\s+)?(sonia|alfred|both(?: of you)?)(?=[\s,:.!?]|$)",re.I)
_TAG=re.compile(r"^\s*(?:hey\s+)?(?:sonia|alfred|both(?: of you)?)\s*[,:\s]*",re.I)

class Floor:
    """Only enrolled human speech starts a round. Verified assistant audio is never transcribed."""
    def __init__(self):
        self.epoch=0
        self.queue=[]
        self.active=None
        self.closed=False

    def human_turn(self,transcript,*,verified_human):
        if self.closed or not verified_human or not isinstance(transcript,str): return None
        m=_ADDRESS.match(transcript)
        if not m: return None
        prompt=_TAG.sub("",transcript,count=1).strip()
        if not prompt or len(prompt)>3000: return None
        self.cancel()
        target=m[1].lower()
        speakers=tuple(Speaker) if target.startswith("both") else (Speaker(target),)
        self.queue=[Turn(self.epoch,speaker) for speaker in speakers]
        return prompt,self._next()

    def _next(self):
        self.active=self.queue.pop(0) if self.queue else None
        return self.active

    def may_play(self,ticket):
        return ticket is not None and ticket==self.active and not self.closed

    def finished(self,ticket):
        if not self.may_play(ticket): return None
        return self._next()

    def cancel(self):
        self.epoch+=1
        self.queue.clear()
        self.active=None

    def end(self):
        self.cancel()
        self.closed=True
