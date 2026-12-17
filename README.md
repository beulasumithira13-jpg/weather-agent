# Weather Agent — Console App

Run the whole application with one command: `python app.py`. The console app gets a forecast for your exact coordinates from the free Open-Meteo service, decides whether to take an umbrella, creates a clean high-contrast HTML report, can send it through Gmail SMTP, schedules reports in Asia/Kolkata, and records status in SQLite.

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
python app.py
```

Enter your name and latitude,longitude when prompted. For city coordinates, use your map app. Example format: `13.0827,80.2707` (Chennai example only). Open-Meteo does not require an API key.

Configure `GMAIL_ADDRESS` and a Google App Password in `.env` for SMTP. The same Gmail account is used as sender and recipient. Never use your normal Gmail password. `GEMINI_API_KEY` is optional: when configured, Gemini checks whether the written recommendation matches forecast facts. The numerical forecast rule remains authoritative and works without Gemini.

Menu options allow a forecast, a confirmed test email, one-time scheduling, history/status, a Gmail login check that does not send email, and exit. Test email sends only after typing `SEND`; application startup never sends email. Scheduled jobs persist to SQLite and resume if the app restarts before the trigger time. Keep the console process running at the trigger time. The requested default is 16 December 2026 at 3:58 PM IST; if it has passed, enter a future time instead. SQLite prevents duplicate schedules at the same time. Status `SMTP accepted` means Gmail's SMTP server accepted the message; it cannot prove inbox delivery.

Rain is expected at probability >=60% or accumulated precipitation >=2 mm; no umbrella at probability <20% and precipitation <0.2 mm; values between those rules get a cautious recommendation. It uses the next eight hourly forecast periods. The decision uses forecast data, not random assumptions.
