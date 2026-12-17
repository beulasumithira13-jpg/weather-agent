"""Forecast-backed weather decision agent using the free Open-Meteo services."""
import requests


class WeatherReminderAgent:
    def __init__(self, forecast_periods=8):
        self.forecast_periods = forecast_periods

    def fetch_forecast(self, location):
        parts = location.split(",")
        if len(parts) == 2:
            try:
                lat, lon = float(parts[0].strip()), float(parts[1].strip())
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError()
                place_name = f"{lat:.4f}, {lon:.4f}"
            except ValueError as exc:
                raise RuntimeError("Enter coordinates as latitude,longitude, for example 13.0827,80.2707.") from exc
        else:
            lookup = requests.get("https://geocoding-api.open-meteo.com/v1/search",
                                 params={"name": location.strip(), "count": 1, "language": "en", "format": "json"}, timeout=15)
            if lookup.status_code != 200:
                raise RuntimeError(f"Open-Meteo location lookup failed ({lookup.status_code}).")
            matches = lookup.json().get("results") or []
            if not matches:
                raise RuntimeError(f"Could not find '{location}'. Try another city or enter latitude,longitude.")
            place = matches[0]
            lat, lon = float(place["latitude"]), float(place["longitude"])
            place_name = ", ".join(x for x in (place.get("name"), place.get("admin1"), place.get("country")) if x)

        response = requests.get("https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lon,
                    "hourly": "precipitation_probability,precipitation,weather_code,temperature_2m",
                    "forecast_days": 1, "timezone": "auto"}, timeout=15)
        if response.status_code != 200:
            raise RuntimeError(f"Open-Meteo forecast failed ({response.status_code}): {response.text}")
        hourly = response.json().get("hourly", {})
        count = min(self.forecast_periods, len(hourly.get("time", [])))
        periods = [{"pop": float(hourly.get("precipitation_probability", [0] * count)[i] or 0) / 100,
                    "rain": {"3h": float(hourly.get("precipitation", [0] * count)[i] or 0)},
                    "weather": [{"description": self._description(hourly.get("weather_code", [0] * count)[i])}],
                    "main": {"temp": hourly.get("temperature_2m", [None] * count)[i]}}
                   for i in range(count)]
        if not periods:
            raise RuntimeError("Open-Meteo returned no forecast periods.")
        return self.analyze({"city": {"name": place_name}, "list": periods}, location)

    @staticmethod
    def _description(code):
        code = int(code or 0)
        if code == 0: return "clear sky"
        if code in (1, 2, 3): return "partly cloudy"
        if code in (45, 48): return "fog"
        if code in (51, 53, 55, 56, 57): return "drizzle"
        if code in (61, 63, 65, 66, 67, 80, 81, 82): return "rain showers"
        if code in (71, 73, 75, 77, 85, 86): return "snow"
        if code in (95, 96, 99): return "thunderstorm"
        return "variable conditions"

    @staticmethod
    def analyze(payload, requested_city):
        periods = payload["list"]
        probability = max(float(p.get("pop", 0) or 0) for p in periods) * 100
        rainfall = sum(float(p.get("rain", {}).get("3h", 0) or 0) for p in periods)
        description = ", ".join(dict.fromkeys(p["weather"][0]["description"] for p in periods if p.get("weather"))) or "Forecast available"
        if probability >= 60 or rainfall >= 2:
            recommendation, message = "YES! TAKE YOUR UMBRELLA ☔", "Rain is expected today. Please take your umbrella when going outside."
        elif probability < 20 and rainfall < 0.2:
            recommendation, message = "NO UMBRELLA NEEDED ☀️", "No significant rain is expected today. You don't need to carry an umbrella."
        else:
            recommendation, message = "MAYBE! CARRY AN UMBRELLA 🌦️", "There is a chance of rain. Carrying an umbrella is recommended."
        return {"city": payload.get("city", {}).get("name") or requested_city,
                "probability": probability, "rainfall": rainfall, "description": description,
                "recommendation": recommendation, "message": message, "periods": periods,
                "temperature": periods[0].get("main", {}).get("temp")}


weather_agent = WeatherReminderAgent()
