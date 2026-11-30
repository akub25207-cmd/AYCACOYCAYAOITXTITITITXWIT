import asyncio
import logging
import os
import time
from datetime import datetime

from aiogram import Bot, Dispatcher, Router, types, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup,
    Message, CallbackQuery
)
from dotenv import load_dotenv

# ==================== НАСТРОЙКИ ====================
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
AUCTION_CHAT_ID = -1003553375055

# Кастомные эмодзи (только те, что дал ты)
E_START = "5424818078833715060"
E_GOAL = "5397782960512444700"
E_WINNERS = "5217822164362739968"
E_PRIZE = "5461151367559141950"
E_INTERCEPT = "5778605968208170641"
E_HURRY = "5461009483314517035"
E_FINISH = "5409008750893734809"
E_GIVEAWAY = "5424818078833715060"
E_CHAT = "5400250414929041085"
E_BUY = "5264713049637409446"

# Ссылки для кнопок в личке
LINK_GIVEAWAY = "https://t.me/+JEqmVBUrNWNhMTky"
LINK_CHAT = "https://t.me/+oLfPUgS9R5NlZGUy"
LINK_BUY = "https://t.me/PhysicHubFizi_Bot"

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
router = Router()
dp = Dispatcher(storage=MemoryStorage())
dp.include_router(router)

DB_FILE = "auction.db"  # не используется для горячей логики, только статистика (в памяти + файл json)

# ==================== СОСТОЯНИЕ АУКЦИОНОВ (В ПАМЯТИ) ====================
# chat_id -> dict
AUCTIONS = {}

# Статистика (в памяти, сбрасывается при рестарте — по твоему ТЗ БД не просили)
STATS = {"total": 0, "winners": []}  # winners: list of {"user_id","username","prize","date"}


def e(eid):
    return f'<tg-emoji emoji-id="{eid}">⭐</tg-emoji>'


def mention(user_id: int, username: str | None) -> str:
    if username:
        return f"@{username}"
    return f'<a href="tg://user?id={user_id}">Пользователь</a>'


# ==================== АДМИН-СОСТОЯНИЯ ====================
class AdminStates(StatesGroup):
    waiting_prize = State()
    confirming_cancel = State()


# ==================== ЛОГИКА АУКЦИОНА ====================
def format_timer(seconds: int) -> str:
    m, s = divmod(max(0, seconds), 60)
    return f"{m} мин {s:02d} сек"


async def send_start_message(chat_id: int, prize: str):
    text = (
        f'{e(E_START)}\n'
        f'Ивент начался!\n\n'
        f'Пишите любое сообщение в чат. Кто написал последним, тот лидер. '
        f'Если никто не перебьёт до конца таймера, вы победитель!\n\n'
        f'{e(E_GOAL)} Цель: продержаться 3 мин 00 сек без перебива.\n'
        f'{e(E_WINNERS)} Победителей: 1\n\n'
        f'{e(E_PRIZE)} Приз: {prize}'
    )
    msg = await bot.send_message(chat_id, text, parse_mode="HTML")
    return msg


async def send_intercept_message(chat_id: int, user_id: int, username: str | None, start_msg_id: int):
    text = (
        f'{mention(user_id, username)} перебивает и выходит на 1 место!\n\n'
        f'{e(E_INTERCEPT)}\n'
        f'До конца ивента: 3 мин 00 сек'
    )
    link = f"https://t.me/c/{str(chat_id).replace('-100', '')}/{start_msg_id}"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Что происходит?", url=link, style="primary")]
    ])
    try:
        await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)
    except Exception as ex:
        logging.error(f"intercept msg error: {ex}")


async def send_hurry_message(chat_id: int):
    text = f'Успей перебить {e(E_HURRY)}\n\nДо конца ивента 25 секунд!'
    try:
        await bot.send_message(chat_id, text, parse_mode="HTML")
    except Exception as ex:
        logging.error(f"hurry msg error: {ex}")


async def send_finish_message(chat_id: int, user_id: int, username: str | None):
    text = (
        f'{e(E_FINISH)}\n'
        f'Аукцион завершён!\n\n'
        f'Победитель:\n'
        f'{mention(user_id, username)}\n\n'
        f'Поздравляю, ты выиграл ивент!\n'
        f'Напиши админу за призом.'
    )
    try:
        await bot.send_message(chat_id, text, parse_mode="HTML")
    except Exception as ex:
        logging.error(f"finish msg error: {ex}")


