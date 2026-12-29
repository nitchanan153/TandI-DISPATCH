"""Try the Thai translation rules, the new sources and a few Gemini stories. Writes only to the job log and summary."""
import json
import os
import xml.etree.ElementTree as ET

import thai_story
import update_news as u

SAMPLES = [
    "Nature - Selective blockade of IL-2 signalling improves OS and PFS in patients treated with CAR-T cells.",
    "Merck's pipeline includes three ADC candidates that missed the primary endpoint.",
    "ORR was 48% (95% CI 40% to 56%; p=0.35) in 676 patients who received TIL therapy.",
    "The FDA granted orphan drug designation to ABBV-400 for multiple myeloma.",
    "The company received a complete response letter from the FDA for its CAR-T therapy.",
    "Roche won accelerated approval after a priority review of its bispecific antibody.",
]
lines = []


def say(text=""):
    print(text, flush=True)
    lines.append(text)


say("## Machine translation")
for s in SAMPLES:
    masked, slots = u.protect(s)
    raw = u._translate(masked, "en", "th")
    say(f"- EN: {s}\n  - markers kept: {u.restore(raw, slots) is not None}\n  - TH: {u.to_thai(s)}")

say("\n## New feeds")
for name, url, *_ in u.FEEDS:
    if name in u.SCIENCE_FEEDS:
        try:
            root = ET.fromstring(u.get(url))
            say(f"- {name}: ok, {sum(1 for e in root.iter() if e.tag.split('}')[-1] in ('item', 'entry'))} entries")
        except Exception as e:
            say(f"- {name}: FAILED {str(e)[:150]}")
log = {"feeds": {}}
found = u.collect_pubmed(log)
for name in sorted(u.SCIENCE_FEEDS):
    if name in log["feeds"]:
        say(f"- {name}: {log['feeds'][name]}")

say("\n## Stories")
if not thai_story.KEY:
    say("GEMINI_API_KEY is not set.")
else:
    with open(os.path.join(u.ROOT, "data.json"), encoding="utf-8") as f:
        items = json.load(f)["items"]
    fit = [i for i in items if u.wants_story(i) and u.source_bullets(i)]
    papers = [i for i in fit if i["kind"] == "paper" and "pubmed." in i["url"]]
    news = [i for i in fit if i["kind"] == "news" and len(u.source_bullets(i)) >= 4]
    done = 0
    for item in papers[:5] + news[:3] + papers[5:8]:
        if done >= 5 or thai_story.stopped:
            break
        try:
            ok = u.add_story(item)
        except Exception as e:
            ok = False
            say(f"- error: {str(e)[:200]}")
        if not ok:
            say(f"\n_Not used: {item['title_en']} ({thai_story.last_error or 'source text too short'})_")
            continue
        done += 1
        st = item["story"]
        say(f"\n### {done}. {item['title']}\n{item['url']}\n\n**{item['key']}**\n")
        for p in st["paras"]:
            say(p + "\n")
        say("\n".join("- " + p for p in item["points"]))
        say(f"\nข้อจำกัด: {st['limits']}\n\nระดับหลักฐาน: {st['evidence']}\n")
        say("\n".join(f"- {t['term']}: {t['meaning']}" for t in st["terms"]))
    say(f"\nStories written: {done}. Stopped: {thai_story.stopped or 'no'}. Last error: {thai_story.last_error or 'none'}")

if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
