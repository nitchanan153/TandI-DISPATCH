#!/usr/bin/env python3
"""Update data.json from public RSS feeds and PubMed, without any LLM.

Runs in GitHub Actions twice a day (see .github/workflows/update-news.yml).
Standard library only. Every network step is best effort: a feed that fails is
skipped and logged in update-log.json, and the run still writes data.json.

What it does:
1. Reads RSS/Atom feeds (news sites, FDA, EMA, Google News searches) and PubMed.
2. Keeps items that match the dashboard's topics, tags them by keyword rules,
   and guesses the kind (news / paper / trial / mfg).
3. Skips duplicates (same id, url or a very similar title).
4. Builds the key takeaway and detail bullets from the feed's own summary text
   (and the article's meta description when the feed text is short).
5. Machine-translates the English text to Thai (free Google Translate endpoint,
   MyMemory as backup). If both fail, the Thai fields keep the English text.
6. Keeps items for 90 days (dc/probio/patent 180): the last 30 days in data.json,
   older ones in archive.json. Prunes past calendar entries, adds the Friday weekly summary,
   and sets updated / updated_time so the Vercel cron sends the push alert.
"""
import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data.json")
LOG = os.path.join(ROOT, "update-log.json")
ARCHIVE = os.path.join(ROOT, "archive.json")
UA = "Mozilla/5.0 (compatible; TI-Dispatch-updater/1.0; +https://ti-dispatch.vercel.app/)"
BKK = dt.timezone(dt.timedelta(hours=7))

MAX_NEW = int(os.environ.get("MAX_NEW", "12"))
PER_SOURCE = 4
MAX_ITEMS = 3000  # safety cap only; retention is by age (see prune)
RECENT_DAYS = 30  # items newer than this stay in data.json; older ones move to archive.json
KEEP_DAYS = 90    # search window on the page (dc/probio/patent: 180)


def gnews(q):
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q + " when:3d", "hl": "en-US", "gl": "US", "ceid": "US:en"})


# name, url, default kind (None = guess), extra tags, needs topic match, priority (higher first)
FEEDS = [
    ("FDA", "https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml", "news", ["fda", "reg"], True, 9),
    ("EMA", "https://www.ema.europa.eu/en/news.xml", "news", ["reg"], True, 9),
    ("BioPharma Dive", "https://www.biopharmadive.com/feeds/news/", None, [], True, 8),
    ("Endpoints News", "https://endpts.com/feed/", None, [], True, 8),
    ("STAT", "https://www.statnews.com/category/biotech/feed/", None, [], True, 7),
    ("BioSpace", "https://www.biospace.com/news.rss", None, [], True, 6),
    # These sites block bots or have no working RSS, so they are read through Google News (headline only).
    ("Google News: Fierce", gnews("site:fiercebiotech.com OR site:fiercepharma.com"), None, [], True, 5),
    ("Google News: oncology", gnews("site:onclive.com OR site:targetedonc.com OR site:cancernetwork.com"), None, ["onc"], True, 5),
    ("Google News: CGT", gnews("site:cgtlive.com OR \"cell therapy\" OR \"gene therapy\""), None, ["cgt"], True, 5),
    ("Google News: manufacturing", gnews("site:biopharminternational.com OR site:pharmtech.com OR bioprocessing OR CDMO"), "mfg", ["mfg"], True, 4),
    # Nature Portfolio (RSS 1.0). Each feed mixes news and research; kind is guessed unless set.
    ("Nature", "https://www.nature.com/nature.rss", None, [], True, 7),
    ("Nature Biotechnology", "https://www.nature.com/nbt.rss", None, [], True, 7),
    ("Nature Medicine", "https://www.nature.com/nm.rss", None, [], True, 7),
    ("Nature Reviews Drug Discovery", "https://www.nature.com/nrd.rss", None, [], True, 6),
    ("Nature Cancer", "https://www.nature.com/natcancer.rss", None, ["onc"], True, 6),
    ("Nature Immunology", "https://www.nature.com/ni.rss", None, [], True, 5),
    ("NutraIngredients", "https://www.nutraingredients.com/arc/outboundfeeds/rss/", None, [], True, 5),
    ("Google News: Thailand", gnews('(Thailand OR Thai) (biotech OR pharmaceutical OR "Thai FDA" OR vaccine OR "cell therapy")'), "news", ["asia"], False, 5),
    ("Google News: China licensing", gnews('Chinese biotech licensing deal upfront'), "news", ["asia", "deal"], False, 5),
    ("Google News: dendritic cell", gnews('"dendritic cell" vaccine'), None, ["dc"], False, 5),
    ("Google News: probiotics", gnews('probiotic OR microbiome (trial OR study OR approval)'), None, ["probio"], True, 4),
    ("Google News: GLP-1 / obesity", gnews('GLP-1 OR semaglutide OR tirzepatide OR "obesity drug"'), None, [], False, 4),
    ("Google News: AI drug discovery", gnews('"AI drug discovery" OR "AI-designed" drug OR "protein design" biotech'), None, [], False, 4),
    ("Google News: autoimmune", gnews('(lupus OR autoimmune OR FcRn OR myasthenia) (trial OR approval OR "CAR-T")'), None, [], False, 4),
    ("Google News: neuro", gnews("(Alzheimer's OR Parkinson's OR ALS OR anti-amyloid) (trial OR approval OR drug)"), None, [], False, 4),
    ("Google News: vaccines", gnews('(mRNA vaccine OR RSV vaccine OR influenza vaccine OR pandemic vaccine) (approval OR trial OR FDA)'), None, [], False, 4),
    ("Google News: Thai pharma", gnews('"Government Pharmaceutical Organization" OR "องค์การเภสัชกรรม" OR TILSNA OR Mahidol OR Siriraj OR Chulalongkorn drug'), "news", ["asia"], False, 4),
    ("Google News: biosimilar", gnews('biosimilar approval OR launch'), "news", ["biosim"], False, 5),
]

