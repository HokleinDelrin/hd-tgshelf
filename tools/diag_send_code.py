# -*- coding: utf-8 -*-
"""一次性诊断：连上 Telegram，报告登录态 + 真发一次验证码并打印真实返回。
不重试、不发消息。session 用副本，不动用户的 tg.session。
"""
import asyncio
import os
import shutil
import sys

from telethon import TelegramClient
from telethon.sessions import SQLiteSession

API_ID = int(os.environ.get("TG_API_ID") or 32977514)
API_HASH = os.environ["TG_API_HASH"]
PHONE = os.environ.get("DIAG_PHONE", "+8618950953951")
PROXY_URL = "socks5://127.0.0.1:7897"

SRC = r"C:\All\Software\TgShelf\state\tg.session"
WORK = r"C:\All\Software\TgShelf\_diag"
COPY = os.path.join(WORK, "diag")          # diag.session


def prep():
    os.makedirs(WORK, exist_ok=True)
    if os.path.exists(SRC):
        shutil.copy2(SRC, COPY + ".session")
    return COPY


async def main():
    sess = SQLiteSession(prep())
    client = TelegramClient(
        sess, API_ID, API_HASH,
        proxy=dict(proxy_type="socks5", addr="127.0.0.1", port=7897, rdns=True),
        connection_retries=1, timeout=20, request_retries=1,
    )
    try:
        await asyncio.wait_for(client.connect(), 40)
        print("CONNECT_OK", client.is_connected())
        auth = await client.is_user_authorized()
        print("IS_USER_AUTHORIZED", auth)
        if auth:
            me = await client.get_me()
            ph = getattr(me, "phone", None) or ""
            print("ME id=%s username=%s phone_tail=%s" % (
                me.id, me.username, ph[-4:] if ph else "(无)"))
            return
        print("SENDING_ONCE phone_tail=%s" % PHONE[-4:])
        try:
            sent = await asyncio.wait_for(
                client.send_code_request(PHONE, force_sms=(os.environ.get("FORCE_SMS","0")=="1")), 60)
            t = getattr(sent, "type", None)
            print("SENT_OK type=%s next_type=%s timeout=%s phone_code_hash_len=%s" % (
                type(t).__name__ if t is not None else "(无type)",
                type(getattr(sent, "next_type", None)).__name__,
                getattr(sent, "timeout", None),
                len(getattr(sent, "phone_code_hash", "") or "")))
        except Exception as e:  # 一次性诊断，任何异常都照实打印
            print("EXC %s.%s: %s" % (type(e).__module__, type(e).__name__, e))
            secs = getattr(e, "seconds", None)
            if secs is not None:
                print("FLOOD_WAIT_SECONDS", secs)
    finally:
        try:
            await client.disconnect()
            print("DISCONNECTED")
        except Exception as e:
            print("DISCONNECT_ERR", type(e).__name__, e)


if __name__ == "__main__":
    asyncio.run(main())
