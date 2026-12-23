#!/usr/bin/env python3
"""Update data.json from public RSS feeds and PubMed, without using Claude.

Runs in GitHub Actions twice a day (see .github/workflows/update-news.yml).
Standard library only. Every network step is best effort: a feed that fails is
skipped and logged in update-log.json, and the run still writes data.json.

What it does:
1. Reads RSS/Atom feeds (news sites, FDA, EMA, Google News searches) and PubMed.
2. Keeps items that match the dashboard's topics, tags them by keyword rules,
   and guesses the kind (news / paper / trial / mfg).
3. Skips duplicates (same id, url or a very similar title).
4. Builds the key takeaway and at least MIN_POINTS detail bullets from the feed's own
   summary text. When that is short it also reads the article page (Google News links
   are resolved to the publisher first). When only a headline can be read, the item says so
   instead of being padded. Abstracts always keep their findings and conclusion.
5. Machine-translates the English text to Thai (free Google Translate endpoint,
   MyMemory as backup), with names, codes and specialist terms protected (thai_text.py).
   If both fail, the Thai fields keep the English text.
   With STORIES=on and a GEMINI_API_KEY, a few items per run get a Thai explainer (thai_story.py).
6. Keeps items for 45 days (dc/probio/patent 180, Thai partnerships 365): the last 30 days in data.json,
   older ones in archive.json. Prunes past calendar entries, adds the Friday weekly summary,
   and sets updated / updated_time so the Vercel cron sends the push alert.
"""
import base64
import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import thai_story
from thai_text import (HEADLINE_ONLY_EN, HEADLINE_ONLY_TH, PADDING_RX, SOURCE_NOTE_EN, abstract_sentences, fix_known,
                       fixed_line, protect, restore, takeaway, thai_date)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data.json")
LOG = os.path.join(ROOT, "update-log.json")
ARCHIVE = os.path.join(ROOT, "archive.json")
THAI_DEALS = os.path.join(ROOT, "scripts", "thai_deals.json")  # hand-checked Thai partnership stories
UA = "Mozilla/5.0 (compatible; TI-Dispatch-updater/1.0; +https://ti-dispatch.vercel.app/)"
BKK = dt.timezone(dt.timedelta(hours=7))

MAX_NEW = int(os.environ.get("MAX_NEW", "16"))
REGION_MIN = 2   # up to this many new items per run are kept aside for each non-US region (see REGION)
PER_SOURCE = 4
MAX_ITEMS = 3000  # safety cap only; retention is by age (see prune)
RECENT_DAYS = 30  # items newer than this stay in data.json; older ones move to archive.json
KEEP_DAYS = 45    # search window on the page (dc/probio/patent: 180, thaideal: 365)
MIN_POINTS = int(os.environ.get("MIN_POINTS", "5"))  # detail bullets per item, source line included
MAX_CONTENT = 7   # bullets taken from the source text (the source line is added after them)
BACKFILL_PER_RUN = int(os.environ.get("BACKFILL_PER_RUN", "150"))  # earlier items given more bullets per run
BACKFILL_SECONDS = int(os.environ.get("BACKFILL_SECONDS", "540"))  # ...and at most this long per run

SCIENCE_MIN = 2     # slots per run kept for the broader science topics (SCIENCE_QUERIES and SCIENCE_FEEDS)
STORIES = os.environ.get("STORIES", "off").lower() == "on"
STORY_NEW = int(os.environ.get("STORY_NEW", "5"))            # Thai explainers for new items, per run
STORY_BACKFILL = int(os.environ.get("STORY_BACKFILL", "5"))  # ...and for research already on the site
REPAIR_SECONDS = int(os.environ.get("REPAIR_SECONDS", "420"))  # time per run for redoing earlier machine translations
TEXT_VERSION = 2    # items translated under older rules are redone


def gnews(q):
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q + " when:3d", "hl": "en-US", "gl": "US", "ceid": "US:en"})


def gnews_th(q, days=3):
    """Google News, Thai edition: headlines come back in Thai."""
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": f"{q} when:{days}d", "hl": "th", "gl": "TH", "ceid": "TH:th"})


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
    ("Nature Aging", "https://www.nature.com/nataging.rss", "paper", ["research"], True, 5),
    ("Nature Reviews Bioengineering", "https://www.nature.com/natrevbioeng.rss", "paper", ["research"], True, 5),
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
    # ---- Europe ----
    ("PharmaTimes", "https://pharmatimes.com/feed/", None, [], True, 6),
    ("Labiotech.eu", "https://www.labiotech.eu/feed/", None, [], True, 6),
    ("MHRA", "https://www.gov.uk/government/organisations/medicines-and-healthcare-products-regulatory-agency.atom", "news", ["reg"], True, 7),
    ("Google News: European Pharmaceutical Review", gnews("site:europeanpharmaceuticalreview.com"), None, [], True, 5),
    # ---- China ----
    ("Google News: BioCentury China", gnews("site:biocentury.com (China OR Chinese)"), "news", ["asia"], True, 6),
    ("Google News: PharmaShots", gnews("site:pharmashots.com"), None, [], True, 5),
    ("Google News: Yicai Global", gnews("site:yicaiglobal.com (pharmaceutical OR biotech OR drug OR medical)"), "news", ["asia"], False, 5),
    ("Google News: NMPA / CDE", gnews('NMPA OR "National Medical Products Administration" OR "Center for Drug Evaluation" China (approval OR approves OR accepted)'), "news", ["asia", "reg"], False, 6),
    # ---- Japan / Korea ----
    ("Google News: Nikkei Asia", gnews("site:asia.nikkei.com (pharmaceutical OR drug OR biotech OR drugmaker)"), "news", ["asia"], False, 5),
    ("Google News: PMDA", gnews('PMDA OR "Japan\'s health ministry" OR MHLW (drug OR approval OR approves)'), "news", ["asia", "reg"], False, 6),
    ("Korea Biomedical Review", "https://www.koreabiomed.com/rss/allArticle.xml", "news", ["asia"], True, 6),
    ("Google News: BioSpectrum Asia", gnews("site:biospectrumasia.com"), "news", ["asia"], True, 5),
    # ---- India ----
    ("Google News: ETPharma", gnews("site:pharma.economictimes.indiatimes.com"), "news", ["asia"], True, 5),
    ("Google News: Express Pharma", gnews("site:expresspharma.in"), "news", ["asia"], True, 5),
    # ---- Thailand (Thai-language headlines, translated to English for tagging) ----
    ("Google News: Thai FDA", gnews_th('"อย." OR "สำนักงานคณะกรรมการอาหารและยา" (ยา OR วัคซีน OR ขึ้นทะเบียน OR อนุมัติ)'), "news", ["asia", "reg"], False, 5),
    ("Google News: NSTDA / BIOTEC", gnews_th('สวทช. OR ไบโอเทค OR BIOTEC (วิจัย OR วัคซีน OR ยา OR เทคโนโลยีชีวภาพ)'), "news", ["asia"], False, 5),
    ("Google News: Prachachat health", gnews_th('site:prachachat.net (ยา OR วัคซีน OR เภสัช OR โรงพยาบาล OR ไบโอเทค)'), "news", ["asia"], False, 4),
    # ---- Thai partnerships: co-investment, licensing, technology transfer (kept only when is_thai_deal() agrees) ----
    ("Google News: Thai deals probiotic", gnews_th('(โพรไบโอติก OR โพรไบโอติกส์ OR โพสต์ไบโอติก OR จุลินทรีย์สายพันธุ์ไทย) (ลงนาม OR ร่วมมือ OR ผนึก OR จับมือ OR ถ่ายทอดเทคโนโลยี OR อนุญาตให้ใช้สิทธิ OR ร่วมทุน)', 7), "news", ["asia"], False, 6),
    ("Google News: Thai deals cell therapy", gnews_th('("CAR-T" OR เซลล์บำบัด OR ยีนบำบัด OR สเต็มเซลล์ OR ATMP OR ภูมิคุ้มกันบำบัด) (ลงนาม OR ร่วมมือ OR ผนึก OR จับมือ OR ถ่ายทอดเทคโนโลยี OR ร่วมทุน OR ลงทุน OR ถือหุ้น)', 7), "news", ["asia"], False, 6),
    ("Google News: Thai deals medicines", gnews_th('(ยาชีววัตถุ OR ไบโอซิมิลาร์ OR วัคซีน OR ยามะเร็ง OR ผลิตยา OR วิจัยยา OR เภสัชกรรม OR ชีวเภสัชภัณฑ์) (ลงนาม OR ร่วมทุน OR ถ่ายทอดเทคโนโลยี OR อนุญาตให้ใช้สิทธิ OR MOU)', 7), "news", ["asia"], False, 6),
    ("Google News: Thai deals (English)", gnews('(Thailand OR Thai) (pharmaceutical OR biotech OR "cell therapy" OR "CAR-T" OR probiotic OR biosimilar OR vaccine) (partnership OR MOU OR licensing OR "joint venture" OR "technology transfer")'), "news", ["asia"], False, 6),
    # ---- Primary sources: company press releases ----
    # GlobeNewswire's own RSS answers 403 to GitHub Actions, so it is read through Google News.
    ("Google News: GlobeNewswire", gnews("site:globenewswire.com (biotech OR therapeutics OR pharmaceuticals) (trial OR FDA OR approval OR data)"), None, [], True, 4),
    ("Google News: Business Wire", gnews("site:businesswire.com (biotech OR therapeutics OR pharmaceuticals) (trial OR FDA OR approval)"), None, [], True, 4),
    # ---- Preprints (NOT peer reviewed: tagged "preprint" and labelled in the summary) ----
    ("medRxiv: oncology", "https://connect.medrxiv.org/medrxiv_xml.php?subject=Oncology", "paper", ["preprint", "research"], True, 3),
    ("bioRxiv: immunology", "https://connect.biorxiv.org/biorxiv_xml.php?subject=immunology", "paper", ["preprint", "research"], True, 3),
    ("bioRxiv: cancer biology", "https://connect.biorxiv.org/biorxiv_xml.php?subject=cancer_biology", "paper", ["preprint", "research"], True, 3),
]