PUBMED_QUERIES = [
    ('("CAR-T" OR "chimeric antigen receptor") AND (therapy OR trial)', ["car-t", "cgt", "research"]),
    ('"dendritic cell" AND (vaccine OR immunotherapy)', ["dc", "io", "research"]),
    ('(bispecific OR "antibody-drug conjugate") AND cancer', ["modality", "mab", "onc", "research"]),
    ('(probiotic OR "live biotherapeutic" OR "fecal microbiota") AND (randomized OR trial)', ["probio", "research"]),
]
PUBMED_JOURNALS = ('"N Engl J Med"[ta] OR "Lancet"[ta] OR "Lancet Oncol"[ta] OR "Nature"[ta] OR "Nat Med"[ta] OR '
                   '"Cell"[ta] OR "Cancer Cell"[ta] OR "J Clin Oncol"[ta] OR "Blood"[ta] OR "J Hematol Oncol"[ta] OR '
                   '"J Immunother Cancer"[ta] OR "Mol Ther"[ta] OR "Front Immunol"[ta] OR "Gut"[ta] OR '
                   '"Gut Microbes"[ta] OR "Microbiome"[ta] OR "Nutrients"[ta]')

# tag -> regex (matched on title + summary, case-insensitive)
TAG_RULES = {
    "car-t": r"\bCAR[- ]?T\b|chimeric antigen receptor|\bBCMA\b|\bGPRC5D\b|cilta-cel|anito-cel|axi-cel|liso-cel|allogeneic CAR|off-the-shelf CAR",
    "dc": r"dendritic[- ]cell|\bDC vaccine|\bcDC1\b|antigen[- ]presenting cell|sipuleucel|Provenge|DCVax|DC-derived (exosome|vesicle)",
    "cgt": r"cell therap|gene therap|gene edit|CRISPR|base edit|prime edit|\bAAV\b|lentivir|\bTIL\b|TCR-T|CAR[- ]?NK|\bCAR[- ]?T\b|in vivo CAR|\biPSC|induced pluripotent|mesenchymal (stem|stromal)|\bMSCs?\b|lipid nanoparticle|\bLNP\b|RNA editing|epigenetic editing|epigenome editing|viral vector",
    "io": r"immunotherap|checkpoint|PD-1|PD-L1|CTLA-4|LAG-3|TIGIT|cancer vaccine|T[- ]cell engager|oncolytic|neoantigen|ivonescimab|PD-1.{0,4}VEGF|NK[- ]cell engager|\bIL-2\b|\bIL-15\b|\bSTING\b|\bCD47\b|mRNA (cancer )?vaccine.{0,40}(cancer|tumou?r|melanoma)|intismeran",
    "probio": r"probiotic|prebiotic|synbiotic|postbiotic|microbiome|microbiota|live biotherapeutic|fecal (microbiota )?transplant|\bFMT\b|Akkermansia|Lactobacill|Lacticaseibacillus|Limosilactobacillus|Bifidobacter|human milk oligosaccharide|\bHMOs?\b|gut[- ]brain axis|bacteriophage|phage therapy|vaginal microbio",
    "glp1": r"\bGLP-1|semaglutide|tirzepatide|retatrutide|orforglipron|survodutide|amylin|cagrilintide|Wegovy|Ozempic|Mounjaro|Zepbound|obesity|weight[- ]loss drug|anti-obesity",
    "ai": r"\bAI\b|artificial intelligence|machine learning|deep learning|foundation model|protein design|AI[- ]driven|generative (AI|model)|AlphaFold|large language model",
    "autoimmune": r"autoimmun|\blupus\b|\bSLE\b|lupus nephritis|myasthenia|\bFcRn\b|rheumatoid arthritis|multiple sclerosis|Sj[oö]gren|scleroderma|systemic sclerosis|vasculitis|\bIgA nephropathy|inflammatory bowel|ulcerative colitis|Crohn",
    "neuro": r"Alzheimer|anti-amyloid|amyloid[- ]beta|\btau\b|pTau|Parkinson|\bALS\b|amyotrophic|Huntington|neurodegenerat|dementia|lecanemab|donanemab",
    "vaccine": r"vaccin",
    "patent": r"\bpatent|\bIPR\b|\bPTAB\b|inter partes|Orange Book|Purple Book|supplementary protection certificate|\bSPC\b|patent term extension|freedom to operate|exclusivity",
    "mab": r"antibod|\bmAb\b|-mab\b|mab\b|bispecific|trispecific|nanobod|\bADC\b|antibody[- ]drug conjugate|ADC payload|subcutaneous formulation|biobetter",
    "modality": r"bispecific|trispecific|T[- ]cell engager|CAR[- ]?NK|TCR-T|in vivo CAR|radioligand|radiopharm|\bADC\b|antibody[- ]drug conjugate|molecular glue|degrader|PROTAC|\bsiRNA\b|antisense|\bASOs?\b|mRNA therapeut|macrocycl|Lu-177|lutetium|Ac-225|actinium|in vivo (gene )?edit",
    "fda": r"\bFDA\b|PDUFA",
    "reg": r"\bFDA\b|\bEMA\b|CHMP|approv|accelerated approval|complete response letter|\bCRL\b|guidance|PDUFA|marketing authori[sz]ation|Thai FDA|\bBLA\b|\bNDA\b|\bMAA\b|Breakthrough Therapy|Fast Track|Orphan Drug|\bRMAT\b|\bPRIME\b|advisory committee|AdCom|clinical hold|boxed warning|\bNMPA\b|\bPMDA\b|\bMFDS\b|label expansion",
    "biosim": r"biosimilar|interchangeab|denosumab|ustekinumab|aflibercept|loss of exclusivity|patent cliff",
    "asia": r"\bChina\b|Chinese|\bJapan|\bKorea|Thailand|\bThai\b|Singapore|\bTaiwan|\bIndia\b|Hong Kong|\bAsia|\bHKEX\b|Vietnam|Malaysia|Indonesia|Philippines|Government Pharmaceutical Organization|\bGPO\b|TILSNA|\bBOI\b|Mahidol|Chulalongkorn|Siriraj|\bNMPA\b|\bPMDA\b|\bMFDS\b",
    "onc": r"cancer|tumou?r|oncolog|lymphoma|leukemia|leukaemia|myeloma|carcinoma|melanoma|sarcoma|glioblastoma|\bKRAS\b|\bEGFR\b|\bHER2\b|TROP2|Claudin ?18\.2|\bB7-H3\b|\bDLL3\b|\bctDNA\b|\bMRD\b|liquid biopsy",
    "research": r"\bstudy\b|published in|\bjournal\b|researchers|preclinical",
    "deal": r"acquir|acquisition|merger|licens|partnership|collaboration|\bdeal\b|upfront|milestone|raises|financing|Series [A-F]\b|\bIPO\b|option (deal|agreement|to acquire)|royalt|\bNewCo\b|venture",
    "mfg": r"manufactur|bioprocess|\bCDMO\b|\bCMC\b|production facility|plant\b|capacity|continuous process|fill[- ]finish|supply chain|shortage|\bGMP\b|Form 483|\b483\b|warning letter|single[- ]use|perfusion|tech(nology)? transfer|Annex 1|BIOSECURE|tariff|onshor|reshor",
    "lifesci": r"biotech|pharma|drug|therap|biologic|vaccine",
}
NATURE_TAGS = {"car-t", "dc", "cgt", "io", "probio", "glp1", "autoimmune", "neuro", "vaccine", "mab", "modality", "reg", "biosim", "onc", "mfg"}
TOPIC_TAGS = {"car-t", "dc", "cgt", "io", "probio", "glp1", "ai", "autoimmune", "neuro", "vaccine", "patent", "mab", "modality", "reg", "biosim", "onc", "mfg", "deal", "asia"}
TRIAL_RX = re.compile(r"phase (1|2|3|i{1,3})\b|phase [123]/[123]|topline|\btrial\b|first patient|dosed|readout|primary endpoint|enrol|clinical hold|\bdata (at|from)\b", re.I)
PAPER_RX = re.compile(r"published in|\bNEJM\b|New England Journal|\bLancet\b|Nature Medicine|\bin Nature\b|\bCell\b|J(ournal of)? Clin(ical)? Oncol|\bBlood\b", re.I)
MFG_RX = re.compile(TAG_RULES["mfg"], re.I)
LONG_LIFE = {"dc", "probio", "patent"}


