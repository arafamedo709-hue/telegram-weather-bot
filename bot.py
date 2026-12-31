#!/usr/bin/env python3
"""Arabic Telegram weather bot using ECMWF data from Open-Meteo.

The bot token is read only from the TELEGRAM_TOKEN environment variable.
On GitHub Actions that variable comes from the TELEGRAM_TOKEN repository
secret, so the token never belongs in this file or in the repository.
"""

import datetime
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo


CAIRO = ZoneInfo("Africa/Cairo")
LOCATION_KEYBOARD = {
    "keyboard": [[{"text": "📍 ابعت موقعي", "request_location": True}]],
    "resize_keyboard": True,
    "one_time_keyboard": False,
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")


OPENER = urllib.request.build_opener(NoRedirect())


def telegram(method, payload=None, timeout=35):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_TOKEN is missing")
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}).encode() if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with OPENER.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def get_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Medo-Telegram-Weather-Bot/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())


def whole(value):
    return "—" if value is None else str(round(value))


def rain(value):
    # Keep tenths: rounding 0.4 mm to 0 would hide light rain.
    return "—" if value is None else f"{value:.1f}"


def weather_text(latitude, longitude, name):
    params = urllib.parse.urlencode(
        {
            "latitude": latitude,
            "longitude": longitude,
            "hourly": (
                "temperature_2m,cloud_cover,cloud_cover_high,"
                "cloud_cover_mid,cloud_cover_low,precipitation,"
                "wind_speed_10m"
            ),
            "forecast_days": 2,
            "timezone": "Africa/Cairo",
        }
    )
    data = get_json(f"https://api.open-meteo.com/v1/ecmwf?{params}")
    hourly = data["hourly"]
    times = hourly["time"]

    # GitHub runners use UTC, while Open-Meteo returns Cairo wall-clock
    # times here. Compare against Cairo time so the selected hour is not
    # shifted by the UTC/Cairo difference.
    current_hour = datetime.datetime.now(CAIRO).strftime("%Y-%m-%dT%H:00")
    index = next((i for i, value in enumerate(times) if value >= current_hour), 0)

    def value(key, at=index):
        return hourly[key][at]

    lines = [
        f"🌦 طقس {name} — ECMWF",
        f"🕐 {times[index].replace('T', ' ')} بتوقيت القاهرة",
        f"🌡 الحرارة: {whole(value('temperature_2m'))}°",
        f"☁️ السحب الكلية: {whole(value('cloud_cover'))}%",
        (
            f"☁️ عالية: {whole(value('cloud_cover_high'))}% | "
            f"متوسطة: {whole(value('cloud_cover_mid'))}% | "
            f"منخفضة: {whole(value('cloud_cover_low'))}%"
        ),
        f"🌧 المطر: {rain(value('precipitation'))} مم",
        f"💨 الرياح: {whole(value('wind_speed_10m'))} كم/س",
        "",
        "الساعات الجاية:",
    ]
    for at in range(index, min(index + 6, len(times))):
        lines.append(
            f"{times[at][11:16]} — {whole(value('temperature_2m', at))}° | "
            f"سحب {whole(value('cloud_cover', at))}% | "
            f"مطر {rain(value('precipitation', at))} مم"
        )
    return "\n".join(lines)


def find_city(text):
    params = urllib.parse.urlencode(
        {"name": text, "count": 5, "language": "ar", "format": "json"}
    )
    data = get_json(f"https://geocoding-api.open-meteo.com/v1/search?{params}")
    results = data.get("results") or []
    if not results:
        return None
    # Prefer an Egyptian match when an Arabic place name exists in more
    # than one country.
    return next((item for item in results if item.get("country_code") == "EG"), results[0])


def reply_for(message):
    text = (message.get("text") or "").strip()
    location = message.get("location")

    if location:
        return weather_text(
            location["latitude"],
            location["longitude"],
            "مكانك",
        ), LOCATION_KEYBOARD
    if text.startswith("/start") or text.startswith("/help"):
        return (
            "أهلًا يا ميدو 👋\n"
            "ابعت اسم مدينة زي: القاهرة أو دسوق\n"
            "أو دوس «📍 ابعت موقعي» وهقولك الطقس والسحب بالأرقام "
            "والمطر من ECMWF.",
            LOCATION_KEYBOARD,
        )
    if text:
        city = find_city(text)
        if city is None:
            return (
                "مش لاقي المدينة دي، جرّب تكتب اسمها تاني أو دوس «📍 ابعت موقعي».",
                LOCATION_KEYBOARD,
            )
        return weather_text(
            city["latitude"],
            city["longitude"],
            city.get("name", text),
        ), LOCATION_KEYBOARD
    return "ابعت اسم مدينة أو دوس «📍 ابعت موقعي».", LOCATION_KEYBOARD


def handle(message):
    chat_id = message["chat"]["id"]
    try:
        reply, keyboard = reply_for(message)
    except Exception as error:  # Keep polling alive after one bad update.
        reply = "حصلت مشكلة مؤقتة، جرّب تاني بعد شوية."
        keyboard = LOCATION_KEYBOARD
        print("handle error", type(error).__name__, flush=True)
    telegram(
        "sendMessage",
        {"chat_id": chat_id, "text": reply, "reply_markup": keyboard},
    )


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "getme":
        result = telegram("getMe", {})
        print(json.dumps(result, ensure_ascii=False))
        return

    offset = 0
    # Poll for almost the whole GitHub Actions job (about 5h45m) so the
    # bot stays awake continuously; the next queued run takes over when
    # this one ends. Telegram keeps unanswered messages, so the short
    # restart gap loses nothing.
    runtime = int(os.environ.get("BOT_RUNTIME_SECONDS", "20700"))
    end = time.time() + runtime
    print("weather bot polling", flush=True)
    while time.time() < end:
        try:
            data = telegram(
                "getUpdates",
                {"offset": offset, "timeout": 20},
                timeout=30,
            )
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                if "message" in update:
                    handle(update["message"])
        except Exception as error:
            print("poll error", type(error).__name__, flush=True)
            time.sleep(5)

    if offset:
        try:
            telegram("getUpdates", {"offset": offset, "timeout": 0}, timeout=15)
        except Exception:
            pass


if __name__ == "__main__":
    main()
