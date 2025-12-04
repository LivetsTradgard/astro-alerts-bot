import asyncio
import os
import sqlite3
from datetime import datetime, timedelta
from contextlib import closing

import requests  # запросы с погодных сервисов
from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from dotenv import load_dotenv
from astral import LocationInfo
from astral.sun import sun
from astral.moon import phase as moon_phase
import pytz  # часовые пояса!!!

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
DEFAULT_LAT = float(os.getenv("DEFAULT_LAT", "55.7558"))
DEFAULT_LON = float(os.getenv("DEFAULT_LON", "37.6173"))
DEFAULT_TZ = os.getenv("DEFAULT_TZ", "Europe/Moscow")

DB_PATH = "db.sqlite3"

bot = Bot(BOT_TOKEN)
dp = Dispatcher()  # хелоу, что делаем???? Прием, какая команда ООП все дела


def init_db():  # БД для хранения вводимых пользователями данных
    with closing(sqlite3.connect(DB_PATH)) as conn:
        c = conn.cursor()
        c.execute("""
        CREATE TABLE IF NOT EXISTS chats (
            chat_id INTEGER PRIMARY KEY,
            lat REAL,
            lon REAL,
            tz TEXT
        )""")
        conn.commit()


def get_chat(chat_id: int):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        c = conn.cursor()
        c.execute("SELECT lat, lon, tz FROM chats WHERE chat_id=?", (chat_id,))
        row = c.fetchone()
    if row:
        return {"lat": row[0], "lon": row[1], "tz": row[2]}
    return None


def upsert_chat(chat_id: int, lat: float, lon: float, tz: str):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        c = conn.cursor()
        c.execute("""
        INSERT INTO chats(chat_id, lat, lon, tz) VALUES(?, ?, ?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET lat=excluded.lat, lon=excluded.lon, tz=excluded.tz
        """, (chat_id, lat, lon, tz))
        conn.commit()


def moon_phase_name(day: int) -> str:
    d = day % 30
    if d < 1: return "Новолуние"
    if d < 7: return "Растущий серп"
    if d < 9: return "Первая четверть"
    if d < 14: return "Растущая Луна"
    if d < 16: return "Полнолуние"
    if d < 22: return "Убывающая Луна"
    if d < 23: return "Последняя четверть"
    return "Старая Луна"


def get_tonight_window(tz_name: str):
    tz = pytz.timezone(tz_name)
    now = datetime.now(tz)
    start = tz.localize(datetime(now.year, now.month, now.day, 20, 0, 0))
    end = start + timedelta(hours=7)
    return start, end


def fetch_open_meteo(lat: float, lon: float, tz_name: str):
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=cloudcover,precipitation_probability"
        "&timezone=auto"
    )
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    data = r.json()
    return data["hourly"]


def format_tonight(lat: float, lon: float, tz_name: str) -> str:
    city = LocationInfo(latitude=lat, longitude=lon, timezone=tz_name)
    tz = pytz.timezone(tz_name)
    today = datetime.now(tz).date()
    s = sun(city.observer, date=today, tzinfo=tz)

    sunset = s["sunset"].strftime("%H:%M")
    sunrise = s["sunrise"].strftime("%H:%M")

    mp = moon_phase(datetime.now(tz))
    mp_name = moon_phase_name(int(mp))

    start, end = get_tonight_window(tz_name)
    hourly = fetch_open_meteo(lat, lon, tz_name)
    times = [
        datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(tz)
        for t in hourly["time"]
    ]
    items = []
    for t, cc, pr in zip(times, hourly["cloudcover"], hourly["precipitation_probability"]):
        if start <= t <= end:
            items.append((t.strftime("%H:%M"), cc, pr))
    if not items:
        return "Нет данных по погоде на ночь."

    best = sorted(items, key=lambda x: (x[1], x[2]))[:3]

    lines = []
    lines.append("<b>🌌 Небо сегодня</b>")
    lines.append(f"<b>Место:</b> {lat:.4f}, {lon:.4f}  ·  <b>TZ:</b> {tz_name}")
    lines.append(f"<b>Солнце:</b> закат {sunset}, рассвет {sunrise}")
    lines.append(f"<b>Луна:</b> {mp_name} (фаза ≈ {int(mp)} дн.)")
    lines.append("")
    lines.append("☁️ <b>Облачность по часу (20:00–03:00):</b>")
    for h, cc, pr in items:
        lines.append(f"  • {h} — облака {cc}% · дождь {pr}%")
    lines.append("")
    if best:
        btxt = ", ".join([f"{h} ({cc}%/дождь {pr}%)" for h, cc, pr in best])
        lines.append(f"✅ <b>Лучшие окна:</b> {btxt}")
    return "\n".join(lines)


@dp.message(Command("start"))
async def start_cmd(message: Message):
    chat = get_chat(message.chat.id)
    if not chat:
        upsert_chat(message.chat.id, DEFAULT_LAT, DEFAULT_LON, DEFAULT_TZ)

    # === Три кнопки с командами ===
    kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="/tonight")],
            [KeyboardButton(text="/setloc"), KeyboardButton(text="/start")]
        ],
        resize_keyboard=True
    )

    await message.answer(
        "Привет! Я <b>Astro Alerts</b>.\n"
        "Команды:\n"
        "• /setloc &lt;lat&gt; &lt;lon&gt; [tz] — задать координаты и часовой пояс\n"
        "• /tonight — сводка на ночь\n\n"
        f"Ваш <b>chat_id</b>: <code>{message.chat.id}</code>",
        parse_mode="HTML",
        reply_markup=kb
    )


@dp.message(Command("setloc"))
async def setloc_cmd(message: Message):
    parts = message.text.split()
    if len(parts) < 3:
        await message.answer("Формат: /setloc &lt;lat&gt; &lt;lon&gt; [Europe/Moscow]", parse_mode="HTML")
        return
    try:
        lat = float(parts[1].replace(",", "."))
        lon = float(parts[2].replace(",", "."))
    except ValueError:
        await message.answer("Координаты должны быть числами.", parse_mode="HTML")
        return
    tz_name = parts[3] if len(parts) >= 4 else DEFAULT_TZ
    try:
        pytz.timezone(tz_name)
    except Exception:
        await message.answer("Неверный часовой пояс. Пример: Europe/Moscow", parse_mode="HTML")
        return
    upsert_chat(message.chat.id, lat, lon, tz_name)
    await message.answer(f"Локация сохранена: {lat:.4f}, {lon:.4f}, TZ={tz_name}", parse_mode="HTML")


@dp.message(Command("tonight"))
async def tonight_cmd(message: Message):
    chat = get_chat(message.chat.id)
    if not chat:
        upsert_chat(message.chat.id, DEFAULT_LAT, DEFAULT_LON, DEFAULT_TZ)
        chat = get_chat(message.chat.id)
    text = format_tonight(chat["lat"], chat["lon"], chat["tz"])
    await message.answer(text, parse_mode="HTML")


async def main():
    init_db()
    print("Astro Alerts bot is running.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
