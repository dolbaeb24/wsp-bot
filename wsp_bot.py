"""
WSP KBTU — Асинхронный бот для авто-отметки посещаемости
=========================================================
Стек: aiogram 3.x · asyncio · Playwright (async) · Python 3.10+

Установка зависимостей:
    pip install aiogram playwright
    playwright install chromium
"""

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from playwright.async_api import async_playwright, Page, BrowserContext

# ─── Настройки ────────────────────────────────────────────────────────────────

TOKEN   = "5676054753:AAEJGzk06oyzhlKVqVBXctGIif4JiIyRg8E"
LOGIN   = "v_katkov@kbtu.kz"
PASSWORD = "O24619613o"

WSP_HOME         = "https://wsp.kbtu.kz/#!LoginView/"
WSP_REGISTRATION = "https://wsp.kbtu.kz/RegistrationOnline"

# Тексты кнопки отметки (любой из вариантов совпадёт)
ATTEND_TEXTS = ["Отметиться", "Тіркелу", "Отметить", "Attendance", "Присутствую"]

CHECK_INTERVAL_SECONDS = 20   # пауза между проверками
LOGIN_RETRY_LIMIT      = 3    # максимум попыток входа подряд

# ─── Логирование ──────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ─── FSM-состояния ────────────────────────────────────────────────────────────

class MonitorStates(StatesGroup):
    choosing_duration = State()


# ─── Глобальное хранилище задач (chat_id → asyncio.Task) ─────────────────────

active_tasks: dict[int, asyncio.Task] = {}


# ─── Playwright: вход и авто-отметка ──────────────────────────────────────────

async def login(page: Page) -> bool:
    """Войти в систему. Возвращает True при успехе."""
    try:
        await page.goto(WSP_HOME, wait_until="networkidle", timeout=60_000)

        door = page.locator('img[src*="login_24.png"]')
        if not await door.is_visible():
            log.info("Уже авторизован")
            return True

        await door.click()
        await page.wait_for_selector('input[type="text"]', state="visible", timeout=15_000)
        await page.fill('input[type="text"]', LOGIN)
        await page.fill('input[type="password"]', PASSWORD)

        remember = page.locator('text="Запомнить меня"')
        if await remember.is_visible():
            await remember.click()

        await page.click('div[role="button"]:has-text("Кіру")')
        await page.wait_for_load_state("networkidle")
        await asyncio.sleep(3)

        log.info("Вход выполнен успешно")
        return True

    except Exception as exc:
        log.error("Ошибка входа: %s", exc)
        return False


async def try_attend(page: Page) -> str:
    """
    Перейти на страницу регистрации и попытаться нажать кнопку отметки.
    Возвращает: 'attended' | 'no_button' | 'need_login' | 'error'
    """
    try:
        await page.goto(WSP_REGISTRATION, wait_until="networkidle", timeout=30_000)
        await asyncio.sleep(2)

        if "LoginView" in page.url:
            return "need_login"

        # Ищем кнопку по любому из известных текстов
        for text in ATTEND_TEXTS:
            btn = page.locator(f'text="{text}"').first
            if await btn.is_visible():
                await btn.click()
                await asyncio.sleep(2)
                log.info("Кнопка '%s' нажата!", text)
                return "attended"

        return "no_button"

    except Exception as exc:
        log.error("Ошибка при попытке отметиться: %s", exc)
        return "error"


# ─── Основной цикл мониторинга ────────────────────────────────────────────────

