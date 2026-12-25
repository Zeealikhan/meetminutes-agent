#!/usr/bin/env python3
"""
Hindi (Devanagari) aur Urdu (Nastaliq) shabdon ko Roman (Hinglish) me badalna.

Meeting me koi Hindi ya Urdu bole, to transcript me wo shabd Roman me
likha jayega — jaise "कल मीटिंग है" -> "kal meeting hai",
"کل میٹنگ ہے" -> "kal meeting hai".

Bina kisi library ke chalta hai. Aam shabdon ki dictionary pehle,
phir akshar-by-akshar transliteration.
"""
import re

# Aam Hindi/Urdu shabd -> Roman (sabse sahi roop)
WORDS = {
    # Devanagari
    "कल": "kal", "आज": "aaj", "अभी": "abhi", "मीटिंग": "meeting",
    "है": "hai", "हैं": "hain", "नहीं": "nahi", "हाँ": "haan",
    "ठीक": "theek", "अच्छा": "acha", "बहुत": "bahut", "काम": "kaam",
    "फैसला": "faisla", "पक्का": "pakka", "रहेगा": "rahega",
    "भेज": "bhej", "देना": "dena", "कर": "kar", "करो": "karo",
    "शुक्रिया": "shukriya", "धन्यवाद": "dhanyavaad", "सर": "sir",
    "पैसे": "paise", "रुपये": "rupaye", "ग्राहक": "customer",
    "दुकान": "dukaan", "मालिक": "maalik", "समय": "time",
    "सुबह": "subah", "शाम": "shaam", "रात": "raat", "दिन": "din",
    "हफ्ता": "hafta", "महीना": "mahina", "साल": "saal",
    "अगली": "agli", "पहले": "pehle", "बाद": "baad", "तक": "tak",
    "चाहिए": "chahiye", "होगा": "hoga", "हो": "ho", "गया": "gaya",
    "बना": "bana", "बनाना": "banana", "तैयार": "taiyaar",
    "समझ": "samajh", "बात": "baat", "सवाल": "sawaal",
    "जवाब": "jawaab", "मदद": "madad", "जरूरी": "zaroori",
    "नया": "naya", "पुराना": "puraana", "बड़ा": "bada",
    "छोटा": "chhota", "सस्ता": "sasta", "महंगा": "mehenga",
    "भाव": "bhaav", "दाम": "daam", "कीमत": "keemat",
    # Urdu
    "کل": "kal", "آج": "aaj", "ابھی": "abhi", "میٹنگ": "meeting",
    "ہے": "hai", "ہیں": "hain", "نہیں": "nahi", "ہاں": "haan",
    "ٹھیک": "theek", "اچھا": "acha", "بہت": "bahut", "کام": "kaam",
    "فیصلہ": "faisla", "پکا": "pakka", "رہے": "rahe", "گا": "ga",
    "بھیج": "bhej", "دینا": "dena", "کر": "kar", "کرو": "karo",
    "شکریہ": "shukriya", "پیسے": "paise", "روپے": "rupaye",
    "دکان": "dukaan", "مالک": "maalik", "وقت": "waqt",
    "صبح": "subah", "شام": "shaam", "رات": "raat", "دن": "din",
    "اگلی": "agli", "پہلے": "pehle", "بعد": "baad", "تک": "tak",
    "چاہیے": "chahiye", "ہوگا": "hoga", "گیا": "gaya",
    "بنا": "bana", "تیار": "taiyaar", "سمجھ": "samajh",
    "بات": "baat", "سوال": "sawaal", "جواب": "jawaab",
    "مدد": "madad", "ضروری": "zaroori", "نیا": "naya",
    "پرانا": "puraana", "بڑا": "bada", "چھوٹا": "chhota",
    "سستا": "sasta", "مہنگا": "mehenga", "قیمت": "keemat",
    "محترم": "muhtaram", "جناب": "janab", "صاحب": "sahab",
    "السلام": "assalam", "علیکم": "alaikum", "علیکم،": "alaikum", "وعلیکم": "walaikum",
    "انشاء": "insha", "اللہ": "allah", "ماشاء": "masha",
}

DEVA = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऋ": "ri",
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ड़": "d", "ढ़": "dh",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "फ़": "f",
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ृ": "ri",
    "ं": "n", "ँ": "n", "ः": "h", "्": "", "़": "",
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}
# Devanagari consonant ke baad implicit 'a', matra/virama par nahi
DEVA_CONS = set("कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसहड़ढ़")
DEVA_MATRA = set("ािीुूेैोौृंँः्")

URDU = {
    "ا": "a", "آ": "aa", "ب": "b", "پ": "p", "ت": "t", "ٹ": "t",
    "ث": "s", "ج": "j", "چ": "ch", "ح": "h", "خ": "kh", "د": "d",
    "ڈ": "d", "ذ": "z", "ر": "r", "ڑ": "d", "ز": "z", "ژ": "zh",
    "س": "s", "ش": "sh", "ص": "s", "ض": "z", "ط": "t", "ظ": "z",
    "ع": "", "غ": "gh", "ف": "f", "ق": "q", "ک": "k", "گ": "g",
    "ل": "l", "م": "m", "ن": "n", "ں": "n", "و": "o", "ہ": "h",
    "ھ": "h", "ء": "", "ی": "i", "ے": "e",
    "َ": "a", "ِ": "i", "ُ": "u", "ّ": "", "ْ": "",
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
}


def _deva_word(word):
    out = []
    chars = list(word)
    for i, ch in enumerate(chars):
        if ch in DEVA:
            out.append(DEVA[ch])
            if ch in DEVA_CONS:
                nxt = chars[i + 1] if i + 1 < len(chars) else None
                if nxt is None:
                    pass  # aakhri 'a' aksar nahi bola jata
                elif nxt not in DEVA_MATRA:
                    out.append("a")
        else:
            out.append(ch)
    return "".join(out)


def _urdu_word(word):
    return "".join(URDU.get(ch, ch) for ch in word)


def romanize(text: str) -> str:
    """Hindi/Urdu shabdon ko Roman me badlo, baaki text waisa hi rakho."""
    if not text:
        return text
    tokens = re.split(r"(\s+)", text)
    out = []
    for tok in tokens:
        if not tok or tok.isspace():
            out.append(tok)
            continue
        # punctuation alag rakho
        m = re.match(r"^([^\w\u0900-\u097F\u0600-\u06FF]*)(.*?)([^\w\u0900-\u097F\u0600-\u06FF]*)$", tok)
        pre, core, post = m.group(1), m.group(2), m.group(3)
        if core in WORDS:
            out.append(pre + WORDS[core] + post)
        elif re.search(r"[\u0900-\u097F]", core):
            out.append(pre + _deva_word(core) + post)
        elif re.search(r"[\u0600-\u06FF]", core):
            out.append(pre + _urdu_word(core) + post)
        else:
            out.append(tok)
    return "".join(out)


if __name__ == "__main__":
    tests = [
        "कल मीटिंग है, फैसला पक्का रहेगा",
        "کل میٹنگ ہے، فیصلہ پکا رہے گا",
        "Sir, kal roster bana kar bhej dena, ठीक है?",
        "السلام علیکم، بہت شکریہ",
        "दुकान पर ग्राहक बहुत हैं, भाव कम करो",
    ]
    for t in tests:
        print(t, " -> ", romanize(t))
