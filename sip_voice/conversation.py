"""Private, half-duplex voice calls with bounded turns and no saved transcript."""
import argparse, array, configparser, contextlib, fcntl, io, itertools, json, math, os, re, runpy, shutil
import shlex, struct, subprocess, sys, tempfile, time, urllib.error, urllib.request, uuid, wave
from pathlib import Path
from fractions import Fraction
import pilot
from interactive_briefing import CALL_ONLY_RULES, InteractiveBriefing
from briefing_delivery import record as record_briefing, reserve as reserve_briefing
from barge import BargeGate
from rtx_provider import RTXError, settings as rtx_settings
from call_style import LANGUAGES, looks_like_echo, model_intro, next_opening, script_matches, style_prompt

ROOT=Path(__file__).resolve().parent
PROFILE=Path(os.environ.get("BCM_HERMES_PROFILE",str(Path.home()/".hermes/profiles/sonia"))).expanduser()
MAX_RESPONSE=260
STANDARD_LIMIT=(3,85)
LONG_LIMIT=(16,300)
UNTIL_HANGUP=(0,0)
MIN_FREE_BYTES=256*1024*1024
CALL_MODELS={'deepseek':'deepseek-ai/deepseek-v4-flash-0731', 'lightning':'nvidia/nemotron-3.5-lightning-30b-a3b'}

def parse_wave_header(f, provisional=None):
    f.seek(0)
    h=f.read(12)
    if len(h)!=12: return None
    if h[:12]==bytes(12):
        # Mediastreamer2 finalizes the 44-byte WAV header at hangup.
        # The native helper pins and verifies PCMU before supplying this layout.
        return provisional
    if h[:4]!=b"RIFF" or h[8:]!=b"WAVE": raise ValueError("Invalid WAV header")
    fmt=None
    for _ in range(24):
        ch=f.read(8)
        if len(ch)!=8: return None
        item,n=struct.unpack("<4sI",ch)
        if item==b"fmt ":
            if n<16 or n>128: raise ValueError("Unsupported WAV fmt")
            b=f.read(n)
            if len(b)!=n: return None
            enc,channels,rate,_,_,bits=struct.unpack("<HHIIHH",b[:16])
            if enc==65534 and len(b)>=40 and b[24:40]==bytes.fromhex("0100000000001000800000aa00389b71"):
                enc=1
            if enc!=1 or channels not in (1,2) or bits!=16 or not 8000<=rate<=48000:
                raise ValueError("Unsupported PCM WAV format")
            fmt=(rate,channels)
            if n%2: f.seek(1,1)
        elif item==b"data": return (fmt[0],f.tell(),fmt[1]) if fmt else None
        elif n>1_048_576: raise ValueError("Unexpected WAV metadata length")
        else: f.seek(n+n%2,1)
    raise ValueError("WAV data chunk not found")

