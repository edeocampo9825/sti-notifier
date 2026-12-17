import base64
import hashlib
import html
import os
import re
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from supabase import Client, create_client

MANILA_TZ = timezone(timedelta(hours=8))
DEFAULT_ELMS_URL = "https://elms.sti.edu"


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def decrypt_url(payload: str, secret: str) -> str:
    parts = payload.split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError("Corrupted encrypted calendar credential.")
    iv = base64.b64decode(parts[0])
    cipher = base64.b64decode(parts[1])
    key = hashlib.sha256(secret.encode("utf-8")).digest()
    plaintext = AESGCM(key).decrypt(iv, cipher, None)
    return plaintext.decode("utf-8")


def clean_description(raw: str) -> str:
    if not raw:
        return ""
    text = (
        raw.replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\\r", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li|tr|h[1-6])>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<li[^>]*>", "- ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [line.strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def parse_ical_date(raw_val: str) -> Optional[datetime]:
    val = raw_val.strip()
    m_utc = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$", val)
    if m_utc:
        y, mo, d, hh, mm, ss = map(int, m_utc.groups())
        return datetime(y, mo, d, hh, mm, ss, tzinfo=timezone.utc)

    m_local = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})$", val)
    if m_local:
        y, mo, d, hh, mm, ss = map(int, m_local.groups())
        return datetime(y, mo, d, hh, mm, ss, tzinfo=MANILA_TZ).astimezone(timezone.utc)

    m_date = re.match(r"^(\d{4})(\d{2})(\d{2})$", val)
    if m_date:
        y, mo, d = map(int, m_date.groups())
        return datetime(y, mo, d, 23, 59, 0, tzinfo=MANILA_TZ).astimezone(timezone.utc)

    return None


def parse_ics_feed(ics_text: str) -> List[Dict[str, str]]:
    if "BEGIN:VCALENDAR" not in ics_text:
        raise ValueError("Invalid iCalendar (.ics) response from STI eLMS.")

    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text)
    lines = re.split(r"\r?\n", unfolded)

    events: List[Dict[str, str]] = []
    in_event = False
    props: Dict[str, str] = {}

    for line in lines:
        if line == "BEGIN:VEVENT":
            in_event = True
            props = {}
            continue
        if line == "END:VEVENT" and in_event:
            in_event = False
            raw_summary = (props.get("SUMMARY") or "Untitled Assignment").strip()
            description = clean_description(props.get("DESCRIPTION") or "")
            raw_due = props.get("DUE") or props.get("DTEND") or props.get("DTSTART") or ""
            due_dt = parse_ical_date(raw_due)
            if not due_dt:
                continue

            due_iso = due_dt.isoformat().replace("+00:00", "Z")
            course_name = (props.get("CATEGORIES") or "").replace("\\,", ", ").strip()
            title = raw_summary

            bracket_match = re.match(r"^\[([^\]]+)\]\s*(.+)$", title)
            if bracket_match:
                if not course_name:
                    course_name = bracket_match.group(1).strip()
                title = bracket_match.group(2).strip()

            code_match = re.search(r"\b([A-Z]{2,5}\s?\d{3,4})\b", f"{course_name} {raw_summary}")
            course_code = code_match.group(1).replace(" ", "") if code_match else "eLMS"
            if not course_name:
                course_name = course_code if course_code != "eLMS" else "STI eLMS Course"

            raw_uid = (props.get("UID") or "").strip()
            uid = raw_uid or sha256_hex(f"{course_name}|{title}|{due_iso}")[:24]

            elms_url = (props.get("URL") or "").strip()
            if not re.match(r"^https?://", elms_url, flags=re.IGNORECASE):
                desc_link = re.search(r"https?://[^\s<>\"')]+", description)
                elms_url = re.sub(r"[.,;:]+$", "", desc_link.group(0)) if desc_link else DEFAULT_ELMS_URL

            feed_status = "cancelled" if (props.get("STATUS") or "").upper() == "CANCELLED" else "active"

            events.append({
                "uid": uid,
                "title": title,
                "course_name": course_name,
                "course_code": course_code,
                "description": description,
                "due_at_iso": due_iso,
                "due_dt": due_dt,
                "elms_url": elms_url,
                "feed_status": feed_status,
            })
            continue

        if in_event and ":" in line:
            key_part, val_part = line.split(":", 1)
            base_key = key_part.split(";")[0].upper()
            props[base_key] = val_part

    return events


def queue_deadline_alerts(
    admin: Client,
    user_id: str,
    assignment_id: str,
    course_code: str,
    title: str,
    due_dt: datetime,
    now_utc: datetime,
    is_new: bool,
) -> None:
    remaining = (due_dt - now_utc).total_seconds()
    if remaining <= 0:
        return

    alerts: List[Tuple[str, str, str]] = []
    if is_new:
        alerts.append(("new_task", f"New Task: {course_code}", title))
    if remaining <= 24 * 3600:
        alerts.append(("due_24h", f"Due in <24h: {course_code}", title))
    if remaining <= 3 * 3600:
        alerts.append(("due_3h", f"Due in <3h: {course_code}", title))
    if remaining <= 3600:
        alerts.append(("due_1h", f"Urgent (<1h): {course_code}", title))

    for alert_type, alert_title, alert_body in alerts:
        admin.table("notifications").upsert(
            {
                "user_id": user_id,
                "assignment_id": assignment_id,
                "alert_type": alert_type,
                "title": alert_title,
                "body": alert_body,
            },
            on_conflict="user_id,assignment_id,alert_type",
        ).execute()