# Feeds outside the US: each region gets up to REGION_MIN slots per run before the rest is filled by priority,
# so the high-priority US feeds do not take all MAX_NEW slots.
REGION = {
    "EMA": "eu", "PharmaTimes": "eu", "Labiotech.eu": "eu", "MHRA": "eu", "Google News: European Pharmaceutical Review": "eu",
    "Google News: China licensing": "cn", "Google News: BioCentury China": "cn", "Google News: PharmaShots": "cn",
    "Google News: Yicai Global": "cn", "Google News: NMPA / CDE": "cn",
    "Google News: Nikkei Asia": "jpkr", "Google News: PMDA": "jpkr", "Korea Biomedical Review": "jpkr", "Google News: BioSpectrum Asia": "jpkr",
    "Google News: ETPharma": "in", "Google News: Express Pharma": "in",
    "Google News: Thailand": "th", "Google News: Thai pharma": "th", "Google News: Thai FDA": "th",
    "Google News: NSTDA / BIOTEC": "th", "Google News: Prachachat health": "th",
    # Own slots, so partnership stories do not compete with other Thai news.
    "Google News: Thai deals probiotic": "thdeal", "Google News: Thai deals cell therapy": "thdeal",
    "Google News: Thai deals medicines": "thdeal", "Google News: Thai deals (English)": "thdeal",
}
THAI_DEAL_FEEDS = {n for n, r in REGION.items() if r == "thdeal"}
THAI_DEAL_DAYS = 7  # these stories are often indexed late; duplicates are skipped anyway
THAI_FEEDS = {"Google News: Thai FDA", "Google News: NSTDA / BIOTEC", "Google News: Prachachat health"} | (
    THAI_DEAL_FEEDS - {"Google News: Thai deals (English)"})
THAI_PER_FEED = 15  # Thai headlines translated per feed per run (keeps the free translator within its limits)
# Broad feeds (general Asian/Thai news searches) must also show a clear biopharma/medical signal,
# because "Thai", "approval" or "deal" alone also match politics, markets, sport and travel.
BROAD_FEEDS = {n for n, _, _, _, need, _ in FEEDS if not need} | set(THAI_FEEDS) | {
    "Google News: BioSpectrum Asia", "Google News: ETPharma", "Google News: Express Pharma", "Korea Biomedical Review"}
BIO_TAGS = {"car-t", "dc", "cgt", "io", "probio", "glp1", "autoimmune", "neuro", "vaccine", "patent", "mab", "modality", "biosim", "onc"}
BIO_RX = re.compile(r"drug|pharma|biotech|biolog|biosimilar|therap|vaccin|medicin|clinical|\btrials?\b|patient|disease|cancer|tumou?r|"
                    r"oncolog|antibod|\bcells?\b|\bgenes?\b|genom|diagnos|\bFDA\b|\bEMA\b|NMPA|PMDA|MFDS|CDSCO|MHRA|\bCDMO\b|"
                    r"microbio|probiotic|syndrome|infection|virus|obesity|diabetes|Alzheimer|hepatitis|"
                    r"ยา|วัคซีน|เภสัช|มะเร็ง|ชีวภาพ|ผู้ป่วย|โรค", re.I)
# Never wanted, from any feed (checked on the English and the Thai headline).
SPORTS_RX = re.compile(r"football|soccer|futsal|\bNFL\b|\bNBA\b|\bMLB\b|\bNHL\b|basketball|baseball|volleyball|badminton|tennis|\bgolf|"
                       r"cricket|rugby|Olympic|Premier League|Champions League|\bFIFA\b|\bUEFA\b|\bUFC\b|\bboxing\b|Muay Thai|"
                       r"marathon|SEA Games|Formula 1|\bF1\b|MotoGP|ฟุตบอล|บอลไทย|ฟุตซอล|กีฬา|นักเตะ|ทีมชาติ|ซีเกมส์|วอลเลย์บอล|"
                       r"แบดมินตัน|มวยไทย|ไทยลีก|พรีเมียร์ลีก", re.I)
# Items already published that are off-topic; removed from data.json/archive.json on the next run.
REMOVE_IDS = {
    "coach-boy-supachai-opens-his-perspective-on-thai", "video-students-in-ho-chi-minh-city-will",
    "japan-s-murata-eyes-ai-agents-as-electronic", "european-stock-markets-stabilize-after-ecb-raises-funds",
    "two-chinese-among-three-arrested-in-fathers-for", "thai-hoteliers-oppose-easing-licence-rules-on-safety",
    "mass-manufacturable-448-gbps-class-monolithic-germanium-photodetectors",
    "neglected-carbon-leakage-across-global-metal-recycling-supply",
    "medqu-mica-acquisition-by-biolab-farma-gen-ricos", "150-million-injection-devices-annual-capacity",
    "shaily-engineering-abu-dhabi-plant",
    # Thailand & Asia clean-up 2026-12-21: stock tips, PR fluff, market-report ads, apps, animal health, devices
    "top-value-biotechs-to-accumulate-in-2027", "fda-sends-happy-new-year-2027-gift-of",
    "the-ncpo-joins-forces-with-the-fda-to", "launching-line-man-health-consult-with-doctors-and",
    "line-man-wongnai-acquires-health-at-work-to", "zaynich-fda-approval-archives",
    "stat-from-two-investors-a-look-at-the", "hong-kong-stock-market-update-genscript-biotech-01548",
    "celltrion-rises-27-as-south-korea-s-kospi", "japan-cell-therapy-market-global-market-to-reach",
    "datam-intelligence-launches-mesenchymal-stem-cells-market-report", "siam-terra-promotes-human-capital-turning-thailand-into",
    "scivision-biotech-secures-china-nmpa-approval-for-lidocaine", "washington-risks-squandering-a-2-trillion-biotech-opportunity",
    "endpoints-at-jpm-how-we-re-defining-the", "japanese-pickle-waste-has-probiotic-effects-on-broiler",
    # Other off-topic or duplicate items (2026-12-21): admin notices, devices, health IT, sponsored pieces
    "new-data-2026-on-renting-buying-or-financing",
    "ema-business-hours-over-holiday-period",
    "call-for-expressions-of-interest-for-representatives-of",
    "guidance-medical-devices-list-of-uk-approved-bodies",
    "merit-medical-s-750m-acquisition-leads-as-j",
    "stat-epic-s-lobbying-over-ai-laws-in",
    "arul-health-raises-2m-to-build-a-personal",
    "fda-grants-first-authorizations-for-xylazine-detection-tests",
    "mastering-latin-america-s-supply-chains-to-unlock",
    "fda-approves-glemway-a-new-weekly-weight-loss",
    "us-fda-approves-novo-nordisk-s-glemway-for",
}
# Sources never used (entertainment / general Thai news portals), matched on the source name and the link.
BLOCKED_SOURCES_RX = re.compile(r"kapook|\bch7\.com|ช่อง ?7|\bCh(annel)? ?7\b", re.I)


