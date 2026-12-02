"""飞书机器人:事件订阅回调的解密/验签 + 群消息回传 + 消息提取。

同构自 sync 项目(app/crypto_util.py + signature.py + notifier.py),但:
- 解密用 cryptography(offer 已装),不引 pycryptodome;
- token 复用现有 app/feishu.get_tenant_token(),不另起缓存。

事件订阅流程(飞书后台「事件订阅」页配回调地址 /api/feishu/event):
1. url_verification 握手:原样回 challenge(在验签之前,握手包不按事件规则签名);
2. 开了 Encrypt Key:body 是 {"encrypt": "..."} 密文,AES-256-CBC 解密;
3. 验签(X-Lark-Signature)+ token 校验,防伪造;
4. im.message.receive_v1 → 提取文本 → 指令路由 → reply_to_chat 回传。
"""
import base64
import hashlib
import json
import logging
import time

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .config import settings
from . import feishu

log = logging.getLogger("feishu_bot")

_MSG_URL_PATH = "/open-apis/im/v1/messages"
# 机器人所在群列表接口:im/v1/chats 只返回机器人已加入的群,正合"通报所有群"
_CHATS_URL_PATH = "/open-apis/im/v1/chats"


# ============ 解密 / 验签 ============

def _decrypt(encrypt_b64: str, encrypt_key: str) -> dict:
    """解密飞书事件 encrypt 字段(AES-256-CBC,key=sha256(encrypt_key))。"""
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    raw = base64.b64decode(encrypt_b64)
    iv, ciphertext = raw[:16], raw[16:]
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = decryptor.update(ciphertext) + decryptor.finalize()
    plain = plain[:-plain[-1]]  # 去 PKCS7 padding
    return json.loads(plain.decode("utf-8"))


def parse_event_secure(raw_body: str, encrypt_key: str):
    """解析请求体,返回 (明文 dict, was_encrypted)。

    was_encrypted=True 表示 body 是密文且解密成功。配了 encrypt_key 却收到明文
    是可疑请求(真实事件必是密文),入口据此拒绝。
    """
    body = json.loads(raw_body)
    if "encrypt" in body:
        if not encrypt_key:
            raise ValueError("收到加密事件但未配置 encrypt_key")
        return _decrypt(body["encrypt"], encrypt_key), True
    return body, False


def verify_signature(timestamp: str, nonce: str, encrypt_key: str,
                     raw_body: str, signature: str) -> bool:
    """校验 X-Lark-Signature = sha256(ts+nonce+key+body)。encrypt_key 空则跳过。"""
    if not encrypt_key:
        return True
    if not signature:
        return False
    s = (timestamp or "") + (nonce or "") + encrypt_key + (raw_body or "")
    return hashlib.sha256(s.encode("utf-8")).hexdigest() == signature


def verify_token(event: dict, expected_token: str) -> bool:
    """校验事件体 token(明文模式唯一防线)。expected_token 空则跳过。"""
    if not expected_token:
        return True
    token = (event.get("header", {}) or {}).get("token") or event.get("token")
    return token == expected_token


def event_type_and_body(event: dict):
    """提取 (event_type, body),兼容 v1/v2。v2 类型在 header.event_type,业务体在 event。"""
    header = event.get("header", {})
    inner = event.get("event", {})
    event_type = (header.get("event_type")
                  or (inner.get("type") if isinstance(inner, dict) else None)
                  or event.get("type"))
    body = event.get("event", event)
    return event_type, body


# ============ 消息提取 / 回传 ============

def extract_message(event_body: dict):
    """从 im.message.receive_v1 提取消息信息。非文本返回 None。

    返回 {chat_id, text, sender_ids, chat_type, mentioned_bot}:
      chat_type     群聊="group" / 单聊="p2p"。群里要求艾特机器人才回,单聊直接回。
      mentioned_bot 这条消息是否艾特了机器人(靠 mentions[].id.open_id 比对配置的机器人 open_id)。
    sender_ids 同时收 open_id/user_id,写指令鉴权时任一命中即放行(避免 id 类型不匹配)。
    """
    from .config import settings
    msg = event_body.get("message", {})
    if msg.get("message_type") != "text":
        return None
    chat_id = msg.get("chat_id", "")
    chat_type = msg.get("chat_type", "")   # group / p2p
    try:
        text = json.loads(msg.get("content", "{}")).get("text", "")
    except (ValueError, TypeError):
        text = ""
    # 去掉 @机器人 占位符(@_user_1 / @_all)
    cleaned = " ".join(w for w in text.split() if not w.startswith("@_"))
    sid = event_body.get("sender", {}).get("sender_id", {}) or {}
    sender_ids = {sid.get("open_id") or "", sid.get("user_id") or ""} - {""}
    # 判断是否【艾特了机器人本人】:mentions 是被艾特者数组,每项 id.open_id 是被艾特人的
    # open_id、name 是显示名。必须精确到机器人本人——群里 @别人(如"@宝蓝")不能触发回复。
    # 优先按机器人 open_id 精确比对;没配 open_id 时按机器人名兜底比对(name==机器人名)。
    # 两者都没配则群聊一律不回(宁可漏回也不错回:"有任意@就回"会把@别人也误当成@机器人)。
    bot_oid = (settings.feishu_bot_open_id or "").strip()
    bot_name = (settings.feishu_bot_name or "").strip()
    mentions = msg.get("mentions", []) or []
    if bot_oid:
        mentioned_bot = any((m.get("id", {}) or {}).get("open_id") == bot_oid
                            for m in mentions)
    elif bot_name:
        mentioned_bot = any((m.get("name") or "").strip() == bot_name
                            for m in mentions)
    else:
        # 未配置机器人身份:信任飞书平台已只推送【@机器人】的群消息(news 项目同款做法)。
        # 前提是在飞书开发者后台把机器人「消息接收范围」设为"仅接收@机器人的消息"(默认即此)。
        # 若后台开了"接收群里所有消息",这里会误把@别人也当成@机器人——那就必须配
        # feishu_bot_open_id 或 feishu_bot_name 走上面的精确判断。
        mentioned_bot = True
    return {"chat_id": chat_id, "text": cleaned.strip(), "sender_ids": sender_ids,
            "chat_type": chat_type, "mentioned_bot": mentioned_bot}


