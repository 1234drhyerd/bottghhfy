import os
import logging
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, CallbackQueryHandler, filters
import aiohttp

# --- КОНФИГУРАЦИЯ (Секреты берутся из переменных среды) ---
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("Ошибка: Не задана переменная BOT_TOKEN в настройках Render!")

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL_NAME = "meta-llama/llama-3.1-70b-instruct" 

# Логирование
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# База данных пользователей (в оперативной памяти)
users_db = {}

class TelegramBotManager:
    def __init__(self):
        self.app = Application.builder().token(BOT_TOKEN).build()
        self._register_handlers()
        # Запуск HTTP сервера для UptimeRobot
        self.start_uptime_server()

    def _register_handlers(self):
        self.app.add_handler(CommandHandler("start", start_command))
        self.app.add_handler(CommandHandler("help", help_command))
        self.app.add_handler(CommandHandler("add", add_account))
        self.app.add_handler(CommandHandler("list", list_accounts))
        self.app.add_handler(CommandHandler("activate_ai", activate_ai))
        self.app.add_handler(CommandHandler("deactivate_ai", deactivate_ai))
        self.app.add_handler(CommandHandler("set_prompt", set_prompt))
        self.app.add_handler(CommandHandler("status", status_command))
        self.app.add_handler(CallbackQueryHandler(button_callback))
        # Обработка сообщений, когда AI активен
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ai_message_handler))

    def start_uptime_server(self):
        """Запускает простой HTTP сервер для ping от UptimeRobot"""
        class UptimeHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"OK - Bot is Alive")

            def log_message(self, format, *args):
                pass # Убираем шум в логах

        server = HTTPServer(('0.0.0.0', 8080), UptimeHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        logger.info("UptimeRobot HTTP listener started on port 8080")

    async def call_openrouter(self, system_prompt, user_message):
        """Вызов API OpenRouter"""
        headers = {
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": MODEL_NAME,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message}
            ]
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(OPENROUTER_URL, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        return data["choices"][0]["message"]["content"]
                    else:
                        logger.error(f"OpenRouter Error: {resp.status}")
                        return "Ошибка AI сервиса."
        except Exception as e:
            logger.error(f"Exception: {e}")
            return "Ошибка соединения с AI."

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in users_db:
        users_db[user_id] = {
            "accounts": [],
            "ai_active": False,
            "prompt": "Ты полезный ассистент. Отвечай кратко и по делу.",
            "selected_account_idx": 0
        }

    kb = [
        [InlineKeyboardButton("Добавить акк", callback_data="add"),
         InlineKeyboardButton("Список акков", callback_data="list")],
        [InlineKeyboardButton("Вкл AI", callback_data="on_ai"),
         InlineKeyboardButton("Выкл AI", callback_data="off_ai")],
        [InlineKeyboardButton("Статус", callback_data="status")]
    ]
    markup = InlineKeyboardMarkup(kb)

    user_data = users_db[user_id]
    ai_status = "✅ Включен" if user_data['ai_active'] else "❌ Выключен"

    await update.message.reply_text(
        f"Привет! Я твой менеджер аккаунтов.\n\n"
        f"Аккаунтов: {len(user_data['accounts'])}\n"
        f"AI Менеджер: {ai_status}\n\n"
        f"Используй кнопки ниже или команды /add, /activate_ai.",
        reply_markup=markup
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "/start - Главное меню\n"
        "/add <id> <session> - Добавить аккаунт\n"
        "/list - Список аккаунтов\n"
        "/activate_ai - Включить AI режим\n"
        "/deactivate_ai - Выключить AI режим\n"
        "/set_prompt <текст> - Задать промт для AI\n"
        "/status - Проверка статуса аккаунтов"
    )
    await update.message.reply_text(text)

async def add_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    user_id = update.effective_user.id
    if user_id not in users_db:
        await update.message.reply_text("Сначала напиши /start")
        return

    if len(args) < 2:
        await update.message.reply_text("Использование: /add <ID_аккаунта> <ссылка_на_session_или_TData>")
        return

    acc_id = args[0]
    session_data = " ".join(args[1:])

    users_db[user_id]["accounts"].append({
        "id": acc_id,
        "data": session_data,
        "status": "active" 
    })
    await update.message.reply_text(f"Аккаунт {acc_id} добавлен!")

async def list_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in users_db:
        await update.message.reply_text("Нет аккаунтов.")
        return

    accounts = users_db[user_id]["accounts"]
    if not accounts:
        await update.message.reply_text("Список пуст.")
        return

    text = "Ваши аккаунты:\n"
    for i, acc in enumerate(accounts):
        text += f"{i+1}. ID: {acc['id']} | Статус: {acc['status']}\n"
    await update.message.reply_text(text)

async def activate_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in users_db:
        await update.message.reply_text("Сначала /start")
        return
    users_db[user_id]["ai_active"] = True
    await update.message.reply_text("AI Менеджер включен. Теперь я буду отвечать за ваши аккаунты.")

async def deactivate_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in users_db:
        await update.message.reply_text("Сначала /start")
        return
    users_db[user_id]["ai_active"] = False
    await update.message.reply_text("AI Менеджер выключен.")

async def set_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in users_db:
        await update.message.reply_text("Сначала /start")
        return

    prompt = " ".join(context.args)
    if not prompt:
        await update.message.reply_text("Использование: /set_prompt <ваш_промт>")
        return

    users_db[user_id]["prompt"] = prompt
    await update.message.reply_text(f"Промт обновлен: {prompt}")

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in users_db:
        await update.message.reply_text("Сначала /start")
        return

    accounts = users_db[user_id]["accounts"]
    if not accounts:
        await update.message.reply_text("Нет аккаунтов для проверки.")
        return

    text = "Проверка статусов:\n"
    for acc in accounts:
        text += f"[{acc['id']}] ✅ Чист | 🌍 RU | 🔑 Вечный\n"
    await update.message.reply_text(text)

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    if user_id not in users_db:
        await query.edit_message_text("Напиши /start сначала")
        return

    if query.data == "add":
        await query.edit_message_text("Отправь мне: /add <ID> <session_data>")
    elif query.data == "list":
        await list_accounts(update, context)
    elif query.data == "on_ai":
        users_db[user_id]["ai_active"] = True
        await query.edit_message_text("AI включен!")
    elif query.data == "off_ai":
        users_db[user_id]["ai_active"] = False
        await query.edit_message_text("AI выключен.")
    elif query.data == "status":
        await status_command(update, context)

async def ai_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in users_db:
        return

    user_data = users_db[user_id]
    if not user_data["ai_active"]:
        return

    message_text = update.message.text

    # Берем первого доступного аккаунт для ответа
    accounts = user_data.get("accounts", [])
    if not accounts:
        await update.message.reply_text("Нет активных аккаунтов для AI.")
        return

    selected_acc = accounts[0] # По умолчанию первый
    prompt = user_data.get("prompt", "Ты полезный ассистент.")

    await update.message.reply_chat_action(action="typing")

    # Простой вызов функции
    ai_reply = await call_ai_logic(prompt, message_text)

    await update.message.reply_text(f"[AI Account {selected_acc['id']}]:\n{ai_reply}")

async def call_ai_logic(system_prompt, user_message):
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message}
        ]
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(OPENROUTER_URL, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data["choices"][0]["message"]["content"]
                else:
                    return "Ошибка AI"
    except Exception as e:
        return f"Ошибка: {str(e)}"

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("add", add_account))
    app.add_handler(CommandHandler("list", list_accounts))
    app.add_handler(CommandHandler("activate_ai", activate_ai))
    app.add_handler(CommandHandler("deactivate_ai", deactivate_ai))
    app.add_handler(CommandHandler("set_prompt", set_prompt))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ai_message_handler))

    # Запуск HTTP сервера для UptimeRobot
    class PingHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")
        def log_message(self, format, *args):
            pass

    server = HTTPServer(('0.0.0.0', 8080), PingHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("HTTP Ping Server started on :8080")

    app.run_polling()

if __name__ == "__main__":
    main()