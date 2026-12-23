"""Short voice notes using the current Sonia TTS profile. No microphone input."""
import io
import json
import re
import shlex
import subprocess
import urllib.error
import urllib.request
import wave
from pathlib import Path

VOICE_LIMIT=420
PCM_CAP=32_000*32
VOICE_RE=re.compile(r"\b(?:voice (?:note|message)|audio (?:reply|message|note)|reply (?:in|with) audio|send (?:me )?(?:an? )?audio|note vocale|réponds en vocal)\b",re.I)

_SECONDS = re.compile(r"\b(\d{1,2})\s*(?:s(?:ec(?:ond)?s?)?)\b",re.I)
_LANGUAGE = re.compile(r"\b(?:speak|talk|say it|in)\s+(?:in\s+)?(Japanese|English|French|Darija|Arabic|Spanish|German|Italian|Korean|Mandarin|Portuguese)\b",re.I)
_REVISION = re.compile(r"^\s*(?:make (?:it|that)|do it|redo|try again|this time|say (?:it|that))\b",re.I)

def target_seconds(text):
    m=_SECONDS.search(text)
    return int(m[1]) if m and 3<=int(m[1])<=30 else None

def voice_revision(text,recent=False):
    if not _REVISION.search(text): return False
    if target_seconds(text) and _LANGUAGE.search(text): return True
    return recent and bool(target_seconds(text) or _LANGUAGE.search(text) or re.search(r"\b(?:shorter|longer|slower|faster)\b",text,re.I))

def revision_prompt(text):
    lang=_LANGUAGE.search(text)
    duration=target_seconds(text)
    settings=(f" Spoken language: {lang[1]}; write solely in that language." if lang else "")
    settings+=(f" Aim for {duration} seconds at a natural speaking pace." if duration else "")
    return ("Revise the previous spoken reply according to this request: "+text.strip()+
            ". Return just the revised words to speak, not a translation or a comment about sending audio."+settings)

def fit_pcm(pcm,seconds):
    """Apply a moderate pitch-preserving adjustment, never synthesize missing words."""
    if not seconds: return pcm
    samples=seconds*16000
    ratio=(len(pcm)/2)/samples
    binary=Path("/opt/homebrew/bin/ffmpeg")
    if not binary.is_file() or not 0.60<=ratio<=1.65: return pcm
    result=subprocess.run([str(binary),"-hide_banner","-loglevel","error","-f","s16le","-ar","16000","-ac","1",
        "-i","pipe:0","-af",f"atempo={ratio:.6f}","-f","s16le","pipe:1"],
        input=pcm,capture_output=True,timeout=6,check=True).stdout
    # atempo can round the output slightly; correct with no more than a brief
    # silence tail. Do not truncate words to meet a requested duration.
    short=samples*2-len(result)
    if 0<=short<=8000: return result+bytes(short)
    return result if result and len(result)%2==0 and len(result)<=PCM_CAP else pcm

_VOICE_FORMAT = re.compile(
    r"\b(?:in|on|as|with|via|by)\s+(?:(?:an?|one)\s+)?"
    r"(?:voice\s+(?:note|message)|audio(?:\s+(?:note|message|reply))?)\b", re.I)
_AUDIO_NEGATION = re.compile(
    r"\b(?:(?:no|without)\s+(?:an?\s+)?(?:voice\s+(?:note|message)|audio)"
    r"|(?:don['’]t|do not|never)\s+(?:send|use|reply|answer|record)\b)", re.I)
_CONTENT_REQUEST = re.compile(
    r"^(?:please\s+|(?:(?:can|could|would|will) you\s+))?(?:translate|say|read|tell|explain|summarize|repeat|answer|respond|give|make|record|send|do)\b",re.I)

