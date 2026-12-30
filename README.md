# T&I Dispatch

แดชบอร์ดข่าว งานวิจัยที่ตีพิมพ์ และ clinical trials ด้าน biopharma, CAR-T, mAb/bispecific/ADC และยามะเร็ง สรุปเป็นภาษาไทยและอังกฤษ

A bilingual (Thai/English) dashboard of biopharma news, published research and clinical-trial updates.

## Files

| File | What it is |
|---|---|
| `index.html` | The whole web app (HTML, CSS, JS in one file) |
| `data.json` | News, research and trial items plus the watch calendar |
| `logo.png` | Logo |
| `manifest.webmanifest`, `icons/` | Lets phones and tablets install the page as an app |
| `sw.js` | Service worker that shows push notifications |
| `api/` | Vercel functions for phone notifications (`vapid`, `subscribe`, `notify`) and the view counter (`hit`) |
| `archive.json` | Items older than 30 days (kept up to 45 days; dc/probio/patent up to 180, Thai partnerships up to 365). The page loads it after `data.json`, so search and the "past 1.5 months" filter cover it |
| `vercel.json` | Crons at 07:30 and 16:30 Bangkok send a notification after each update run (07:00 and 16:00), with backup runs an hour later that send only if nothing was sent yet |

## Features

- Tabs: industry news, published research, clinical trials, manufacturing technology
- Topic tabs: regulatory & approvals (FDA, EMA, Thai FDA, CMC), biosimilars & patent expiries, new modalities, Thailand & Asia, Thai partnerships & licensing (`#thai-partnerships`)
- Save items to read later (stored in your browser)
- Summary button next to the alerts bell: today, this week, this month or a custom date range, with the AI-written weekly summary (Fridays) and an optional Claude-written summary
- Top stories button next to the alerts bell: up to 10 stories from the last 3, 7 or 30 days, ranked in the browser by the event in the headline (approval, rejection, key trial result, major deal and so on), source, recency and how many outlets covered it. The rules are `HOTR`, `HOT_SKIP` and `HOT_SRC` in `index.html`
- One-line key takeaway per item, with details on demand (headline-only items say so instead of being padded)
- Pop-up alert for items added since your last visit
- Watch calendar (PDUFA dates and conferences such as ASCO, AACR, ESMO, ASH, BIO) with source links
- Keyword search, category filters, Thai/English switch
- Links to search Nature, Google News, PubMed, Europe PMC, ClinicalTrials.gov, Fierce, STAT and FDA

## Run locally

`index.html` loads `data.json` with `fetch`, so serve the folder rather than opening the file directly:

```
python3 -m http.server 8000
```

Then open http://localhost:8000. It also works on GitHub Pages.

The "Ask Claude" box only appears when the page runs as a Claude artifact; elsewhere it stays hidden.

## Phone and iPad notifications (Vercel)

1. Import this repo into Vercel (Add New → Project). No build settings are needed.
2. In the Vercel project, open **Storage** (or Marketplace) and add **Upstash Redis** (free tier is fine), connected to this project. It adds `KV_REST_API_URL` and `KV_REST_API_TOKEN` automatically.
3. Redeploy. The first visit creates the VAPID keys and stores them in Redis, so no other secrets are needed. To use your own keys instead, set `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` and optionally `VAPID_SUBJECT` (a `mailto:` or https URL).
4. Optional: set `CRON_SECRET` so only Vercel Cron can call `/api/notify`.

On each device, open the site, tap the bell, then **📱 Get alerts on this phone / iPad** and allow notifications. A test notification arrives right away.

- iPhone / iPad: iOS or iPadOS 16.4 or later. Open the site in Safari, tap Share → **Add to Home Screen**, open the app from the Home Screen icon, then turn alerts on there.
- Android, Windows, macOS: Chrome, Edge, Firefox or Safari work directly in the browser.

Every morning the daily update commits `data.json`; the cron then sends one notification per device with the number of new items and the top key takeaway. It only sends when `data.json` has a new `updated` date.

The notification button stays hidden where `/api` is not available (for example the Claude artifact or a plain static server).

## View counter

On Vercel, the page counts one view per browser session in the same Upstash Redis (`api/hit`) and shows total views, unique visitors (approximate, per browser), today and the last 7 days in the footer, with a 30-day chart. `GET /api/hit` returns the numbers as JSON. No extra setup is needed beyond the Redis connection above.

## Automatic updates (no Claude needed)

`.github/workflows/update-news.yml` runs `scripts/update_news.py` on GitHub Actions at about 06:17 and 15:17 Bangkok (GitHub may start a few minutes late). It reads public RSS feeds (FDA, EMA, Nature, Nature Biotechnology, Nature Medicine, Nature Reviews Drug Discovery, Nature Cancer, Nature Immunology, Fierce, BioPharma Dive, Endpoints, STAT, BioSpace, OncLive, Targeted Oncology, CancerNetwork, CGTLive, BioPharm International, NutraIngredients, Google News searches) and PubMed, tags items by keyword, skips duplicates, prunes old items and past calendar dates, and commits `data.json`. Vercel redeploys and the existing cron sends the 07:30 / 16:30 push alert.

