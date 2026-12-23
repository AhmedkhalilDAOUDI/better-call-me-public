"""Conservative speech-onset detection while Sonia's local WAV is playing."""
import array
import math
import sys
import wave

def samples(data):
    x=array.array("h",data)
    if sys.byteorder!="little": x.byteswap()
    return x

def average(x,width):
    return [sum(x[i:i+width])/width for i in range(0,len(x)-width+1,width)]

def unit(x):
    if not x: return []
    mean=sum(x)/len(x)
    y=[v-mean for v in x]
    norm=math.sqrt(sum(v*v for v in y))
    return [v/norm for v in y] if norm else []

class BargeGate:
    """Require sustained loud input that is not correlated with our own reply."""
    def __init__(self,reference,onset_frames=5,min_rms=310):
        with wave.open(str(reference),"rb") as w:
            if (w.getnchannels(),w.getsampwidth(),w.getframerate())!=(1,2,16000):
                raise ValueError("Unexpected reply audio format")
            src=samples(w.readframes(min(w.getnframes(),320000)))
        self.ref=average(src,16) # 1 kHz envelope samples with phase information.
        self.streak=0
        self.frame=0
        self.onset_frames=onset_frames
        self.min_rms=min_rms
    def accept(self,pcm8):
        x=samples(pcm8)
        expected=20*self.frame
        self.frame+=1
        if not x or sum(v*v for v in x)<len(x)*self.min_rms**2:
            self.streak=0
            return False
        y=unit(average(x,8))
        lo=max(0,expected-1150)
        hi=min(len(self.ref)-len(y)+1,expected+1150)
        echo=False
        if y:
            for j in range(lo,hi,2):
                u=unit(self.ref[j:j+len(y)])
                if u and abs(sum(a*b for a,b in zip(u,y)))>=0.82:
                    echo=True
                    break
        self.streak=0 if echo else self.streak+1
        return self.streak>=self.onset_frames