def sync_user_calendar(admin: Client, conn: Dict, encryption_secret: str) -> None:
    user_id = conn["user_id"]
    now_utc = datetime.now(timezone.utc)

    try:
        plain_url = decrypt_url(conn["encrypted_ical_url"], encryption_secret)
        resp = requests.get(
            plain_url,
            headers={"User-Agent": "STI-eLMS-Notifier-Worker/3.0", "Accept": "text/calendar, text/plain"},
            timeout=25,
        )
        resp.raise_for_status()
        events = parse_ics_feed(resp.text)

        unique_courses: Dict[str, str] = {}
        for ev in events:
            unique_courses.setdefault(ev["course_name"], ev["course_code"])

        course_id_map: Dict[str, str] = {}
        for c_name, c_code in unique_courses.items():
            res = (
                admin.table("courses")
                .upsert(
                    {"user_id": user_id, "course_name": c_name, "course_code": c_code},
                    on_conflict="user_id,course_name",
                )
                .execute()
            )
            if res.data:
                course_id_map[c_name] = res.data[0]["id"]

        existing_rows = (
            admin.table("assignments")
            .select("id, external_event_uid, content_hash, is_deleted, is_completed")
            .eq("user_id", user_id)
            .execute()
            .data
            or []
        )
        existing_map = {row["external_event_uid"]: row for row in existing_rows}
        incoming_uids = set()

        added = 0
        updated = 0
        removed = 0

        for ev in events:
            uid = ev["uid"]
            incoming_uids.add(uid)
            content_hash = sha256_hex(
                f"{ev['title']}|{ev['course_name']}|{ev['description']}|{ev['due_at_iso']}|{ev['feed_status']}|{ev['elms_url']}"
            )
            prev = existing_map.get(uid)

            if not prev:
                ins = (
                    admin.table("assignments")
                    .insert({
                        "user_id": user_id,
                        "course_id": course_id_map.get(ev["course_name"]),
                        "external_event_uid": uid,
                        "title": ev["title"],
                        "course_name": ev["course_name"],
                        "course_code": ev["course_code"],
                        "description": ev["description"],
                        "due_at": ev["due_at_iso"],
                        "elms_url": ev["elms_url"],
                        "feed_status": ev["feed_status"],
                        "is_deleted": ev["feed_status"] == "cancelled",
                        "content_hash": content_hash,
                    })
                    .execute()
                )
                added += 1
                if ins.data and ev["feed_status"] == "active":
                    queue_deadline_alerts(
                        admin,
                        user_id,
                        ins.data[0]["id"],
                        ev["course_code"],
                        ev["title"],
                        ev["due_dt"],
                        now_utc,
                        is_new=True,
                    )
            else:
                if prev.get("content_hash") != content_hash or prev.get("is_deleted"):
                    admin.table("assignments").update({
                        "course_id": course_id_map.get(ev["course_name"]),
                        "title": ev["title"],
                        "course_name": ev["course_name"],
                        "course_code": ev["course_code"],
                        "description": ev["description"],
                        "due_at": ev["due_at_iso"],
                        "elms_url": ev["elms_url"],
                        "feed_status": ev["feed_status"],
                        "is_deleted": ev["feed_status"] == "cancelled",
                        "content_hash": content_hash,
                        "updated_at": now_utc.isoformat(),
                    }).eq("id", prev["id"]).eq("user_id", user_id).execute()
                    updated += 1

                if ev["feed_status"] == "active" and not prev.get("is_completed"):
                    queue_deadline_alerts(
                        admin,
                        user_id,
                        prev["id"],
                        ev["course_code"],
                        ev["title"],
                        ev["due_dt"],
                        now_utc,
                        is_new=False,
                    )

        for uid, row in existing_map.items():
            if uid not in incoming_uids and not row.get("is_deleted"):
                admin.table("assignments").update({
                    "feed_status": "cancelled",
                    "is_deleted": True,
                    "updated_at": now_utc.isoformat(),
                }).eq("id", row["id"]).eq("user_id", user_id).execute()
                removed += 1

        synced_iso = now_utc.isoformat()
        admin.table("calendar_connections").update({
            "status": "connected",
            "last_synced_at": synced_iso,
            "last_error": None,
            "updated_at": synced_iso,
        }).eq("user_id", user_id).execute()

        admin.table("sync_logs").insert({
            "user_id": user_id,
            "trigger_source": "scheduled",
            "status": "success",
            "events_added": added,
            "events_updated": updated,
            "events_removed": removed,
        }).execute()

        print(f"[OK] user={user_id[:8]} added={added} updated={updated} removed={removed}")

    except Exception as exc:
        err_msg = str(exc)[:400]
        admin.table("calendar_connections").update({
            "status": "error",
            "last_error": err_msg,
            "updated_at": now_utc.isoformat(),
        }).eq("user_id", user_id).execute()

        admin.table("sync_logs").insert({
            "user_id": user_id,
            "trigger_source": "scheduled",
            "status": "error",
            "error_message": err_msg,
        }).execute()

        print(f"[ERR] user={user_id[:8]} error={err_msg}")


def main() -> None:
    supabase_url = os.environ["SUPABASE_URL"].strip()
    service_role_key = os.environ["SUPABASE_SERVICE_ROLE_KEY"].strip()
    encryption_secret = os.environ["CALENDAR_ENCRYPTION_KEY"].strip()

    if len(encryption_secret) < 16:
        raise RuntimeError("CALENDAR_ENCRYPTION_KEY must be at least 16 characters.")

    admin = create_client(supabase_url, service_role_key)
    connections = (
        admin.table("calendar_connections")
        .select("user_id, encrypted_ical_url, status")
        .in_("status", ["connected", "error"])
        .execute()
        .data
        or []
    )

    print(f"Syncing {len(connections)} active calendar connection(s)...")
    for conn in connections:
        sync_user_calendar(admin, conn, encryption_secret)


if __name__ == "__main__":
    main()
