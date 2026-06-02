import asyncio
import os
import sqlite3
from datetime import datetime, timedelta
from contextlib import closing
import math

import requests  # запросы к погодному API
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from dotenv import load_dotenv
from astral import LocationInfo
from astral.sun import sun
from astral.moon import phase as moon_phase
import pytz  # часовые пояса

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
DEFAULT_LAT = float(os.getenv("DEFAULT_LAT", "55.7558"))
DEFAULT_LON = float(os.getenv("DEFAULT_LON", "37.6173"))
DEFAULT_TZ = os.getenv("DEFAULT_TZ", "Europe/Moscow")

DB_PATH = "db.sqlite3"

bot = Bot(BOT_TOKEN)
dp = Dispatcher()

POPULAR_CITIES = {
    "Москва": (55.7558, 37.6173, "Europe/Moscow", 9),
    "Санкт-Петербург": (59.9375, 30.3086, "Europe/Moscow", 8),
    "Новосибирск": (55.0302, 82.9204, "Asia/Novosibirsk", 7),
    "Екатеринбург": (56.8389, 60.6057, "Asia/Yekaterinburg", 7),
    "Казань": (55.7963, 49.1088, "Europe/Moscow", 7),
    "Нижний Новгород": (56.3269, 44.0059, "Europe/Moscow", 7),
    "Ростов-на-Дону": (47.2357, 39.7015, "Europe/Moscow", 7),
    "Владивосток": (43.1155, 131.8855, "Asia/Vladivostok", 7),
}


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✨ Прогноз наблюдений на сегодня")],
            [KeyboardButton(text="📍 Выбрать город"), KeyboardButton(text="🌐 Ввести координаты")],
            [KeyboardButton(text="📡 Отправить текущую геопозицию", request_location=True)],
            [KeyboardButton(text="💡 Указать класс Бортля")],
        ],
        resize_keyboard=True
    )


