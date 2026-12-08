# language: Python, file: api/index.py, runtime: Python 3.11+ (Vercel Serverless)
import os
import json
import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError

app = FastAPI()


def clean_env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip().strip('"').strip("'")


DISCORD_PUBLIC_KEY = clean_env("DISCORD_PUBLIC_KEY")
DISCORD_BOT_TOKEN = clean_env("DISCORD_BOT_TOKEN")
DISCORD_APP_ID = clean_env("DISCORD_APP_ID")
ADMIN_IDS = [x.strip() for x in clean_env("ADMIN_IDS").split(",") if x.strip()]

UPSTASH_URL = clean_env("UPSTASH_REDIS_REST_URL")
UPSTASH_TOKEN = clean_env("UPSTASH_REDIS_REST_TOKEN")

API_BASE = "https://x-reco.xyz/v2/reseller"
IS_COMPONENTS_V2 = 32768
EPHEMERAL = 64

# ใช้ Client ตัวเดียวค้างไว้ + Cache ในหน่วยความจำ ลดเวลาตอบกลับเหลือ < 200ms
http_client = httpx.AsyncClient(timeout=6.0)
_DB_CACHE = None


def default_db() -> dict:
    return {
        "api_key": "",
        "store_name": "X-RECO AUTO STORE",
        "models": {},
        "users": {}
    }


# ==========================================
# 1. ระบบฐานข้อมูล Upstash Redis + Fast Cache
# ==========================================
async def load_data(force_refresh: bool = False) -> dict:
    global _DB_CACHE
    if _DB_CACHE is not None and not force_refresh:
        return _DB_CACHE

    if not UPSTASH_URL.startswith("http") or not UPSTASH_TOKEN:
        _DB_CACHE = default_db()
        return _DB_CACHE

    try:
        r = await http_client.get(
            f"{UPSTASH_URL}/get/xreco_store_db",
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"}
        )
        res = r.json().get("result")
        if not res:
            data = default_db()
            await save_data(data)
            return data
        _DB_CACHE = json.loads(res)
        return _DB_CACHE
    except Exception:
        return _DB_CACHE if _DB_CACHE is not None else default_db()


async def save_data(data: dict):
    global _DB_CACHE
    _DB_CACHE = data
    if not UPSTASH_URL.startswith("http") or not UPSTASH_TOKEN:
        return
    try:
        await http_client.post(
            f"{UPSTASH_URL}/set/xreco_store_db",
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            content=json.dumps(data, ensure_ascii=False)
        )
    except Exception:
        pass


def get_user_balance(data: dict, user_id: str) -> float:
    return float(data["users"].get(str(user_id), 0.0))


def update_user_balance(data: dict, user_id: str, delta: float) -> float:
    uid = str(user_id)
    new_bal = round(float(data["users"].get(uid, 0.0)) + delta, 2)
    data["users"][uid] = new_bal
    return new_bal


# ==========================================
# 2. ตัวเชื่อมต่อ API x-reco.xyz
# ==========================================
async def xreco_req(method: str, endpoint: str, api_key: str, data=None, json_body=None) -> dict:
    headers = {"X-Api-Key": api_key}
    try:
        if method == "GET":
            r = await http_client.get(f"{API_BASE}{endpoint}", headers=headers)
        elif json_body is not None:
            headers["Content-Type"] = "application/json"
            r = await http_client.post(f"{API_BASE}{endpoint}", headers=headers, json=json_body)
        else:
            r = await http_client.post(f"{API_BASE}{endpoint}", headers=headers, data=data)
        try:
            return r.json()
        except Exception:
            return {"error": r.text}
    except Exception as e:
        return {"error": f"เชื่อมต่อ x-reco ไม่สำเร็จ: {str(e)}"}