async def auction_timer(chat_id: int, generation: int):
    """
    Один таймер на чат. generation — чтобы старые таймеры не мешали новым.
    """
    state = AUCTIONS.get(chat_id)
    if not state:
        return
    if state.get("generation") != generation:
        return

    # 3 минуты = 180 сек
    # 25 сек осталось -> предупреждение
    # 10 сек -> отсчёт
    total = 180
    hurry_sent = False
    countdown_msg = None
    countdown_started = False

    for remaining in range(total, -1, -1):
        await asyncio.sleep(1)

        st = AUCTIONS.get(chat_id)
        if not st or st.get("generation") != generation:
            # аукцион перебили или отменили
            return

        # 25 сек
        if remaining == 25 and not hurry_sent:
            hurry_sent = True
            await send_hurry_message(chat_id)

        # 10 сек -> отсчёт 10..0 в одном сообщении
        if remaining <= 10 and remaining >= 0:
            if not countdown_started:
                countdown_started = True
                try:
                    countdown_msg = await bot.send_message(chat_id, f"До конца ивента: {remaining} сек")
                except Exception as ex:
                    logging.error(f"countdown start error: {ex}")
            else:
                if countdown_msg:
                    try:
                        await countdown_msg.edit_text(f"До конца ивента: {remaining} сек")
                    except Exception:
                        pass

        # 0 -> финал
        if remaining == 0:
            st = AUCTIONS.get(chat_id)
            if st and st.get("generation") == generation and st.get("leader_id"):
                leader_id = st["leader_id"]
                leader_username = st.get("leader_username")
                prize = st.get("prize", "")
                await send_finish_message(chat_id, leader_id, leader_username)
                STATS["total"] += 1
                STATS["winners"].append({
                    "user_id": leader_id,
                    "username": leader_username,
                    "prize": prize,
                    "date": datetime.now().strftime("%d.%m.%Y %H:%M")
                })
            AUCTIONS.pop(chat_id, None)
            return


async def is_admin_in_chat(user_id: int) -> bool:
    """Проверка: админ/владелец чата. Кэшируем на 60 сек."""
    cache = AUCTIONS.get(AUCTION_CHAT_ID)
    now = time.time()
    admin_cache = {}
    # отдельный кэш в глобалке
    if "_admin_cache" not in AUCTIONS:
        AUCTIONS["_admin_cache"] = {}
    admin_cache = AUCTIONS["_admin_cache"]

    cached = admin_cache.get(user_id)
    if cached and now - cached[1] < 60:
        return cached[0]

    try:
        member = await bot.get_chat_member(AUCTION_CHAT_ID, user_id)
        is_admin = member.status in ("creator", "administrator")
    except Exception:
        is_admin = False

    admin_cache[user_id] = (is_admin, now)
    return is_admin


# ==================== ЛИЧКА БОТА ====================
@router.message(CommandStart())
async def cmd_start(message: Message):
    if message.chat.type != "private":
        return
    text = "Выбери, куда перейти:"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Раздача призов", url=LINK_GIVEAWAY, style="primary", icon_custom_emoji_id=E_GIVEAWAY)],
        [InlineKeyboardButton(text="Чат где проходит аукцион", url=LINK_CHAT, style="primary", icon_custom_emoji_id=E_CHAT)],
        [InlineKeyboardButton(text="Покупка n", url=LINK_BUY, style="primary", icon_custom_emoji_id=E_BUY)],
    ])
    await message.answer(text, reply_markup=kb)


# ==================== АДМИН-ПАНЕЛЬ ====================
def admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Запустить аукцион", callback_data="admin_start", style="success")],
        [InlineKeyboardButton(text="Отменить аукцион", callback_data="admin_cancel", style="danger")],
        [InlineKeyboardButton(text="Статистика", callback_data="admin_stats", style="primary")],
    ])


@router.message(Command("admin"))
async def admin_panel(message: Message):
    if message.from_user.id != OWNER_ID:
        return
    await message.answer("Админ-панель аукциона:", reply_markup=admin_kb())


