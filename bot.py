import os
import time
import logging
import asyncio
import sqlite3
import requests
from datetime import datetime
from telegram import Bot, Update
from telegram.ext import Application, CommandHandler, ContextTypes

# --- КОНФИГУРАЦИЯ ---
BOT_TOKEN = "9019821589:AAEfPfdYfM-xK9RheQ6fqCiCVh5lARfZi_E"
CHECK_INTERVAL = 3600  # Проверка каждый час (в секундах)
DB_PATH = "deals.db"

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# --- БАЗА ДАННЫХ ---
class Database:
    def __init__(self):
        self.init_db()
    
    def init_db(self):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("""CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT UNIQUE,
            username TEXT,
            first_name TEXT,
            is_active INTEGER DEFAULT 1
        )""")
        cursor.execute("""CREATE TABLE IF NOT EXISTS epic_games (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id TEXT UNIQUE,
            title TEXT,
            sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        cursor.execute("""CREATE TABLE IF NOT EXISTS steam_deals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id TEXT UNIQUE,
            title TEXT,
            discount_percent INTEGER,
            sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.commit()
        conn.close()
    
    def add_user(self, chat_id, username=None, first_name=None):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        try:
            cursor.execute("INSERT INTO users (chat_id, username, first_name) VALUES (?, ?, ?)",
                           (chat_id, username, first_name))
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            cursor.execute("UPDATE users SET is_active = 1 WHERE chat_id = ?", (chat_id,))
            conn.commit()
            return False
        finally:
            conn.close()
    
    def get_all_users(self):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT chat_id FROM users WHERE is_active = 1")
        users = [row[0] for row in cursor.fetchall()]
        conn.close()
        return users
    
    def is_epic_sent(self, game_id):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM epic_games WHERE game_id = ?", (game_id,))
        count = cursor.fetchone()[0]
        conn.close()
        return count > 0
    
    def save_epic(self, game_id, title):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        try:
            cursor.execute("INSERT INTO epic_games (game_id, title) VALUES (?, ?)", (game_id, title))
            conn.commit()
        except sqlite3.IntegrityError:
            pass
        finally:
            conn.close()
            
    def is_steam_sent(self, app_id):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM steam_deals WHERE app_id = ?", (app_id,))
        count = cursor.fetchone()[0]
        conn.close()
        return count > 0
    
    def save_steam(self, app_id, title, discount):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        try:
            cursor.execute("INSERT INTO steam_deals (app_id, title, discount_percent) VALUES (?, ?, ?)", 
                           (app_id, title, discount))
            conn.commit()
        except sqlite3.IntegrityError:
            pass
        finally:
            conn.close()

# --- ПРОВЕРКА EPIC GAMES ---
def get_epic_games():
    try:
        url = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
        response = requests.get(url, timeout=10)
        data = response.json()
        games = []
        elements = data.get("data", {}).get("Catalog", {}).get("searchStore", {}).get("elements", [])
        
        for el in elements:
            promos = el.get("promotions", {})
            if not promos: continue
            
            offers = promos.get("promotionalOffers", []) + promos.get("upcomingPromotionalOffers", [])
            for offer in offers:
                for p in offer.get("promotionalOffers", []):
                    start = p.get("startDate")
                    end = p.get("endDate")
                    if start and end:
                        now = datetime.utcnow()
                        s = datetime.strptime(start.split(".")[0], "%Y-%m-%dT%H:%M:%S")
                        e = datetime.strptime(end.split(".")[0], "%Y-%m-%dT%H:%M:%S")
                        if s <= now <= e:
                            games.append({
                                "id": el.get("id"),
                                "title": el.get("title"),
                                "desc": el.get("description", "")[:150],
                                "slug": el.get("productSlug"),
                                "end": end[:10]
                            })
        return games
    except Exception as e:
        logger.error(f"Epic Error: {e}")
        return []

# --- ПРОВЕРКА STEAM ---
def get_steam_deals():
    try:
        url = "https://store.steampowered.com/api/featured"
        response = requests.get(url, timeout=10)
        data = response.json()
        deals = []
        
        # Теперь берём из всех трёх секций
        all_items = (
            data.get("featured_win", []) +
            data.get("featured_mac", []) +
            data.get("featured_linux", [])
        )
        
        # Убираем дубликаты (одна игра может быть в нескольких секциях)
        seen_ids = set()
        for item in all_items:
            app_id = str(item.get("id", ""))
            if app_id in seen_ids:
                continue
            seen_ids.add(app_id)
            
            discount = item.get("discount_percent", 0)
            if discount >= 50 and item.get("discounted", False):
                deals.append({
                    "id": app_id,
                    "title": item.get("name"),
                    "old_price": item.get("original_price", 0) / 100,
                    "new_price": item.get("final_price", 0) / 100,
                    "discount": discount
                })
        
        return deals[:10]  # Ограничиваем 10 играми
    except Exception as e:
        logger.error(f"Steam Error: {e}")
        return []

# --- ОСНОВНОЙ КЛАСС БОТА ---
class DealsBot:
    def __init__(self):
        self.bot = Bot(token=BOT_TOKEN)
        self.db = Database()

    async def send_to_all(self, text):
        if not text: return
        users = self.db.get_all_users()
        for uid in users:
            try:
                await self.bot.send_message(chat_id=uid, text=text, parse_mode="Markdown")
                await asyncio.sleep(0.1)
            except: pass

        async def start_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        chat_id = str(update.effective_chat.id)
        name = update.effective_chat.first_name
        self.db.add_user(chat_id, update.effective_chat.username, name)
        
        msg = f"👋 Привет, {name}!\n\nЗдесь ты можешь узнать, какие игры на данный момент по скидке.\n\n✅ Бесплатные игры Epic Games\n💰 Скидки в Steam от 50%\n\n*Отправляю актуальные предложения...*"
        await update.message.reply_text(msg, parse_mode="Markdown")
        
        # Epic Games — показываем все текущие бесплатные игры
        epic = get_epic_games()
        if epic:
            txt = "🎮 *БЕСПЛАТНЫЕ EPIC GAMES*\n\n"
            for g in epic:
                txt += f"🔹 *{g['title']}*\n⏰ До: {g['end']}\n🔗 https://store.epicgames.com/ru/p/{g['slug']}\n\n"
                self.db.save_epic(g['id'], g['title'])
            await self.bot.send_message(chat_id=chat_id, text=txt, parse_mode="Markdown")
        else:
            await self.bot.send_message(chat_id=chat_id, text="😔 Сейчас нет бесплатных игр в Epic Games.")
            
               # Steam — показываем ВСЁ текущее
        logger.info("Начинаю проверку Steam для /start...")
        steam = get_steam_deals()
        logger.info(f"Steam вернул {len(steam)} игр")
        
        if steam:
            txt = "💰 *СКИДКИ STEAM*\n\n"
            for s in steam:
                txt += f"🔸 *{s['title']}*\n💵 {s['old_price']}₽ → {s['new_price']}₽ (-{s['discount']}%)\n🔗 https://store.steampowered.com/app/{s['id']}\n\n"
                self.db.save_steam(s['id'], s['title'], s['discount'])
            await self.bot.send_message(chat_id=chat_id, text=txt, parse_mode="Markdown")
        else:
            logger.info("Скидок нет, отправляю сообщение 'нет скидок'")
            await self.bot.send_message(chat_id=chat_id, text="😔 Сейчас нет скидок от 50% в Steam. Загляни позже!")
            
        await self.bot.send_message(chat_id=chat_id, text="✅ Готово! Теперь ждите уведомлений о новых играх.")
    async def check_loop(self):
        while True:
            logger.info("Проверка обновлений...")
            
            # Epic
            epic = get_epic_games()
            new_epic = [g for g in epic if not self.db.is_epic_sent(g['id'])]
            if new_epic:
                txt = "🎮 *НОВЫЕ БЕСПЛАТНЫЕ ИГРЫ EPIC*\n\n"
                for g in new_epic:
                    txt += f"🔹 *{g['title']}*\n⏰ До: {g['end']}\n🔗 https://store.epicgames.com/ru/p/{g['slug']}\n\n"
                    self.db.save_epic(g['id'], g['title'])
                await self.send_to_all(txt)

            # Steam
            steam = get_steam_deals()
            new_steam = [s for s in steam if not self.db.is_steam_sent(s['id'])]
            if new_steam:
                txt = "💰 *НОВЫЕ СКИДКИ STEAM*\n\n"
                for s in new_steam:
                    txt += f"🔸 *{s['title']}*\n💵 {s['old_price']}₽ → {s['new_price']}₽ (-{s['discount']}%)\n🔗 https://store.steampowered.com/app/{s['id']}\n\n"
                    self.db.save_steam(s['id'], s['title'], s['discount'])
                await self.send_to_all(txt)
                
            logger.info(f"Следующая проверка через {CHECK_INTERVAL} сек")
            await asyncio.sleep(CHECK_INTERVAL)

    def run(self):
        app = Application.builder().token(BOT_TOKEN).build()
        app.add_handler(CommandHandler("start", self.start_cmd))
        
        async def main():
            await app.initialize()
            await app.start()
            asyncio.create_task(self.check_loop())
            await app.updater.start_polling()
            try:
                while True: await asyncio.sleep(1)
            except KeyboardInterrupt:
                await app.stop()
                await app.shutdown()
                
        asyncio.run(main())

if __name__ == "__main__":
    DealsBot().run()