def reply_to_chat(chat_id: str, text: str) -> bool:
    """回复到指定群(机器人指令响应用)。用交互卡片(lark_md)发文本。"""
    if not chat_id:
        return False
    try:
        token = feishu.get_tenant_token()
    except Exception as e:
        log.error("回复取 token 失败: %s", e)
        return False
    card = {"elements": [{"tag": "div",
                          "text": {"tag": "lark_md", "content": text}}]}
    body = {"receive_id": chat_id, "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False)}
    url = settings.feishu_base_url.rstrip("/") + _MSG_URL_PATH
    try:
        r = httpx.post(url, params={"receive_id_type": "chat_id"}, json=body,
                       timeout=10, headers={"Authorization": f"Bearer {token}"})
        data = r.json()
        if data.get("code") == 0:
            return True
        log.error("发消息被拒 chat=%s: %s", chat_id, data)
        return False
    except Exception as e:
        log.error("发消息失败 chat=%s: %s", chat_id, e)
        return False


# ============ 主动通报所有群 ============

def list_bot_chats_detailed() -> list[dict]:
    """列出机器人已加入的所有群(带群名/头像)。im/v1/chats 只返回机器人「当前」
    所在的群,是实时的:退过的群不会再出现。分页拉全,失败返回已拿到的部分。

    返回 [{chat_id, name, avatar}, ...]。给前端做「勾选播报群」用——每次打开
    实时拉,退群后前端自然就不显示了(解决"退了的群还挂在配置里"的问题)。
    """
    try:
        token = feishu.get_tenant_token()
    except Exception as e:
        log.error("列群取 token 失败: %s", e)
        return []
    url = settings.feishu_base_url.rstrip("/") + _CHATS_URL_PATH
    chats: list[dict] = []
    page_token = ""
    try:
        with httpx.Client(timeout=10,
                          headers={"Authorization": f"Bearer {token}"}) as client:
            for _ in range(20):  # 上限 20 页(2000 群)兜底,防异常死循环
                params = {"page_size": 100}
                if page_token:
                    params["page_token"] = page_token
                r = client.get(url, params=params)
                data = r.json()
                if data.get("code") != 0:
                    log.error("拉群列表失败: %s", data)
                    break
                d = data.get("data", {})
                for it in d.get("items", []):
                    cid = it.get("chat_id")
                    if cid:
                        chats.append({"chat_id": cid,
                                      "name": it.get("name") or "(未命名群)",
                                      "avatar": it.get("avatar") or ""})
                page_token = d.get("page_token", "")
                if not d.get("has_more"):
                    break
    except Exception as e:
        log.error("拉群列表异常: %s", e)
    return chats


def list_bot_chats() -> list[str]:
    """列出机器人已加入的所有群 chat_id(只要 id,广播全部群时用)。"""
    return [c["chat_id"] for c in list_bot_chats_detailed()]


def send_card_to_chats(chat_ids: list[str], text: str, title: str = "",
                       template: str = "red", retries: int = 2) -> int:
    """把一张卡片发到指定的群列表,返回成功发送的群数。单群失败重试 retries 次。

    通用底座:broadcast_to_all_chats(发所有群)和定向播报(发白名单群)都调它。
    每个群独立发、独立重试,单群失败不影响其它群。
    """
    if not chat_ids:
        return 0
    try:
        token = feishu.get_tenant_token()
    except Exception as e:
        log.error("发卡片取 token 失败: %s", e)
        return 0
    card = {"elements": [{"tag": "div",
                          "text": {"tag": "lark_md", "content": text}}]}
    if title:
        card["header"] = {"title": {"tag": "plain_text", "content": title},
                          "template": template}
    url = settings.feishu_base_url.rstrip("/") + _MSG_URL_PATH
    sent = 0
    with httpx.Client(timeout=10,
                      headers={"Authorization": f"Bearer {token}"}) as client:
        for cid in chat_ids:
            body = {"receive_id": cid, "msg_type": "interactive",
                    "content": json.dumps(card, ensure_ascii=False)}
            # 有限重试:飞书接口偶发抖动,重试几次再放弃(泄密/变动通报别轻易丢)
            for attempt in range(retries + 1):
                try:
                    r = client.post(url, params={"receive_id_type": "chat_id"},
                                    json=body)
                    if r.json().get("code") == 0:
                        sent += 1
                        break
                    log.error("发卡片被拒 chat=%s (第%d次): %s", cid, attempt + 1, r.json())
                except Exception as e:
                    log.error("发卡片失败 chat=%s (第%d次): %s", cid, attempt + 1, e)
                if attempt < retries:
                    time.sleep(1.0)  # 重试前短暂退避
    return sent


def broadcast_to_all_chats(text: str, title: str = "", template: str = "red") -> int:
    """把一条消息发到机器人加入的所有群(泄密通报用)。返回成功发送的群数。

    title 非空则用带标题的卡片;逐群发+重试,单群失败不影响其它群。
    """
    return send_card_to_chats(list_bot_chats(), text, title, template)
