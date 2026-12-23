"""Thai wording that must not go through the machine translator: fixed lines, names and specialist terms."""
import datetime as dt
import re

MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
SOURCE_NOTE_EN = "Summary taken from the source's own text; open the original for full details."
HEADLINE_ONLY_EN = "Short item: the source gives only the headline here. Open the original to read the story."
HEADLINE_ONLY_TH = "ข่าวสั้น: แหล่งข่าวเปิดให้อ่านเฉพาะหัวข้อ กดอ่านต้นฉบับเพื่อดูเนื้อหา"
PREPRINT_TH = "Preprint: ยังไม่ผ่าน peer review ผลเป็นข้อมูลเบื้องต้นและอาจเปลี่ยนแปลงได้ ไม่ควรถือเป็นหลักฐานที่ยืนยันแล้ว"
# Lines that earlier runs added only to reach five bullets.
PADDING_RX = re.compile(r"^(Type: |Topics: |Region: |Published by )")


def thai_date(iso):
    try:
        d = dt.date.fromisoformat(iso)
    except ValueError:
        return iso
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def fixed_line(p):
    """Thai text for a line the script itself wrote in English, or None when the line is source text."""
    m = re.match(r"Source: (.+), (\d{4}-\d\d-\d\d)\. ", p)
    if m:
        return f"ที่มา: {m.group(1)}, {thai_date(m.group(2))} สรุปจากข้อความของแหล่งข่าว เปิดต้นฉบับเพื่อดูรายละเอียดทั้งหมด"
    if p == HEADLINE_ONLY_EN:
        return HEADLINE_ONLY_TH
    if p.startswith("Preprint: not yet peer reviewed."):
        return PREPRINT_TH
    m = re.fullmatch(r"Planned enrolment: (\d+) participants\.", p)
    if m:
        return f"จำนวนผู้เข้าร่วมที่วางแผนไว้: {m.group(1)} คน"
    m = re.fullmatch(r"Lead sponsor: (.+)\.", p)
    if m:
        return f"ผู้สนับสนุนหลัก: {m.group(1)}"
    return None