def mono(pcm,channels):
    if channels==1: return pcm
    x=array.array("h",pcm)
    if sys.byteorder!="little": x.byteswap()
    y=array.array("h",((a+b)//2 for a,b in zip(x[::2],x[1::2])))
    if sys.byteorder!="little": y.byteswap()
    return y.tobytes()

def as_wave(pcm,rate):
    out=io.BytesIO()
    with wave.open(out,"wb") as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(rate);w.writeframes(pcm)
    return out.getvalue()

class VoiceActivity:
    def __init__(self,rate,max_frames=375):
        self.rate=rate
        self.max_frames=max_frames
        self.frames=[]
        self.pre=[]
        self.voiced=0
        self.quiet=0
        self.pending=False
    def accept(self,chunk):
        x=array.array("h",chunk)
        if sys.byteorder!="little": x.byteswap()
        power=sum(s*s for s in x)/max(1,len(x))
        voice=power>350**2
        if not self.pending:
            self.pre=(self.pre+[chunk])[-10:]
            self.voiced=self.voiced+1 if voice else max(0,self.voiced-1)
            if self.voiced>=4:
                self.frames=self.pre[:]
                self.pending=True
        else:
            self.frames.append(chunk)
            self.quiet=0 if voice else self.quiet+1
            if self.quiet>=28 or len(self.frames)>=self.max_frames:
                return self.take()
        return None
    def take(self):
        return b"".join(self.frames) if self.pending else None

def listen(path,proc,seconds=16,provisional=None,max_frames=375,start_offset=None):
    began=time.monotonic()
    deadline=began+seconds
    while proc.poll() is None and time.monotonic()<deadline:
        try:
            with path.open("rb") as f:
                header=parse_wave_header(f,provisional)
                if header:
                    rate,start,channels=header
                    f.seek(0,2)
                    initial=max(start,f.tell() if start_offset is None else start_offset)
                    alignment=2*channels
                    f.seek(start+(initial-start)//alignment*alignment)
                    n=rate//50*alignment
                    activity=VoiceActivity(rate,max_frames)
                    while proc.poll() is None and time.monotonic()<deadline:
                        at=f.tell(); chunk=f.read(n)
                        if len(chunk)<n:
                            f.seek(at);time.sleep(.08);continue
                        found=activity.accept(mono(chunk,channels))
                        if found: return as_wave(found,rate)
                    found=activity.take()
                    return as_wave(found,rate) if found else None
        except FileNotFoundError: pass
        time.sleep(.1)
    return None

def capture_interruption(path,proc,turn,limit,greeting=None,max_wait=26):
    previous=turn-1
    reference=(greeting if previous==0 else path/f"reply-{previous}.wav")
    if reference is None: return None
    if not reference.is_file(): return None
    listen_marker=path/f"listen-{turn}"
    playing=path/f"play-{previous}"
    rx=path/"rx.wav"
    header=None
    while proc.poll() is None and not listen_marker.exists() and time.monotonic()<limit:
        if playing.exists():
            try:
                with rx.open("rb") as f:
                    header=parse_wave_header(f,(8000,44,1))
                    if header==(8000,44,1):
                        try: offset=int(playing.read_text().strip())
                        except ValueError:
                            f.seek(0,2)
                            offset=max(44,f.tell()-3200)
                        break
            except FileNotFoundError: pass
        time.sleep(.025)
    if header!=(8000,44,1): return None
    try:
        with rx.open("rb") as f:
            f.seek(max(44,offset//2*2))
            gate=BargeGate(reference)
            recent=[]
            activity=None
            deadline=min(limit,time.monotonic()+max_wait)
            while proc.poll() is None and time.monotonic()<deadline:
                if activity is None and listen_marker.exists(): break
                at=f.tell()
                chunk=f.read(320)
                if len(chunk)<320:
                    f.seek(at);time.sleep(.035);continue
                if activity is None:
                    recent=(recent+[chunk])[-10:]
                    if gate.accept(chunk) and not listen_marker.exists():
                        marker=path/f"cut-{previous}"
                        marker.touch()
                        print("Interrupted Sonia’s playback; listening.",flush=True)
                        activity=VoiceActivity(8000,750)
                        activity.pending=True
                        activity.frames=recent[:]
                    continue
                found=activity.accept(chunk)
                if found: return as_wave(found,8000)
            if activity:
                found=activity.take()
                if found: return as_wave(found,8000)
    except FileNotFoundError:
        pass
    return None

def envkeys():
    data={}
    for line in (PROFILE/".env").read_text().splitlines():
        m=re.fullmatch(r"(ELEVENLABS_API_KEY|SONIA_ELEVENLABS_STT_API_KEY|ELEVENLABS_STT_API_KEY|NVIDIA_API_KEY|NVIDIA_NIM_API_KEY)=(.*)",line)
        if m:
            vals=shlex.split(m[2],comments=True)
            if len(vals)==1 and vals[0]: data[m[1]]=vals[0]
    return data

def choices(require_hosted=True):
    cfg=(PROFILE/"config.yaml").read_text()
    t=re.search(r"(?ms)^tts:\s*\n(.*?)(?=^[^ \t\n]|\Z)",cfg)[1]
    voice=re.search(r"(?m)^    voice_id: ([A-Za-z0-9]+)\s*$",t)[1]
    voice_model=re.search(r"(?m)^    model_id: ([A-Za-z0-9_]+)\s*$",t)[1]
    m=re.search(r"(?ms)^model:\s*\n(.*?)(?=^[^ \t\n]|\Z)",cfg)[1]
    model=re.search(r"(?m)^  default: ['\"]?([A-Za-z0-9_./:-]+)",m)[1]
    if require_hosted and not re.search(r"(?m)^  provider: nvidia\s*$",m): raise ValueError("Expected Sonia NVIDIA backend")
    keys=envkeys()
    eleven=keys.get("ELEVENLABS_API_KEY")
    nvidia=keys.get("NVIDIA_API_KEY") or keys.get("NVIDIA_NIM_API_KEY")
    if not eleven or (require_hosted and not nvidia): raise ValueError("Configured voice or model credential not found")
    return voice,voice_model,model,eleven,nvidia

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

class ProviderFailure(RuntimeError):
    def __init__(self,stage,status,label):
        self.stage,self.status,self.label=stage,status,label
        super().__init__(f"{stage}: HTTP {status} {label}".rstrip())

def post(url,headers,body,cap=128_000):
    req=urllib.request.Request(url,headers=headers,data=body,method="POST")
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=12) as res:
            data=res.read(cap+1)
    except urllib.error.HTTPError as e:
        stage=("transcription" if url.endswith("/speech-to-text") else
               "model" if url.endswith("/chat/completions") else "voice synthesis")
        try:
            obj=json.loads(e.read(8192))
            detail=obj.get("detail",obj.get("error",{}))
            token=detail.get("status",detail.get("code","")) if isinstance(detail,dict) else ""
        except (ValueError,OSError,AttributeError):
            token=""
        if not isinstance(token,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",token):
            token=""
        raise ProviderFailure(stage,e.code,token) from None
    if len(data)>cap: raise ValueError("Provider response exceeded cap")
    return data

def cloud_transcript(clip,eleven,lang=None):
    bound=uuid.uuid4().hex
    pieces=[]
    fields=[("model_id","scribe_v2"),("tag_audio_events","false"),("diarize","false")]
    if lang: fields.append(("language_code",LANGUAGES[lang][1]))
    for k,v in fields:
        pieces.append(f'--{bound}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    pieces.extend((f'--{bound}\r\nContent-Disposition: form-data; name="file"; filename="turn.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode(),clip,f'\r\n--{bound}--\r\n'.encode()))
    raw=post("https://api.elevenlabs.io/v1/speech-to-text",{"xi-api-key":eleven,"Content-Type":f"multipart/form-data; boundary={bound}"},b"".join(pieces))
    return str(json.loads(raw).get("text","")).strip()[:1000]

def cloud_reply(clip,settings,history):
    return spoken_reply(cloud_transcript(clip,settings[3]),settings,history)

def local_transcript(clip, directory, lang="en"):
    p=directory/"local-turn.wav"
    try:
        p.write_bytes(clip)
        ret=subprocess.run([str(ROOT/"transcribe-local"),"--file",LANGUAGES[lang][2],str(p)],
                           capture_output=True,text=True,timeout=14,check=True)
        return ret.stdout.strip()[:1000]
    finally:
        p.unlink(missing_ok=True)

NUMBER_WORDS=dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(),range(21)))
NUMBER_PATTERN=r"(?:-?\d{1,5}|"+ "|".join(NUMBER_WORDS) +r")"
ARITHMETIC_PATTERN=re.compile(
    r"(?:(?:what(?: is|'s)|calculate|compute|tell me)\s+)?"
    rf"(?P<left>{NUMBER_PATTERN})\s*(?P<op>plus|minus|times|multiplied by|divided by|[+−×÷*/-])\s*"
    rf"(?P<right>{NUMBER_PATTERN})(?:\s*(?:equals?\s*(?:{NUMBER_PATTERN})?|=\s*(?:{NUMBER_PATTERN})?))?"
    r"[.?!]?",re.I)

def simple_arithmetic(text):
    """Exact, bounded two-integer arithmetic. Never evaluates arbitrary text."""
    m=ARITHMETIC_PATTERN.fullmatch(" ".join(text.strip().casefold().replace("’","'").split()))
    if not m: return None
    def number(value):
        return NUMBER_WORDS[value] if value in NUMBER_WORDS else int(value)
    a,b=number(m["left"]),number(m["right"])
    op=m["op"]
    if op in ("+","plus"): label,result="plus",a+b
    elif op in ("-","−","minus"): label,result="minus",a-b
    elif op in ("*","×","times","multiplied by"): label,result="times",a*b
    else:
        if b==0: return "Division by zero is undefined."
        label,result="divided by",Fraction(a,b)
    result_text=(f"{result.numerator} over {result.denominator}"
                 if isinstance(result,Fraction) and result.denominator!=1 else str(result))
    return f"{a} {label} {b} is {result_text}."

def spoken_reply(spoken,settings,history,long_call=False,lang="en",text_client=None,briefing_context=None):
    if not spoken: return None
    voice,voice_model,model,eleven,nvidia=settings
    candidate=[*history,{"role":"user","content":spoken}]
    rules=style_prompt(lang,long_call)
    if briefing_context is not None:
        rules+="\n"+CALL_ONLY_RULES
    messages=[{"role":"system","content":rules}]
    if briefing_context is not None:
        messages.append({"role":"assistant","content":"Prepared briefing context (background only): "+briefing_context})
    messages+=candidate[-32 if long_call else -6:]
    reply=simple_arithmetic(spoken) if lang=="en" else None
    if reply is None:
        if text_client is not None:
            reply=text_client.reply(messages)[:MAX_RESPONSE]
        else:
            raw=post("https://integrate.api.nvidia.com/v1/chat/completions",
                     {"Authorization":"Bearer "+nvidia,"Content-Type":"application/json"},
                     json.dumps({"model":model,"messages":messages,"max_tokens":160,"temperature":0.5,**({"chat_template_kwargs":{"enable_thinking":False}} if model.startswith("nvidia/nemotron-3") or model==CALL_MODELS["deepseek"] else {})}).encode())
            reply=str(json.loads(raw)["choices"][0]["message"].get("content") or "").strip()[:MAX_RESPONSE]
    if not reply: raise ValueError("Text model returned an empty reply")
    if len(reply)==MAX_RESPONSE and " " in reply:
        reply=reply.rsplit(" ",1)[0].rstrip(" ,;:")+"."
    reply=" ".join("".join(c for c in reply if c.isprintable() or c.isspace()).split())
    if not reply: raise ValueError("Text model returned an empty reply")
    identity_question=bool(re.search(r"\b(?:who are you|what model|qui es-tu|quel modèle)\b",spoken,re.I))
    if not script_matches(reply,lang) or (model_intro(reply) and not identity_question):
        raise ValueError("Unexpected reply language or model introduction")
    pcm=post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000",
             {"xi-api-key":eleven,"Content-Type":"application/json"},
             json.dumps({"text":reply,"model_id":voice_model}).encode(),cap=960_000)
    if len(pcm)<2000 or len(pcm)%2: raise ValueError("Invalid voice output")
    audio=as_wave(pcm,16000)
    history[:]=(candidate+[{"role":"assistant","content":reply}])[-32:]
    return audio

def render_turn(clip,settings,history,path,transcriber,long_call=False,lang="en",text_client=None,briefing_context=None):
    """Return ordinary audio, a cached recovery line, or None for silence."""
    stage="transcription"
    try:
        spoken=transcriber(clip)
        if not spoken: return None,False
        echo_history=history if briefing_context is None else [{"role":"assistant","content":briefing_context},*history]
        if looks_like_echo(spoken,echo_history):
            print("Ignored probable playback echo.",flush=True)
            return None,False
        if not script_matches(spoken,lang):
            raise ValueError("Unclear speech in selected language")
        print("Transcription succeeded.",flush=True)
        stage="reply"
        answer=spoken_reply(spoken,settings,history,long_call=long_call,lang=lang,text_client=text_client,
                            **({"briefing_context":briefing_context} if briefing_context is not None else {}))
        return answer,False
    except (ProviderFailure,RTXError,ValueError,TypeError,KeyError,IndexError,OSError,
            subprocess.SubprocessError) as e:
        known={"Provider response exceeded cap","Text model returned an empty reply","Invalid voice output","Unexpected reply language or model introduction","Unclear speech in selected language"}
        note=str(e) if isinstance(e,ProviderFailure) or isinstance(e,RTXError) or str(e) in known else type(e).__name__
        print(f"{stage} failed ({note}). Keeping the call open.",flush=True)
        try:
            fallback=(ROOT/("recovery.wav" if lang=="en" else f"recovery-{lang}.wav")).read_bytes()
            with wave.open(io.BytesIO(fallback),"rb") as w:
                assert (w.getnchannels(),w.getsampwidth(),w.getframerate())==(1,2,16000)
            return fallback,True
        except (OSError,wave.Error,AssertionError):
            return None,True

def reserve(guard, attempt_id=None):
    with guard["STATE"].open("a+",encoding="ascii") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        f.seek(0); last=f.read().strip(); now=int(time.time())
        if last and (not last.isdigit() or now-int(last)<120): raise ValueError("Call guard blocked repeat")
        entry=reserve_briefing(guard["STATE"], attempt_id) if attempt_id is not None else None
        f.seek(0);f.truncate();f.write(str(now));f.flush();os.fsync(f.fileno())
        return entry

@contextlib.contextmanager
def active_call(guard):
    path=guard["STATE"].with_name("sonia-active-call.lock")
    with path.open("a",encoding="ascii") as m:
        try: fcntl.flock(m,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise ValueError("A Sonia voice call is already active") from None
        yield

def call_limits(long_call=False,until_hangup=False):
    if long_call and until_hangup: raise ValueError("Conflicting call limits")
    return UNTIL_HANGUP if until_hangup else (LONG_LIMIT if long_call else STANDARD_LIMIT)

def fresh_greeting(path,settings,guard,lang):
    try:
        text=next_opening(guard["STATE"].with_name(f"better-call-opening-{lang}.txt"),lang)
        voice,voice_model,_,key,_=settings
        pcm=post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000",
                 {"xi-api-key":key,"Content-Type":"application/json"},
                 json.dumps({"text":text,"model_id":voice_model}).encode(),cap=256_000)
        if not (2000<=len(pcm)<=256_000 and len(pcm)%2==0):
            raise ValueError("Invalid greeting audio")
        output=path/"opening.wav"
        output.write_bytes(as_wave(pcm,16000))
        return output
    except (OSError,ValueError,ProviderFailure):
        print("Dynamic opener unavailable; using the cached opener.",flush=True)
        if lang=="en": return pilot.GREETING
        fallback=ROOT/f"greeting-{lang}.wav"
        if fallback.is_file(): return fallback
        raise ValueError("No opener available for the selected language") from None

def start_call(mode,approves,stt="local",reply_model="profile",long_call=False,until_hangup=False,interruptible=False,lang="en",fresh_open=False,incoming=False,wait_seconds=300,briefing=None):
    os.umask(0o077)
    if briefing is not None and (incoming or mode!="live" or not approves or until_hangup):
        raise ValueError("Interactive briefing requires one separately approved bounded outbound call.")
    guard=runpy.run_path(str(pilot.GUARD))
    guard["preflight"]()
    config=pilot.config()
    settings=None
    text_client=None
    if mode=="live":
        if not approves: raise ValueError("Explicit provider consent required")
        if reply_model=="rtx":
            text_client=rtx_settings()
            if briefing is None: text_client.verify()
            settings=choices(require_hosted=False)
        else:
            settings=choices()
        if reply_model in CALL_MODELS: settings=(*settings[:2],CALL_MODELS[reply_model],*settings[3:])
        if stt=="local" and (not LANGUAGES[lang][2] or not (ROOT/"transcribe-local").is_file()): raise ValueError("Local recognizer unavailable")
        if stt=="elevenlabs":
            keys=envkeys()
            speech_key=keys.get("SONIA_ELEVENLABS_STT_API_KEY") or keys.get("ELEVENLABS_STT_API_KEY") or settings[3]
    turns,call_seconds=LONG_LIMIT if briefing else call_limits(long_call,until_hangup)
    natural=bool(briefing) or long_call or until_hangup
    exchanges=0
    recoveries=0
    entry=None
    with active_call(guard), tempfile.TemporaryDirectory(prefix="sonia-duplex-") as td:
        if not incoming:
            entry=reserve(guard, **({"attempt_id":briefing.attempt_id} if briefing else {}))
        path=Path(td)
        greeting=fresh_greeting(path,settings,guard,lang) if fresh_open and mode=="live" and not incoming else pilot.GREETING
        if briefing:
            greeting=path/"prepared-briefing.wav"
            greeting.write_bytes(as_wave(briefing.pcm,16000))
        proc=subprocess.Popen([str(ROOT/"duplex"),"--incoming" if incoming else "--chat",str(greeting),str(pilot.CA),td,str(turns),str(call_seconds)],
                              stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            proc.stdin.write(config.encode())
            proc.stdin.close()
            config=None
            history=[]
            if incoming:
                ready_deadline=time.monotonic()+18
                while proc.poll() is None and not (path/"inbound-ready").exists() and time.monotonic()<ready_deadline:
                    time.sleep(.12)
                if proc.poll() is not None or not (path/"inbound-ready").exists():
                    raise ValueError("Sonia could not register for incoming calls")
                print("Sonia is listening for one incoming Linphone call.",flush=True)
                wait_until=time.monotonic()+wait_seconds if wait_seconds else math.inf
                while proc.poll() is None and not (path/"inbound-connected").exists() and time.monotonic()<wait_until:
                    time.sleep(.12)
                if proc.poll() is not None or not (path/"inbound-connected").exists():
                    raise ValueError("The incoming call did not connect")
            until=time.monotonic()+call_seconds+40 if call_seconds else math.inf
            for turn in (range(1,turns+1) if turns else itertools.count(1)):
                overlap=(capture_interruption(path,proc,turn,until,greeting,
                                              **({"max_wait":125} if briefing and turn==1 else {}))
                         if interruptible or briefing else None)
                while proc.poll() is None and not (path/f"listen-{turn}").exists() and time.monotonic()<until:
                    time.sleep(.12)
                if proc.poll() is not None or time.monotonic()>=until: break
                if turn>1: (path/f"reply-{turn-1}.wav").unlink(missing_ok=True)
                spec=(path/f"listen-{turn}").read_text().strip()
                if spec != "8000 44 1": break
                answer=None
                recovered=False
                idle_until=min(until,time.monotonic()+briefing.idle_seconds) if briefing else None
                listen_offset=None
                if briefing:
                    try:
                        listen_offset=int((path/f"listen-offset-{turn}").read_text().strip())
                    except (FileNotFoundError,ValueError):
                        pass
                for _ in (itertools.count() if until_hangup or briefing else range(2)):
                    if proc.poll() is not None or (idle_until is not None and time.monotonic()>=idle_until): break
                    if shutil.disk_usage(path).free<MIN_FREE_BYTES:
                        raise ValueError("Insufficient space for private call audio")
                    if overlap:
                        clip,overlap=overlap,None
                    else:
                        seconds=max(0,idle_until-time.monotonic()) if briefing else (28 if natural else 16)
                        clip=listen(path/"rx.wav",proc,seconds=seconds,provisional=(8000,44,1),
                                    max_frames=750 if natural else 375,
                                    **({"start_offset":listen_offset} if listen_offset is not None else {}))
                        listen_offset=None
                    if not clip:
                        if until_hangup: continue
                        break
                    if proc.poll() is not None: break
                    print(f"Incoming speech reached the Mac (turn {turn}).",flush=True)
                    if mode=="echo":
                        answer=clip
                        break
                    transcriber=(lambda data: cloud_transcript(data,speech_key,lang)) if stt=="elevenlabs" else (lambda data: local_transcript(data,path,lang))
                    answer,recovered=render_turn(clip,settings,history,path,transcriber,long_call=natural,lang=lang,text_client=text_client,
                                                 **({"briefing_context":briefing.summary} if briefing else {}))
                    if not answer:
                        print(f"No reply audio (turn {turn}); waiting for fresh speech.",flush=True)
                        if briefing or until_hangup or not recovered: continue
                    break
                if not answer or proc.poll() is not None:
                    if briefing and proc.poll() is None and time.monotonic()>=idle_until:
                        print("Interactive briefing ended after silence; no action taken.",flush=True)
                    break
                temp=path/f"out-{turn}.tmp";temp.write_bytes(answer);temp.replace(path/f"reply-{turn}.wav")
                if recovered:
                    recoveries+=1
                    print(f"Recovery line prepared (turn {turn}).",flush=True)
                else:
                    exchanges+=1
                    print(f"Audio reply prepared (turn {turn}).",flush=True)
                if mode=="echo":
                    # One echo is enough; leave room for actual playback.
                    end=time.monotonic()+min(10, len(answer)/16000+2)
                    while proc.poll() is None and time.monotonic()<end: time.sleep(.12)
                    break
            if briefing and exchanges+recoveries==turns:
                # Let the SDK finish the last queued reply instead of terminating
                # the native process immediately after writing its WAV.
                while proc.poll() is None and time.monotonic()<until: time.sleep(.12)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(4)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()
            if entry:
                # Speech reaching the Mac is remote evidence; anything else stays unverified.
                # A failed write leaves the conservative "started_unconfirmed" record in place.
                with contextlib.suppress(OSError):
                    record_briefing(entry,"caller_speech_received" if exchanges+recoveries
                                    else "attempt_ended_remote_unverified")
    print(f"Call ended. {exchanges} audio replies were handed to the call player; {recoveries} recovery prompts.",flush=True)

def main():
    p=argparse.ArgumentParser()
    modes=p.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check",action="store_true")
    modes.add_argument("--echo",action="store_true")
    modes.add_argument("--rtx-check",action="store_true")
    modes.add_argument("--live",action="store_true")
    modes.add_argument("--incoming",action="store_true",help="Wait for one private incoming call instead of dialing")
    modes.add_argument("--serve-incoming",action="store_true",help="Listen for enrolled incoming calls and re-register after each hangup")
    modes.add_argument("--interactive-briefing",type=Path,metavar="PREPARED_WAV")
    p.add_argument("--invitation-wav",type=Path)
    p.add_argument("--briefing-context",type=Path)
    p.add_argument("--attempt-id")
    p.add_argument("--approve-single-call",action="store_true")
    p.add_argument("--idle-seconds",type=int,default=None)
    p.add_argument("--provider-consent",action="store_true")
    p.add_argument("--stt",choices=("local","elevenlabs"),default="local")
    caps=p.add_mutually_exclusive_group()
    caps.add_argument("--long",action="store_true",help="Cap a longer call at five minutes or sixteen replies")
    caps.add_argument("--until-hangup",action="store_true",help="No time or reply cap after answer")
    p.add_argument("--reply-model",choices=("profile","rtx",*CALL_MODELS),default="profile")
    p.add_argument("--interruptible",action="store_true")
    p.add_argument("--language",choices=tuple(LANGUAGES),default="en")
    p.add_argument("--wait-seconds",type=int,choices=range(30,901),metavar="30–900",default=300)
    a=p.parse_args()
    specific=(a.invitation_wav,a.briefing_context,a.attempt_id,a.approve_single_call,a.idle_seconds)
    if a.interactive_briefing and not (all(specific[:4]) and a.provider_consent and not a.until_hangup):
        p.error("Interactive briefing requires the approved local invitation and summary, an attempt ID, --approve-single-call and --provider-consent. Unbounded sessions are not allowed.")
    if not a.interactive_briefing and any(v is not None and v is not False for v in specific):
        p.error("Briefing options require --interactive-briefing.")
    try:
        if a.interactive_briefing:
            prepared=InteractiveBriefing.load(a.interactive_briefing,a.invitation_wav,a.briefing_context,
                                              a.attempt_id,45 if a.idle_seconds is None else a.idle_seconds)
            start_call("live",True,a.stt,a.reply_model,lang=a.language,briefing=prepared)
            return
        if a.rtx_check:
            client=rtx_settings()
            client.verify()
            client.reply([{"role":"user","content":"Reply with a short greeting."}])
            print("Private RTX model answered a synthetic text probe. No call placed.")
        elif a.check:
            pilot.config()
            subprocess.run([str(ROOT/"duplex"),"--check"],check=True,timeout=12)
            try: choices()
            except (ValueError,TypeError,OSError): print("Model and speech credentials not ready.")
            else: print("Configured model and speech credentials found; no provider request made.")
        elif a.serve_incoming:
            import signal
            if not a.provider_consent: raise ValueError("Explicit provider consent required")
            def shutdown(signum,frame): raise KeyboardInterrupt
            signal.signal(signal.SIGTERM,shutdown)
            try:
                while True:
                    start_call("live",True,a.stt,a.reply_model,a.long,a.until_hangup,
                               a.interruptible or a.until_hangup,a.language,incoming=True,wait_seconds=0)
                    time.sleep(2)
            except KeyboardInterrupt:
                return
        else:
            start_call("echo" if a.echo else "live",a.provider_consent,a.stt,a.reply_model,a.long,a.until_hangup,a.interruptible or a.until_hangup,a.language,True,incoming=a.incoming,wait_seconds=a.wait_seconds)
    except (ProviderFailure,RTXError) as e:
        p.exit(1,f"The conversation pilot did not complete ({e}). No automatic retry.\n")
    except (ValueError,TypeError,AttributeError,RuntimeError,KeyError,OSError,configparser.Error,subprocess.SubprocessError) as e:
        safe={"Invalid WAV header","Unsupported PCM WAV format","Unexpected WAV metadata length",
              "WAV data chunk not found","Call guard blocked repeat","Configured voice or model credential not found",
              "A Sonia voice call is already active","Insufficient space for private call audio",
              "Sonia could not register for incoming calls","The incoming call did not connect",
              "Briefing attempt already exists. No automatic retry.","Use a valid briefing attempt ID.",
              "Briefing attempt directory must be private.",
              "Interactive briefing inputs must be private local files.",
              "Interactive briefing input exceeds the allowed length.",
              "Invalid interactive briefing attempt ID or idle window.",
              "Provide a short approved briefing summary.",
              "Use private mono PCM16 16kHz briefing audio.","Incomplete prepared briefing audio.",
              "Invalid prepared briefing WAV."}
        code=str(e) if str(e) in safe else (f"HTTP {e.code}" if isinstance(e,urllib.error.HTTPError) else type(e).__name__)
        p.exit(1,f"The conversation pilot did not complete ({code}). No automatic retry.\n")
if __name__=="__main__": main()
