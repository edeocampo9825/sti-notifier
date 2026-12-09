import json
import os
from datetime import date, datetime, timedelta, timezone
import requests
from icalendar import Calendar
from pywebpush import WebPushException, webpush

PHT = timezone(timedelta(hours=8))
OUTPUT_PATH = "data/assignments.json"


def extract_course(component) -> str:
    categories = component.get("categories")
    if categories:
        if isinstance(categories, list):
            first = categories[0]
            if hasattr(first, "cats") and first.cats:
                return str(first.cats[0]).strip()
            return str(first).strip()
        if hasattr(categories, "cats") and categories.cats:
            return str(categories.cats[0]).strip()

    description = str(component.get("description", "")).strip()
    if description:
        first_line = description.splitlines()[0].strip()
        if first_line and len(first_line) < 80:
            return first_line

    return "STI eLMS"


def parse_due_datetime(dt_prop) -> datetime:
    raw_dt = dt_prop.dt
    if isinstance(raw_dt, datetime):
        if raw_dt.tzinfo is None:
            raw_dt = raw_dt.replace(tzinfo=timezone.utc)
        return raw_dt.astimezone(PHT)
    if isinstance(raw_dt, date):
        return datetime(raw_dt.year, raw_dt.month, raw_dt.day, 23, 59, tzinfo=PHT)
    raise ValueError(f"Unsupported date value: {raw_dt}")


def fetch_assignments(ical_url: str) -> list[dict]:
    response = requests.get(ical_url, timeout=30)
    response.raise_for_status()

    cal = Calendar.from_ical(response.content)
    assignments = []

    for component in cal.walk():
        if component.name != "VEVENT":
            continue

        title = str(component.get("summary", "Untitled Task")).strip()
        if title.lower() == "course ends":
            continue

        # Use DTSTART (actual due time) instead of DTEND (+1 hour calendar block)
        dt_prop = component.get("dtstart") or component.get("due")
        if not dt_prop:
            continue

        due_pht = parse_due_datetime(dt_prop)
        due_iso = due_pht.isoformat()
        uid = str(component.get("uid", f"{title}-{due_iso}")).strip()
        course = extract_course(component)
        description = str(component.get("description", "")).strip()

        assignments.append(
            {
                "id": uid,
                "uid": uid,
                "title": title,
                "summary": title,
                "course": course,
                "description": description,
                "dueDate": due_iso,
                "due_date": due_iso,
                "completed": False,
            }
        )

    assignments.sort(key=lambda item: item["dueDate"])
    return assignments


def send_due_notifications(assignments: list[dict]) -> None:
    vapid_private_key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    push_sub_raw = os.environ.get("PUSH_SUBSCRIPTION", "").strip()

    if not vapid_private_key or not push_sub_raw:
        return

    try:
        subscription_info = json.loads(push_sub_raw)
    except json.JSONDecodeError:
        print("PUSH_SUBSCRIPTION is not valid JSON; skipping push notifications.")
        return

    now_pht = datetime.now(PHT)

    for task in assignments:
        due_dt = datetime.fromisoformat(task["dueDate"])
        minutes_left = (due_dt - now_pht).total_seconds() / 60

        # Notify when a deadline is ~24 hours away or ~1 hour away (within a 35-min cron window)
        should_notify = (1405 <= minutes_left <= 1440) or (25 <= minutes_left <= 60)
        if not should_notify:
            continue

        time_label = due_dt.strftime("%b %d, %I:%M %p")
        payload = json.dumps(
            {
                "title": f"STI Deadline: {task['title']}",
                "body": f"{task['course']} — Due {time_label}",
                "url": "./",
            }
        )

        try:
            webpush(
                subscription_info=subscription_info,
                data=payload,
                vapid_private_key=vapid_private_key,
                vapid_claims={"sub": "mailto:sti-notifier@example.com"},
            )
            print(f"Sent push notification for: {task['title']}")
        except WebPushException as exc:
            print(f"Push notification failed for {task['title']}: {exc}")


def main() -> None:
    ical_url = os.environ.get("ICAL_URL", "").strip()
    if not ical_url:
        raise RuntimeError("Missing ICAL_URL environment variable.")

    assignments = fetch_assignments(ical_url)

    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(assignments, f, indent=2, ensure_ascii=False)

    print(f"Saved {len(assignments)} assignments to {OUTPUT_PATH}.")
    send_due_notifications(assignments)


if __name__ == "__main__":
    main()