def init_db():
    # бдшка
    with closing(sqlite3.connect(DB_PATH)) as conn:
        c = conn.cursor()
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                lat REAL,
                lon REAL,
                tz TEXT
            )
            """
        )
        # наличие колонки bortle
        c.execute("PRAGMA table_info(chats)")
        cols = [row[1] for row in c.fetchall()]
        if "bortle" not in cols:
            c.execute("ALTER TABLE chats ADD COLUMN bortle INTEGER")
        conn.commit()


def get_chat(chat_id: int):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        c = conn.cursor()
        c.execute("SELECT lat, lon, tz, bortle FROM chats WHERE chat_id=?", (chat_id,))
        row = c.fetchone()
    if row:
        return {"lat": row[0], "lon": row[1], "tz": row[2], "bortle": row[3]}
    return None


def upsert_chat(chat_id: int, lat: float, lon: float, tz: str, bortle: int | None = None):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        c = conn.cursor()
        c.execute(
            """
            INSERT INTO chats(chat_id, lat, lon, tz, bortle)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                lat    = excluded.lat,
                lon    = excluded.lon,
                tz     = excluded.tz,
                bortle = COALESCE(excluded.bortle, bortle)
            """,
            (chat_id, lat, lon, tz, bortle),
        )
        conn.commit()


def update_bortle(chat_id: int, bortle: int):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        c = conn.cursor()
        c.execute("UPDATE chats SET bortle=? WHERE chat_id=?", (bortle, chat_id))
        conn.commit()


def moon_phase_name(day: int) -> str:
    d = day % 30
    if d < 1:
        return "Новолуние"
    if d < 7:
        return "Растущий серп"
    if d < 9:
        return "Первая четверть"
    if d < 14:
        return "Растущая Луна"
    if d < 16:
        return "Полнолуние"
    if d < 22:
        return "Убывающая Луна"
    if d < 23:
        return "Последняя четверть"
    return "Старая Луна"


def moon_illumination_fraction(phase_days: float) -> float:
    synodic_month = 29.53
    phase = phase_days % synodic_month
    return 0.5 * (1 - math.cos(2 * math.pi * phase / synodic_month))


def moon_illumination_comment(frac: float) -> str:
    if frac < 0.25:
        return "Луна почти не мешает наблюдениям."
    elif frac < 0.5:
        return "Луна слегка подсвечивает небо, но слабые объекты ещё видны."
    elif frac < 0.75:
        return "Луна заметно засвечивает небо, слабые туманности и галактики теряются."
    else:
        return "Сильная засветка от Луны: лучше смотреть Луну, планеты и яркие объекты."


def bortle_comment(bortle: int) -> str:
    if bortle <= 2:
        return "очень тёмное небо (хорошо для дипскай)."
    elif bortle <= 4:
        return "сравнительно тёмное пригородное небо."
    elif bortle <= 6:
        return "городское небо с заметной засветкой."
    elif bortle <= 8:
        return "сильная городская засветка, видны в основном яркие объекты."
    else:
        return "центр крупного города: небо сильно засвечено."


def get_tonight_window(tz_name: str):
    tz = pytz.timezone(tz_name)
    now = datetime.now(tz)
    if now.hour < 5:
        now -= timedelta(days=1)
    start = tz.localize(datetime(now.year, now.month, now.day, 20, 0, 0))
    end = start + timedelta(hours=7)
    return start, end


def fetch_open_meteo(lat: float, lon: float):
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=cloudcover"
        "&timezone=auto"
    )
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    data = r.json()
    return data["hourly"]


def sky_comment(cc: int) -> str:
    if cc <= 30:
        return "отличные условия"
    elif cc <= 50:
        return "терпимые условия"
    else:
        return "плохие условия"


def format_tonight(lat: float, lon: float, tz_name: str, bortle: int | None = None) -> str:
    city = LocationInfo(latitude=lat, longitude=lon, timezone=tz_name)
    tz = pytz.timezone(tz_name)
    now = datetime.now(tz)
    if now.hour < 5:
        now -= timedelta(days=1)
    today = now.date()

    try:
        s = sun(city.observer, date=today, tzinfo=tz)
        sunset = s["sunset"].strftime("%H:%M")
        sunrise = s["sunrise"].strftime("%H:%M")
        sun_text = f"<b>Солнце:</b> закат {sunset}, рассвет {sunrise}"
    except ValueError:
        sun_text = "<b>Солнце:</b> период белых ночей или полярного дня"

    mp = moon_phase(datetime.now(tz))
    mp_name = moon_phase_name(int(mp))
    illum_frac = moon_illumination_fraction(mp)
    illum_percent = int(round(illum_frac * 100))
    illum_text = moon_illumination_comment(illum_frac)

    start, end = get_tonight_window(tz_name)
    hourly = fetch_open_meteo(lat, lon)
    times = [
        datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(tz)
        for t in hourly["time"]
    ]

    items = []
    for t, cc in zip(times, hourly["cloudcover"]):
        if start <= t <= end:
            items.append((t.strftime("%H:%M"), cc))

    if not items:
        return "Нет данных по погоде на ночь."

    lines = []
    lines.append("<b>🌌 Небо сегодня</b>")
    lines.append(f"<b>Место:</b> {lat:.4f}, {lon:.4f}  ·  <b>TZ:</b> {tz_name}")
    lines.append(sun_text)
    lines.append(
        f"🌙 <b>Луна:</b> {mp_name} (фаза ≈ {int(mp)} дн., освещённость ≈ {illum_percent}%)"
    )
    lines.append(f"   {illum_text}")

    if bortle is not None:
        lines.append(
            f"💡 <b>Засветка по Бортлю:</b> класс {bortle} — {bortle_comment(bortle)}"
        )
    else:
        lines.append(
            "💡 <b>Засветка по Бортлю:</b> класс не задан. Можно указать командой "
            "<code>/setbortle 1-9</code> или через кнопку «💡 Указать класс Бортля»."
        )

    lines.append("")
    lines.append("☁️ <b>Облачность по часу (20:00–03:00):</b>")

    for h, cc in items:
        comment = sky_comment(cc)
        if h == "00:00":
            lines.append("  ➖➖➖➖➖➖➖➖")
        lines.append(f"  • {h} — облака {cc}% ({comment})")

    lines.append("")
    clouds = [cc for _, cc in items]

    if all(cc > 50 for cc in clouds):
        lines.append("❌ <b>Сегодня понаблюдать не получится</b>: облачность выше 50% всю ночь.")
    elif any(cc <= 30 for cc in clouds):
        best_hours = [h for h, cc in items if cc <= 30]
        hours_str = ", ".join(best_hours)
        lines.append(f"✅ <b>Лучшие условия</b> в часы: {hours_str} (облачность ≤ 30%).")
    else:
        lines.append("⚠️ <b>Условия средние</b>: облачность держится между 30% и 50%.")

    return "\n".join(lines)



@dp.message(Command("start"))
async def start_cmd(message: Message):
    chat = get_chat(message.chat.id)
    if not chat:
        upsert_chat(message.chat.id, DEFAULT_LAT, DEFAULT_LON, DEFAULT_TZ)

    await message.answer(
        "Привет! Я <b>Astro Alerts</b>.\n\n"
        "Как задать локацию:\n"
        "• Нажми <b>«📍 Выбрать город»</b> — популярные города по кнопке.\n"
        "• Нажми <b>«📡 Отправить текущую геопозицию»</b> — чтобы поделиться точными координатами.\n"
        "• Или <b>«🌐 Ввести координаты»</b> — если знаешь широту и долготу.\n\n"
        "Также можно вручную:\n"
        "<code>/setloc 55.7558 37.6173 Europe/Moscow</code>\n\n"
        "Чтобы посмотреть условия для наблюдений на сегодня — жми:\n"
        "«✨ Прогноз наблюдений на сегодня».\n\n"
        "Класс засветки по Бортлю можно задать командой:\n"
        "<code>/setbortle 1-9</code>\n"
        "или через кнопку «💡 Указать класс Бортля».\n\n"
        f"Ваш <b>chat_id</b>: <code>{message.chat.id}</code>",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


# лока автомат
@dp.message(F.location)
async def handle_location(message: Message):
    lat = message.location.latitude
    lon = message.location.longitude
    
    # текущий проверка если есть
    chat = get_chat(message.chat.id)
    tz_name = chat["tz"] if chat else DEFAULT_TZ
    bortle = chat["bortle"] if chat else None
    
    upsert_chat(message.chat.id, lat, lon, tz_name, bortle=bortle)
    
    await message.answer(
        f"✅ <b>Геопозиция успешно сохранена!</b>\n"
        f"Координаты: {lat:.4f}, {lon:.4f}\n"
        f"Часовой пояс остался: <code>{tz_name}</code> (можно изменить через /setloc)\n\n"
        "Теперь прогнозы будут строиться для этой точки.",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


@dp.message(Command("setloc"))
async def setloc_cmd(message: Message):
    parts = message.text.split()

    if len(parts) < 3:
        await message.answer(
            "Формат команды:\n"
            "<code>/setloc 55.7558 37.6173 Europe/Moscow</code>\n\n"
            "Но удобнее воспользоваться кнопками:\n"
            "«📍 Выбрать город» или «🌐 Ввести координаты».",
            parse_mode="HTML"
        )
        return

    try:
        lat = float(parts[1].replace(",", "."))
        lon = float(parts[2].replace(",", "."))
    except ValueError:
        await message.answer(
            "Координаты должны быть числами.\n"
            "Пример: <code>/setloc 55.7558 37.6173 Europe/Moscow</code>",
            parse_mode="HTML"
        )
        return

    tz_name = parts[3] if len(parts) >= 4 else DEFAULT_TZ
    try:
        pytz.timezone(tz_name)
    except Exception:
        await message.answer(
            "Неверный часовой пояс. Пример: <code>Europe/Moscow</code>",
            parse_mode="HTML"
        )
        return

    upsert_chat(message.chat.id, lat, lon, tz_name)
    await message.answer(
        f"Локация сохранена: {lat:.4f}, {lon:.4f}, TZ={tz_name}\n"
        "Класс Бортля можно задать командой <code>/setbortle 1-9</code> "
        "или через кнопку «💡 Указать класс Бортля».",
        parse_mode="HTML"
    )


@dp.message(Command("setbortle"))
async def set_bortle_cmd(message: Message):
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer(
            "Формат: <code>/setbortle N</code>, где N от 1 до 9.\n"
            "Например: <code>/setbortle 7</code>",
            parse_mode="HTML"
        )
        return

    try:
        b = int(parts[1])
    except ValueError:
        await message.answer(
            "Класс Бортля должен быть числом от 1 до 9.",
            parse_mode="HTML"
        )
        return

    if not (1 <= b <= 9):
        await message.answer(
            "Класс Бортля должен быть в диапазоне 1–9.",
            parse_mode="HTML"
        )
        return

    chat = get_chat(message.chat.id)
    if not chat:
        upsert_chat(message.chat.id, DEFAULT_LAT, DEFAULT_LON, DEFAULT_TZ, bortle=b)
    else:
        update_bortle(message.chat.id, b)

    await message.answer(
        f"Класс Бортля для этого чата установлен: <b>{b}</b> — {bortle_comment(b)}",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


@dp.message(Command("tonight"))
async def tonight_cmd(message: Message):
    chat = get_chat(message.chat.id)
    if not chat:
        upsert_chat(message.chat.id, DEFAULT_LAT, DEFAULT_LON, DEFAULT_TZ)
        chat = get_chat(message.chat.id)
    text = format_tonight(chat["lat"], chat["lon"], chat["tz"], chat["bortle"])
    await message.answer(text, parse_mode="HTML")


@dp.message(F.text == "✨ Прогноз наблюдений на сегодня")
async def tonight_button(message: Message):
    await tonight_cmd(message)


@dp.message(F.text == "📍 Выбрать город")
async def choose_city_menu(message: Message):
    kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=name)] for name in POPULAR_CITIES.keys()
        ] + [[KeyboardButton(text="⬅ Назад")]],
        resize_keyboard=True
    )
    await message.answer("Выберите город из списка:", reply_markup=kb)


@dp.message(F.text.in_(list(POPULAR_CITIES.keys())))
async def choose_city(message: Message):
    name = message.text
    lat, lon, tz_name, bortle = POPULAR_CITIES[name]
    upsert_chat(message.chat.id, lat, lon, tz_name, bortle=bortle)
    await message.answer(
        f"Локация установлена: <b>{name}</b>\n"
        f"Координаты: {lat:.4f}, {lon:.4f}\n"
        f"Часовой пояс: <code>{tz_name}</code>\n"
        f"Класс Бортля: <b>{bortle}</b> — {bortle_comment(bortle)}",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


@dp.message(F.text == "💡 Указать класс Бортля")
async def bortle_menu(message: Message):
    kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=str(i)) for i in range(1, 4)],
            [KeyboardButton(text=str(i)) for i in range(4, 7)],
            [KeyboardButton(text=str(i)) for i in range(7, 10)],
            [KeyboardButton(text="⬅ Назад")],
        ],
        resize_keyboard=True
    )
    await message.answer(
        "Выберите класс Бортля (1–9):\n\n"
        "1 — идеальное тёмное небо\n"
        "9 — сильная городская засветка",
        reply_markup=kb
    )


@dp.message(F.text.in_([str(i) for i in range(1, 10)]))
async def set_bortle_from_button(message: Message):
    b = int(message.text)
    chat = get_chat(message.chat.id)
    if not chat:
        upsert_chat(message.chat.id, DEFAULT_LAT, DEFAULT_LON, DEFAULT_TZ, bortle=b)
    else:
        update_bortle(message.chat.id, b)

    await message.answer(
        f"Класс Бортля установлен: <b>{b}</b>\n{bortle_comment(b)}",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


@dp.message(F.text == "⬅ Назад")
async def go_back(message: Message):
    await start_cmd(message)


@dp.message(F.text == "🌐 Ввести координаты")
async def ask_coords(message: Message):
    await message.answer(
        "Отправьте координаты в одном сообщении.\n\n"
        "Форматы:\n"
        "• <code>55.7558 37.6173</code>\n"
        "• <code>55.7558, 37.6173</code>\n\n"
        f"Часовой пояс по умолчанию: <code>{DEFAULT_TZ}</code>\n"
        "После этого вы можете задать класс Бортля командой:\n"
        "<code>/setbortle 1-9</code>\n"
        "или через кнопку «💡 Указать класс Бортля».",
        parse_mode="HTML"
    )


def try_parse_coords(text: str):
    cleaned = text.replace(",", " ")
    parts = cleaned.split()
    if len(parts) != 2:
        return None
    try:
        lat = float(parts[0])
        lon = float(parts[1])
    except ValueError:
        return None
    return lat, lon


@dp.message()
async def free_text_handler(message: Message):
    if not message.text:
        return

    result = try_parse_coords(message.text)
    if result is None:
        return

    lat, lon = result
    tz_name = DEFAULT_TZ
    upsert_chat(message.chat.id, lat, lon, tz_name)
    await message.answer(
        f"Локация сохранена по координатам:\n"
        f"{lat:.4f}, {lon:.4f}\n"
        f"Часовой пояс: <code>{tz_name}</code>\n"
        "Класс Бортля можно задать командой <code>/setbortle 1-9</code> "
        "или через кнопку «💡 Указать класс Бортля».",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


async def main():
    init_db()
    print("Astro Alerts bot is running.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())