- Key takeaway and details come from the source's own summary text (no AI writing). Thai text is machine translated (free Google Translate endpoint, MyMemory as backup); if both fail the Thai fields keep the English text.
- On Fridays the afternoon run adds a simple weekly summary built from the week's key takeaways.
- New PDUFA / conference dates are not added automatically; past ones are removed.
- `update-log.json` shows which sources worked in the last run. Run it by hand from the repo's Actions tab → Update news → Run workflow, or locally with `python3 scripts/update_news.py`.
- Edit the `FEEDS`, `PUBMED_QUERIES` and `TAG_RULES` lists at the top of the script to change sources or topics.

## News sources

The twice-daily update (`scripts/update_news.py`, GitHub Actions) reads the feeds in `FEEDS`, PubMed (`PUBMED_QUERIES`) and new ClinicalTrials.gov studies (`CTGOV_QUERIES`). Besides the US trade press, it covers:

- Europe: EMA, MHRA, PharmaTimes, Labiotech.eu, European Pharmaceutical Review
- China: BioCentury (China), PharmaShots, Yicai Global, NMPA/CDE news
- Japan/Korea: Nikkei Asia, PMDA/MHLW news, Korea Biomedical Review, BioSpectrum Asia
- India: ETPharma, Express Pharma
- Thailand: Thai FDA (อย.), NSTDA/BIOTEC, Prachachat (Thai headlines, machine translated to English for tagging)
- Thai partnerships (`thaideal` tag): Google News searches for co-investment, licensing and technology transfer in probiotics, cell therapy/CAR-T, biologics, vaccines and other medicines. `is_thai_deal()` keeps a story only when its headline names a Thai organisation, a deal and a medicine or biotech topic; animal-health stories are skipped. These items stay for 12 months. `scripts/thai_deals.json` holds hand-checked stories that the script adds if they are missing.
- Broader science (`SCIENCE_QUERIES`, `SCIENCE_JOURNALS`): tissue repair, gut and immunity, ageing, protein and immune engineering, plus the Nature Aging and Nature Reviews Bioengineering feeds. Up to 2 places per run (`SCIENCE_MIN`)
- Primary sources: GlobeNewswire and Business Wire press releases, ClinicalTrials.gov
- Preprints: medRxiv (oncology), bioRxiv (immunology, cancer biology). These get the `preprint` tag, a "not peer reviewed" chip on the page and a warning as their first bullet.

Sites that block bots or have no RSS are read through Google News searches (headline only). Each run keeps up to 2 new items for each region outside the US (`REGION`, `REGION_MIN`) before filling the rest of the 16 slots by priority. `update-log.json` shows which feeds worked on the last run.

## Data format

Each item in `data.json` → `items`:

```json
{"id":"kebab-case","kind":"news|paper|trial|mfg","date":"YYYY-MM-DD","added":"YYYY-MM-DD",
 "source":"...","url":"https://...","title":"(TH)","title_en":"...",
 "key":"(TH one line)","key_en":"...","tags":["car-t","dc","cgt","io","probio","glp1","ai","autoimmune","neuro","vaccine","patent","mab","fda","onc","research","deal","lifesci","mfg","reg","biosim","modality","asia","thaideal","preprint"],
 "points":["(TH)"],"points_en":["..."]}
```

`data.json` also holds `calendar` (each with `type`: `pdufa` or `conf`) and `weekly` (Friday summaries).

Content is summarized from public news, journals and press releases for tracking only. Not medical advice.

## Thai translation

New items are translated to Thai inside `scripts/update_news.py`. If the GitHub secret `ANTHROPIC_API_KEY` is set (repo Settings → Secrets and variables → Actions), each item is translated by Claude (`CLAUDE_MODEL`, default `claude-sonnet-5-5`) with the specialist-translator rules in `TRANSLATOR_RULES`: keep meaning and technical detail, concise formal Thai, keep drug/gene/protein/agency names and codes in English, and add short notes for ambiguous terms (shown as "หมายเหตุการแปล" under the details). Each run also re-translates up to 20 older machine-translated items. Without the secret, the free machine translation is used and the card says so.

`scripts/thai_text.py` guards the machine translation: source and date lines come from Thai templates, names and codes (journals, drugs, genes, OS/PFS) are masked before translating, and specialist terms use a fixed glossary. For abstracts it always keeps the findings and conclusion. Items translated under older rules are redone a few minutes per run (`REPAIR_SECONDS`, tracked by `tv`).

## Thai explainers (Gemini)

`scripts/thai_story.py` writes a full Thai explainer for a few items per run (`STORY_NEW`, plus `STORY_BACKFILL` for research already on the site). It reads the abstract, the full text when PubMed Central has it under a Creative Commons licence, or the open part of a news page. Before an explainer is used, the script checks that its numbers, names and codes stand in the source, that lab or animal results are labelled as such, and that no long passage is copied. Each run makes at most `GEMINI_CALLS` requests (default 9) and spends at most `STORY_SECONDS` on stories. A second Gemini pass then edits the draft against the source, and the edited version must pass the same checks. If a check keeps failing, or the free quota runs out, the item keeps its machine translation.

1. Create a key at https://aistudio.google.com/apikey and save it as the repository **secret** `GEMINI_API_KEY`. On the free tier Google may use the submitted text to improve its products; only public source text is sent.
2. Try it: Actions → Update news → Run workflow → tick **pilot**. Five sample stories appear in the run summary and the site does not change.
3. Turn it on: add the repository **variable** `STORIES` with the value `on`. Any other value turns it off.

These items have `"tr":"gemini"` and `"story":{"paras":[],"limits":"","evidence":"","terms":[{"term":"","meaning":""}]}`. The page shows the story inside the card's details, in Thai only. Searching for "เรื่องเต็ม" lists them.