# Thailand & Asia items are kept only when their own text matches one of the dashboard's topics
# (every category on the site except "asia" itself). Feed tags such as "reg" from the Thai FDA search
# do not count, because those searches also return crime, celebrity and general news.
ASIA_TOPICS = {"car-t", "dc", "cgt", "io", "probio", "glp1", "ai", "autoimmune", "neuro", "vaccine", "mab", "modality",
               "fda", "reg", "biosim", "patent", "onc", "research", "deal", "mfg", "lifesci", "preprint"}
# Illegal-drug and crime stories ("drugs" also matches the lifesci rule); never wanted from any feed.
CRIME_RX = re.compile(r"drug (trafficking|traffickers?|dealers?|dealing|smuggl\w*|bust|gang|haunt\w*|addict\w*|lords?)|"
                      r"(dealing|carrying|smuggling|selling) drugs|airstrike|narcotic|methamphetamine|\bmeth\b|\bya ?ba\b|"
                      r"cocaine|heroin|ยาเสพติด|ยาบ้า|ค้ายา", re.I)


def asia_off_topic(tags, text):
    """True for an Asia item whose text matches none of the listed topics."""
    if "asia" not in tags or "preprint" in tags:
        return False
    return not any(re.search(TAG_RULES[t], text, re.I) for t in ASIA_TOPICS if t in TAG_RULES)


def off_topic(item):
    """True for published items that should not be on the site (sport, crime, URL-slug headlines, listed ids, Asia items with no topic)."""
    if item.get("id") in REMOVE_IDS or BLOCKED_SOURCES_RX.search(item.get("source", "") + " " + item.get("url", "")):
        return True
    t_en, t_th = item.get("title_en", ""), item.get("title", "")
    if asia_off_topic(item.get("tags", []), " ".join([t_en, item.get("key_en", "")] + item.get("points_en", []))):
        return True
    return bool(SPORTS_RX.search(t_en + " " + t_th) or CRIME_RX.search(t_en + " " + t_th)) or (t_en.count("+") >= 3 and " " not in t_en)


# "thaideal": a Thai organisation + a partnership/licensing/investment word + a medicine or biotech word, all in the
# headline (English or Thai). Bare "ยา" is not used because it also sits inside มหาวิทยาลัย and พัทยา.
TH_PLACE_RX = re.compile(r"Thailand|\bThai\b|Bangkok|\bGPO\b|Government Pharmaceutical|Mahidol|Chulalongkorn|\bChula\b|Siriraj|Ramathibodi|"
                         r"Srinakharinwirot|\bSWU\b|Khon Kaen|Chiang Mai|Prince of Songkla|Kasetsart|Thammasat|Chulabhorn|NSTDA|\bBIOTEC\b|TILSNA|"
                         r"\bBDMS\b|Siam Bio|Genepeutic|GNPT|MEDEZE|Medical Investment Hub|Innobic|ไทย|มหาวิทยาลัย|จุฬา|มหิดล|ศิริราช|รามาธิบดี|มศว|(?<![ก-๙])ม\.|(?<![ก-๙])มช\.|(?<![ก-๙])มข\.|"
                         r"องค์การเภสัช|อภ\.|สธ\.|(?<![ก-๙])อย\.|สวทช|ไบโอเทค|สยามไบโอ|เจเนพูติก|เมดีซ", re.I)
DEAL_RX = re.compile(r"\bMOUs?\b|memorandum|joint venture|co-?invest|\binvest(s|ed|ment)?\b|licen[sc]|technology transfer|transfers? technology|partner|"
                     r"collaborat|cooperat|commerciali[sz]|join(s|ed)? (hands|forces)|team(s|ed)? up|sign(s|ed)?\b|\bstake\b|acqui|ลงนาม|ร่วมทุน|ร่วมลงทุน|ลงทุน|"
                     r"ถ่ายทอดเทคโนโลยี|เชิงพาณิชย์|ใช้สิทธิ|ผนึก|จับมือ|ร่วมมือ|บันทึกความเข้าใจ|เอ็มโอยู|ถือหุ้น|ซื้อหุ้น", re.I)
DEAL_BIO_RX = re.compile(r"\bdrugs?\b|pharmaceutical|\bmedicines\b|biotech|biologic|biopharm|biosimilar|vaccin|probiotic|postbiotic|microbiome|CAR[- ]?T\b|"
                         r"(cell|gene|immuno)[- ]?therap|stem cell|antibod|exosome|\bATMPs?\b|clinical (trial|research)|cancer (drug|treatment|therap|vaccine)|"
                         r"ไบโอติก|เซลล์บำบัด|ยีนบำบัด|สเต็มเซลล์|เซลล์ต้นกำเนิด|ภูมิคุ้มกันบำบัด|วัคซีน|ชีววัตถุ|ชีวเภสัช|ไบโอซิมิลาร์|แอนติบอดี|"
                         r"ยามะเร็ง|รักษามะเร็ง|รักษาโรคมะเร็ง|เภสัชกรรม|ความมั่นคงด้านยา|ความมั่นคงทางยา|ผลิตยา|วิจัยยา|พัฒนายา|นวัตกรรมยา|วิจัยทางคลินิก|วิจัยคลินิก|"
                         r"\b(GSK|Roche|Bayer|MSD|Sandoz|Pfizer|Novartis|AstraZeneca|Sanofi|Takeda|Novo Nordisk|Lilly)\b", re.I)
DEAL_SKIP_RX = re.compile(r"poultry|chicken|broiler|swine|\bpigs?\b|shrimp|livestock|aquacultur|veterinar|animal|\bpets?\b|cannabis|"
                          r"ไก่|สุกร|หมู|กุ้ง|ปศุสัตว์|อาหารสัตว์|สัตว์เลี้ยง|สัตว์น้ำ|กัญชา", re.I)


def is_thai_deal(title, title_th=""):
    """True when the headline reports a Thai medicine/biotech partnership, license, technology transfer or investment."""
    t = title + " " + title_th
    return all(rx.search(t) for rx in (TH_PLACE_RX, DEAL_RX, DEAL_BIO_RX)) and not DEAL_SKIP_RX.search(t)


def similar_th(a, b):
    """Same press release under slightly different Thai headlines (Thai has no spaces between words, so compare letter trigrams)."""
    ga, gb = ({x[i:i + 3] for i in range(len(x) - 2)} for x in (re.sub(r"[^ก-๙a-z0-9]", "", t.lower()) for t in (a, b)))
    return min(len(ga), len(gb)) >= 15 and len(ga & gb) / min(len(ga), len(gb)) >= 0.55


# Names that identify a deal, so one signing reported by several outlets is taken once.
DEAL_NAMES = {k: re.compile(v, re.I) for k, v in {
    "gpo": r"\bGPO\b|Government Pharmaceutical|องค์การเภสัช|อภ\.", "moph": r"Public Health|สธ\.|กระทรวงสาธารณสุข|Medical Investment Hub",
    "bdms": r"BDMS|Bangkok Dusit", "genepeutic": r"Genepeutic|GNPT|เจเนพูติก", "siambio": r"Siam Bio|สยามไบโอ", "medeze": r"MEDEZE|เมดีซ",
    "mahidol": r"Mahidol|มหิดล", "siriraj": r"Siriraj|ศิริราช", "rama": r"Ramathibodi|รามาธิบดี", "chula": r"\bChula|จุฬาฯ|จุฬาลงกรณ์",
    "swu": r"Srinakharinwirot|\bSWU\b|มศว", "livplus": r"Li[fv]e?plus|ลิฟพลัส", "greater": r"Greater Pharma|เกร๊ทเตอร์", "kmp": r"\bK\.?M\.?P|เค\.?เอ็ม\.?พี",
    "sandoz": r"Sandoz|แซนดอส", "gsk": r"\bGSK", "roche": r"Roche|โรช", "bayer": r"Bayer|ไบเออร์", "msd": r"\bMSD\b|เอ็มเอสดี", "novo": r"Novo Nordisk|โนโว",
    "innobic": r"Innobic|อินโนบิก", "oxford": r"Oxford|ออกซ์ฟอร์ด", "tufts": r"Tufts", "wincell": r"Wincell|วินเซลล์"}.items()}


