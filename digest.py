import os
from dotenv import load_dotenv
import requests
from main import format_tonight  # переиспользуем логику из бота

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
LAT = float(os.getenv("DEFAULT_LAT", "55.7558"))
LON = float(os.getenv("DEFAULT_LON", "37.6173"))
TZ = os.getenv("DEFAULT_TZ", "Europe/Moscow")

assert BOT_TOKEN and CHAT_ID, "Нужны BOT_TOKEN и CHAT_ID в .env"

text = format_tonight(LAT, LON, TZ)

url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
resp = requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "Markdown"}, timeout=20)
resp.raise_for_status()
print("Digest sent.")
