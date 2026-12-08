# T&I Dispatch

แดชบอร์ดข่าว งานวิจัยที่ตีพิมพ์ และ clinical trials ด้าน biopharma, CAR-T, mAb/bispecific/ADC และยามะเร็ง สรุปเป็นภาษาไทยและอังกฤษ

A bilingual (Thai/English) dashboard of biopharma news, published research and clinical-trial updates.

## Files

| File | What it is |
|---|---|
| `index.html` | The whole web app (HTML, CSS, JS in one file) |
| `data.json` | News, research and trial items plus the watch calendar |
| `logo.png` | Logo |

## Features

- Tabs: industry news, published research, clinical trials, manufacturing technology
- Topic tabs: regulatory & approvals (FDA, EMA, Thai FDA, CMC), biosimilars & patent expiries, new modalities, Thailand & Asia
- Save items to read later (stored in your browser)
- Summary button next to the alerts bell: today, this week, this month or a custom date range, with the Friday editor summary and an optional Claude-written summary
- One-line key takeaway per item, with details on demand
- Pop-up alert for items added since your last visit
- Watch calendar (PDUFA dates and conferences such as ASCO, AACR, ESMO, ASH, BIO) with source links
- Keyword search, category filters, Thai/English switch
- Links to search Google News, PubMed, Europe PMC, ClinicalTrials.gov, Fierce, STAT and FDA

## Run locally

`index.html` loads `data.json` with `fetch`, so serve the folder rather than opening the file directly:

```
python3 -m http.server 8000
```

Then open http://localhost:8000. It also works on GitHub Pages.

The "Ask Claude" box only appears when the page runs as a Claude artifact; elsewhere it stays hidden.

## Data format

Each item in `data.json` → `items`:

```json
{"id":"kebab-case","kind":"news|paper|trial|mfg","date":"YYYY-MM-DD","added":"YYYY-MM-DD",
 "source":"...","url":"https://...","title":"(TH)","title_en":"...",
 "key":"(TH one line)","key_en":"...","tags":["car-t","mab","fda","onc","research","deal","lifesci","mfg","reg","biosim","modality","asia"],
 "points":["(TH)"],"points_en":["..."]}
```

`data.json` also holds `calendar` (each with `type`: `pdufa` or `conf`) and `weekly` (Friday summaries).

Content is summarized from public news, journals and press releases for tracking only. Not medical advice.