def same_deal(a, date_a, b, date_b):
    """Two headlines within 14 days of each other that name the same two (or more) organisations."""
    na, nb = ({k for k, rx in DEAL_NAMES.items() if rx.search(t)} for t in (a, b))
    try:
        gap = abs((dt.date.fromisoformat(date_a) - dt.date.fromisoformat(date_b)).days)
    except ValueError:
        return False
    return gap <= 14 and len(na & nb) >= 2


def load_thai_deals(items, today):
    """Hand-checked stories from scripts/thai_deals.json that are not on the site yet and are still within their keep time."""
    try:
        with open(THAI_DEALS, encoding="utf-8") as fh:
            deals = json.load(fh)["items"]
    except (OSError, ValueError, KeyError):
        return []
    ids, urls = {i.get("id") for i in items}, {norm_url(i.get("url", "")) for i in items}
    recent, old = prune([d for d in deals if d["id"] not in ids and norm_url(d["url"]) not in urls], today)
    return recent + old


PREPRINT_NOTE = "Preprint: not yet peer reviewed. Findings are preliminary and may change; do not treat them as established evidence."

# ClinicalTrials.gov API v2: newly registered interventional studies in the dashboard's core topics.
CTGOV_QUERIES = [
    ('"CAR-T" OR "chimeric antigen receptor" OR "dendritic cell vaccine"', ["car-t", "cgt"]),
    ('bispecific OR "antibody-drug conjugate" OR "antibody drug conjugate"', ["modality", "mab", "onc"]),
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

# Broader science topics: tissue repair, gut and immunity, ageing, protein and immune engineering. They use their own
# journal list and their own slots (SCIENCE_MIN), and carry the existing "research" tag, so no new category appears.
SCIENCE_JOURNALS = " OR ".join(f'"{j}"[ta]' for j in (
    "Science", "Sci Adv", "Sci Transl Med", "Sci Immunol", "Cell", "Cell Host Microbe", "Immunity", "Cell Metab", "Cell Rep Med",
    "Nature", "Nat Med", "Nat Biotechnol", "Nat Commun", "Nat Immunol", "Nat Microbiol", "Nat Aging", "Gut", "Gastroenterology",
    "N Engl J Med", "Lancet", "Biochim Biophys Acta Rev Cancer"))
SCIENCE_QUERIES = [
    ("tissue repair", '("wound healing"[tiab] OR "tissue regeneration"[tiab] OR "tissue healing"[tiab] OR "regenerative medicine"[tiab]) '
                      'AND (protein OR "growth factor" OR biologic OR "cell therapy")', ["research"]),
    ("gut and immunity", '("inflammatory bowel disease"[tiab] OR "gut microbiota"[tiab] OR "Helicobacter pylori"[tiab] OR butyrate[tiab]) '
                         'AND (immun* OR cancer)', ["research"]),
    ("ageing and immunity", '(immunosenescence[tiab] OR senolytic*[tiab] OR "cellular senescence"[tiab] OR inflammaging[tiab]) '
                            'AND (immun* OR cancer OR therap*)', ["research"]),
    ("protein and immune engineering", '("protein engineering"[tiab] OR immunoengineering[tiab] OR "engineered protein"[tiab] OR organoid*[tiab]) '
                                       'AND (therap* OR immun*)', ["research"]),
]
SCIENCE_FEEDS = {"PubMed: " + n for n, _, _ in SCIENCE_QUERIES} | {"Nature Aging", "Nature Reviews Bioengineering"}
SCIENCE_RX = re.compile(r"immun|ag(e)?ing|senescen|regenerat|wound|healing|organoid|microbio|tissue engineer|protein engineer", re.I)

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
# "preprint" is never matched by keyword: only the medRxiv/bioRxiv feeds add it.
NATURE_TAGS = {"car-t", "dc", "cgt", "io", "probio", "glp1", "autoimmune", "neuro", "vaccine", "mab", "modality", "reg", "biosim", "onc", "mfg"}
TOPIC_TAGS = {"car-t", "dc", "cgt", "io", "probio", "glp1", "ai", "autoimmune", "neuro", "vaccine", "patent", "mab", "modality", "reg", "biosim", "onc", "mfg", "deal", "asia"}
TRIAL_RX = re.compile(r"phase (1|2|3|i{1,3})\b|phase [123]/[123]|topline|\btrial\b|first patient|dosed|readout|primary endpoint|enrol|clinical hold|\bdata (at|from)\b", re.I)
PAPER_RX = re.compile(r"published in|\bNEJM\b|New England Journal|\bLancet\b|Nature Medicine|\bin Nature\b|\bCell\b|J(ournal of)? Clin(ical)? Oncol|\bBlood\b", re.I)
MFG_RX = re.compile(TAG_RULES["mfg"], re.I)
ASIA_RX = re.compile(TAG_RULES["asia"], re.I)
LONG_LIFE = {"dc", "probio", "patent"}
THAI_DEAL_KEEP = 365  # Thai partnership stories are rare, so keep a year of them


def now_bkk():
    return dt.datetime.now(BKK)


def get(url, timeout=25, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


_retries_429 = 0


def get_feed(url):
    """get(), with one retry after a pause when the site says "too many requests" (at most 3 such pauses per run)."""
    global _retries_429
    try:
        return get(url)
    except urllib.error.HTTPError as e:
        if e.code != 429 or _retries_429 >= 3:
            raise
        _retries_429 += 1
        time.sleep(20)
        return get(url)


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


# ---------- more detail: publisher page text ----------
def resolve_gnews(url):
    """Google News RSS links open a redirect page; return the publisher's own URL (best effort)."""
    m = re.search(r"news\.google\.com/(?:rss/)?articles/([A-Za-z0-9_-]+)", url)
    if not m:
        return url
    gid = m.group(1)
    try:  # older ids carry the URL inside the base64 id
        raw = base64.urlsafe_b64decode(gid + "=" * (-len(gid) % 4))
        u = re.search(rb"https?://[\x21-\x7e]+", raw)
        if u and not raw.startswith(b"\x08\x13\"\xe0") and "news.google." not in u.group(0).decode():
            return u.group(0).decode()
    except Exception:
        pass
    try:  # newer ids: ask Google News for the target with the page's signature
        page = get(f"https://news.google.com/rss/articles/{gid}", timeout=15).decode("utf-8", "ignore")
        sg = re.search(r'data-n-a-sg="([^"]+)"', page)
        ts = re.search(r'data-n-a-ts="([^"]+)"', page)
        if not (sg and ts):
            return url
        inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
                 '"X","X",1,[1,1,1],1,1,null,0,0,null,0],"%s",%s,"%s"]' % (gid, ts.group(1), sg.group(1)))
        body = urllib.parse.urlencode({"f.req": json.dumps([[["Fbv4je", inner]]])}).encode()
        req = urllib.request.Request("https://news.google.com/_/DotsSplashUi/data/batchexecute", data=body, headers={
            "User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
        with urllib.request.urlopen(req, timeout=15) as r:
            txt = r.read().decode("utf-8", "ignore")
        arr = json.loads(txt.split("\n\n", 1)[1])
        target = json.loads(arr[0][2])[1]
        if isinstance(target, str) and target.startswith("http"):
            return target
    except Exception:
        pass
    return url


BOILER_RX = re.compile(r"cookie|subscribe|sign up|sign in|log in|newsletter|copyright|©|all rights reserved|advertis|"
                       r"click here|read more|follow us|share this|related (articles|stories|content)|javascript|"
                       r"terms of (use|service)|privacy policy|this article (was|is) (originally|reproduced)|"
                       r"forward-looking statements?|safe harbor|e-?mail:|tel\.?:|^photo|^image|getty images|"
                       r"please (enable|disable)|your browser|free trial|paywall|premium content|editorial process|"
                       r"editors have highlighted|reviewed according to|fact-checked|proofread|"
                       r"^(he|she|they|\w+ \w+) (is|works as) an? [\w ]*(editor|reporter|journalist|correspondent|writer)\b|"
                       r"your go-to media platform|connect with us at|loves to read|^\w+ is an? [\w ]*researcher who follows|^\w+ is (the|an?) [\w ]*(editor|writer) at", re.I)


def article_paragraphs(url):
    """Paragraph text from a publisher page (main article body when marked up), boilerplate removed."""
    try:
        page = get(url, timeout=20)[:1500000].decode("utf-8", "ignore")
    except Exception:
        return []
    page = re.sub(r"(?is)<(script|style|noscript|nav|footer|header|aside|figure|form|svg)\b.*?</\1>", " ", page)
    m = re.search(r"(?is)<article\b.*?</article>", page)
    body = m.group(0) if m and len(m.group(0)) > 1500 else page
    out = []
    for p in re.findall(r"(?is)<p\b[^>]*>(.*?)</p>", body):
        t = clean(p)
        if len(t) < 60 or len(t.split()) < 10 or BOILER_RX.search(t):
            continue
        if t not in out:
            out.append(t)
    return out[:25]


def more_sentences(url, title, have):
    """Extra sentences for an item from the publisher page, skipping ones already used or repeating the title."""
    if "news.google." in url:
        url = resolve_gnews(url)
        if "news.google." in url:
            return []
    add = []
    for para in article_paragraphs(url):
        for s in sentences(para):
            if len(s.split()) > 70 or BOILER_RX.search(s) or similar(s, title) or any(similar(s, h) or s in h or h in s for h in have + add):
                continue
            add.append(s)
            if len(have) + len(add) >= MAX_CONTENT:
                return add
    return add


def detail_points(title, url, kind, source, date, sents, facts=(), feed="", preprint=False, fetch=True):
    """Detail bullets (English): source text first, then the publisher page; always ends with the source line."""
    pts = []
    if kind == "paper":  # an abstract is short and every sentence differs: keep its findings and conclusion
        pts = abstract_sentences(list(dict.fromkeys(sents)), MAX_CONTENT)
        sents = []
    for s in list(sents) + list(facts):
        if s and not any(similar(s, h) for h in pts) and len(pts) < MAX_CONTENT:
            pts.append(s)
    # Fewer than MIN_POINTS source bullets: read the publisher page (up to MAX_CONTENT bullets in all).
    if fetch and len(pts) < MIN_POINTS and not feed.startswith(("PubMed", "ClinicalTrials.gov")) and "pubmed." not in url:
        pts += more_sentences(url, title, pts)
    if not pts:
        pts = [HEADLINE_ONLY_EN]
    if preprint:
        pts.insert(0, PREPRINT_NOTE)
    pts.append(f"Source: {source}, {date}. {SOURCE_NOTE_EN}")
    return pts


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


def _gtx(text, sl="en", tl="th"):
    q = urllib.parse.urlencode({"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": text})
    j = json.loads(get("https://translate.googleapis.com/translate_a/single?" + q, timeout=15))
    return "".join(seg[0] for seg in j[0] if seg and seg[0])


def _mymemory(text, sl="en", tl="th"):
    q = urllib.parse.urlencode({"q": text[:480], "langpair": f"{sl}|{tl}"})
    j = json.loads(get("https://api.mymemory.translated.net/get?" + q, timeout=15))
    t = (j.get("responseData") or {}).get("translatedText") or ""
    if not t or "MYMEMORY WARNING" in t.upper():
        raise RuntimeError("mymemory quota")
    return html.unescape(t)


def _translate(text, sl, tl):
    global _tr_fail
    if not text or _tr_fail >= 6:
        return text
    if (sl, text) in _tr_cache:
        return _tr_cache[(sl, text)]
    for fn in (_gtx, _mymemory):
        for attempt in range(2):
            try:
                t = fn(text, sl, tl).strip()
                if t:
                    _tr_cache[(sl, text)] = t
                    time.sleep(0.4)
                    return t
            except Exception:
                time.sleep(1.5 * (attempt + 1))
    _tr_fail += 1
    return text


def to_thai(text):
    """English -> Thai. Fixed lines use set wording; names, codes and specialist terms are kept out of the translator."""
    if not text:
        return text
    line = fixed_line(text)
    if line:
        return line
    masked, slots = protect(text)
    if slots:
        if not re.search(r"[a-z]{3}", MARK_FREE_RX.sub("", masked)):
            return restore(masked, slots) or text  # nothing left to translate
        th = restore(_translate(masked, "en", "th"), slots)
        if th and is_thai_enough(th):
            return fix_known(text, th)
    return fix_known(text, _translate(text, "en", "th"))


MARK_FREE_RX = re.compile(r"\[\[\d+\]\]")


def is_thai_enough(text):
    return bool(re.search(r"[ก-๙]{4}", text))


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


def to_english(text):
    """Thai headline -> English (machine translation), so the English tag rules and the EN view work."""
    return _translate(text, "th", "en") if text else text


def is_thai(text):
    """True when the text is mostly Thai (an English sentence may still quote a Thai name)."""
    return len(re.findall(r"[ก-๙]", text or "")) > len(re.findall(r"[A-Za-z]", text or ""))


def keep_thai_source(item):
    """Thai publishers' pages give Thai sentences: show those as they are in Thai, and put a translation in the English
    fields. (Sending them through the English-to-Thai translator garbles them.) Returns True if the item changed."""
    changed = False
    pe, pt = item.get("points_en") or [], item.get("points") or []
    if len(pe) == len(pt):
        for n, p in enumerate(pe):
            if is_thai(p):
                pt[n], pe[n], changed = p, to_english(p), True
    if is_thai(item.get("key_en", "")):
        item["key"], item["key_en"], changed = item["key_en"], to_english(item["key_en"]), True
    if changed:
        item["src_lang"] = "th"
    return changed


def translate_item(item, title_th=""):
    """Fill the Thai fields: Claude with the specialist rules if available, else machine translation."""
    if title_th:  # Thai-language source: keep its own Thai headline
        item["title"] = title_th
        item["head_lang"] = "th"  # never replaced by a machine translation later
        item["key"] = to_thai(item["key_en"]) if item["key_en"] != item["title_en"] else title_th
        item["points"] = [p if is_thai(p) else to_thai(p) for p in item["points_en"]]
        item["tr"] = "mt"
        keep_thai_source(item)
        return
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
            entries = parse_feed(get_feed(url))
            log["feeds"][name] = {"ok": True, "entries": len(entries)}
        except Exception as e:
            log["feeds"][name] = {"ok": False, "error": str(e)[:200]}
            continue
        kept, thai_done = 0, 0
        for f in entries:
            d = f["date"]
            long_life = any(t in LONG_LIFE for t in extra)
            limit = since - dt.timedelta(days=30) if long_life else since
            if name.startswith(("Nature", "medRxiv", "bioRxiv")):
                limit = since - dt.timedelta(days=4)  # journals post date-only stamps; duplicates are skipped later
            if name in THAI_DEAL_FEEDS:
                limit = min(limit, dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=THAI_DEAL_DAYS))
            if d and d < limit:
                continue
            if not d:
                d = dt.datetime.now(dt.timezone.utc)
            title = f["title"]
            source = name
            title_th = ""
            if name.startswith("Google News"):
                m = re.match(r"(.*) - ([^-]{2,60})$", title)
                if m:
                    title, source = m.group(1).strip(), m.group(2).strip()
                source = f["src"] or source
                f["desc"] = ""  # Google News descriptions only repeat the title
            if name in THAI_FEEDS:
                if thai_done >= THAI_PER_FEED:
                    continue
                thai_done += 1
                title_th = title
                title = to_english(title_th)
                if title == title_th:
                    continue  # translation failed: the English rules cannot tag it
            elif name.startswith(("medRxiv", "bioRxiv")):
                source = name.split(":")[0] + " (preprint)"
            elif name.startswith("Nature"):
                # Nature feed text is "<Journal>, Published online: <date>; doi:<doi><title>"; keep only real summary text.
                f["desc"] = re.sub(r"^.*?doi:\S+\s*", "", f["desc"]).strip()
                if similar(f["desc"], title) or len(f["desc"]) < 40:
                    f["desc"] = ""
            if SPORTS_RX.search(title + " " + title_th):
                continue
            if title.count("+") >= 3 and " " not in title:
                continue  # Google News sometimes gives the URL slug ("a+b+c") instead of a headline
            text = title + " " + f["desc"]
            matched = set(tag_item(text, []))
            if name in BROAD_FEEDS and not (matched & BIO_TAGS) and not BIO_RX.search(text + " " + title_th):
                continue
            if need_topic and not matched & TOPIC_TAGS and not (name in SCIENCE_FEEDS and SCIENCE_RX.search(text)):
                continue
            if name == "MHRA" and re.match(r"Class \d+ Medicines? (Recall|Defect)|Company[- ]led|Field Safety", title, re.I):
                continue  # routine batch recalls and defect notices
            if name.startswith("Nature"):
                if re.match(r"(Author|Publisher)? ?Correction|Retraction|Addendum|Erratum|Expression of Concern", title, re.I):
                    continue
                if not matched & NATURE_TAGS and not (name in SCIENCE_FEEDS and SCIENCE_RX.search(text)):
                    continue  # Nature also runs careers, columns and non-biomedical news
            if not matched & (TOPIC_TAGS | {"lifesci", "research"}) and name not in SCIENCE_FEEDS:
                continue
            deal = is_thai_deal(title, title_th)
            if name in THAI_DEAL_FEEDS and not deal:
                continue
            tags = tag_item(text, (["thaideal", "asia"] if deal else []) + extra)
            cands.append({"title": title, "url": f["link"], "desc": f["desc"], "date": d, "source": source,
                          "kind": guess_kind(kind, text), "tags": tags, "prio": prio, "feed": name, "title_th": title_th})
            kept += 1
        log["feeds"][name]["kept"] = kept
    return cands


EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"


def ncbi(tool, params, timeout=40):
    """Call an NCBI service, waiting and trying again when it says there were too many requests."""
    for wait in (3, 8, 0):
        try:
            return get(EUTILS + tool + "?" + urllib.parse.urlencode(params), timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code != 429 or not wait:
                raise
            time.sleep(wait)


def pubmed_records(ids):
    """PMID -> title, abstract, journal and PMC id, from PubMed."""
    root = ET.fromstring(ncbi("efetch.fcgi", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}))
    out = {}
    for art in root.iter("PubmedArticle"):
        pmid, t = art.findtext(".//PMID"), art.find(".//ArticleTitle")
        if not pmid:
            continue
        own_ids = art.findall("./PubmedData/ArticleIdList/ArticleId")
        out[pmid] = {
            "title": clean("".join(t.itertext())) if t is not None else "",
            "abstract": " ".join(clean("".join(a.itertext())) for a in art.findall(".//Abstract/AbstractText")),
            "journal": art.findtext(".//Journal/ISOAbbreviation") or art.findtext(".//Journal/Title") or "PubMed",
            "pmc": next((x.text for x in own_ids if x.get("IdType") == "pmc" and x.text), "")}
    return out


def open_access_text(pmc):
    """Body text of a PMC article, only when it carries a Creative Commons licence; otherwise empty."""
    try:
        raw = ncbi("efetch.fcgi", {"db": "pmc", "id": pmc.removeprefix("PMC"), "retmode": "xml"})
        root = ET.fromstring(raw)
        lic = " ".join(ET.tostring(x, encoding="unicode") for x in root.iter("license"))
        body = root.find(".//body")
        if body is None or "creativecommons.org" not in lic:
            return ""
        return " ".join(clean("".join(p.itertext())) for p in body.iter("p"))
    except Exception:
        return ""


def collect_pubmed(log):
    cands = []
    queries = [(tags[0], q, tags, PUBMED_JOURNALS) for q, tags in PUBMED_QUERIES]
    queries += [(name, q, tags, SCIENCE_JOURNALS) for name, q, tags in SCIENCE_QUERIES]
    for label, q, tags, journals in queries:
        name = "PubMed: " + label
        try:
            term = f"({q}) AND ({journals})"
            s = json.loads(ncbi("esearch.fcgi", {
                "db": "pubmed", "term": term, "reldate": 3, "datetype": "edat", "retmax": 5, "retmode": "json", "sort": "date"}))
            ids = s["esearchresult"]["idlist"]
            if not ids:
                log["feeds"][name] = {"ok": True, "entries": 0, "kept": 0}
                continue
            time.sleep(0.5)
            n = 0
            for pmid, rec in pubmed_records(ids).items():
                title, abstract = rec["title"], rec["abstract"]
                if not title or not abstract or re.match(r"(Author |Publisher )?(Correction|Erratum|Retraction)", title, re.I):
                    continue
                cands.append({"title": title.rstrip("."), "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/", "desc": abstract,
                              "date": dt.datetime.now(dt.timezone.utc), "source": f"{rec['journal']} (PubMed)", "kind": "paper",
                              "tags": tag_item(title + " " + abstract, tags), "prio": 6, "feed": name})
                n += 1
            log["feeds"][name] = {"ok": True, "entries": len(ids), "kept": n}
            time.sleep(0.5)
        except Exception as e:
            log["feeds"][name] = {"ok": False, "error": str(e)[:200]}
    return cands


def collect_ctgov(log, since):
    """Newly first-posted interventional studies from the ClinicalTrials.gov API v2."""
    cands = []
    start = (since - dt.timedelta(days=2)).date().isoformat()
    for q, tags in CTGOV_QUERIES:
        name = "ClinicalTrials.gov: " + tags[0]
        try:
            params = {"query.term": q, "pageSize": 10, "format": "json",
                      "filter.advanced": f"AREA[StudyFirstPostDate]RANGE[{start},MAX] AND AREA[StudyType]INTERVENTIONAL"}
            j = json.loads(get("https://clinicaltrials.gov/api/v2/studies?" + urllib.parse.urlencode(params)))
            studies = j.get("studies", [])
            n = 0
            for st in studies:
                ps = st.get("protocolSection", {})
                ident = ps.get("identificationModule", {})
                nct, title = ident.get("nctId"), clean(ident.get("briefTitle", ""))
                if not nct or not title:
                    continue
                stat = ps.get("statusModule", {})
                posted = (stat.get("studyFirstPostDateStruct") or {}).get("date", "")
                try:
                    d = dt.datetime.fromisoformat(posted).replace(tzinfo=dt.timezone.utc)
                except ValueError:
                    d = dt.datetime.now(dt.timezone.utc)
                sponsor = ((ps.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name", "")
                phases = ", ".join(p.replace("PHASE", "Phase ").replace("EARLY_", "Early ").replace("NA", "N/A")
                                   for p in (ps.get("designModule") or {}).get("phases", []))
                conds = ", ".join(((ps.get("conditionsModule") or {}).get("conditions") or [])[:4])
                summary = clean((ps.get("descriptionModule") or {}).get("briefSummary", ""))
                design = ps.get("designModule") or {}
                enrol = (design.get("enrollmentInfo") or {}).get("count")
                arms = ps.get("armsInterventionsModule") or {}
                ivs = ", ".join(f"{i.get('name')} ({i.get('type', '').replace('_', ' ').lower()})"
                                for i in (arms.get("interventions") or [])[:4] if i.get("name"))
                status = (stat.get("overallStatus") or "").replace("_", " ").lower()
                facts = [x for x in (
                    f"Interventions: {ivs}." if ivs else "",
                    f"Planned enrolment: {enrol} participants." if enrol else "",
                    f"Recruitment status: {status}." if status else "",
                    f"Lead sponsor: {sponsor}." if sponsor else "",
                    f"Conditions: {conds}." if conds else "") if x]
                lead = f"New {phases + ' ' if phases else ''}study {nct} registered on ClinicalTrials.gov" + (f" by {sponsor}" if sponsor else "") + (f" in {conds}." if conds else ".")
                desc = lead + " " + summary
                cands.append({"title": title, "url": f"https://clinicaltrials.gov/study/{nct}", "desc": desc, "date": d,
                              "source": "ClinicalTrials.gov", "kind": "trial", "tags": tag_item(title + " " + desc, tags),
                              "prio": 4, "feed": name, "title_th": "", "facts": facts})
                n += 1
            log["feeds"][name] = {"ok": True, "entries": len(studies), "kept": n}
        except Exception as e:
            log["feeds"][name] = {"ok": False, "error": str(e)[:200]}
    return cands


def short_key(sents, kind):
    """One-line takeaway: what a paper found, or the opening sentence of a news story."""
    key = takeaway(sents) if kind == "paper" else (sents[0] if sents else "")
    limit = 60 if kind == "paper" else 40
    return " ".join(key.split()[:limit]).rstrip(",;:") + "…" if len(key.split()) > limit else key


def build_item(c, today, slot, used_ids):
    desc = c["desc"]
    if len(desc) < 160 and not c["feed"].startswith(("PubMed", "ClinicalTrials.gov", "medRxiv", "bioRxiv")):
        md = meta_description(c["url"])
        if len(md) > len(desc):
            desc = md
    sents = [s for s in sentences(desc) if not similar(s, c["title"])]
    if not sents and desc and not similar(desc, c["title"]):
        sents = [desc]
    key_en = short_key(sents, c["kind"]) or c["title"]
    points_en = detail_points(c["title"], c["url"], c["kind"], c["source"], f"{c['date'].astimezone(BKK):%Y-%m-%d}",
                              sents, c.get("facts", []), c["feed"], "preprint" in c["tags"])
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
        "auto": True, "detail_try": today, "tv": TEXT_VERSION,
    }
    translate_item(item, c.get("title_th", ""))
    return item


def enrich_item(item):
    """Rebuild an earlier item's detail bullets so it has at least MIN_POINTS. Returns True if it changed."""
    old = item.get("points_en") or []
    sents = source_bullets(item)
    pts = detail_points(item.get("title_en") or item.get("title", ""), item.get("url", ""), item.get("kind", "news"),
                        item.get("source", ""), item.get("date", ""), sents, preprint="preprint" in item.get("tags", []))
    if len(pts) <= len(old):
        return False
    item["points_en"] = pts
    if any(is_thai(p) for p in pts):
        item["points"] = [p if is_thai(p) else to_thai(p) for p in pts]
        item["tr"] = "mt"
        keep_thai_source(item)
        return True
    r = claude_translate(item.get("title_en", ""), item.get("key_en", ""), pts)
    if r:
        title = item.get("title")
        apply_translation(item, r)
        if title:
            item["title"] = title  # keep the existing Thai headline (Thai sources keep their own)
    else:
        item["points"] = [to_thai(p) for p in pts]
        item["tr"] = "mt"
    return True


def source_bullets(item):
    """An item's English bullets that carry source text (not the source line, notes, old padding or the headline again)."""
    title = (item.get("title_en") or "").rstrip(" .").lower()
    return [p for p in item.get("points_en") or [] if p not in (PREPRINT_NOTE, HEADLINE_ONLY_EN) and not p.startswith("Source: ")
            and not PADDING_RX.match(p) and not BOILER_RX.search(p) and p.rstrip(" .").lower() != title]


def drop_padding(item):
    """Remove filler bullets from an earlier item and rewrite its fixed Thai lines. No network. True if it changed."""
    pe, pt = item.get("points_en") or [], item.get("points") or []
    if len(pe) != len(pt):
        return False
    real = set(source_bullets(item))
    pairs = [(e, t) for e, t in zip(pe, pt) if e in real or e == PREPRINT_NOTE or e == HEADLINE_ONLY_EN or e.startswith("Source: ")]
    if not real and not any(e == HEADLINE_ONLY_EN for e, _ in pairs):
        pairs.insert(1 if pairs and pairs[0][0] == PREPRINT_NOTE else 0, (HEADLINE_ONLY_EN, HEADLINE_ONLY_TH))
    pairs = [(e, fixed_line(e) or t) for e, t in pairs]
    if pairs == list(zip(pe, pt)):
        return False
    item["points_en"], item["points"] = [e for e, _ in pairs], [t for _, t in pairs]
    return True


def repair_item(item):
    """Redo an earlier machine translation under the current rules. False when the translator failed (item untouched)."""
    fails = _tr_fail
    new = {}
    if item.get("src_lang") != "th" and not any(is_thai(p) for p in item.get("points_en") or []):
        pe, key_en = item["points_en"], item.get("key_en", "")
        m = re.search(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)", item.get("url", ""))
        if m:  # earlier runs could cut an abstract before its results: read it again
            time.sleep(0.4)
            rec = pubmed_records([m.group(1)]).get(m.group(1))
            if rec and rec["abstract"]:
                sents = sentences(rec["abstract"])
                key_en = short_key(sents, "paper") or key_en
                pe = detail_points(item["title_en"], item["url"], "paper", item["source"], item["date"], sents, feed="PubMed")
        new = {"points_en": pe, "key_en": key_en, "points": [to_thai(p) for p in pe], "key": to_thai(key_en)}
        if item.get("head_lang") == "th":
            if key_en == item["title_en"]:
                new["key"] = item["title"]
        elif not re.search(r"[ก-๙]", item.get("title_en", "")):
            new["title"] = to_thai(item["title_en"])
    if _tr_fail > fails:
        return False
    item.update(new)
    item["tv"] = TEXT_VERSION
    return True


# ---------- Thai explainers ----------
def story_source(item, desc=""):
    """The fullest text that may be read for an item: abstract or licensed full text, or the open part of a news page."""
    url = item.get("url", "")
    m = re.search(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)", url)
    if m:
        rec = pubmed_records([m.group(1)]).get(m.group(1)) or {}
        body = open_access_text(rec["pmc"]) if rec.get("pmc") else ""
        return (rec.get("abstract", "") + " " + body).strip()
    if "clinicaltrials.gov" in url:
        return ""
    if "news.google." in url:
        url = resolve_gnews(url)
        if "news.google." in url:
            return desc
    page = " ".join(article_paragraphs(url))
    return max((desc + " " + page).strip(), " ".join(source_bullets(item)), key=len)


def add_story(item, desc=""):
    """Give an item a checked Thai explainer. True when it was added; on failure the item keeps its translation."""
    text = story_source(item, desc)
    preprint = "preprint" in item.get("tags", [])
    st = thai_story.write(item.get("title_en", ""), item.get("source", ""), item.get("kind", ""), text, preprint)
    if not st:
        if len(text) < thai_story.MIN_SOURCE or not thai_story.stopped:
            item["story_try"] = item.get("story_try", 0) + 1
        return False
    item["title"], item["key"], item["key_en"] = st["title"], st["summary"], st["summary_en"]
    note = (fixed_line(PREPRINT_NOTE), PREPRINT_NOTE)
    pairs = ([note] if preprint else []) + st["points"]
    pairs.append((f"ที่มา: {item['source']}, {thai_date(item['date'])} เรียบเรียงโดย AI จากต้นฉบับ เปิดต้นฉบับเพื่อดูรายละเอียดทั้งหมด",
                  f"Source: {item['source']}, {item['date']}. Rewritten by AI from the source; open the original for full details."))
    item["points"], item["points_en"] = [t for t, _ in pairs], [e for _, e in pairs]
    item["story"] = {"paras": st["paras"], "limits": st["limits"], "terms": st["terms"],
                     "evidence": thai_story.EVIDENCE[st["evidence"]] + (" (preprint ยังไม่ผ่าน peer review)" if preprint else "")}
    item["tr"], item["tv"] = "gemini", TEXT_VERSION
    item.pop("tr_notes", None)
    item.pop("story_try", None)
    return True


def wants_story(item):
    return (item.get("auto") and not item.get("story") and item.get("src_lang") != "th" and item.get("head_lang") != "th" and item.get("tr") != "claude"
            and item.get("story_try", 0) < 2 and not re.search(r"[ก-๙]", item.get("title_en", "")) and "clinicaltrials.gov" not in item.get("url", ""))


def write_stories(new, items, descs, log):
    """Up to STORY_NEW stories for new items (research first), then STORY_BACKFILL for research already on the site."""
    rank = lambda i: (i["kind"] == "paper" and "preprint" not in i["tags"], i["kind"] in ("paper", "trial"), len(source_bullets(i)))
    fresh = sorted((i for i in new if wants_story(i) and source_bullets(i)), key=rank, reverse=True)
    older = sorted((i for i in items if i.get("kind") in ("paper", "trial") and wants_story(i) and source_bullets(i)),
                   key=lambda i: (i["kind"] == "paper", i.get("date", "")), reverse=True)
    done = []
    for pool, limit in ((fresh, STORY_NEW), (older, STORY_BACKFILL)):
        added = 0
        for i in pool[:limit * 4]:
            if added >= limit or thai_story.stopped:
                break
            try:
                if add_story(i, descs.get(i["id"], "")):
                    added += 1
                    done.append(i["id"])
            except Exception as e:
                log.setdefault("errors", []).append(f"story {i.get('id')}: {e}"[:200])
    log["stories"] = {"added": done, "stopped": thai_story.stopped, "last_error": thai_story.last_error}


def prune(items, today):
    t = dt.date.fromisoformat(today)
    keep = []
    for i in items:
        try:
            age = (t - dt.date.fromisoformat(i.get("date", today))).days
        except ValueError:
            age = 0
        tags = set(i.get("tags", []))
        limit = THAI_DEAL_KEEP if "thaideal" in tags else 180 if LONG_LIFE & tags else KEEP_DAYS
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
    items += load_thai_deals(items, today)
    removed = [i["id"] for i in items if off_topic(i)]
    items = [i for i in items if not off_topic(i)]

    # Look back to the previous update, with a 12-hour overlap (duplicates are filtered anyway).
    try:
        last = dt.datetime.fromisoformat(f"{data['updated']}T{data.get('updated_time', '07:00')}:00+07:00")
    except Exception:
        last = now - dt.timedelta(days=1)
    since = min(last, now - dt.timedelta(hours=12)) - dt.timedelta(hours=12)

    log = {"run": now.isoformat(timespec="seconds"), "slot": slot, "since": since.isoformat(timespec="minutes"), "feeds": {}}
    cands = collect_feeds(log, since) + collect_pubmed(log) + collect_ctgov(log, since)
    cands = [c for c in cands if not asia_off_topic(c["tags"], c["title"] + " " + c["desc"])
             and not CRIME_RX.search(c["title"] + " " + c.get("title_th", ""))
             and not BLOCKED_SOURCES_RX.search(c["source"] + " " + c["url"])]
    # Outside the Asian feeds, "Thailand & Asia" needs the place in the headline, not just a passing mention
    # of China in the summary (US policy and pipeline stories otherwise land in the Asia tab).
    for c in cands:
        if "asia" in c["tags"] and c["feed"] not in REGION and not ASIA_RX.search(c["title"]):
            c["tags"] = [t for t in c["tags"] if t != "asia"]

    seen_urls = {norm_url(i.get("url", "")) for i in items}
    titles = [i.get("title_en") or i.get("title", "") for i in items]
    deals = [(i.get("title", "") + " " + i.get("title_en", ""), i.get("title", ""), i.get("date", ""))
             for i in items if "thaideal" in i.get("tags", [])]  # both headlines, Thai headline, date
    used_ids = {i["id"] for i in items}
    cands.sort(key=lambda c: (c["prio"], len(set(c["tags"]) & TOPIC_TAGS), c["date"]), reverse=True)
    chosen, per_src, per_region = [], {}, {}

    def take(c):
        u = norm_url(c["url"])
        if u in seen_urls or any(similar(c["title"], t) for t in titles):
            return False
        if "thaideal" in c["tags"]:
            th, both, day = c.get("title_th") or "", c["title"] + " " + (c.get("title_th") or ""), f"{c['date'].astimezone(BKK):%Y-%m-%d}"
            if any((th and similar_th(th, t)) or same_deal(both, day, b, d) for b, t, d in deals):
                return False
        if per_src.get(c["source"], 0) >= PER_SOURCE:
            return False
        seen_urls.add(u)
        titles.append(c["title"])
        if "thaideal" in c["tags"]:
            deals.append((both, th, day))
        per_src[c["source"]] = per_src.get(c["source"], 0) + 1
        chosen.append(c)
        return True

    # 1) Up to REGION_MIN items for each region outside the US, best first.
    for c in cands:
        r = REGION.get(c["feed"])
        if r and per_region.get(r, 0) < REGION_MIN and len(chosen) < MAX_NEW and take(c):
            per_region[r] = per_region.get(r, 0) + 1
    # ...and SCIENCE_MIN for the broader science topics.
    science = 0
    for c in cands:
        if c["feed"] in SCIENCE_FEEDS and science < SCIENCE_MIN and len(chosen) < MAX_NEW and take(c):
            science += 1
    log["science"] = science
    # 2) Fill the rest by priority, from every source.
    for c in cands:
        if len(chosen) >= MAX_NEW:
            break
        if c not in chosen:
            take(c)
    log["regions"] = per_region

    new, descs = [], {}
    for c in chosen:
        try:
            new.append(build_item(c, today, slot, used_ids))
            descs[new[-1]["id"]] = c["desc"]
        except Exception as e:
            log.setdefault("errors", []).append(f"{c['url']}: {e}"[:200])

    # Drop page boilerplate that slipped into earlier bullets (Thai bullets share the same positions).
    for i in items:
        pe, pt = i.get("points_en") or [], i.get("points") or []
        if not i.get("auto") or i.get("story") or len(pe) != len(pt):
            continue
        keep = [k for k, p in enumerate(pe) if p.startswith("Source: ") or PADDING_RX.match(p)
                or p in (PREPRINT_NOTE, HEADLINE_ONLY_EN) or not BOILER_RX.search(p)]
        if len(keep) < len(pe):
            i["points_en"], i["points"] = [pe[k] for k in keep], [pt[k] for k in keep]
            if len(keep) < MIN_POINTS:
                i.pop("detail_try", None)

    # Earlier items: no filler bullets, and set wording for dates and sources.
    for i in items:
        if i.get("auto") and not i.get("story") and drop_padding(i):
            i.setdefault("detail_try", today)

    # Give earlier items with too few detail bullets more detail from the publisher page, newest first.
    thin = [i for i in items if i.get("auto") and not i.get("story") and len(i.get("points_en") or []) < MIN_POINTS and not i.get("detail_try")]
    thin.sort(key=lambda i: (i.get("date", ""), i.get("added", "")), reverse=True)
    filled, t0, tried = 0, time.time(), 0
    for i in thin[:BACKFILL_PER_RUN]:
        if time.time() - t0 > BACKFILL_SECONDS:
            break
        tried += 1
        try:
            if enrich_item(i):
                filled += 1
        except Exception as e:
            log.setdefault("errors", []).append(f"backfill {i.get('id')}: {e}"[:200])
        i["detail_try"] = today
    log["backfilled"] = filled
    log["thin_left"] = len(thin) - tried

    # Repair earlier items whose English fields hold Thai source text.
    log["thai_source_fixed"] = sum(keep_thai_source(i) for i in items if i.get("auto"))

    # Thai explainers, when switched on.
    if STORIES and thai_story.KEY:
        write_stories(new, items, descs, log)

    # Redo earlier machine translations under the current rules, newest first, within a time limit.
    old_mt = [i for i in items if i.get("auto") and i.get("tr") == "mt" and i.get("tv", 1) < TEXT_VERSION and i.get("points_en")]
    old_mt.sort(key=lambda i: (i.get("date", ""), i.get("added", "")), reverse=True)
    repaired, t0 = 0, time.time()
    for i in old_mt:
        if time.time() - t0 > REPAIR_SECONDS:
            break
        try:
            if not repair_item(i):
                break
            repaired += 1
        except Exception as e:
            log.setdefault("errors", []).append(f"repair {i.get('id')}: {e}"[:200])
    log["repaired"], log["repair_left"] = repaired, len(old_mt) - repaired

    # Re-translate earlier machine-translated items with the specialist rules, newest first.
    if ANTHROPIC_KEY:
        redo = [i for i in items if i.get("auto") and i.get("tr") not in ("claude", "gemini") and i.get("src_lang") != "th" and i.get("points_en")]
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
    log["removed_off_topic"] = removed

    tmp = DATA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    json.load(open(tmp, encoding="utf-8"))  # validate
    os.replace(tmp, DATA)
    arc = {"note": "Items older than %d days (kept up to %d days; dc/probio/patent up to 180, thaideal up to 365). Loaded by index.html after data.json." % (RECENT_DAYS, KEEP_DAYS), "updated": today, "items": old_items}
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