def requested(text):
    # Explicit requests, not a mention such as "what is a voice note?"
    body=text.strip()
    if body.lower().startswith("voice:") or body.lower().startswith("vocal:"): return True
    if _AUDIO_NEGATION.search(body): return False
    if _CONTENT_REQUEST.search(body) and _VOICE_FORMAT.search(body): return True
    return bool(re.match(r"^(?:please\s+|(?:can|could|would) you\s+)?(?:send\b|reply\b|answer\b|réponds\b|envoie\b|say\b|give\b|record\b)",body,re.I)
                and (VOICE_RE.search(body) or re.search(r"\bas audio\b",body,re.I)))

_SPOKEN_HELLO = "Say a short, natural hello as Sonia. Output only the words to speak."
_VOICE_ONLY = re.compile(
    r"^(?:(?:hey(?: sonia)?[,! ]+)?(?:please\s+)?(?:can|could|would|will)\s+you\s+|please\s+)?"
    r"(?:send(?:\s+me)?|record|give(?:\s+me)?|reply\s+(?:with|in)|answer\s+(?:with|in)|envoie(?:-moi)?|réponds(?:\s+en)?)"
    r"\s+(?:(?:a|an|one|un|une)\s+)?(?:(?:short|quick|petit|petite)\s+)?"
    r"(?:voice\s+(?:note|message)s?|audio(?:\s+(?:note|message|reply))?|note\s+vocale|vocal)"
    r"\s*(?:(?:please|for\s+me|s['’]il\s+te\s+plaît)\s*)?[.!?]*$", re.I)
_VOICE_WRAPPER = re.compile(
    r"^(?:(?:please\s+)?(?:can|could|would|will)\s+you\s+|please\s+)?"
    r"(?:send(?:\s+me)?|record|give(?:\s+me)?|reply\s+(?:with|in)|answer\s+(?:with|in)|envoie(?:-moi)?)"
    r"\s+(?:(?:a|an|one|un|une)\s+)?(?:(?:short|quick|petit|petite)\s+)?"
    r"(?:voice\s+(?:note|message)|audio(?:\s+(?:note|message|reply))?|note\s+vocale|vocal)"
    r"\s*(?:(about|on|sur|à propos de)\s+|(?:saying|that says|pour dire)\s+|:\s*)",
    re.I)
_FALSE_LIMIT = re.compile(
    r"\b(?:i\s+(?:can['’]t|cannot|can not|am unable to|(?:do not|don['’]t) have the ability to)"
    r"|je\s+(?:ne\s+peux\s+pas|peux\s+pas|ne\s+suis\s+pas\s+en\s+mesure\s+de))"
    r"\s+(?:(?:actually|directly|currently)\s+)?"
    r"(?:send|record|make|generate|deliver|transmit|provide|reply\s+with|envoyer|enregistrer|générer)"
    r"\b[^.!?\n]{0,55}\b(?:voice|audio|vocal(?:e|es|s)?)\b", re.I)
_MISLEADING_FALLBACK = re.compile(
    r"^(?:but\s+|however[, ]+|instead[, ]+|mais\s+)?(?:i\s+(?:can|could|can only)"
    r"|je\s+peux)\s+(?:only\s+)?(?:write|type|text|écrire|taper)\b", re.I)

def strip_request(text):
    """Give the model the requested words/topic, not the transport instruction."""
    orig=text.strip()
    body=re.sub(r"^(?:voice|vocal):\s*","",orig,flags=re.I).strip()
    if not body or _VOICE_ONLY.fullmatch(body):
        return _SPOKEN_HELLO
    if _CONTENT_REQUEST.search(body) and _VOICE_FORMAT.search(body) and re.match(r"^(?:(?:please|(?:can|could|would|will) you)\s+)?(?:translate|say|read|tell|explain|summarize|repeat|answer|respond)\b",body,re.I):
        words=_VOICE_FORMAT.sub("",body).strip(" ,.?!")
        if words:
            return words+". Return only the words to speak, with no delivery commentary."
    wrapper=_VOICE_WRAPPER.match(body)
    if wrapper:
        rest=body[wrapper.end():].strip()
        if rest:
            return ("Talk briefly about " if wrapper[1] else "")+rest
    return body