@router.callback_query(F.data == "admin_start")
async def admin_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != OWNER_ID:
        return
    if AUCTION_CHAT_ID in AUCTIONS:
        await call.answer("Аукцион уже идёт.", show_alert=True)
        return
    await call.message.edit_text("Введи название приза:")
    await state.set_state(AdminStates.waiting_prize)
    await call.answer()


@router.message(AdminStates.waiting_prize)
async def admin_prize(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    prize = message.text.strip()
    if not prize:
        await message.answer("Введи название приза текстом.")
        return

    # создаём аукцион
    if AUCTION_CHAT_ID in AUCTIONS:
        AUCTIONS.pop(AUCTION_CHAT_ID, None)

    start_msg = await send_start_message(AUCTION_CHAT_ID, prize)

    gen = int(time.time() * 1000)
    AUCTIONS[AUCTION_CHAT_ID] = {
        "prize": prize,
        "leader_id": None,
        "leader_username": None,
        "start_msg_id": start_msg.message_id,
        "generation": gen,
        "active": True,
    }
    asyncio.create_task(auction_timer(AUCTION_CHAT_ID, gen))

    await message.answer(f"Аукцион запущен. Приз: {prize}")
    await state.clear()


@router.callback_query(F.data == "admin_cancel")
async def admin_cancel(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != OWNER_ID:
        return
    if AUCTION_CHAT_ID not in AUCTIONS:
        await call.answer("Нет активного аукциона.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Подтвердить отмену", callback_data="admin_cancel_yes", style="danger")],
        [InlineKeyboardButton(text="Назад", callback_data="admin_back")],
    ])
    await call.message.edit_text("Точно отменить аукцион? (в чат ничего не пишем)", reply_markup=kb)
    await call.answer()


@router.callback_query(F.data == "admin_cancel_yes")
async def admin_cancel_yes(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        return
    st = AUCTIONS.get(AUCTION_CHAT_ID)
    if st:
        st["generation"] = -1  # ломаем generation -> таймер сам выйдет
        st["active"] = False
        AUCTIONS.pop(AUCTION_CHAT_ID, None)
    await call.message.edit_text("Аукцион отменён (тихо).", reply_markup=admin_kb())
    await call.answer()


@router.callback_query(F.data == "admin_stats")
async def admin_stats(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        return
    total = STATS["total"]
    winners = STATS["winners"]
    lines = [f"Всего аукционов: {total}", "", "Победители:"]
    if not winners:
        lines.append("—")
    else:
        for w in winners[-20:]:
            username = w.get("username")
            name = f"@{username}" if username else w.get("user_id")
            lines.append(f"{w['date']} — {name} — {w['prize']}")
    await call.message.edit_text("\n".join(lines), reply_markup=admin_kb())
    await call.answer()


@router.callback_query(F.data == "admin_back")
async def admin_back(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        return
    await call.message.edit_text("Админ-панель аукциона:", reply_markup=admin_kb())
    await call.answer()


# ==================== ЛОВИМ СООБЩЕНИЯ В ЧАТЕ АУКЦИОНА ====================
@router.message(F.chat.id == AUCTION_CHAT_ID)
async def auction_message(message: Message):
    st = AUCTIONS.get(AUCTION_CHAT_ID)
    if not st or not st.get("active"):
        return

    sender = message.from_user
    if not sender or sender.is_bot:
        return

    # Анонимный админ
    if sender.id == 1087968824:  # GroupAnonymousBot
        return

    # Админов не считаем
    if await is_admin_in_chat(sender.id):
        return

    # Тот же лидер -> игнор, таймер не сбрасываем
    if st.get("leader_id") == sender.id:
        return

    # Новый лидер
    st["leader_id"] = sender.id
    st["leader_username"] = sender.username
    gen = int(time.time() * 1000)
    st["generation"] = gen

    await send_intercept_message(AUCTION_CHAT_ID, sender.id, sender.username, st["start_msg_id"])
    asyncio.create_task(auction_timer(AUCTION_CHAT_ID, gen))


# ==================== ЗАПУСК ====================
async def main():
    logging.info("Аукцион-бот запущен")
    await dp.start_polling(bot, allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    asyncio.run(main())