async def monitor_loop(bot: Bot, chat_id: int, duration_hours: int) -> None:
    deadline = datetime.now() + timedelta(hours=duration_hours)
    login_failures = 0
    attended = False

    await bot.send_message(
        chat_id,
        f"🚀 Мониторинг запущен на {duration_hours} ч.\n"
        f"Проверка каждые {CHECK_INTERVAL_SECONDS} сек. Буду отмечаться автоматически!",
    )

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)  # headless=True — нет GUI
        context: BrowserContext = await browser.new_context()
        page: Page = await context.new_page()

        # Первоначальный вход
        if not await login(page):
            await bot.send_message(chat_id, "❌ Не удалось войти в систему. Проверь логин/пароль.")
            await browser.close()
            active_tasks.pop(chat_id, None)
            return

        while datetime.now() < deadline:
            now = datetime.now().strftime("%H:%M:%S")
            result = await try_attend(page)

            if result == "attended":
                await bot.send_message(
                    chat_id,
                    f"✅ [{now}] Отметка поставлена автоматически!\n{WSP_REGISTRATION}",
                )
                attended = True
                # Не останавливаемся — преподаватель может открывать кнопку несколько раз

            elif result == "no_button":
                log.info("[%s] Кнопки нет, ждём...", now)

            elif result == "need_login":
                log.warning("[%s] Сессия истекла, перелогиниваюсь...", now)
                success = await login(page)
                if not success:
                    login_failures += 1
                    if login_failures >= LOGIN_RETRY_LIMIT:
                        await bot.send_message(
                            chat_id,
                            f"❌ [{now}] Не могу войти {LOGIN_RETRY_LIMIT} раза подряд. Останавливаюсь.",
                        )
                        break
                else:
                    login_failures = 0

            elif result == "error":
                log.warning("[%s] Произошла ошибка, пропускаю итерацию", now)

            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

        await browser.close()

    active_tasks.pop(chat_id, None)

    if attended:
        await bot.send_message(chat_id, f"⌛️ Мониторинг завершён. Отметки были поставлены.")
    else:
        await bot.send_message(chat_id, f"⌛️ Мониторинг завершён. Кнопка так и не появилась.")


# ─── Хэндлеры aiogram ─────────────────────────────────────────────────────────

router_dp = Dispatcher(storage=MemoryStorage())


@router_dp.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="1 час"), KeyboardButton(text="2 часа")],
            [KeyboardButton(text="3 часа"), KeyboardButton(text="⛔ Остановить")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    await message.answer(
        "👋 Привет! На сколько часов запустить мониторинг?\n"
        "Буду проверять каждые 20 секунд и отмечаться автоматически.",
        reply_markup=kb,
    )
    await state.set_state(MonitorStates.choosing_duration)


@router_dp.message(Command("stop"))
async def cmd_stop(message: Message, state: FSMContext) -> None:
    await _stop_monitoring(message.chat.id, message, state)


@router_dp.message(MonitorStates.choosing_duration, F.text.in_(["1 час", "2 часа", "3 часа"]))
async def choose_duration(message: Message, state: FSMContext, bot: Bot) -> None:
    chat_id = message.chat.id

    if chat_id in active_tasks and not active_tasks[chat_id].done():
        await message.answer("⚠️ Мониторинг уже запущен! Сначала останови его командой /stop.")
        return

    hours = int(message.text.split()[0])
    await state.clear()
    await message.answer(
        f"⏱ Запускаю мониторинг на {hours} ч...",
        reply_markup=ReplyKeyboardRemove(),
    )

    task = asyncio.create_task(monitor_loop(bot, chat_id, hours))
    active_tasks[chat_id] = task

    # Когда задача завершится сама — убираем из словаря
    task.add_done_callback(lambda t: active_tasks.pop(chat_id, None))


@router_dp.message(F.text == "⛔ Остановить")
async def btn_stop(message: Message, state: FSMContext) -> None:
    await _stop_monitoring(message.chat.id, message, state)


async def _stop_monitoring(chat_id: int, message: Message, state: FSMContext) -> None:
    await state.clear()
    task = active_tasks.get(chat_id)
    if task and not task.done():
        task.cancel()
        active_tasks.pop(chat_id, None)
        await message.answer("🛑 Мониторинг остановлен.", reply_markup=ReplyKeyboardRemove())
    else:
        await message.answer("ℹ️ Нет активного мониторинга.", reply_markup=ReplyKeyboardRemove())


# ─── Запуск ───────────────────────────────────────────────────────────────────

async def main() -> None:
    bot = Bot(token=TOKEN)
    log.info("Бот запущен. Ожидание команд...")
    await router_dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