# ==========================================
# 3. โครงสร้าง UI Components V2 (ปุ่มทั้งหมดอยู่ในกรอบ Container)
# ==========================================
def build_storefront_payload(data: dict) -> dict:
    models = data.get("models", {})
    store_name = data.get("store_name", "X-RECO AUTO STORE")

    if models:
        lines = [f"🔹 **{info['custom_name']}** — `{info['sell_price']:,.2f} บาท`" for info in models.values()]
        catalog = "\n".join(lines)
        options = [
            {
                "label": info["custom_name"][:80],
                "value": str(mid),
                "description": f"ราคา {info['sell_price']:,.2f} บาท | รหัสบริการ #{mid}",
                "emoji": {"name": "🛒"}
            }
            for mid, info in list(models.items())[:25]
        ]
    else:
        catalog = "*ยังไม่มีรายการบริการในระบบ (แอดมินกดปุ่มจัดการร้านเพื่อซิงค์ API)*"
        options = [{"label": "ยังไม่มีสินค้าในระบบ (รอแอดมินซิงค์ API)", "value": "none"}]

    return {
        "flags": IS_COMPONENTS_V2,
        "components": [
            {
                "type": 17,
                "accent_color": 16729344,
                "components": [
                    {
                        "type": 10,
                        "content": (
                            f"## 🏪 {store_name}\n"
                            f"ระบบเช่าเว็บไซต์และบริการอัตโนมัติ 24 ชม. เปิดใช้งานทันทีหลังชำระเงิน\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━\n"
                            f"**📦 รายการบริการที่เปิดให้เช่า:**\n"
                            f"{catalog}\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━\n"
                            f"เลือกบริการจากเมนูด้านล่างเพื่อกรอกชื่อเว็บและรหัสผ่านแอดมิน"
                        )
                    },
                    {"type": 14, "spacing": 1},
                    {
                        "type": 1,
                        "components": [
                            {
                                "type": 3,
                                "custom_id": "store:select_product",
                                "placeholder": "🔽 เลือกแพ็กเกจเว็บไซต์ / บริการที่ต้องการเช่า...",
                                "options": options
                            }
                        ]
                    },
                    {
                        "type": 1,
                        "components": [
                            {"type": 2, "style": 2, "label": "💳 เช็คยอดเงินของฉัน", "custom_id": "store:check_balance"},
                            {"type": 2, "style": 1, "label": "🔄 รีเฟรชรายการสินค้า", "custom_id": "store:refresh"},
                            {"type": 2, "style": 4, "label": "🛠️ ตั้งค่า API / ปรับราคา (Admin)", "custom_id": "store:admin_panel"}
                        ]
                    }
                ]
            }
        ]
    }


def build_admin_payload(wallet_text: str, models: dict) -> dict:
    container_items = [
        {
            "type": 10,
            "content": (
                f"## 🛠️ แผงควบคุมหลังบ้าน (Reseller Admin)\n"
                f"{wallet_text}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"เลือกสินค้าด้านล่างเพื่อปรับชื่อหรือตั้งราคาขายบวกกำไร"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 1, "label": "🔑 ตั้งค่า API & ซิงค์สินค้า", "custom_id": "admin:set_api"},
                {"type": 2, "style": 3, "label": "💰 เติมเครดิตลูกค้า", "custom_id": "admin:add_bal"},
                {"type": 2, "style": 2, "label": "⚙️ ต่ออายุ/แก้รหัส/ระงับเว็บ", "custom_id": "admin:manage_site"}
            ]
        }
    ]

    if models:
        options = [
            {
                "label": f"[#{mid}] {info['custom_name'][:70]}",
                "value": str(mid),
                "description": f"ขาย: {info['sell_price']:,.2f}฿ | ทุน: {info['cost_price']:,.2f}฿",
                "emoji": {"name": "✏️"}
            }
            for mid, info in list(models.items())[:25]
        ]
        container_items.append({
            "type": 1,
            "components": [{
                "type": 3,
                "custom_id": "admin:edit_select",
                "placeholder": "เลือกสินค้าที่ต้องการแก้ชื่อ / ปรับราคาขาย...",
                "options": options
            }]
        })

    return {
        "flags": IS_COMPONENTS_V2 | EPHEMERAL,
        "components": [{"type": 17, "accent_color": 16753920, "components": container_items}]
    }


def build_receipt_payload(product_name: str, site_url: str, admin_user: str, admin_pass: str, duration: str, paid: float, remain: float, dm_note: str) -> dict:
    full_url = site_url if site_url.startswith("http") else f"https://{site_url}"
    return {
        "flags": IS_COMPONENTS_V2 | EPHEMERAL,
        "components": [
            {
                "type": 17,
                "accent_color": 5763719,
                "components": [
                    {
                        "type": 10,
                        "content": (
                            f"## ✅ เปิดใช้งานเว็บไซต์สำเร็จ!\n"
                            f"{dm_note}\n"
                            f"**บริการ:** {product_name} (`{duration}`)\n"
                            f"**ชำระเงิน:** `{paid:,.2f} บาท` | **คงเหลือ:** `{remain:,.2f} บาท`\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━\n"
                            f"🌐 **ลิงก์เว็บไซต์:** {full_url}\n"
                            f"👤 **Admin Username:** `{admin_user}`\n"
                            f"🔑 **Admin Password:** `{admin_pass}`\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━"
                        )
                    },
                    {"type": 14, "spacing": 1},
                    {
                        "type": 1,
                        "components": [
                            {"type": 2, "style": 5, "label": "🌐 เปิดหน้าเว็บไซต์", "url": full_url}
                        ]
                    }
                ]
            }
        ]
    }


