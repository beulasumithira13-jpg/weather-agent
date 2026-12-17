"""Weather Agent: console-first forecast, outing advice, email and scheduler."""
import os
import sqlite3
import smtplib
import threading
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate
from html import escape
from zoneinfo import ZoneInfo

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from dotenv import load_dotenv

load_dotenv()
TZ = ZoneInfo("Asia/Kolkata")
DB_PATH = os.getenv("DATABASE_PATH", "weather_agent.sqlite3")
JOB_LOCK = threading.Lock()
SCHEDULER = BackgroundScheduler(timezone=TZ, job_defaults={"coalesce": True, "max_instances": 1})


def database():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def initialize_database():
    with database() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY, run_at TEXT NOT NULL UNIQUE, latitude REAL NOT NULL,
            longitude REAL NOT NULL, location TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, completed_at TEXT, error TEXT)""")
        con.execute("""CREATE TABLE IF NOT EXISTS email_history (
            id INTEGER PRIMARY KEY, schedule_id INTEGER, location TEXT NOT NULL,
            recipient TEXT NOT NULL, sent_at TEXT NOT NULL, status TEXT NOT NULL,
            subject TEXT NOT NULL, rain_probability REAL NOT NULL, rainfall_mm REAL NOT NULL,
            recommendation TEXT NOT NULL, details TEXT, FOREIGN KEY(schedule_id) REFERENCES schedules(id))""")


def get_forecast(latitude, longitude):
    response = requests.get("https://api.open-meteo.com/v1/forecast", params={
        "latitude": latitude, "longitude": longitude,
        "hourly": "precipitation_probability,precipitation,weather_code,temperature_2m",
        "forecast_days": 1, "timezone": "auto"}, timeout=20)
    if response.status_code != 200:
        raise RuntimeError(f"Open-Meteo returned HTTP {response.status_code}: {response.text}")
    data = response.json()
    hourly = data.get("hourly", {})
    # Upcoming eight hourly periods: probability is the highest chance and rainfall is accumulated.
    times = hourly.get("time", [])
    start = 0
    if times:
        local_now = datetime.now(TZ).replace(tzinfo=None)
        start = next((i for i, stamp in enumerate(times) if datetime.fromisoformat(stamp) >= local_now), 0)
    end = min(start + 8, len(times))
    if start >= end:
        raise RuntimeError("The forecast source returned no upcoming hourly periods.")
    probs = hourly.get("precipitation_probability", [0] * len(times))[start:end]
    rains = hourly.get("precipitation", [0] * len(times))[start:end]
    codes = hourly.get("weather_code", [0] * len(times))[start:end]
    temps = hourly.get("temperature_2m", [None] * len(times))[start:end]
    probability = max((float(v or 0) for v in probs), default=0)
    rainfall = sum(float(v or 0) for v in rains)
    if probability >= 60 or rainfall >= 2:
        recommendation = "TAKE AN UMBRELLA"
        message = "Rain is expected today. Please take your umbrella when going outside."
    elif probability < 20 and rainfall < 0.2:
        recommendation = "NO UMBRELLA NEEDED"
        message = "No significant rain is expected today. You do not need to carry an umbrella."
    else:
        recommendation = "UMBRELLA RECOMMENDED"
        message = "There is a chance of rain. Carrying an umbrella is recommended."
    conditions = ", ".join(dict.fromkeys(wmo_text(c) for c in codes))
    return {"probability": probability, "rainfall": rainfall, "recommendation": recommendation,
            "message": message, "conditions": conditions, "temperature": temps[0],
            "period_start": times[start], "period_end": times[end - 1]}


def wmo_text(code):
    code = int(code or 0)
    if code == 0: return "Clear sky"
    if code in (1, 2, 3): return "Partly cloudy"
    if code in (45, 48): return "Fog"
    if code in (51, 53, 55, 56, 57): return "Drizzle"
    if code in (61, 63, 65, 66, 67, 80, 81, 82): return "Rain showers"
    if code in (71, 73, 75, 77, 85, 86): return "Snow"
    if code in (95, 96, 99): return "Thunderstorm"
    return "Variable conditions"


def gemini_review(forecast):
    """Optional Gemini wording check; forecast-derived decision remains authoritative."""
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return "Skipped (GEMINI_API_KEY is not configured); decision uses forecast thresholds."
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    response = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": key, "Content-Type": "application/json"},
        json={"systemInstruction": {"parts": [{"text": "Check whether the stated umbrella advice is consistent with supplied forecast facts. Do not change the facts or decision. Reply with one short sentence."}]},
              "contents": [{"role": "user", "parts": [{"text": str({k: forecast[k] for k in ("probability", "rainfall", "recommendation", "message")})}]}],
              "generationConfig": {"temperature": 0}}, timeout=20)
    if response.status_code != 200:
        if response.status_code in (400, 401, 403):
            return f"Gemini API key was rejected (HTTP {response.status_code}); forecast-based decision retained. Check GEMINI_API_KEY in .env."
        return f"Unavailable (Gemini HTTP {response.status_code}); forecast-based decision retained."
    candidates = response.json().get("candidates", [])
    try:
        return "".join(part.get("text", "") for part in candidates[0]["content"]["parts"]).strip()
    except (IndexError, KeyError, TypeError):
        return "Gemini returned no review text; forecast-based decision retained."


def make_html(name, location, forecast, at):
    safe_name, safe_loc = escape(name), escape(location)
    return f'''<!doctype html><html><body style="margin:0;background:#edf1f5;color:#17202b;font-family:Arial,sans-serif"><div style="max-width:620px;margin:32px auto;background:#fff;border:1px solid #c8d0da"><div style="background:#111827;color:#fff;padding:28px 32px"><div style="font-size:12px;letter-spacing:2px;color:#d1d5db">WEATHER AGENT</div><h1 style="font-size:25px;margin:12px 0 4px">Your weather and outing report</h1><div style="font-size:14px;color:#e5e7eb">{safe_loc} · {at.strftime('%d %B %Y, %I:%M %p IST')}</div></div><div style="padding:30px 32px"><p style="font-size:16px">Hi {safe_name},</p><p style="line-height:1.6">Here is the forecast for your upcoming hours outside.</p><div style="border:2px solid #25364b;padding:20px;margin:22px 0"><div style="font-size:12px;font-weight:bold;letter-spacing:1px">OUTING DECISION</div><div style="font-size:24px;font-weight:bold;margin:10px 0">{forecast['recommendation']}</div><div style="line-height:1.5">{escape(forecast['message'])}</div></div><table style="border-collapse:collapse;width:100%"><tr><td style="padding:10px;border-bottom:1px solid #d8dee7">Rain probability</td><td style="padding:10px;border-bottom:1px solid #d8dee7"><b>{forecast['probability']:.0f}%</b></td></tr><tr><td style="padding:10px;border-bottom:1px solid #d8dee7">Expected rainfall</td><td style="padding:10px;border-bottom:1px solid #d8dee7"><b>{forecast['rainfall']:.1f} mm</b></td></tr><tr><td style="padding:10px;border-bottom:1px solid #d8dee7">Conditions</td><td style="padding:10px;border-bottom:1px solid #d8dee7">{escape(forecast['conditions'])}</td></tr><tr><td style="padding:10px">Temperature</td><td style="padding:10px">{forecast['temperature']} °C</td></tr></table><p style="color:#596579;font-size:12px;line-height:1.5;margin-top:24px">Forecast source: Open-Meteo. Decision is based on the next eight hourly forecast periods.</p></div></div></body></html>'''


def send_report(name, location, latitude, longitude, schedule_id=None):
    sender = os.getenv("GMAIL_ADDRESS", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")
    if not sender or not password:
        raise RuntimeError("Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in the .env file first.")
    forecast = get_forecast(latitude, longitude)
    review = gemini_review(forecast)
    at = datetime.now(TZ)
    subject = f"Weather Agent outing report: {location}"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, sender
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(f"Hi {name},\n\n{forecast['recommendation']}\n{forecast['message']}\nRain probability: {forecast['probability']:.0f}%\nExpected rainfall: {forecast['rainfall']:.1f} mm\nConditions: {forecast['conditions']}\nTemperature: {forecast['temperature']} C\n\nWeather Agent review: {review}")
    msg.add_alternative(make_html(name, location, forecast, at), subtype="html")
    # Port 587 with STARTTLS is tried first; port 465 SSL is a safe fallback
    # only before sending begins. Never retry after send_message, since delivery
    # may have succeeded even if its final acknowledgement was lost.
    errors = []
    delivered_to_smtp = False
    for port in (587, 465):
        stage = "connect"
        try:
            if port == 587:
                smtp = smtplib.SMTP("smtp.gmail.com", port, timeout=25)
                with smtp:
                    stage = "TLS setup"
                    smtp.ehlo(); smtp.starttls(); smtp.ehlo()
                    stage = "Gmail login"
                    smtp.login(sender, password)
                    stage = "message submission"
                    refused = smtp.send_message(msg)
            else:
                with smtplib.SMTP_SSL("smtp.gmail.com", port, timeout=25) as smtp:
                    stage = "Gmail login"
                    smtp.login(sender, password)
                    stage = "message submission"
                    refused = smtp.send_message(msg)
            if refused:
                raise RuntimeError(f"Gmail SMTP refused the recipient: {refused}")
            delivered_to_smtp = True
            break
        except Exception as exc:
            if stage == "message submission":
                raise RuntimeError(f"SMTP connection ended during message submission; delivery is uncertain, so the app did not retry to avoid a duplicate. Details: {exc}") from exc
            errors.append(f"port {port} {stage}: {exc}")
    if not delivered_to_smtp:
        raise RuntimeError("Could not connect or authenticate with Gmail SMTP. " + " | ".join(errors))
    with database() as con:
        con.execute("INSERT INTO email_history(schedule_id,location,recipient,sent_at,status,subject,rain_probability,rainfall_mm,recommendation,details) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (schedule_id, location, sender, at.isoformat(), "SMTP accepted", subject, forecast["probability"], forecast["rainfall"], forecast["recommendation"], review))
    return forecast, review


def check_gmail_login():
    """Validate SMTP authentication only; this function never sends a message."""
    sender = os.getenv("GMAIL_ADDRESS", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not sender or not password:
        return False, "GMAIL_ADDRESS or GMAIL_APP_PASSWORD is missing in .env."
    failures = []
    for port in (587, 465):
        try:
            if port == 587:
                with smtplib.SMTP("smtp.gmail.com", port, timeout=15) as smtp:
                    smtp.ehlo(); smtp.starttls(); smtp.ehlo(); smtp.login(sender, password)
            else:
                with smtplib.SMTP_SSL("smtp.gmail.com", port, timeout=15) as smtp:
                    smtp.login(sender, password)
            return True, f"Gmail login succeeded on port {port}. No email was sent."
        except smtplib.SMTPAuthenticationError:
            return False, "Gmail rejected the App Password. Create a new App Password for the same Gmail account and update .env."
        except Exception as exc:
            failures.append(f"port {port}: {exc}")
    return False, "Gmail SMTP AUTH failed on both ports. Verify the App Password was created for this exact Gmail account and is current. " + " | ".join(failures)


def ask_coordinates():
    while True:
        try:
            raw = input("Location coordinates (latitude,longitude): ").strip()
            lat_text, lon_text = raw.split(",", 1)
            lat, lon = float(lat_text.strip()), float(lon_text.strip())
            if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError()
            return lat, lon, raw
        except ValueError:
            print("Enter valid coordinates, for example 13.0827,80.2707. You can find them in your map app.")


def display_forecast(location, forecast):
    print("\n" + "=" * 58)
    print("WEATHER AGENT — OUTING DECISION")
    print("=" * 58)
    print(f"Location:          {location}")
    print(f"Forecast window:   {forecast['period_start']} to {forecast['period_end']}")
    print(f"Conditions:        {forecast['conditions']}")
    print(f"Temperature:       {forecast['temperature']} C")
    print(f"Rain probability:  {forecast['probability']:.0f}%")
    print(f"Expected rainfall: {forecast['rainfall']:.1f} mm")
    print(f"Decision:          {forecast['recommendation']}")
    print(f"Advice:            {forecast['message']}")
    print("=" * 58)


def scheduled_job(schedule_id, name, location, lat, lon):
    if not JOB_LOCK.acquire(blocking=False): return
    try:
        with database() as con:
            row = con.execute("SELECT status FROM schedules WHERE id=?", (schedule_id,)).fetchone()
            if not row or row["status"] != "scheduled": return
            con.execute("UPDATE schedules SET status='running' WHERE id=? AND status='scheduled'", (schedule_id,))
        try:
            forecast, review = send_report(name, location, lat, lon, schedule_id)
            with database() as con:
                con.execute("UPDATE schedules SET status='SMTP accepted',completed_at=?,error=NULL WHERE id=?", (datetime.now(TZ).isoformat(), schedule_id))
            print(f"\n[{datetime.now(TZ):%Y-%m-%d %H:%M:%S IST}] Scheduled email SMTP accepted for {location}.")
            display_forecast(location, forecast)
        except Exception as exc:
            with database() as con:
                con.execute("UPDATE schedules SET status='failed',completed_at=?,error=? WHERE id=?", (datetime.now(TZ).isoformat(), str(exc), schedule_id))
            print(f"\nSCHEDULE FAILED: {exc}")
    finally:
        JOB_LOCK.release()


def schedule_report(name, location, lat, lon):
    raw = input("Schedule date and time (YYYY-MM-DD HH:MM, IST) [2026-12-16 15:58]: ").strip() or "2026-12-16 15:58"
    try:
        run_at = datetime.strptime(raw, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    except ValueError:
        print("Invalid date format."); return
    if run_at <= datetime.now(TZ):
        print("That time has passed. Enter a future date and time in IST."); return
    with database() as con:
        try:
            cursor = con.execute("INSERT INTO schedules(run_at,latitude,longitude,location,status,created_at) VALUES(?,?,?,?,?,?)",
                (run_at.isoformat(), lat, lon, location, "scheduled", datetime.now(TZ).isoformat()))
        except sqlite3.IntegrityError:
            print("A report is already scheduled at that time."); return
        sid = cursor.lastrowid
    SCHEDULER.add_job(scheduled_job, DateTrigger(run_date=run_at), args=[sid, name, location, lat, lon], id=f"weather-{sid}")
    print(f"Report scheduled for {run_at:%A, %d %B %Y at %I:%M %p IST}. Keep this app running.")


def restore_schedules():
    now = datetime.now(TZ)
    with database() as con:
        rows = con.execute("SELECT * FROM schedules WHERE status='scheduled'").fetchall()
    for row in rows:
        run_at = datetime.fromisoformat(row["run_at"])
        if run_at > now:
            # Scheduled jobs persist the location and coordinates. Name is prompted at runtime below.
            SCHEDULER.add_job(scheduled_job, DateTrigger(run_date=run_at), args=[row["id"], os.getenv("USER_NAME", "there"), row["location"], row["latitude"], row["longitude"]], id=f"weather-{row['id']}", replace_existing=True)
        else:
            with database() as con: con.execute("UPDATE schedules SET status='missed' WHERE id=?", (row["id"],))


def show_history():
    with database() as con:
        rows = con.execute("SELECT id,location,sent_at,status,recommendation,error FROM email_history LEFT JOIN schedules ON schedules.id=email_history.schedule_id ORDER BY email_history.id DESC LIMIT 12").fetchall()
        schedules = con.execute("SELECT id,location,run_at,status,error FROM schedules ORDER BY id DESC LIMIT 12").fetchall()
    print("\nEMAIL HISTORY")
    if not rows: print("No email has been sent yet.")
    for row in rows: print(f"#{row['id']} {row['sent_at']} | {row['location']} | {row['status']} | {row['recommendation']}")
    print("\nSCHEDULES")
    if not schedules: print("No schedules.")
    for row in schedules: print(f"#{row['id']} {row['run_at']} | {row['location']} | {row['status']} {row['error'] or ''}")


def main():
    initialize_database()
    SCHEDULER.start()
    restore_schedules()
    name = os.getenv("USER_NAME", "there").strip() or "there"
    lat, lon, location = ask_coordinates()
    print("\nWeather Agent ready. Forecast source: Open-Meteo. Email From and To: configured Gmail.")
    while True:
        print("\n[1] Forecast  [2] Send test email  [3] Schedule  [4] History/status  [5] Check Gmail login  [6] Exit")
        choice = input("Choose 1-6: ").strip()
        if choice == "1":
            try:
                forecast = get_forecast(lat, lon); display_forecast(location, forecast)
                print("Gemini check:", gemini_review(forecast))
            except Exception as exc: print(f"Forecast failed: {exc}")
        elif choice == "2":
            confirm = input("Send a test report email to your configured Gmail now? Type SEND to confirm: ").strip()
            if confirm != "SEND": print("Cancelled; no email sent."); continue
            try:
                forecast, review = send_report(name, location, lat, lon)
                print("Gmail SMTP accepted the test message. Check your inbox.")
                display_forecast(location, forecast); print("Gemini check:", review)
            except Exception as exc: print(f"Email failed; no success recorded: {exc}")
        elif choice == "3": schedule_report(name, location, lat, lon)
        elif choice == "4": show_history()
        elif choice == "5":
            ok, detail = check_gmail_login()
            print(("GMAIL LOGIN OK: " if ok else "GMAIL LOGIN FAILED: ") + detail)
        elif choice == "6":
            if SCHEDULER.get_jobs():
                print("Pending schedules exist. Exiting stops this local scheduler; keep the app open until they run.")
                if input("Exit anyway? Type YES: ").strip() != "YES": continue
            SCHEDULER.shutdown(wait=False); print("Weather Agent closed."); break
        else: print("Choose one of the listed options.")


if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: print("\nWeather Agent stopped. Pending local scheduled jobs will not run while it is closed.")