def now_bkk():
    return dt.datetime.now(BKK)


def get(url, timeout=25, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*(The post .* appeared first on .*|Continue reading.*|Read more.*|\[…\]|\[\.\.\.\])$", "", s)
    return s.strip()


def sentences(text):
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])", text)
    return [p.strip() for p in parts if len(p.strip()) > 25]


def parse_date(s):
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(raw):
    root = ET.fromstring(raw)
    out = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        f = {"title": "", "link": "", "desc": "", "date": None, "src": ""}
        for c in el:
            n = local(c.tag)
            if n == "title":
                f["title"] = clean(c.text)
            elif n == "link":
                f["link"] = (c.text or c.get("href") or "").strip() or f["link"]
            elif n in ("description", "summary", "encoded", "content") and len(clean(c.text)) > len(f["desc"]):
                f["desc"] = clean(c.text)
            elif n in ("pubDate", "published", "updated", "date") and not f["date"]:
                f["date"] = parse_date(c.text)
            elif n == "source":
                f["src"] = clean(c.text)
        if f["title"] and f["link"].startswith("http"):
            out.append(f)
    return out


def meta_description(url):
    try:
        page = get(url, timeout=15)[:400000].decode("utf-8", "ignore")
    except Exception:
        return ""
    best = ""
    for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:description|description|twitter:description)["\'][^>]+content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:description|description)["\']'):
        for m in re.finditer(pat, page, re.I):
            t = clean(m.group(1))
            if len(t) > len(best):
                best = t
    return best