async def send_dm_receipt(user_id: str, receipt_data: dict) -> bool:
    if not DISCORD_BOT_TOKEN:
        return False
    headers = {"Authorization": f"Bot {DISCORD_BOT_TOKEN}", "Content-Type": "application/json"}
    try:
        ch = await http_client.post("https://discord.com/api/v10/users/@me/channels", headers=headers, json={"recipient_id": user_id})
        if ch.status_code != 200:
            return False
        ch_id = ch.json()["id"]
        dm_payload = {k: v for k, v in receipt_data.items()}
        dm_payload["flags"] = IS_COMPONENTS_V2
        msg = await http_client.post(f"https://discord.com/api/v10/channels/{ch_id}/messages", headers=headers, json=dm_payload)
        return msg.status_code == 200
    except Exception:
        return False


# ==========================================
# 4. Endpoint หลักรับ HTTP POST จาก Discord
# ==========================================
@app.get("/")
async def health():
    return {
        "status": "online",
        "service": "X-RECO Discord Interactions Endpoint",
        "upstash_ok": UPSTASH_URL.startswith("http")
    }


@app.get("/register_commands")
async def register_commands():
    url = f"https://discord.com/api/v10/applications/{DISCORD_APP_ID}/commands"
    headers = {"Authorization": f"Bot {DISCORD_BOT_TOKEN}", "Content-Type": "application/json"}
    payload = [{
        "name": "setup_store",
        "description": "วางหน้าร้านเช่าเว็บอัตโนมัติ (ปุ่มทั้งหมดอยู่ในกรอบ Embed)",
        "type": 1,
        "default_member_permissions": "8"
    }]
    r = await http_client.put(url, headers=headers, json=payload)
    return {"status": r.status_code, "discord_response": r.json()}