# English term -> Thai wording used on the site. Longer phrases first; matched case-insensitively.
GLOSSARY = {
    "multiple myeloma": "มะเร็งไขกระดูกชนิด multiple myeloma",
    "breakthrough therapy designation": "สถานะ breakthrough therapy",
    "fast track designation": "สถานะ fast track",
    "orphan drug designation": "สถานะยาสำหรับโรคหายาก (orphan drug designation)",
    "complete response letter": "หนังสือแจ้งยังไม่อนุมัติ (complete response letter)",
    "accelerated approval": "การอนุมัติแบบเร่งรัด (accelerated approval)",
    "priority review": "การพิจารณาแบบเร่งด่วน (priority review)",
    "adc candidates": "ยา ADC ที่อยู่ระหว่างพัฒนา",
    "adc candidate": "ยา ADC ที่อยู่ระหว่างพัฒนา",
    "progression-free survival": "ระยะเวลาที่โรคไม่ลุกลาม (progression-free survival)",
    "overall survival": "การรอดชีวิตโดยรวม (overall survival)",
    "overall response rate": "อัตราการตอบสนองโดยรวม (overall response rate)",
    "objective response rate": "อัตราการตอบสนอง (objective response rate)",
    "complete response rate": "อัตราการตอบสนองสมบูรณ์ (complete response rate)",
    "complete response": "การตอบสนองสมบูรณ์ (complete response)",
    "primary endpoint": "ตัวชี้วัดหลัก (primary endpoint)",
    "secondary endpoint": "ตัวชี้วัดรอง (secondary endpoint)",
    "investigator-initiated": "ที่ริเริ่มโดยแพทย์ผู้วิจัย",
    "clinical investigators": "แพทย์ผู้วิจัย",
    "orphan diseases": "โรคหายาก",
    "orphan disease": "โรคหายาก",
    "orphan drug": "ยาสำหรับโรคหายาก",
    "patent cliff": "ช่วงที่สิทธิบัตรยาทยอยหมดอายุ (patent cliff)",
    "drug candidates": "ยาที่อยู่ระหว่างพัฒนา",
    "drug candidate": "ยาที่อยู่ระหว่างพัฒนา",
    "pipelines": "รายการยาที่กำลังพัฒนา (pipeline)",
    "pipeline": "รายการยาที่กำลังพัฒนา (pipeline)",
    "control arm": "กลุ่มควบคุม",
    "treatment arm": "กลุ่มที่ได้รับการรักษา",
    "upfront payment": "เงินจ่ายล่วงหน้า",
    "boxed warning": "คำเตือนในกรอบ (boxed warning)",
    "topline results": "ผลเบื้องต้น (topline results)",
    "topline data": "ผลเบื้องต้น (topline data)",
    "first-in-class": "ยากลุ่มใหม่ตัวแรก (first-in-class)",
    "first-in-human": "การทดสอบครั้งแรกในคน (first-in-human)",
    "tumor microenvironment": "สภาพแวดล้อมรอบเนื้องอก (tumor microenvironment)",
    "tumour microenvironment": "สภาพแวดล้อมรอบเนื้องอก (tumour microenvironment)",
    "murine models": "หนูทดลอง",
    "authorities sanctioned": "หน่วยงานรัฐลงโทษ",
}
# Kept exactly as written.
KEEP_NAMES = ["Nature Reviews Drug Discovery", "Nature Reviews Bioengineering", "Nature Biotechnology", "Nature Medicine",
              "Nature Immunology", "Nature Cancer", "Nature Aging", "Nature", "Science Advances", "Science", "Cell Host & Microbe",
              "Cell", "Blood", "Gut", "The Lancet", "Lancet", "STAT", "Endpoints News", "Endpoints", "Fierce Biotech",
              "Fierce Pharma", "BioSpace", "BioPharma Dive",
              "Merck", "Pfizer", "Novartis", "Roche", "AstraZeneca", "Eli Lilly", "Sandoz", "Bristol Myers Squibb", "Gilead", "Amgen",
              "Moderna", "BioNTech", "Regeneron", "Sanofi", "Takeda", "Daiichi Sankyo", "Johnson & Johnson", "AbbVie", "Bayer", "GSK"]
_gloss_rx = re.compile(r"(?<![\w-])(" + "|".join(re.escape(k) for k in sorted(GLOSSARY, key=len, reverse=True)) + r")(?![\w-])", re.I)
# Journal names that are also everyday words count as names only next to a journal cue.
_AMBIGUOUS = {"Nature", "Science", "Cell", "Blood", "Gut", "Endpoints"}
_names = "|".join(re.escape(k) for k in KEEP_NAMES if k not in _AMBIGUOUS)
_amb = "|".join(sorted(_AMBIGUOUS))
_name_rx = re.compile(rf"(?<!\w)(?:{_names})(?!\w)|^(?:{_amb})(?= [-–—])|(?<=published in )(?:{_amb})(?!\w)"
                      rf"|(?<=reported in )(?:{_amb})(?!\w)|(?<=journal )(?:{_amb})(?!\w)")
# Abbreviations and codes such as OS, PFS, IL-2, CD8, ABBV-400, GPRC5D.
_code_rx = re.compile(r"(?<![\w-])(?:[A-Z]{2,}[A-Za-z]?|[A-Za-z]*[A-Z][A-Za-z]*\d+[A-Za-z0-9]*|[A-Z]{1,6}-\d+[A-Za-z0-9]*)(?:[-/][A-Z0-9][A-Za-z0-9]*)*(?![\w-])")


