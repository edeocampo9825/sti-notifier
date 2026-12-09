import json
import os
import re
import urllib.request
from datetime import datetime, timezone, timedelta
from pywebpush import webpush, WebPushException

ICAL_URL = os.environ.get("ICAL_URL", "").replace("webcal://", "https://").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
PUSH_SUBSCRIPTION = os.environ.get("PUSH_SUBSCRIPTION", "").strip()
DATA_FILE = "data/assignments.json"
PHT = timezone(timedelta(hours=8))

def parse_ics_dt(raw):
    clean = re.sub(r"[^0-9T]", "", raw)
    try:
        if "T" in clean:
            dt = datetime.strptime(clean[:15], "%Y%m%dT%H%M%S")
            dt = dt.replace(tzinfo=timezone.utc).astimezone(PHT) if raw.endswith("Z") else dt.replace(tzinfo=PHT)
            return dt.strftime("%b %d, %I:%M %p"), dt.isoformat()
        dt = datetime.strptime(clean[:8], "%Y%m%d").replace(hour=23, minute=59, tzinfo=PHT)
        return dt.strftime("%b %d, %Y"), dt.isoformat()
    except ValueError:
        return raw, ""

def split_course_title(summary):
    clean = summary.replace("\\,", ",").strip()
    m = re.search(r"^(.*?)\s*[\[\(]([^\]\)]+)[\]\)]$", clean)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return clean, "STI eLMS"

def fetch_events(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
    unfolded = re.sub(r"\r?\n[ \t]", "", raw)
    events = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", unfolded, flags=re.DOTALL):
        uid = re.search(r"^UID(?:;[^:]*)?:(.*)$", block, flags=re.MULTILINE)
        summary = re.search(r"^SUMMARY(?:;[^:]*)?:(.*)$", block, flags=re.MULTILINE)
        dtend = re.search(r"^DTEND(?:;[^:]*)?:(.*)$", block, flags=re.MULTILINE)
        dtstart = re.search(r"^DTSTART(?:;[^:]*)?:(.*)$", block, flags=re.MULTILINE)
        if uid and summary:
            # Read DTSTART first so deadlines don't get the +1 hour DTEND block offset
            raw_due = (dtstart or dtend).group(1).strip() if (dtstart or dtend) else ""
            due_label, due_iso = parse_ics_dt(raw_due) if raw_due else ("No due date", "")
            title, course = split_course_title(summary.group(1))
            events.append({
                "uid": uid.group(1).strip(),
                "course": course,
                "title": title,
                "due": due_label,
                "due_iso": due_iso
            })
    events.sort(key=lambda x: x["due_iso"] or "9999-12-31")
    return events

def send_push(sub_info, title, body):
    try:
        webpush(
            subscription_info=sub_info,
            data=json.dumps({"title": title, "body": body, "url": "https://elms.sti.edu"}),
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims={"sub": "mailto:student@sti.edu.ph"}
        )
        print(f"Sent: {title} -> {body}")
    except WebPushException as err:
        print(f"Push error: {err}")

def main():
    if not ICAL_URL:
        raise RuntimeError("Missing ICAL_URL secret.")

    old_data = {}
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                old_data = loaded

    old_uids = {item["uid"] for item in old_data.get("assignments", [])}
    notified = old_data.get("notified", {})
    events = fetch_events(ICAL_URL)
    now = datetime.now(PHT)

    if VAPID_PRIVATE_KEY and PUSH_SUBSCRIPTION:
        sub_info = json.loads(PUSH_SUBSCRIPTION)
        for item in events:
            uid = item["uid"]
            # 1. Newly posted assignment
            if old_uids and uid not in old_uids and not notified.get(f"{uid}_new"):
                send_push(sub_info, f"New {item['course']} Task", f"{item['title']} • Due {item['due']}")
                notified[f"{uid}_new"] = True

            # 2. Deadline reminders (24h and 2h windows)
            if item["due_iso"]:
                hrs_left = (datetime.fromisoformat(item["due_iso"]) - now).total_seconds() / 3600
                if 0 < hrs_left <= 24 and not notified.get(f"{uid}_24h"):
                    send_push(sub_info, f"Due Tomorrow: {item['course']}", f"{item['title']} ({item['due']})")
                    notified[f"{uid}_24h"] = True
                if 0 < hrs_left <= 2 and not notified.get(f"{uid}_2h"):
                    send_push(sub_info, f"Due in 2 Hours: {item['course']}", f"{item['title']} ({item['due']})")
                    notified[f"{uid}_2h"] = True

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "updated_at": now.strftime("%b %d, %I:%M %p"),
            "assignments": events,
            "notified": notified
        }, f, indent=2)

if __name__ == "__main__":
    main()