def norm_url(u):
    p = urllib.parse.urlsplit(u)
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")).lower()


STOP = set("the and for with from into over after its new first that this will are has have can not via than more says said amid "
           "fda approves approval drug drugs biotech pharma cancer phase trial trials data study patients therapy "
           "treatment company deal plan launch news update".split())


def words(t):
    return set(re.findall(r"[a-z0-9$]{3,}", t.lower())) - STOP


def similar(a, b):
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return False
    inter = len(wa & wb)
    if inter / len(wa | wb) >= 0.6 or (inter >= 3 and inter / min(len(wa), len(wb)) >= 0.5):
        return True
    # Same lead company/drug name and at least one more shared word (e.g. "Enara raises $117M ...").
    fa, fb = (re.findall(r"[a-z0-9$]{3,}", x.lower())[:1] for x in (a, b))
    return bool(fa) and fa == fb and fa[0] not in STOP and inter >= 2


def slug(t):
    s = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
    return "-".join(s.split("-")[:8]) or "item"


def tag_item(text, extra):
    tags = list(dict.fromkeys(extra))
    for t, rx in TAG_RULES.items():
        if t not in tags and re.search(rx, text, re.I):
            tags.append(t)
    if "car-t" in tags and "cgt" not in tags:
        tags.append("cgt")
    if any(t in tags for t in TOPIC_TAGS):
        tags = [t for t in tags if t != "lifesci"] if len(tags) > 2 else tags
    return tags[:7]


def guess_kind(default, text):
    if default:
        return default
    if MFG_RX.search(text) and re.search(r"manufactur|bioprocess|CDMO|CMC|plant|facility|fill[- ]finish", text, re.I):
        return "mfg"
    if PAPER_RX.search(text):
        return "paper"
    if TRIAL_RX.search(text):
        return "trial"
    return "news"


# ---------- translation ----------
_tr_cache = {}
_tr_fail = 0


