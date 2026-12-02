import os
import time
import sqlite3
import threading
import requests
import vk_api
from vk_api.longpoll import VkLongPoll, VkEventType
from vk_api.utils import get_random_id

VK_TOKEN = os.environ.get("VK_TOKEN", "")
ADMIN_VK_ID = int(os.environ.get("ADMIN_VK_ID", "0"))
YANDEX_API_KEY = os.environ.get("YANDEX_API_KEY", "")
YANDEX_FOLDER_ID = "b1giokd1nnd3f7gfki8s"

state = {"is_active": False, "goal": "Не задана"}

vk_session = vk_api.VkApi(token=VK_TOKEN)
vk = vk_session.get_api()
longpoll = VkLongPoll(vk_session)

db = sqlite3.connect("seen_vk.db", check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS seen (post_id TEXT PRIMARY KEY)")
db.commit()

def send_msg(user_id: int, text: str):
    vk.messages.send(user_id=user_id, message=text, random_id=get_random_id())

def analyze_post(text: str, goal: str, debug: bool = False) -> str | None:
    prompt = (
        f"Цель пользователя: {goal}.\n"
        f"Текст объявления:\n---\n{text}\n---\n"
        "Если объявление ТОЧНО подходит под цель (реальный покупатель или выгодная цена без спама), "
        "напиши краткую выжимку (2-3 строки) и готовый короткий шаблон ответа. "
        "Если не подходит или спам — ответь строго одним словом: SKIP."
    )
    url = "https://yandex.net"
    headers = {
        "Authorization": f"Api-Key {YANDEX_API_KEY}",
        "x-folder-id": YANDEX_FOLDER_ID,
        "Content-Type": "application/json"
    }
    payload = {
        "modelUri": f"gpt://{YANDEX_FOLDER_ID}/yandexgpt-lite/latest",
        "completionOptions": {
            "stream": False,
            "temperature": 0.1,
            "maxTokens": "250"
        },
        "messages": [
            {"role": "user", "text": prompt}
        ]
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=15)
        if r.status_code != 200:
            return f"Ошибка Яндекса ({r.status_code}): {r.text}" if debug else None
        ans = r.json()["result"]["alternatives"][0]["message"]["text"].strip()
        return None if "SKIP" in ans.upper() else ans
    except Exception as e:
        return f"Ошибка сети: {e}" if debug else None

def monitor_loop():
    while True:
        if state["is_active"]:
            pass
        time.sleep(15)

threading.Thread(target=monitor_loop, daemon=True).start()

print("Радар запущен в спящем режиме!")
for event in longpoll.listen():
    if event.type == VkEventType.MESSAGE_NEW and event.to_me:
        if event.user_id != ADMIN_VK_ID:
            continue

        msg = event.text.strip()
        if msg.lower().startswith("/hunt"):
            goal = msg[5:].strip()
            if not goal:
                send_msg(ADMIN_VK_ID, "Укажите цель после команды.\nПример: /hunt Ищу покупателей на iPhone 15")
            else:
                state["goal"] = goal
                state["is_active"] = True
                send_msg(ADMIN_VK_ID, f"🚀 Проснулся! Веду поиск по цели: {goal}")

        elif msg.lower() == "/sleep":
            state["is_active"] = False
            send_msg(ADMIN_VK_ID, "💤 Ушел в спящий режим. Расходы = 0.")

        elif msg.lower() == "/test":
            send_msg(ADMIN_VK_ID, "⏳ Проверяю связь с YandexGPT...")
            res = analyze_post(
                "Куплю срочно iPhone 15 Pro в хорошем состоянии, бюджет до 75к, писать в лс",
                "Ищу покупателей на iPhone 15",
                debug=True
            )
            send_msg(ADMIN_VK_ID, f"✅ Ответ нейросети:\n\n{res}")

        else:
            status = "🟢 АКТИВЕН" if state["is_active"] else "💤 СПИТ"
            send_msg(ADMIN_VK_ID, f"Статус: {status}\nЦель: {state['goal']}\n\nКоманды:\n/hunt [цель] — разбудить\n/sleep — усыпить\n/test — проверить нейросеть")
