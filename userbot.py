"""Юзербот-приёмник NFT: сидит в обычном Telegram-аккаунте (Premium не нужен), видит входящие NFT-подарки
и сообщает серверу, чтобы NFT сразу появился в профиле отправителя.

ВНИМАНИЕ: юзерботы не одобрены Telegram, аккаунт могут ограничить или заблокировать, а вместе с ним пропадут NFT.
Используйте отдельный аккаунт и не храните на нём ничего ценного, кроме принятых подарков.
Строка сессии (TG_SESSION) даёт ПОЛНЫЙ доступ к аккаунту: никогда не публикуйте её и не коммитьте в git.

Установка:  pip install telethon
Ключи api_id и api_hash: https://my.telegram.org -> API development tools.

1) Один раз получить строку сессии (на своём компьютере):
     TG_API_ID=... TG_API_HASH=... python3 userbot.py --login
   Введите номер, код из Telegram (и пароль 2FA, если есть). Скрипт напечатает длинную строку сессии.

2) Запуск (на сервере/в Railway как отдельный сервис):
     TG_API_ID=... TG_API_HASH=... TG_SESSION=<строка> SERVER_URL=https://ваш-сервер USERBOT_SECRET=<тот же, что на сервере> python3 userbot.py
"""
import asyncio, base64, json, os, sys, urllib.request

API_ID = int(os.environ.get("TG_API_ID", "0") or 0)
API_HASH = os.environ.get("TG_API_HASH", "")
SESSION = os.environ.get("TG_SESSION", "")
SERVER_URL = os.environ.get("SERVER_URL", "").rstrip("/")
SECRET = os.environ.get("USERBOT_SECRET", "")
# как часто обновлять цены (флор маркета), секунд: по умолчанию 30 минут
PRICE_INTERVAL = max(300, int(os.environ.get("PRICE_INTERVAL", "1800") or 1800))