def _gtx(text):
    q = urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": "th", "dt": "t", "q": text})
    j = json.loads(get("https://translate.googleapis.com/translate_a/single?" + q, timeout=15))
    return "".join(seg[0] for seg in j[0] if seg and seg[0])


def _mymemory(text):
    q = urllib.parse.urlencode({"q": text[:480], "langpair": "en|th"})
    j = json.loads(get("https://api.mymemory.translated.net/get?" + q, timeout=15))
    t = (j.get("responseData") or {}).get("translatedText") or ""
    if not t or "MYMEMORY WARNING" in t.upper():
        raise RuntimeError("mymemory quota")
    return html.unescape(t)


def to_thai(text):
    global _tr_fail
    if not text or _tr_fail >= 6:
        return text
    if text in _tr_cache:
        return _tr_cache[text]
    for fn in (_gtx, _mymemory):
        for attempt in range(2):
            try:
                t = fn(text).strip()
                if t:
                    _tr_cache[text] = t
                    time.sleep(0.4)
                    return t
            except Exception:
                time.sleep(1.5 * (attempt + 1))
    _tr_fail += 1
    return text


# ---------- specialist translation with Claude (used when ANTHROPIC_API_KEY is set) ----------
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
RETRANSLATE_PER_RUN = int(os.environ.get("RETRANSLATE_PER_RUN", "20"))
_llm_fail = 0

TRANSLATOR_RULES = """คุณคือผู้เชี่ยวชาญด้านการแปลเฉพาะทางที่ครอบคลุมหลายด้าน ได้แก่ ไบโอเทค / การแพทย์ / กฎหมาย / การลงทุน และอื่นๆ แปลจากภาษาต้นฉบับเป็นภาษาไทยอย่างแม่นยำและเป็นมืออาชีพ
กติกา:
* รักษาความหมายเดิมและรายละเอียดเชิงเทคนิคให้ครบถ้วน ห้ามตีความเกินจริงหรือตัดสาระสำคัญออก
* ใช้ภาษาไทยที่กระชับ ชัดเจน และเป็นทางการตามบริบทของวงการนั้นๆ
* คงคำศัพท์เฉพาะ ชื่อสาร ชื่อยีน/โปรตีน ชื่อหน่วยงาน หรือรหัสมาตรฐานเป็นภาษาอังกฤษตามต้นฉบับ
* หากมีคำที่กำกวมหรือแปลได้หลายนัย ให้แปลตามบริบทหลักและใส่หมายเหตุสั้นๆ แยกไว้ท้ายคำตอบ

รูปแบบงาน: ผู้ใช้จะส่ง JSON ที่มี "title", "key" และ "points" (ข้อความภาษาอังกฤษ) ของข่าวหรืองานวิจัยหนึ่งเรื่อง
ให้ตอบเป็น JSON อย่างเดียว ไม่มีข้อความอื่น ในรูปแบบ {"title": "...", "key": "...", "points": ["...", ...], "notes": ["...", ...]}
- "points" ต้องมีจำนวนและลำดับเท่ากับต้นฉบับ แปลทีละข้อ ห้ามรวมหรือแยกข้อ
- "notes" คือหมายเหตุสั้นๆ ภาษาไทยสำหรับคำที่กำกวมหรือแปลได้หลายนัย ถ้าไม่มีให้เป็น []
- ห้ามเพิ่มข้อเท็จจริงที่ไม่มีในต้นฉบับ"""


