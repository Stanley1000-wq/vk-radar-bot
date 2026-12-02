import os
import sys
import time
import json
import sqlite3
import threading
import requests
import vk_api
from vk_api.longpoll import VkLongPoll, VkEventType
from vk_api.utils import get_random_id

sys.stdout.reconfigure(line_buffering=True)

VK_TOKEN = os.environ.get("VK_TOKEN", "").strip()
VK_USER_TOKEN = os.environ.get("VK_USER_TOKEN", "").strip()
ADMIN_VK_ID = int(os.environ.get("ADMIN_VK_ID", "0").strip() or "0")
YANDEX_API_KEY = os.environ.get("YANDEX_API_KEY", "").strip()
YANDEX_FOLDER_ID = "b1giokd1nnd3f7gfki8s"

state = {
    "is_active": False,
    "mode": "",
    "query": "",
    "step": "idle",
    "group_ids": []
}

vk_session = vk_api.VkApi(token=VK_TOKEN)
vk = vk_session.get_api()

db = sqlite3.connect("seen_vk.db", check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS seen (post_id TEXT PRIMARY KEY)")
db.commit()

def kb_main() -> str:
    return json.dumps({
        "one_time": False,
        "buttons": [
            [{"action": {"type": "text", "label": "🔍 Новый поиск"}, "color": "primary"}],
            [
                {"action": {"type": "text", "label": "💤 Усыпить бота"}, "color": "negative"},
                {"action": {"type": "text", "label": "📊 Статус"}, "color": "secondary"}
            ]
        ]
    }, ensure_ascii=False)

def kb_mode() -> str:
    return json.dumps({
        "one_time": True,
        "buttons": [
            [{"action": {"type": "text", "label": "🛒 Ищу продавцов (хочу купить)"}, "color": "positive"}],
            [{"action": {"type": "text", "label": "💰 Ищу покупателей (хочу продать)"}, "color": "primary"}],
            [{"action": {"type": "text", "label": "❌ Отмена"}, "color": "secondary"}]
        ]
    }, ensure_ascii=False)

def send_msg(user_id: int, text: str, keyboard: str | None = None):
    try:
        params = {
            "user_id": user_id,
            "message": text,
            "random_id": get_random_id(),
            "dont_parse_links": 0
        }
        if keyboard:
            params["keyboard"] = keyboard
        vk.messages.send(**params)
    except Exception as e:
        print(f"Ошибка отправки в ВК: {e}", flush=True)

def analyze_post(text: str, mode: str, query: str) -> str | None:
    role_desc = (
        "Пользователь ХОЧЕТ КУПИТЬ этот товар и ищет реального ПРОДАВЦА."
        if mode == "buy"
        else "Пользователь ХОЧЕТ ПРОДАТЬ этот товар и ищет реального ПОКУПАТЕЛЯ (кто пишет куплю, ищу, нужен)."
    )
    prompt = (
        f"Задача: {role_desc}\n"
        f"Запрос пользователя: {query}\n"
        f"Текст объявления:\n---\n{text[:1500]}\n---\n"
        "Правила:\n"
        "1. Если объявление НЕ совпадает по направлению или товар совсем другой — ответь строго одним словом: SKIP.\n"
        "2. Если объявление ТОЧНО подходит — напиши краткую выжимку (цена, город, суть в 2-3 строках) и короткий готовый шаблон первого сообщения автору. Ссылки не пиши."
    )
    url = "https://yandex.net"
    headers = {
        "Authorization": f"Api-Key {YANDEX_API_KEY}",
        "x-folder-id": YANDEX_FOLDER_ID,
        "Content-Type": "application/json"
    }
    payload = {
        "modelUri": f"gpt://{YANDEX_FOLDER_ID}/aliceai-llm-flash/latest",
        "completionOptions": {"stream": False, "temperature": 0.1, "maxTokens": "250"},
        "messages": [{"role": "user", "text": prompt}]
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=15)
        if r.status_code != 200:
            print(f"Ошибка Яндекса ({r.status_code}): {r.text}", flush=True)
            return None
        ans = r.json()["result"]["alternatives"][0]["message"]["text"].strip()
        return None if "SKIP" in ans.upper() else ans
    except Exception as e:
        print(f"Ошибка сети Яндекса: {e}", flush=True)
        return None

def find_relevant_groups(query: str) -> list[int]:
    if not VK_USER_TOKEN:
        return []
    words = query.split()
    short_q = " ".join(words[:2]) if len(words) > 2 else query
    group_ids = []
    for search_term in {query, short_q}:
        try:
            r = requests.get(
                "https://vk.com",
                params={
                    "q": search_term,
                    "count": 8,
                    "access_token": VK_USER_TOKEN,
                    "v": "5.199"
                },
                timeout=15
            ).json()
            for g in r.get("response", {}).get("items", []):
                if g.get("is_closed") == 0 and g["id"] not in group_ids:
                    group_ids.append(g["id"])
        except Exception as e:
            print(f"Ошибка groups.search: {e}", flush=True)
    print(f"Найдено открытых групп для мониторинга: {len(group_ids)}", flush=True)
    return group_ids[:10]

def get_wall_posts(group_id: int) -> list[dict]:
    try:
        r = requests.get(
            "https://vk.com",
            params={
                "owner_id": -group_id,
                "count": 10,
                "access_token": VK_USER_TOKEN,
                "v": "5.199"
            },
            timeout=15
        ).json()
        return r.get("response", {}).get("items", [])
    except Exception as e:
        print(f"Ошибка wall.get ({group_id}): {e}", flush=True)
        return []

def monitor_loop():
    while True:
        if state["is_active"] and state["query"]:
            if not state["group_ids"]:
                state["group_ids"] = find_relevant_groups(state["query"])
                if not state["group_ids"]:
                    time.sleep(30)
                    continue

            for gid in list(state["group_ids"]):
                if not state["is_active"]:
                    break
                posts = get_wall_posts(gid)
                for item in posts:
                    if not state["is_active"]:
                        break
                    owner_id = item.get("owner_id")
                    post_id = item.get("id")
                    text = item.get("text", "").strip()
                    if not owner_id or not post_id or len(text) < 12:
                        continue

                    uid = f"vk_{owner_id}_{post_id}"
                    cur = db.execute("SELECT 1 FROM seen WHERE post_id = ?", (uid,))
                    if cur.fetchone():
                        continue

                    db.execute("INSERT INTO seen (post_id) VALUES (?)", (uid,))
                    db.commit()

                    summary = analyze_post(text, state["mode"], state["query"])
                    if summary:
                        link = f"https://vk.com{owner_id}_{post_id}"
                        send_msg(ADMIN_VK_ID, f"🎯 Найдено объявление:\n\n{summary}\n\n🔗 Ссылка на объявление:\n{link}")
                    time.sleep(0.5)
                time.sleep(1)
        time.sleep(25)

threading.Thread(target=monitor_loop, daemon=True).start()

while True:
    try:
        longpoll = VkLongPoll(vk_session)
        print("Радар с поиском по сообществам запущен!", flush=True)
        for event in longpoll.listen():
            if event.type == VkEventType.MESSAGE_NEW and event.to_me:
                if event.user_id != ADMIN_VK_ID:
                    continue

                msg = event.text.strip()

                if msg in ("🔍 Новый поиск", "/hunt"):
                    state["step"] = "wait_mode"
                    send_msg(ADMIN_VK_ID, "Выберите направление поиска:", kb_mode())

                elif msg in ("💤 Усыпить бота", "/sleep"):
                    state["is_active"] = False
                    state["step"] = "idle"
                    send_msg(ADMIN_VK_ID, "💤 Бот усыплён. Расход ресурсов = 0.", kb_main())

                elif msg in ("📊 Статус", "/status"):
                    status = "🟢 АКТИВЕН" if state["is_active"] else "💤 СПИТ"
                    mode_txt = "Ищу продавцов (купить)" if state["mode"] == "buy" else ("Ищу покупателей (продать)" if state["mode"] == "sell" else "Не выбрано")
                    send_msg(ADMIN_VK_ID, f"Статус: {status}\nНаправление: {mode_txt}\nЗапрос: {state['query'] or 'Не задан'}\nГрупп в мониторинге: {len(state['group_ids'])}", kb_main())

                elif msg == "❌ Отмена":
                    state["step"] = "idle"
                    send_msg(ADMIN_VK_ID, "Настройка отменена.", kb_main())

                elif state["step"] == "wait_mode":
                    if "продавцов" in msg.lower():
                        state["mode"] = "buy"
                        state["step"] = "wait_query"
                        send_msg(ADMIN_VK_ID, "✏️ Напишите, что вы хотите КУПИТЬ (например: двигатель ВАЗ 2112):")
                    elif "покупателей" in msg.lower():
                        state["mode"] = "sell"
                        state["step"] = "wait_query"
                        send_msg(ADMIN_VK_ID, "✏️ Напишите, что вы хотите ПРОДАТЬ (например: двигатель иж планета 5):")
                    else:
                        send_msg(ADMIN_VK_ID, "Пожалуйста, выберите вариант кнопкой ниже:", kb_mode())

                elif state["step"] == "wait_query":
                    state["query"] = msg
                    state["group_ids"] = find_relevant_groups(msg)
                    state["step"] = "idle"
                    state["is_active"] = True
                    mode_txt = "продавцов" if state["mode"] == "buy" else "покупателей"
                    send_msg(ADMIN_VK_ID, f"🚀 Проснулся! Подключено сообществ по теме: {len(state['group_ids'])}.\nИщу {mode_txt} по запросу: «{msg}».", kb_main())

                else:
                    send_msg(ADMIN_VK_ID, "Управление радаром через кнопки внизу экрана 👇", kb_main())

    except Exception as e:
        print(f"Переподключение Long Poll ВК: {e}", flush=True)
        time.sleep(5)