def unwrap_text(text):
    """Tolerate the model's single-field voice wrapper without speaking JSON."""
    if not text.lstrip().startswith("{"): return text
    try: obj=json.loads(text)
    except ValueError: return text
    if isinstance(obj,dict) and set(obj)=={"text"} and isinstance(obj["text"],str) and obj["text"].strip():
        return obj["text"].strip()
    return text

_AR_FALSE_LIMIT = re.compile(
    r"(?:صوت|فوكال|رسائل الصوت|رسالة صوتية).{0,45}(?:(?:مش|غير|ماشي) متاح|فقط.{0,12}(?:تلغرام|تيليجرام))"
    r"|(?:ما فيني|ما بقدر|مش قادر|لا أستطيع).{0,36}(?:صوت|فوكال|رسالة صوتية)"
    r"|(?:صوت|فوكال).{0,35}(?:تلغرام|تيليجرام)",re.I)

def spoken_reply(text):
    """Drop a false claim about this channel, but retain a genuine substantive answer."""
    text=unwrap_text(text)
    if not _FALSE_LIMIT.search(text) and not _AR_FALSE_LIMIT.search(text):
        return text
    parts=re.split(r"(?<=[.!?؟])\s+|\n+",text.strip())
    keep=[]
    for part in parts:
        if _FALSE_LIMIT.search(part) or _AR_FALSE_LIMIT.search(part):
            continue
        if _MISLEADING_FALLBACK.match(part):
            continue
        if part.casefold().strip(" .!,") in {"sorry","désolée","désolé"}:
            continue
        keep.append(part)
    return " ".join(keep).strip() or "Hey, I’m here. What would you like to talk about?"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def configured_voice(profile):
    txt=(profile/"config.yaml").read_text()
    block=re.search(r"(?ms)^tts:[ \t]*\n(.*?)(?=^[^ \t\n]|\Z)",txt)
    if not block: raise ValueError("Sonia TTS is not configured")
    def get(key):
        m=re.search(rf"(?m)^    {key}: ['\"]?([A-Za-z0-9_]+)['\"]?[ \t]*$",block[1])
        return m[1] if m else ""
    voice,model=get("voice_id"),get("model_id")
    if not re.fullmatch(r"[A-Za-z0-9]{8,80}",voice) or not re.fullmatch(r"eleven_[A-Za-z0-9_]{1,48}",model):
        raise ValueError("Unsupported Sonia voice settings")
    for line in (profile/".env").read_text().splitlines():
        m=re.fullmatch(r"\s*(?:export\s+)?ELEVENLABS_API_KEY=(.*)",line)
        if not m: continue
        values=shlex.split(m[1],comments=True)
        if len(values)==1 and values[0] and not re.search(r"\s",values[0]): return voice,model,values[0]
        break
    raise ValueError("Sonia TTS credential unavailable")

def make_wave(text,profile=None,seconds=None):
    text=re.sub(r"[*_#\x60]","",text).strip()
    if not text or len(text)>VOICE_LIMIT: raise ValueError("Voice note is too long")
    profile=profile or Path.home()/".hermes/profiles/sonia"
    voice,model,key=configured_voice(profile)
    endpoint=f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000"
    req=urllib.request.Request(endpoint,data=json.dumps({"text":text,"model_id":model}).encode(),
                                headers={"xi-api-key":key,"Content-Type":"application/json"},method="POST")
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=12) as r:
        pcm=r.read(PCM_CAP+1)
    if not (2_000<=len(pcm)<=PCM_CAP and len(pcm)%2==0):
        raise ValueError("Invalid voice note audio")
    try: pcm=fit_pcm(pcm,seconds)
    except (OSError,subprocess.SubprocessError): pass
    out=io.BytesIO()
    with wave.open(out,"wb") as audio:
        audio.setparams((1,2,16000,0,"NONE","not compressed"))
        audio.writeframes(pcm)
    return out.getvalue(),len(pcm)*1000//32000