def claude_translate(title, key, points):
    """Translate one item with the specialist rules. Returns (title, key, points, notes) or None."""
    global _llm_fail
    if not ANTHROPIC_KEY or _llm_fail >= 3:
        return None
    payload = json.dumps({"title": title, "key": key, "points": points}, ensure_ascii=False)
    body = json.dumps({"model": CLAUDE_MODEL, "max_tokens": 4000, "system": TRANSLATOR_RULES,
                       "messages": [{"role": "user", "content": payload}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    err = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                out = json.loads(r.read().decode())
            text = "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")
            j = json.loads(text[text.index("{"): text.rindex("}") + 1])
            tp = [clean(x) for x in j.get("points", [])]
            if len(tp) != len(points) or not j.get("title"):
                raise ValueError("shape mismatch")
            notes = [clean(x) for x in j.get("notes", []) if clean(x)]
            return clean(j["title"]), clean(j.get("key", "")), tp, notes[:4]
        except Exception as e:
            err = str(e)[:150]
            time.sleep(3 * (attempt + 1))
    _llm_fail += 1
    print("Claude translation failed:", err, file=sys.stderr)
    return None


def apply_translation(item, r):
    item["title"], item["key"], item["points"], notes = r
    if not item["key"]:
        item["key"] = to_thai(item.get("key_en", ""))
    if notes:
        item["tr_notes"] = notes
    else:
        item.pop("tr_notes", None)
    item["tr"] = "claude"


def translate_item(item):
    """Fill the Thai fields: Claude with the specialist rules if available, else machine translation."""
    r = claude_translate(item["title_en"], item["key_en"], item["points_en"])
    if r:
        apply_translation(item, r)
        return
    item["title"] = to_thai(item["title_en"])
    item["key"] = to_thai(item["key_en"])
    item["points"] = [to_thai(p) for p in item["points_en"]]
    item["tr"] = "mt"


# ---------- collect ----------
def collect_feeds(log, since):
    cands = []
    for name, url, kind, extra, need_topic, prio in FEEDS:
        try:
            entries = parse_feed(get(url))
            log["feeds"][name] = {"ok": True, "entries": len(entries)}
        except Exception as e:
            log["feeds"][name] = {"ok": False, "error": str(e)[:200]}
            continue
        kept = 0
        for f in entries:
            d = f["date"]
            long_life = any(t in LONG_LIFE for t in extra)
            limit = since - dt.timedelta(days=30) if long_life else since
            if name.startswith("Nature"):
                limit = since - dt.timedelta(days=4)  # journals post date-only stamps; duplicates are skipped later
            if d and d < limit:
                continue
            if not d:
                d = dt.datetime.now(dt.timezone.utc)
            title = f["title"]
            source = name
            if name.startswith("Google News"):
                m = re.match(r"(.*) - ([^-]{2,60})$", title)
                if m:
                    title, source = m.group(1).strip(), m.group(2).strip()
                source = f["src"] or source
                f["desc"] = ""  # Google News descriptions only repeat the title
            elif name.startswith("Nature"):
                # Nature feed text is "<Journal>, Published online: <date>; doi:<doi><title>"; keep only real summary text.
                f["desc"] = re.sub(r"^.*?doi:\S+\s*", "", f["desc"]).strip()
                if similar(f["desc"], title) or len(f["desc"]) < 40:
                    f["desc"] = ""
            text = title + " " + f["desc"]
            matched = set(tag_item(text, []))
            if need_topic and not matched & TOPIC_TAGS:
                continue
            if name.startswith("Nature"):
                if re.match(r"(Author|Publisher)? ?Correction|Retraction|Addendum|Erratum|Expression of Concern", title, re.I):
                    continue
                if not matched & NATURE_TAGS:
                    continue  # Nature also runs careers, columns and non-biomedical news
            if not matched & (TOPIC_TAGS | {"lifesci", "research"}):
                continue
            tags = tag_item(text, extra)
            cands.append({"title": title, "url": f["link"], "desc": f["desc"], "date": d, "source": source,
                          "kind": guess_kind(kind, text), "tags": tags, "prio": prio, "feed": name})
            kept += 1
        log["feeds"][name]["kept"] = kept
    return cands


def collect_pubmed(log):
    cands = []
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    for q, tags in PUBMED_QUERIES:
        name = "PubMed: " + tags[0]
        try:
            term = f"({q}) AND ({PUBMED_JOURNALS})"
            s = json.loads(get(base + "esearch.fcgi?" + urllib.parse.urlencode(
                {"db": "pubmed", "term": term, "reldate": 3, "datetype": "edat", "retmax": 5, "retmode": "json", "sort": "date"})))
            ids = s["esearchresult"]["idlist"]
            if not ids:
                log["feeds"][name] = {"ok": True, "entries": 0, "kept": 0}
                continue
            time.sleep(0.5)
            root = ET.fromstring(get(base + "efetch.fcgi?" + urllib.parse.urlencode(
                {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"})))
            n = 0
            for art in root.iter("PubmedArticle"):
                pmid = art.findtext(".//PMID")
                title = clean("".join(art.find(".//ArticleTitle").itertext())) if art.find(".//ArticleTitle") is not None else ""
                abstract = " ".join(clean("".join(a.itertext())) for a in art.iter("AbstractText"))
                journal = art.findtext(".//Journal/ISOAbbreviation") or art.findtext(".//Journal/Title") or "PubMed"
                if not title or not pmid or not abstract:
                    continue
                cands.append({"title": title.rstrip("."), "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/", "desc": abstract,
                              "date": dt.datetime.now(dt.timezone.utc), "source": f"{journal} (PubMed)", "kind": "paper",
                              "tags": tag_item(title + " " + abstract, tags), "prio": 6, "feed": name})
                n += 1
            log["feeds"][name] = {"ok": True, "entries": len(ids), "kept": n}
            time.sleep(0.5)
        except Exception as e:
            log["feeds"][name] = {"ok": False, "error": str(e)[:200]}
    return cands


def build_item(c, today, slot, used_ids):
    desc = c["desc"]
    if len(desc) < 160 and not c["feed"].startswith("PubMed"):
        md = meta_description(c["url"])
        if len(md) > len(desc):
            desc = md
    sents = [s for s in sentences(desc) if not similar(s, c["title"])]
    if not sents and desc and not similar(desc, c["title"]):
        sents = [desc]
    key_en = (sents[0] if sents else c["title"])
    if len(key_en.split()) > 40:
        key_en = " ".join(key_en.split()[:40]).rstrip(",;:") + "…"
    points_en = sents[:6]
    if not points_en:
        points_en = [c["title"] + "."]
    points_en.append(f"Source: {c['source']}, {c['date'].astimezone(BKK):%Y-%m-%d}. Summary taken from the source's own text; open the original for full details.")
    base = slug(c["title"])
    iid, n = base, 2
    while iid in used_ids:
        iid, n = f"{base}-{n}", n + 1
    used_ids.add(iid)
    item = {
        "id": iid, "kind": c["kind"], "date": c["date"].astimezone(BKK).strftime("%Y-%m-%d"),
        "added": today, "added_time": slot, "source": c["source"], "url": c["url"],
        "title": "", "title_en": c["title"],
        "key": "", "key_en": key_en,
        "tags": c["tags"],
        "points": [], "points_en": points_en,
        "auto": True,
    }
    translate_item(item)
    return item


def prune(items, today):
    t = dt.date.fromisoformat(today)
    keep = []
    for i in items:
        try:
            age = (t - dt.date.fromisoformat(i.get("date", today))).days
        except ValueError:
            age = 0
        limit = 180 if LONG_LIFE & set(i.get("tags", [])) else KEEP_DAYS
        if age <= limit:
            i["_age"] = age
            keep.append(i)
    keep.sort(key=lambda i: (i.get("date", ""), i.get("added", "")), reverse=True)
    keep = keep[:MAX_ITEMS]
    recent = [i for i in keep if i["_age"] <= RECENT_DAYS]
    old = [i for i in keep if i["_age"] > RECENT_DAYS]
    for i in keep:
        i.pop("_age", None)
    return recent, old


def weekly(data, now):
    """Friday afternoon: simple editor summary from the week's items (no LLM)."""
    if now.weekday() != 4 or now.hour < 12:
        return
    mon = (now - dt.timedelta(days=4)).date()
    start, end = mon.isoformat(), now.date().isoformat()
    week = [i for i in data["items"] if start <= max(i.get("date", ""), i.get("added", "")) <= end]
    if not week:
        return
    score = lambda i: (len(set(i.get("tags", [])) & TOPIC_TAGS) + (2 if not i.get("auto") else 0) + len(i.get("points", [])) / 4)
    picked, seen_tags = [], set()
    for i in sorted(week, key=score, reverse=True):
        main = next((t for t in i.get("tags", []) if t in TOPIC_TAGS), "x")
        if main in seen_tags and len(picked) < 4:
            continue
        seen_tags.add(main)
        picked.append(i)
        if len(picked) == 6:
            break
    iso = now.isocalendar()
    mths = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
    nxt = [c for c in data.get("calendar", []) if c.get("date", "") > end][:2]
    entry = {
        "id": f"{iso[0]}-w{iso[1]:02d}", "start": start, "end": end,
        "title": f"สรุปสัปดาห์ {mon.day}–{now.day} {mths[now.month]} {now.year}",
        "title_en": f"Week of {mon:%b} {mon.day}–{now.day}, {now.year}",
        "summary": [i.get("key") or i.get("title") for i in picked],
        "summary_en": [i.get("key_en") or i.get("title_en") for i in picked],
        "watch": "สัปดาห์หน้า: " + "; ".join(c.get("label", "") for c in nxt) if nxt else "",
        "watch_en": "Next: " + "; ".join(c.get("label_en", "") for c in nxt) if nxt else "",
        "top": [i["id"] for i in picked],
        "auto": True,
    }
    w = [x for x in data.get("weekly", []) if x.get("id") != entry["id"]]
    w.append(entry)
    data["weekly"] = sorted(w, key=lambda x: x.get("end", ""))[-8:]


def main():
    now = now_bkk()
    today = now.date().isoformat()
    slot = os.environ.get("SLOT") or ("07:00" if now.hour < 12 else "16:00")
    with open(DATA, encoding="utf-8") as fh:
        data = json.load(fh)
    items = data.get("items", [])
    try:
        with open(ARCHIVE, encoding="utf-8") as fh:
            arch = json.load(fh).get("items", [])
    except (OSError, ValueError):
        arch = []
    ids = {i["id"] for i in items}
    items = items + [i for i in arch if i.get("id") not in ids]

    # Look back to the previous update, with a 12-hour overlap (duplicates are filtered anyway).
    try:
        last = dt.datetime.fromisoformat(f"{data['updated']}T{data.get('updated_time', '07:00')}:00+07:00")
    except Exception:
        last = now - dt.timedelta(days=1)
    since = min(last, now - dt.timedelta(hours=12)) - dt.timedelta(hours=12)

    log = {"run": now.isoformat(timespec="seconds"), "slot": slot, "since": since.isoformat(timespec="minutes"), "feeds": {}}
    cands = collect_feeds(log, since) + collect_pubmed(log)

    seen_urls = {norm_url(i.get("url", "")) for i in items}
    titles = [i.get("title_en") or i.get("title", "") for i in items]
    used_ids = {i["id"] for i in items}
    cands.sort(key=lambda c: (c["prio"], len(set(c["tags"]) & TOPIC_TAGS), c["date"]), reverse=True)
    chosen, per_src = [], {}
    for c in cands:
        u = norm_url(c["url"])
        if u in seen_urls or any(similar(c["title"], t) for t in titles):
            continue
        if per_src.get(c["source"], 0) >= PER_SOURCE:
            continue
        seen_urls.add(u)
        titles.append(c["title"])
        per_src[c["source"]] = per_src.get(c["source"], 0) + 1
        chosen.append(c)
        if len(chosen) >= MAX_NEW:
            break

    new = []
    for c in chosen:
        try:
            new.append(build_item(c, today, slot, used_ids))
        except Exception as e:
            log.setdefault("errors", []).append(f"{c['url']}: {e}"[:200])

    # Re-translate earlier machine-translated items with the specialist rules, newest first.
    if ANTHROPIC_KEY:
        redo = [i for i in items if i.get("auto") and i.get("tr") != "claude" and i.get("points_en")]
        redo.sort(key=lambda i: (i.get("date", ""), i.get("added", "")), reverse=True)
        done = 0
        for i in redo[:RETRANSLATE_PER_RUN]:
            i["points_en"] = [p.replace(" and machine translated;", ";") for p in i["points_en"]]
            r = claude_translate(i.get("title_en", ""), i.get("key_en", ""), i["points_en"])
            if not r:
                break
            apply_translation(i, r)
            done += 1
        log["retranslated"] = done
    log["translator"] = "claude" if ANTHROPIC_KEY and _llm_fail < 3 else "machine"

    data["items"], old_items = prune(new + items, today)
    data["calendar"] = [c for c in data.get("calendar", []) if (c.get("end") or c.get("date", "")) >= today]
    weekly(data, now)
    data["updated"] = today
    data["updated_time"] = slot
    data["next_update"] = today if slot == "07:00" else (now.date() + dt.timedelta(days=1)).isoformat()

    log["candidates"] = len(cands)
    log["added"] = len(new)
    log["translation_failures"] = _tr_fail
    log["new_ids"] = [i["id"] for i in new]

    tmp = DATA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    json.load(open(tmp, encoding="utf-8"))  # validate
    os.replace(tmp, DATA)
    arc = {"note": "Items older than %d days (kept up to %d days; dc/probio/patent up to 180). Loaded by index.html after data.json." % (RECENT_DAYS, KEEP_DAYS), "updated": today, "items": old_items}
    with open(ARCHIVE + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(arc, fh, ensure_ascii=False, indent=1)
    os.replace(ARCHIVE + ".tmp", ARCHIVE)
    with open(LOG, "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=1)
    print(json.dumps(log, ensure_ascii=False, indent=1))
    ok = sum(1 for f in log["feeds"].values() if f.get("ok"))
    if ok == 0:
        print("All sources failed", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