def protect(text):
    """Replace names, codes and glossary terms with markers. Returns (masked text, [Thai or original wording])."""
    slots = []

    def put(value):
        slots.append(value)
        return f"[[{len(slots)}]]"

    letters = re.findall(r"[A-Za-z]", text)
    shouting = letters and sum(c.isupper() for c in letters) / len(letters) > 0.6  # all-caps headline: no codes to find
    text = _name_rx.sub(lambda m: put(m.group(0)), text)
    text = _gloss_rx.sub(lambda m: put(GLOSSARY[m.group(1).lower()]), text)
    if not shouting:
        text = _code_rx.sub(lambda m: put(m.group(0)), text)
    return text, slots


MARK_RX = re.compile(r"\[\s*\[\s*(\d+)\s*\]\s*\]")


def restore(text, slots):
    """Put the protected wording back. None when the translator lost, repeated or invented a marker."""
    if sorted(int(n) for n in MARK_RX.findall(text)) != list(range(1, len(slots) + 1)):
        return None
    out = MARK_RX.sub(lambda m: slots[int(m.group(1)) - 1], text)
    return None if "[[" in out or "]]" in out else out


# Known wrong renderings, corrected when the markers could not be used: (word in the English text, wrong Thai, right Thai).
FIXES = [
    (r"\bcandidates?\b(?! (for|to)\b)", "ผู้สมัคร", "ยาที่อยู่ระหว่างพัฒนา"),
    (r"\bclearance\b", "การกวาดล้าง", "การอนุญาต"),
    (r"\bperipheral\b", "อุปกรณ์ต่อพ่วง", "ในกระแสเลือด"),
    (r"\bOS\b", "ระบบปฏิบัติการ", "OS"),
    (r"\bpipelines?\b", "ท่อส่งก๊าซ", "รายการยาที่กำลังพัฒนา"),
    (r"\bpipelines?\b", "ท่อส่ง", "รายการยาที่กำลังพัฒนา"),
    (r"\bpatent cliff\b", "หน้าผาสิทธิบัตร", "ช่วงสิทธิบัตรหมดอายุ"),
    (r"\bendpoint\b", "จุดสิ้นสุดหลัก", "ตัวชี้วัดหลัก"),
    (r"\borphan\b", "โรคเด็กกำพร้า", "โรคหายาก"),
    (r"^Nature\b", "ธรรมชาติ", "Nature"),
]


def fix_known(en, th):
    for rx, bad, good in FIXES:
        if bad in th and re.search(rx, en):
            th = th.replace(bad, good)
    return th


# ---------- choosing sentences from an abstract ----------
FINDING_RX = re.compile(r"\b(we (show|found|find|demonstrate|report|identif\w+|observed)|(these|our) (findings|results|data)|"
                        r"results (show|suggest|indicate)\w*|in (conclusion|summary)|together,|collectively,|"
                        r"was associated with|were associated with|reduced|improved|increased|significant\w*|outperformed)\b|\d%|\bp ?[<=]", re.I)
CONCLUSION_RX = re.compile(r"\b(together,|collectively,|in (conclusion|summary)|overall,|(these|our) (findings|results|data)|"
                           r"we (show|demonstrate|conclude)|our study)\b", re.I)


def abstract_sentences(sents, limit):
    """At most `limit` sentences in their original order: background, the findings, and always the ending."""
    if len(sents) <= limit:
        return list(sents)
    keep = {0, len(sents) - 1, len(sents) - 2}
    for n, s in enumerate(sents):
        if len(keep) >= limit:
            break
        if FINDING_RX.search(s):
            keep.add(n)
    for n in range(len(sents)):
        if len(keep) >= limit:
            break
        keep.add(n)
    return [sents[n] for n in sorted(keep)]


def takeaway(sents):
    """The sentence that says what was found: the last conclusion-like one, else the last finding, else the first."""
    for rx in (CONCLUSION_RX, FINDING_RX):
        hits = [s for s in sents if rx.search(s)]
        if hits:
            return hits[-1]
    return sents[0] if sents else ""