def post_deposit(payload):
    req = urllib.request.Request(
        SERVER_URL + "/api/userbot/nft", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Userbot-Secret": SECRET})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def gift_info(action):
    """Достаёт коллекцию, номер, точную модель и файл модели NFT из service-сообщения (с запасом на разные версии Telethon).
    Возвращает (коллекция, номер, модель, gift_id, документ модели)."""
    g = getattr(action, "gift", None)
    title = getattr(g, "title", None) or getattr(g, "slug", None) or "NFT"
    num = getattr(g, "num", 0) or 0
    model, doc = "", None
    for a in (getattr(g, "attributes", None) or []):
        if type(a).__name__ == "StarGiftAttributeModel":
            model = getattr(a, "name", "") or ""
            doc = getattr(a, "document", None)
    return title, num, model, getattr(g, "gift_id", None), doc


def post_json(path, payload=None):
    req = urllib.request.Request(
        SERVER_URL + path, data=None if payload is None else json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Userbot-Secret": SECRET})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def stars_of(gift):
    """Цена лота в Stars (resell_amount может содержать и TON; берём только Stars)."""
    for a in (getattr(gift, "resell_amount", None) or []):
        if type(a).__name__ == "StarsAmount":
            return int(a.amount)
    return 0


async def floor_of(client, gift_id, model_doc_id=None):
    """Самый дешёвый лот в Stars по подарку (и по модели, если указана) + ответ с атрибутами. 0, если лотов нет."""
    from telethon.tl import functions, types
    attrs = [types.StarGiftAttributeIdModel(document_id=model_doc_id)] if model_doc_id else None
    res = await client(functions.payments.GetResaleStarGiftsRequest(
        gift_id=gift_id, offset="", limit=1, sort_by_price=True, stars_only=True, attributes=attrs))
    gifts = getattr(res, "gifts", None) or []
    return (stars_of(gifts[0]) if gifts else 0), res


async def price_cycle(client):
    """Один проход: берём у сервера список моделей, узнаём флор модели (если у неё нет лотов — флор коллекции) и отправляем цены.
    Сервер сам обновляет price у всех подарков этих моделей."""
    from telethon.tl import functions
    pairs = (await asyncio.to_thread(post_json, "/api/userbot/gifts")).get("pairs") or []
    if not pairs:
        return 0
    # коллекция → gift_id: из депозитов, а для старых подарков — по названию из каталога подарков Telegram
    by_title = {}
    try:
        cat = await client(functions.payments.GetStarGiftsRequest(hash=0))
        for g in getattr(cat, "gifts", None) or []:
            if getattr(g, "title", None):
                by_title[g.title.strip().lower()] = g.id
    except Exception as e:
        print("PRICE: каталог подарков недоступен:", repr(e), flush=True)
    cols = {}
    for p in pairs:
        gid = p.get("gift_id") or by_title.get(str(p["collection"]).strip().lower())
        if gid:
            cols.setdefault(p["collection"], {"gid": int(gid), "pairs": []})["pairs"].append(p)
    out = []
    for col, info in cols.items():
        try:
            cfloor, res = await floor_of(client, info["gid"])
            # модели коллекции из ответа: название → id документа (нужен, чтобы спросить флор именно модели)
            docs = {getattr(a, "name", ""): getattr(getattr(a, "document", None), "id", None)
                    for a in (getattr(res, "attributes", None) or []) if type(a).__name__ == "StarGiftAttributeModel"}
            for p in info["pairs"]:
                doc_id = p.get("model_doc_id") or docs.get(p["model"])
                mfloor = 0
                if doc_id:
                    await asyncio.sleep(1)
                    mfloor, _ = await floor_of(client, info["gid"], int(doc_id))
                if mfloor:
                    out.append({"collection": col, "model": p["model"], "price": mfloor, "src": "model"})
                elif cfloor:
                    out.append({"collection": col, "model": p["model"], "price": cfloor, "src": "collection"})
            await asyncio.sleep(1)
        except Exception as e:
            print("PRICE ERROR:", col, repr(e), flush=True)
            await asyncio.sleep(5)  # FloodWait и сетевые сбои: пауза и дальше
    if out:
        res = await asyncio.to_thread(post_json, "/api/userbot/prices", {"prices": out})
        print("PRICES SENT:", len(out), res, flush=True)
    return len(out)


async def price_loop(client):
    while True:
        try:
            await price_cycle(client)
        except Exception as e:
            print("PRICE LOOP ERROR:", repr(e), flush=True)
        await asyncio.sleep(PRICE_INTERVAL)


async def main():
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession

    if not (API_ID and API_HASH):
        raise SystemExit("Задайте TG_API_ID и TG_API_HASH (https://my.telegram.org)")

    if "--login" in sys.argv:
        async with TelegramClient(StringSession(), API_ID, API_HASH) as c:
            print("\nВаша строка сессии (держите в секрете):\n" + c.session.save() + "\n")
        return

    if not (SESSION and SERVER_URL and SECRET):
        raise SystemExit("Задайте TG_SESSION, SERVER_URL и USERBOT_SECRET")

    client = TelegramClient(StringSession(SESSION), API_ID, API_HASH)
    await client.start()
    me = await client.get_me()
    account = "@" + me.username if getattr(me, "username", None) else ""
    print("USERBOT OK:", account or me.id, flush=True)

    @client.on(events.NewMessage(incoming=True))
    async def on_msg(event):
        action = getattr(event.message, "action", None)
        if type(action).__name__ != "MessageActionStarGiftUnique":
            return  # не NFT-подарок
        if not event.is_private or not event.sender_id or event.sender_id == me.id:
            return
        title, num, model, gift_id, doc = gift_info(action)
        saved = getattr(action, "saved_id", None)
        payload = {
            "key": f"ub:{saved}" if saved else f"ub:{event.chat_id}:{event.message.id}",
            "user_id": event.sender_id, "name": f"{title}-{num}", "base": title, "num": num, "model": model,
            "collection_name": title, "model_name": model, "gift_id": gift_id, "model_doc_id": getattr(doc, "id", None),
            "account": account,
        }
        if doc is not None:  # анимация модели (.tgs): сервер распакует и сохранит у себя
            try:
                data = await client.download_media(doc, bytes)
                if data:
                    payload["media_b64"] = base64.b64encode(data).decode()
            except Exception as e:
                print("MEDIA ERROR:", repr(e), flush=True)
        try:
            res = await asyncio.to_thread(post_deposit, payload)
            print("DEPOSIT", event.sender_id, title, num, res, flush=True)
        except Exception as e:
            print("DEPOSIT ERROR:", repr(e), flush=True)

    asyncio.create_task(price_loop(client))  # цены всех моделей каждые PRICE_INTERVAL секунд (30 минут)
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
