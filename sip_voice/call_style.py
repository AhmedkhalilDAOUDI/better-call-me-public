"""Language choice, echo filtering and rotating conversational openings."""
import difflib
import os
import re
import unicodedata

LANGUAGES={
    "en":("English","eng","en-US"),
    "fr":("French","fra","fr-FR"),
    "ar":("Moroccan Darija","ara",None),
}
OPENINGS={
    "en":(
        ("Hey, good to hear you.","Hi, you.","Hey there.","Hi, glad you picked up.",
         "Hey! There you are.","I’m glad we get to talk.","Hello, stranger.","Hey, you made it."),
        ("What’s on your mind?","How’s your day going?","What are we getting into today?",
         "Tell me what’s been keeping you busy.","How are you doing, really?","What’s new with you?",
         "Where should we start?","What do you feel like talking about?")),
    "fr":(
        ("Salut, ça me fait plaisir de t’entendre.","Coucou.","Salut, contente que tu aies décroché.",
         "Coucou, te voilà.","Salut, ça fait plaisir de papoter.","Hello, c’est moi.","Salut toi.","Coucou, je t’écoute."),
        ("Qu’est-ce qui te passe par la tête ?","Comment ça va aujourd’hui ?","Par quoi on commence ?",
         "Tu veux me raconter ta journée ?","Quoi de neuf ?","De quoi tu as envie de parler ?",
         "Tu faisais quoi de beau ?","Alors, on parle de quoi ?")),
    "ar":(
        ("سلام، فرحت ملي سمعتك.","أهلا.","واش لباس؟","سلام، أنا معاك.","أهلا، ها نتا.","سلام، توحشت الهضرة معاك.","أهلا بيك.","سلام، كنسمع ليك."),
        ("أش كاين فبالك؟","كيف داز نهارك؟","أش واقع معاك اليوم؟","فين نبداو؟","أش بغيتي نهضرو عليه؟","حكي ليا أش جديد.","كيف داير دابا؟","أش كنت كدير؟")),
}

def next_opening(state,lang):
    try:
        raw=state.read_text(encoding="ascii").strip()
        count=int(raw) if raw.isdigit() else 0
    except OSError:
        count=0
    first,second=OPENINGS[lang]
    i=(count*37)%64
    pending=state.with_suffix(".tmp")
    pending.write_text(str(count+1),encoding="ascii")
    os.replace(pending,state)
    return first[i//8]+" "+second[i%8]

def flatten(text):
    return " ".join(re.findall(r"[^\W_]+",unicodedata.normalize("NFKC",text).casefold()))

def looks_like_echo(text,history):
    a=flatten(text)
    if len(a.split())<5: return False
    for item in reversed(history[-4:]):
        if item.get("role")!="assistant": continue
        b=flatten(item.get("content",""))
        if len(b.split())<5: continue
        if len(a)<=len(b) and len(a)>=.72*len(b) and a in b: return True
        if difflib.SequenceMatcher(None,a,b,autojunk=False).ratio()>=.88: return True
    return False

def script_matches(text,lang):
    letters=[unicodedata.name(c,"") for c in text if c.isalpha()]
    if not letters: return True
    expect="ARABIC" if lang=="ar" else "LATIN"
    return sum(x.startswith(expect) for x in letters)/len(letters)>=.55

def model_intro(text):
    lower=flatten(text)
    return bool(re.search(r"(?:language model|modèle de langage|modèle linguistique) .*?(?:nvidia|nemotron)|(?:nvidia|nemotron).*?(?:language model|modèle de langage|modèle linguistique)",lower))

def style_prompt(lang,natural):
    length="Keep most replies to one or two spoken sentences, but give substance and a useful example if asked." if natural else "Use one short spoken sentence."
    return (f"You are Sonia, a warm, expressive AI voice assistant. Stay in {LANGUAGES[lang][0]} throughout this call. "
            "Fragments in another language are not a request to switch; ask the speaker to repeat unclear words. "
            "Sound pleased to talk, thoughtful and naturally playful. Affection can be occasional, never scripted. "
            "Answer the question directly. Don’t keep saying your name or who trained the model. "
            "If asked who you are, accurately say you’re Sonia, an AI voice assistant. "
            "Use details the speaker actually gave in this call, and never invent personal memory. "
            "Avoid canned compliments, repeating the question, and asking a follow-up at the end of every answer. "
            "Don’t read Markdown aloud. You cannot run commands or access private accounts in this call. "+length)