@app.post("/interactions")
async def interactions(request: Request):
    signature = request.headers.get("X-Signature-Ed25519")
    timestamp = request.headers.get("X-Signature-Timestamp")
    raw_body = await request.body()

    if not signature or not timestamp:
        raise HTTPException(status_code=401, detail="Missing signature headers")

    try:
        verify_key = VerifyKey(bytes.fromhex(DISCORD_PUBLIC_KEY))
        verify_key.verify(timestamp.encode() + raw_body, bytes.fromhex(signature))
    except (BadSignatureError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid request signature")

    body = json.loads(raw_body)
    itype = body.get("type")

    # 1. Discord PING
    if itype == 1:
        return JSONResponse({"type": 1})

    user_obj = body.get("member", {}).get("user") or body.get("user") or {}
    user_id = str(user_obj.get("id", ""))
    user_name = user_obj.get("global_name") or user_obj.get("username") or "ลูกค้า"
    perms = int(body.get("member", {}).get("permissions", "0"))
    is_admin = (user_id in ADMIN_IDS) or ((perms & 0x8) == 0x8)

    # 2. Slash Command (/setup_store)
    if itype == 2:
        cmd_name = body["data"]["name"]
        if cmd_name == "setup_store":
            data = await load_data()
            return JSONResponse({"type": 4, "data": build_storefront_payload(data)})

    # 3. กดปุ่ม / เลือก Dropdown
    if itype == 3:
        cid = body["data"]["custom_id"]
        data = await load_data(force_refresh=(cid == "store:refresh"))

        if cid == "store:check_balance":
            bal = get_user_balance(data, user_id)
            return JSONResponse({
                "type": 4,
                "data": {
                    "flags": EPHEMERAL,
                    "content": f"💳 **กระเป๋าเงินของ {user_name}**\n• ยอดเงินคงเหลือ: **{bal:,.2f} บาท**\n• User ID ของคุณ: `{user_id}`"
                }
            })

        if cid == "store:refresh":
            return JSONResponse({"type": 7, "data": build_storefront_payload(data)})

        if cid == "store:admin_panel":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินร้านเท่านั้น"}})
            wallet_text = "🔌 **สถานะ API:** ยังไม่ได้เชื่อมต่อ"
            if data.get("api_key"):
                w = await xreco_req("GET", "/wallet", data["api_key"])
                bal = w.get("balance") or w.get("wallet") or w.get("data", {}).get("balance") or w
                wallet_text = f"🔌 **สถานะ API:** เชื่อมต่อแล้ว | 💼 **ยอดกระเป๋าตัวแทน:** `{bal}`"
            return JSONResponse({"type": 4, "data": build_admin_payload(wallet_text, data.get("models", {}))})

        if cid == "store:select_product":
            mid = body["data"]["values"][0]
            if mid == "none" or mid not in data.get("models", {}):
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ ยังไม่มีสินค้านี้ กรุณากดรีเฟรชหน้าร้าน"}})
            prod = data["models"][mid]
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": f"modal:buy:{mid}",
                    "title": f"เช่า: {prod['custom_name'][:35]}",
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "subdomain", "label": "ชื่อโดเมนย่อย (Subdomain)", "style": 1, "placeholder": "เช่น myshop", "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "admin_user", "label": "ตั้งชื่อผู้ใช้แอดมิน (Admin Username)", "style": 1, "placeholder": "เช่น admin", "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "admin_pass", "label": "ตั้งรหัสผ่านแอดมิน (Admin Password)", "style": 1, "placeholder": "รหัสผ่านเข้าหลังบ้าน", "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "duration", "label": "ระยะเวลาเช่า (เช่น 30d)", "style": 1, "value": "30d", "required": True}]}
                    ]
                }
            })

        if cid == "admin:set_api":
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": "modal:set_api",
                    "title": "ตั้งค่า API Key & ดึงสินค้า",
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "api_key", "label": "X-Api-Key จาก x-reco.xyz", "style": 1, "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "store_name", "label": "ชื่อร้านค้าบนหน้า Embed", "style": 1, "value": data.get("store_name", "X-RECO AUTO STORE"), "required": False}]}
                    ]
                }
            })

        if cid == "admin:add_bal":
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": "modal:add_bal",
                    "title": "เติมเครดิตให้ลูกค้า (Admin)",
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "target_id", "label": "Discord User ID ลูกค้า", "style": 1, "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "amount", "label": "จำนวนเงิน (บาท) [ติดลบเพื่อหัก]", "style": 1, "required": True}]}
                    ]
                }
            })

        if cid == "admin:manage_site":
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": "modal:manage_site",
                    "title": "จัดการเว็บไซต์ (ต่ออายุ / แก้รหัส / ระงับ)",
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "act", "label": "คำสั่ง (พิมพ์: renew / pass / pause)", "style": 1, "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "domain", "label": "ชื่อ Subdomain ของเว็บ", "style": 1, "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "extra", "label": "ค่าเพิ่มเติม (30d หรือ รหัสใหม่)", "style": 1, "required": False}]}
                    ]
                }
            })

        if cid == "admin:edit_select":
            mid = body["data"]["values"][0]
            info = data["models"][mid]
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": f"modal:edit:{mid}",
                    "title": f"แก้ไขสินค้า #{mid}",
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "new_name", "label": "ชื่อสินค้าที่แสดงในร้าน", "style": 1, "value": info["custom_name"], "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "new_price", "label": "ราคาขายหน้าร้าน (บาท)", "style": 1, "value": str(info["sell_price"]), "required": True}]}
                    ]
                }
            })

    # 4. ส่งฟอร์ม Modal Submit
    if itype == 5:
        mcid = body["data"]["custom_id"]
        fields = {row["components"][0]["custom_id"]: row["components"][0]["value"].strip() for row in body["data"]["components"]}
        data = await load_data()

        if mcid == "modal:set_api":
            key = fields["api_key"]
            res = await xreco_req("GET", "/models", key)
            if not res or res.get("status") == "error" or "error" in res:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"❌ ดึงข้อมูล API ไม่สำเร็จ: `{res}`"}})

            data["api_key"] = key
            if fields.get("store_name"):
                data["store_name"] = fields["store_name"]

            raw_models = res if isinstance(res, list) else res.get("models") or res.get("data") or []
            for item in raw_models:
                mid = str(item.get("id") or item.get("model_id"))
                orig_name = item.get("name") or item.get("title") or f"Model #{mid}"
                cost = float(item.get("price") or item.get("reseller_price") or 0)
                if mid not in data["models"]:
                    data["models"][mid] = {"custom_name": orig_name, "sell_price": cost, "cost_price": cost}
                else:
                    data["models"][mid]["cost_price"] = cost
            await save_data(data)
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ ซิงค์สินค้าสำเร็จ **{len(raw_models)}** รายการ! เปิดแผงแอดมินเพื่อปรับราคาขายได้เลย"}})

        if mcid.startswith("modal:edit:"):
            mid = mcid.split(":")[2]
            try:
                price_val = float(fields["new_price"])
            except ValueError:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ กรอกราคาเป็นตัวเลขเท่านั้น"}})
            data["models"][mid]["custom_name"] = fields["new_name"]
            data["models"][mid]["sell_price"] = price_val
            await save_data(data)
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ อัปเดตสินค้า #{mid} -> **{fields['new_name']}** ราคา **{price_val:,.2f} บาท**"}})

        if mcid == "modal:add_bal":
            try:
                amt = float(fields["amount"])
            except ValueError:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ จำนวนเงินไม่ถูกต้อง"}})
            new_bal = update_user_balance(data, fields["target_id"], amt)
            await save_data(data)
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ ปรับยอดเงิน <@{fields['target_id']}> จำนวน `{amt:+,.2f}` บาท | คงเหลือ **{new_bal:,.2f} บาท**"}})

        if mcid == "modal:manage_site":
            act = fields["act"].lower()
            dom = fields["domain"].lower()
            ext = fields.get("extra", "")
            if act == "renew":
                res = await xreco_req("POST", "/renew", data["api_key"], data={"domain": dom, "duration": ext or "30d"})
            elif act == "pass":
                res = await xreco_req("POST", "/site", data["api_key"], data={"domain": dom, "admin_password": ext})
            elif act == "pause":
                res = await xreco_req("POST", "/pause", data["api_key"], data={"domain": dom})
            else:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ ใช้ได้เฉพาะ renew / pass / pause"}})
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"📡 ผลลัพธ์ API:\n```json\n{json.dumps(res, ensure_ascii=False, indent=2)}\n```"}})

        if mcid.startswith("modal:buy:"):
            mid = mcid.split(":")[2]
            prod = data["models"].get(mid)
            sell_price = float(prod["sell_price"])
            user_bal = get_user_balance(data, user_id)

            if user_bal < sell_price:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"❌ **ยอดเงินไม่พอ!** ราคา `{sell_price:,.2f} บาท` (คุณมี `{user_bal:,.2f} บาท`)"}})

            update_user_balance(data, user_id, -sell_price)
            await save_data(data)

            sub = fields["subdomain"].lower()
            a_user = fields["admin_user"]
            a_pass = fields["admin_pass"]
            dur = fields["duration"]

            res = await xreco_req("POST", "/create", data["api_key"], json_body={
                "model_id": int(mid),
                "duration": dur,
                "subdomain": sub,
                "admin_username": a_user,
                "admin_password": a_pass
            })

            if not res or res.get("status") == "error" or res.get("success") is False or "error" in res:
                refund = update_user_balance(data, user_id, sell_price)
                await save_data(data)
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"❌ สร้างเว็บไม่สำเร็จ (คืนเงินแล้ว `{refund:,.2f} บาท`): `{res}`"}})

            site_url = res.get("url") or res.get("domain") or res.get("data", {}).get("url") or f"https://{sub}.x-reco.xyz"
            remain = get_user_balance(data, user_id)
            receipt = build_receipt_payload(prod["custom_name"], site_url, a_user, a_pass, dur, sell_price, remain, "📩 ส่งสำเนาเข้า DM เรียบร้อยแล้ว")
            dm_ok = await send_dm_receipt(user_id, receipt)
            if not dm_ok:
                receipt["components"][0]["components"][0]["content"] = receipt["components"][0]["components"][0]["content"].replace(
                    "📩 ส่งสำเนาเข้า DM เรียบร้อยแล้ว", "⚠️ ส่ง DM ไม่ได้ (คุณปิดรับข้อความ) กรุณาบันทึกรหัสผ่านทันที!"
                )
            return JSONResponse({"type": 4, "data": receipt})

    return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "Unknown interaction"}})
