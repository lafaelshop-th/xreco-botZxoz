# language: Python, file: api/index.py, runtime: Python 3.11+ (Vercel Serverless)
import os
import json
import time
from datetime import datetime, timezone, timedelta
import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, HTMLResponse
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

IS_COMPONENTS_V2 = 32768
EPHEMERAL = 64
BKK_TZ = timezone(timedelta(hours=7))

http_client = httpx.AsyncClient(timeout=8.0)
_DB_CACHE = None


def now_bkk() -> str:
    return datetime.now(BKK_TZ).strftime("%d/%m/%Y %H:%M:%S")


def parse_hex_color(hex_str: str, default: int = 16729344) -> int:
    try:
        cleaned = hex_str.strip().lstrip("#")
        return int(cleaned, 16)
    except Exception:
        return default


def default_db() -> dict:
    return {
        "api_url": "https://x-reco.xyz/v2/reseller",
        "api_key": "",
        "appearance": {
            "title": "X-RECO AUTO STORE",
            "description": "ระบบเช่าเว็บไซต์และบริการอัตโนมัติ 24 ชม. เปิดใช้งานทันทีหลังชำระเงิน",
            "color": "#FF4500",
            "banner_url": "",
            "logo_url": "",
            "show_time": True,
            "dropdown_placeholder": "🔽 เลือกแพ็กเกจเว็บไซต์ / บริการที่ต้องการเช่า..."
        },
        "models": {},
        "users": {},
        "rentals": []
    }


# ==========================================
# 1. ระบบฐานข้อมูล Upstash Redis + Fast Cache
# ==========================================
async def load_data(force_refresh: bool = False) -> dict:
    global _DB_CACHE
    if _DB_CACHE is not None and not force_refresh:
        return _DB_CACHE

    base = default_db()
    if not UPSTASH_URL.startswith("http") or not UPSTASH_TOKEN:
        _DB_CACHE = base
        return _DB_CACHE

    try:
        r = await http_client.get(
            f"{UPSTASH_URL}/get/xreco_store_v2",
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"}
        )
        res = r.json().get("result")
        if not res:
            await save_data(base)
            return base
        loaded = json.loads(res)
        for k, v in base.items():
            if k not in loaded:
                loaded[k] = v
        for k, v in base["appearance"].items():
            if k not in loaded["appearance"]:
                loaded["appearance"][k] = v
        _DB_CACHE = loaded
        return _DB_CACHE
    except Exception:
        return _DB_CACHE if _DB_CACHE is not None else base


async def save_data(data: dict):
    global _DB_CACHE
    _DB_CACHE = data
    if not UPSTASH_URL.startswith("http") or not UPSTASH_TOKEN:
        return
    try:
        await http_client.post(
            f"{UPSTASH_URL}/set/xreco_store_v2",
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
# 2. ตัวเชื่อมต่อ API (รองรับการเปลี่ยน URL API + API Key)
# ==========================================
async def api_request(data: dict, method: str, endpoint: str, form_data=None, json_body=None, override_key: str = None, override_url: str = None) -> dict:
    base_url = (override_url or data.get("api_url") or "https://x-reco.xyz/v2/reseller").rstrip("/")
    api_key = override_key if override_key is not None else data.get("api_key", "")
    headers = {"X-Api-Key": api_key}

    try:
        if method == "GET":
            r = await http_client.get(f"{base_url}{endpoint}", headers=headers)
        elif json_body is not None:
            headers["Content-Type"] = "application/json"
            r = await http_client.post(f"{base_url}{endpoint}", headers=headers, json=json_body)
        else:
            r = await http_client.post(f"{base_url}{endpoint}", headers=headers, data=form_data)
        try:
            return r.json()
        except Exception:
            return {"status_code": r.status_code, "raw": r.text[:400]}
    except Exception as e:
        return {"error": f"เชื่อมต่อ API ไม่สำเร็จ: {str(e)}"}


# ==========================================
# 3. ตัวสร้าง UI Components V2 (ปุ่มทั้งหมดอยู่ใน Container 100%)
# ==========================================
def wrap_container(items: list, color_int: int = 16729344, ephemeral: bool = False) -> dict:
    flags = IS_COMPONENTS_V2 | EPHEMERAL if ephemeral else IS_COMPONENTS_V2
    return {
        "flags": flags,
        "components": [
            {
                "type": 17,
                "accent_color": color_int,
                "components": items
            }
        ]
    }


def build_storefront(data: dict) -> dict:
    app_cfg = data["appearance"]
    models = data.get("models", {})
    color_int = parse_hex_color(app_cfg.get("color", "#FF4500"))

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
        catalog = "*ยังไม่มีรายการบริการในระบบ (แอดมินใช้คำสั่ง `/api_settings` เพื่อซิงค์สินค้า)*"
        options = [{"label": "ยังไม่มีสินค้าในระบบ", "value": "none"}]

    time_footer = f"\n🕒 *อัปเดตล่าสุด: {now_bkk()} น.*" if app_cfg.get("show_time", True) else ""
    header_md = (
        f"## 🏪 {app_cfg.get('title', 'X-RECO AUTO STORE')}\n"
        f"{app_cfg.get('description', '')}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"**📦 รายการบริการที่เปิดให้เช่า:**\n"
        f"{catalog}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"เลือกบริการจากเมนูด้านล่างเพื่อกรอกชื่อเว็บและรหัสผ่านแอดมิน{time_footer}"
    )

    items = []
    logo_url = app_cfg.get("logo_url", "").strip()
    if logo_url.startswith("http"):
        items.append({
            "type": 9,
            "components": [{"type": 10, "content": header_md}],
            "accessory": {"type": 11, "media": {"url": logo_url}}
        })
    else:
        items.append({"type": 10, "content": header_md})

    banner_url = app_cfg.get("banner_url", "").strip()
    if banner_url.startswith("http"):
        items.append({
            "type": 12,
            "items": [{"media": {"url": banner_url}}]
        })

    items.append({"type": 14, "spacing": 1})
    items.append({
        "type": 1,
        "components": [{
            "type": 3,
            "custom_id": "store:select_product",
            "placeholder": app_cfg.get("dropdown_placeholder", "🔽 เลือกแพ็กเกจเว็บไซต์...")[:100],
            "options": options
        }]
    })
    items.append({
        "type": 1,
        "components": [
            {"type": 2, "style": 2, "label": "💳 เช็คยอดเงิน", "custom_id": "store:check_balance"},
            {"type": 2, "style": 2, "label": "🌐 เว็บของฉัน", "custom_id": "store:my_sites"},
            {"type": 2, "style": 1, "label": "🔄 รีเฟรช", "custom_id": "store:refresh"}
        ]
    })

    return wrap_container(items, color_int=color_int, ephemeral=False)


def build_appearance_panel(data: dict) -> dict:
    cfg = data["appearance"]
    status_time = "เปิดแสดงเวลา ✅" if cfg.get("show_time") else "ปิดแสดงเวลา ❌"
    items = [
        {
            "type": 10,
            "content": (
                f"## 🎨 ตั้งค่าหน้าตาบอท & หน้าร้าน (`/bot_appearance`)\n"
                f"• **หัวข้อ (Title):** `{cfg.get('title')}`\n"
                f"• **คำอธิบาย:** `{cfg.get('description')[:60]}`\n"
                f"• **สีกรอบ (Hex):** `{cfg.get('color')}`\n"
                f"• **โลโก้ (Logo):** `{cfg.get('logo_url') or 'ยังไม่ตั้งค่า'}`\n"
                f"• **แบนเนอร์ (Banner):** `{cfg.get('banner_url') or 'ยังไม่ตั้งค่า'}`\n"
                f"• **สถานะเวลา:** `{status_time}`\n"
                f"• **ชื่อช่องดรอปดาวน์:** `{cfg.get('dropdown_placeholder')}`"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [{
                "type": 3,
                "custom_id": "cfg:select_field",
                "placeholder": "🔽 เลือกส่วนที่ต้องการแก้ไข...",
                "options": [
                    {"label": "✏️ แก้ไขหัวข้อ (Title)", "value": "title", "description": "เปลี่ยนชื่อหัวข้อด้านบนสุดของร้าน"},
                    {"label": "📝 แก้ไขคำอธิบาย (Description)", "value": "description", "description": "เปลี่ยนข้อความรายละเอียดใต้หัวข้อ"},
                    {"label": "🎨 แก้ไขสีกรอบ (Accent Color)", "value": "color", "description": "ใส่รหัสสี Hex เช่น #FF4500 หรือ #00FF88"},
                    {"label": "🖼️ แก้ไขรูปแบนเนอร์ (Banner URL)", "value": "banner_url", "description": "ใส่ลิงก์รูปภาพแบนเนอร์ใหญ่ด้านล่าง"},
                    {"label": "🛡️ แก้ไขรูปโลโก้ (Logo URL)", "value": "logo_url", "description": "ใส่ลิงก์รูปโลโก้มุมขวาบน"},
                    {"label": "🕒 เปิด / ปิด การแสดงเวลา", "value": "toggle_time", "description": "สลับเปิดหรือปิดตัวบอกเวลาอัปเดตล่าสุด"},
                    {"label": "🔽 เปลี่ยนชื่อช่องดรอปดาวน์", "value": "dropdown_placeholder", "description": "เปลี่ยนข้อความในช่องเลือกสินค้า"}
                ]
            }]
        }
    ]
    return wrap_container(items, color_int=3447003, ephemeral=True)


def build_api_panel(data: dict, wallet_str: str = "กดซิงค์หรือเช็คยอดเพื่อดู") -> dict:
    masked_key = f"{data['api_key'][:6]}...{data['api_key'][-4:]}" if len(data.get("api_key", "")) > 10 else ("ตั้งค่าแล้ว" if data.get("api_key") else "ยังไม่ใส่ API Key")
    items = [
        {
            "type": 10,
            "content": (
                f"## 🔌 หมวดหมู่จัดการ API (`/api_settings`)\n"
                f"• **URL API:** `{data.get('api_url')}`\n"
                f"• **API Key:** `{masked_key}`\n"
                f"• **กระเป๋าตัวแทน:** `{wallet_str}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"เลือกเมนูจากดรอปดาวน์ด้านล่างเพื่อตั้งค่า API หรือเรียกใช้คำสั่ง API"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [{
                "type": 3,
                "custom_id": "api:select_action",
                "placeholder": "🔽 เลือกคำสั่งจัดการ API...",
                "options": [
                    {"label": "🔑 แก้ไข API Key & URL API", "value": "edit_api", "description": "ใส่ X-Api-Key พร้อม URL ปลายทางของระบบเช่า"},
                    {"label": "🔄 ดึง/ซิงค์รายการโมเดลทั้งหมดจาก API", "value": "sync_models", "description": "เรียก GET /models เพื่อดึงสินค้าล่าสุดเข้าร้าน"},
                    {"label": "💸 ย้ายเงินกระเป๋าตัวแทน (Wallet In/Out)", "value": "wallet_transfer", "description": "เรียก POST /wallet ย้ายเงินเข้า-ออกกระเป๋าตัวแทน"},
                    {"label": "🎟️ สร้างคีย์ไปขายต่อ (Generate Keys)", "value": "create_keys", "description": "เรียก POST /keys สร้างคีย์ตาม model_id และจำนวน"},
                    {"label": "💰 เติมเครดิตให้ลูกค้าในร้าน", "value": "add_user_bal", "description": "เพิ่มหรือลดยอดเงินในกระเป๋าของลูกค้า Discord"}
                ]
            }]
        }
    ]
    return wrap_container(items, color_int=15105570, ephemeral=True)


def build_websites_panel(data: dict, api_sites_note: str = "") -> dict:
    rentals = data.get("rentals", [])
    if rentals:
        lines = [
            f"🌐 **{r['subdomain']}** (`{r['model_name']}`) — ผู้เช่า: <@{r['user_id']}> | สถานะ: `{r.get('status', 'active')}`"
            for r in rentals[-15:]
        ]
        list_text = "\n".join(lines)
        options = [
            {
                "label": f"{r['subdomain']} ({r['model_name'][:40]})",
                "value": r["subdomain"],
                "description": f"ผู้เช่า: {r['user_name'][:30]} | สถานะ: {r.get('status', 'active')}"
            }
            for r in rentals[-25:]
        ]
    else:
        list_text = "*ยังไม่มีรายการเว็บไซต์ที่เช่าผ่านระบบ*"
        options = [{"label": "จัดการเว็บด้วยตนเอง (กรอก Subdomain เอง)", "value": "manual"}]

    if options[0]["value"] != "manual":
        options.append({"label": "⌨️ พิมพ์ชื่อ Subdomain อื่นด้วยตนเอง", "value": "manual", "description": "จัดการเว็บที่ไม่ได้อยู่ในรายการด้านบน"})

    items = [
        {
            "type": 10,
            "content": (
                f"## 🌐 จัดการเว็บไซต์ทั้งหมดของลูกค้า (`/manage_websites`)\n"
                f"{api_sites_note}"
                f"{list_text}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"เลือกเว็บไซต์จากดรอปดาวน์เพื่อ **ต่ออายุ (renew) / เปลี่ยนรหัสแอดมิน (site) / ระงับเว็บ (pause)**"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [{
                "type": 3,
                "custom_id": "site:select_domain",
                "placeholder": "🔽 เลือกเว็บไซต์ที่ต้องการแก้ไขหรือจัดการ...",
                "options": options
            }]
        }
    ]
    return wrap_container(items, color_int=10181046, ephemeral=True)


def build_members_panel(data: dict) -> dict:
    rentals = data.get("rentals", [])
    if rentals:
        lines = [
            f"👤 <@{r['user_id']}> (`{r['user_name']}`) $\rightarrow$ เช่า **{r['model_name']}** (`{r['subdomain']}`) | `{r['duration']}` | `{r['price']:,.2f}฿`"
            for r in rentals[-20:]
        ]
        member_text = "\n".join(lines)
        seen = {}
        for r in rentals:
            seen[r["user_id"]] = r["user_name"]
        options = [
            {
                "label": f"{uname[:50]} (ID: {uid})",
                "value": uid,
                "description": f"ยอดเงินคงเหลือ: {get_user_balance(data, uid):,.2f} บาท"
            }
            for uid, uname in list(seen.items())[:25]
        ]
    else:
        member_text = "*ยังไม่มีสมาชิกเช่าบริการในขณะนี้*"
        options = [{"label": "ยังไม่มีข้อมูลสมาชิก", "value": "none"}]

    items = [
        {
            "type": 10,
            "content": (
                f"## 👥 รายชื่อสมาชิกในการเช่า (`/rental_members`)\n"
                f"รวมรายการเช่าทั้งหมด **{len(rentals)}** รายการ:\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{member_text}"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [{
                "type": 3,
                "custom_id": "member:inspect",
                "placeholder": "🔽 เลือกสมาชิกเพื่อดูประวัติเช่าทั้งหมดและรหัสเว็บ...",
                "options": options
            }]
        }
    ]
    return wrap_container(items, color_int=3066993, ephemeral=True)


def build_bot_status_panel(data: dict, api_ping_ms: float, db_ping_ms: float, wallet_info: str, reset_count: int = 0) -> dict:
    items = [
        {
            "type": 10,
            "content": (
                f"## 📡 ข้อมูลบอท & สถานะระบบ (`/bot_status`)\n"
                f"• **สถานะการทำงาน:** `ONLINE (Serverless HTTP Endpoint)`\n"
                f"• **ปิงเชื่อมต่อ API ภายนอก:** `{api_ping_ms:.1f} ms`\n"
                f"• **ปิงฐานข้อมูล (Upstash Redis):** `{db_ping_ms:.1f} ms`\n"
                f"• **จำนวนโมเดลในร้าน:** `{len(data.get('models', {}))} รายการ`\n"
                f"• **ยอดการเช่าทั้งหมด:** `{len(data.get('rentals', []))} เว็บ`\n"
                f"• **กระเป๋าตัวแทน API:** `{wallet_info}`\n"
                f"• **รอบรีเฟรชข้อมูล:** `#{reset_count}` | **เวลา:** `{now_bkk()}`"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 1, "label": "🔄 รีเซ็ตข้อมูลบอท & วัดปิงใหม่", "custom_id": f"status:ping:{reset_count + 1}"}
            ]
        }
    ]
    return wrap_container(items, color_int=5793266, ephemeral=True)


def build_edit_products_panel(data: dict) -> dict:
    models = data.get("models", {})
    if models:
        lines = [
            f"📦 **[#{mid}] {info['custom_name']}** — ราคาขาย: `{info['sell_price']:,.2f}฿` *(ทุน API: {info['cost_price']:,.2f}฿)*"
            for mid, info in models.items()
        ]
        prod_text = "\n".join(lines)
        options = [
            {
                "label": f"[#{mid}] {info['custom_name'][:65]}",
                "value": str(mid),
                "description": f"ขาย: {info['sell_price']:,.2f}฿ | ทุน: {info['cost_price']:,.2f}฿"
            }
            for mid, info in list(models.items())[:25]
        ]
    else:
        prod_text = "*ยังไม่มีสินค้าในระบบ กดปุ่มซิงค์สินค้าจาก API ด้านล่างได้เลย*"
        options = [{"label": "ยังไม่มีสินค้า (กดซิงค์จาก API ก่อน)", "value": "none"}]

    items = [
        {
            "type": 10,
            "content": (
                f"## 🏷️ แก้ไขชื่อและราคาสินค้า API (`/edit_products`)\n"
                f"{prod_text}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"เลือกสินค้าจากดรอปดาวน์เพื่อตั้งชื่อและราคาขายเอง (เมื่อลูกค้ากดซื้อ ระบบจะหักเงินตามราคาที่คุณตั้งและส่งคำสั่งเช่าเข้า API ทันที)"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [{
                "type": 3,
                "custom_id": "prod:select_edit",
                "placeholder": "🔽 เลือกสินค้าที่ต้องการแก้ไขชื่อและราคา...",
                "options": options
            }]
        },
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 3, "label": "🔄 ดึงสินค้าล่าสุดจาก API", "custom_id": "prod:sync_now"}
            ]
        }
    ]
    return wrap_container(items, color_int=16753920, ephemeral=True)


def build_receipt_payload(product_name: str, site_url: str, admin_user: str, admin_pass: str, duration: str, paid: float, remain: float, dm_note: str) -> dict:
    full_url = site_url if site_url.startswith("http") else f"https://{site_url}"
    items = [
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
    return wrap_container(items, color_int=5763719, ephemeral=True)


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
# 4. Endpoints หน้าเว็บซิงค์คำสั่ง & รับ Discord POST
# ==========================================
@app.get("/")
async def health():
    return {
        "status": "online",
        "service": "X-RECO Full Reseller Suite",
        "upstash_ok": UPSTASH_URL.startswith("http")
    }


@app.get("/sync", response_class=HTMLResponse)
async def sync_panel():
    return """<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>X-RECO Command Sync</title>
<style>
  body{background:#0d0f14;color:#f1f5f9;font-family:sans-serif;display:flex;justify-content:center;align-items:center;min-height:100vh;margin:0;padding:16px}
  .card{width:100%;max-width:440px;background:#161922;border:1px solid #2a2f3d;border-radius:16px;padding:24px}
  h2{color:#ff5722;margin:0 0 12px}
  button{width:100%;padding:14px;border:none;border-radius:10px;font-size:16px;font-weight:700;cursor:pointer;margin-bottom:10px}
  .btn-sync{background:#22c55e;color:#052e16}
  .btn-check{background:#3b82f6;color:#fff}
  .btn-reset{background:#ef4444;color:#fff}
  pre{background:#090b0f;padding:12px;border-radius:10px;font-size:12px;color:#38bdf8;white-space:pre-wrap;word-break:break-all;max-height:260px;overflow-y:auto}
</style></head><body><div class="card">
  <h2>⚡ X-RECO Command Sync</h2>
  <button class="btn-sync" onclick="run('/register_commands')">🔄 ซิงค์คำสั่งทั้งหมด (7 คำสั่ง)</button>
  <button class="btn-check" onclick="run('/')">📡 เช็คสถานะเซิร์ฟเวอร์</button>
  <button class="btn-reset" onclick="run('/reset_commands')">🗑️ ล้างคำสั่งเก่าทั้งหมด (Reset)</button>
  <pre id="out">กดปุ่มด้านบนเพื่อเริ่มทำงาน...</pre>
</div><script>
  async function run(path){
    const out=document.getElementById('out');
    out.textContent='⏳ กำลังทำงาน...';
    try{const r=await fetch(path);const d=await r.json();out.textContent=JSON.stringify(d,null,2);}
    catch(e){out.textContent='❌ Error: '+e.message;}
  }
</script></body></html>"""


@app.get("/reset_commands")
async def reset_commands():
    url = f"https://discord.com/api/v10/applications/{DISCORD_APP_ID}/commands"
    headers = {"Authorization": f"Bot {DISCORD_BOT_TOKEN}", "Content-Type": "application/json"}
    r = await http_client.put(url, headers=headers, json=[])
    return {"status": r.status_code, "message": "ล้างคำสั่งเก่าทั้งหมดแล้ว", "discord_response": r.json()}


@app.get("/register_commands")
async def register_commands():
    url = f"https://discord.com/api/v10/applications/{DISCORD_APP_ID}/commands"
    headers = {"Authorization": f"Bot {DISCORD_BOT_TOKEN}", "Content-Type": "application/json"}
    commands_payload = [
        {"name": "setup_store", "description": "วางหน้าร้านเช่าเว็บอัตโนมัติ (ปุ่มทั้งหมดอยู่ในกรอบ Embed)", "type": 1, "default_member_permissions": "8"},
        {"name": "bot_appearance", "description": "ข้อมูลบอท: แก้ไขหัวข้อ คำอธิบาย สี โลโก้ แบนเนอร์ เวลา ชื่อดรอปดาวน์", "type": 1, "default_member_permissions": "8"},
        {"name": "api_settings", "description": "หมวดหมู่แก้ไข API: ตั้งค่า API Key, URL API, โอนเงินกระเป๋า, สร้างคีย์", "type": 1, "default_member_permissions": "8"},
        {"name": "manage_websites", "description": "แก้ไขเว็บไซต์: ดูเว็บลูกค้าทั้งหมด ต่ออายุ เปลี่ยนรหัสแอดมิน ระงับเว็บ", "type": 1, "default_member_permissions": "8"},
        {"name": "rental_members", "description": "สมาชิกในการเช่า: ดูรายชื่อลูกค้าที่เช่าโมเดลต่างๆ และประวัติการเช่า", "type": 1, "default_member_permissions": "8"},
        {"name": "bot_status", "description": "ข้อมูลบอท & สถานะ: เช็คปิง API, ปิงฐานข้อมูล และรีเฟรชข้อมูลบอท", "type": 1, "default_member_permissions": "8"},
        {"name": "edit_products", "description": "การแก้ไขสินค้าของ API: ตั้งชื่อและราคาขายหน้าร้านเอง", "type": 1, "default_member_permissions": "8"}
    ]
    r = await http_client.put(url, headers=headers, json=commands_payload)
    return {"status": r.status_code, "registered_count": len(commands_payload), "discord_response": r.json()}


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

    if itype == 1:
        return JSONResponse({"type": 1})

    user_obj = body.get("member", {}).get("user") or body.get("user") or {}
    user_id = str(user_obj.get("id", ""))
    user_name = user_obj.get("global_name") or user_obj.get("username") or "ลูกค้า"
    perms = int(body.get("member", {}).get("permissions", "0"))
    is_admin = (user_id in ADMIN_IDS) or ((perms & 0x8) == 0x8)

    if itype == 2:
        cmd = body["data"]["name"]
        data = await load_data()

        if cmd == "setup_store":
            return JSONResponse({"type": 4, "data": build_storefront(data)})

        if not is_admin:
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินร้านเท่านั้นที่ใช้คำสั่งนี้ได้"}})

        if cmd == "bot_appearance":
            return JSONResponse({"type": 4, "data": build_appearance_panel(data)})

        if cmd == "api_settings":
            wallet_str = "ยังไม่ได้ใส่ API Key"
            if data.get("api_key"):
                w = await api_request(data, "GET", "/wallet")
                wallet_str = str(w.get("balance") or w.get("wallet") or w.get("data", {}).get("balance") or w)
            return JSONResponse({"type": 4, "data": build_api_panel(data, wallet_str)})

        if cmd == "manage_websites":
            api_note = ""
            if data.get("api_key"):
                res = await api_request(data, "GET", "/sites")
                if isinstance(res, list) or (isinstance(res, dict) and ("sites" in res or "data" in res)):
                    raw_sites = res if isinstance(res, list) else res.get("sites") or res.get("data") or []
                    if raw_sites:
                        api_note = f"📡 *พบข้อมูลเว็บไซต์บน API จำนวน {len(raw_sites)} เว็บ*\n"
            return JSONResponse({"type": 4, "data": build_websites_panel(data, api_note)})

        if cmd == "rental_members":
            return JSONResponse({"type": 4, "data": build_members_panel(data)})

        if cmd == "bot_status":
            t0 = time.perf_counter()
            await load_data(force_refresh=True)
            db_ms = (time.perf_counter() - t0) * 1000

            t1 = time.perf_counter()
            wallet_info = "ยังไม่ตั้งค่า API"
            if data.get("api_key"):
                w = await api_request(data, "GET", "/wallet")
                wallet_info = str(w.get("balance") or w.get("wallet") or w.get("data", {}).get("balance") or w)
            api_ms = (time.perf_counter() - t1) * 1000
            return JSONResponse({"type": 4, "data": build_bot_status_panel(data, api_ms, db_ms, wallet_info, 1)})

        if cmd == "edit_products":
            return JSONResponse({"type": 4, "data": build_edit_products_panel(data)})

    if itype == 3:
        cid = body["data"]["custom_id"]
        data = await load_data(force_refresh=(cid == "store:refresh"))

        if cid == "store:check_balance":
            bal = get_user_balance(data, user_id)
            return JSONResponse({
                "type": 4,
                "data": {"flags": EPHEMERAL, "content": f"💳 **กระเป๋าเงินของ {user_name}**\n• ยอดเงินคงเหลือ: **{bal:,.2f} บาท**\n• User ID: `{user_id}`"}
            })

        if cid == "store:my_sites":
            my_list = [r for r in data.get("rentals", []) if r["user_id"] == user_id]
            if not my_list:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "🌐 คุณยังไม่มีประวัติการเช่าเว็บไซต์ในร้านนี้"}})
            txt = "\n".join([f"• **{r['model_name']}** | 🌐 {r['url']} | User: `{r['admin_user']}` | Pass: `{r['admin_pass']}`" for r in my_list[-10:]])
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"🌐 **เว็บไซต์ทั้งหมดของคุณ ({len(my_list)} เว็บ):**\n{txt}"}})

        if cid == "store:refresh":
            return JSONResponse({"type": 7, "data": build_storefront(data)})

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

        if cid == "cfg:select_field":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            field = body["data"]["values"][0]
            if field == "toggle_time":
                data["appearance"]["show_time"] = not data["appearance"].get("show_time", True)
                await save_data(data)
                return JSONResponse({"type": 7, "data": build_appearance_panel(data)})

            labels = {
                "title": ("แก้ไขหัวข้อร้าน (Title)", "หัวข้อใหม่", data["appearance"].get("title", "")),
                "description": ("แก้ไขคำอธิบายร้าน", "คำอธิบายใหม่", data["appearance"].get("description", "")),
                "color": ("แก้ไขสีกรอบ (Hex)", "รหัสสี เช่น #FF4500", data["appearance"].get("color", "#FF4500")),
                "banner_url": ("แก้ไขรูปแบนเนอร์", "ลิงก์รูปภาพ Banner (เว้นว่างเพื่อลบ)", data["appearance"].get("banner_url", "")),
                "logo_url": ("แก้ไขรูปโลโก้", "ลิงก์รูปภาพ Logo (เว้นว่างเพื่อลบ)", data["appearance"].get("logo_url", "")),
                "dropdown_placeholder": ("เปลี่ยนชื่อช่องดรอปดาวน์", "ข้อความในช่องเลือกสินค้า", data["appearance"].get("dropdown_placeholder", ""))
            }
            m_title, m_label, m_val = labels[field]
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": f"modal:cfg:{field}",
                    "title": m_title[:45],
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "val", "label": m_label[:45], "style": 2 if field == "description" else 1, "value": m_val[:4000], "required": field not in ("banner_url", "logo_url")}]}
                    ]
                }
            })

        if cid == "api:select_action":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            act = body["data"]["values"][0]

            if act == "edit_api":
                return JSONResponse({
                    "type": 9,
                    "data": {
                        "custom_id": "modal:api:edit",
                        "title": "ตั้งค่า API Key & URL API",
                        "components": [
                            {"type": 1, "components": [{"type": 4, "custom_id": "api_url", "label": "URL API หลัก", "style": 1, "value": data.get("api_url", "https://x-reco.xyz/v2/reseller"), "required": True}]},
                            {"type": 1, "components": [{"type": 4, "custom_id": "api_key", "label": "X-Api-Key", "style": 1, "value": data.get("api_key", ""), "required": True}]}
                        ]
                    }
                })

            if act == "sync_models":
                if not data.get("api_key"):
                    return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ กรุณาตั้งค่า API Key ก่อนซิงค์สินค้า"}})
                res = await api_request(data, "GET", "/models")
                raw_models = res if isinstance(res, list) else res.get("models") or res.get("data") or []
                if not raw_models:
                    return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"❌ ไม่พบข้อมูลโมเดลจาก API: `{res}`"}})
                for item in raw_models:
                    mid = str(item.get("id") or item.get("model_id"))
                    orig_name = item.get("name") or item.get("title") or f"Model #{mid}"
                    cost = float(item.get("price") or item.get("reseller_price") or 0)
                    if mid not in data["models"]:
                        data["models"][mid] = {"custom_name": orig_name, "sell_price": cost, "cost_price": cost}
                    else:
                        data["models"][mid]["cost_price"] = cost
                await save_data(data)
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ ซิงค์โมเดลจาก API สำเร็จทั้งหมด **{len(raw_models)}** รายการ!"}})

            if act == "wallet_transfer":
                return JSONResponse({
                    "type": 9,
                    "data": {
                        "custom_id": "modal:api:wallet",
                        "title": "ย้ายเงินกระเป๋าตัวแทน (Wallet)",
                        "components": [
                            {"type": 1, "components": [{"type": 4, "custom_id": "direction", "label": "ทิศทาง (พิมพ์: in หรือ out)", "style": 1, "value": "in", "required": True}]},
                            {"type": 1, "components": [{"type": 4, "custom_id": "amount", "label": "จำนวนเงิน (บาท)", "style": 1, "placeholder": "เช่น 500", "required": True}]}
                        ]
                    }
                })

            if act == "create_keys":
                return JSONResponse({
                    "type": 9,
                    "data": {
                        "custom_id": "modal:api:keys",
                        "title": "สร้างคีย์ไปขายต่อ (Generate Keys)",
                        "components": [
                            {"type": 1, "components": [{"type": 4, "custom_id": "model_id", "label": "รหัส Model ID", "style": 1, "placeholder": "เช่น 6", "required": True}]},
                            {"type": 1, "components": [{"type": 4, "custom_id": "duration", "label": "ระยะเวลา (เช่น 30d)", "style": 1, "value": "30d", "required": True}]},
                            {"type": 1, "components": [{"type": 4, "custom_id": "qty", "label": "จำนวนคีย์ที่ต้องการสร้าง", "style": 1, "value": "5", "required": True}]}
                        ]
                    }
                })

            if act == "add_user_bal":
                return JSONResponse({
                    "type": 9,
                    "data": {
                        "custom_id": "modal:api:add_bal",
                        "title": "เติมเครดิตให้ลูกค้า",
                        "components": [
                            {"type": 1, "components": [{"type": 4, "custom_id": "target_id", "label": "Discord User ID ลูกค้า", "style": 1, "required": True}]},
                            {"type": 1, "components": [{"type": 4, "custom_id": "amount", "label": "จำนวนเงิน (บาท) [ติดลบเพื่อหัก]", "style": 1, "required": True}]}
                        ]
                    }
                })

        if cid == "site:select_domain":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            dom_val = body["data"]["values"][0]
            default_dom = "" if dom_val == "manual" else dom_val
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": "modal:site:manage",
                    "title": "จัดการเว็บไซต์ลูกค้า (API)",
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "domain", "label": "ชื่อ Subdomain ของเว็บ", "style": 1, "value": default_dom, "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "action", "label": "คำสั่ง (พิมพ์: renew / pass / pause)", "style": 1, "placeholder": "renew = ต่ออายุ, pass = แก้รหัส, pause = ระงับ", "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "extra", "label": "ค่าเพิ่มเติม (30d สำหรับ renew / รหัสผ่านใหม่)", "style": 1, "required": False}]}
                    ]
                }
            })

        if cid == "member:inspect":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            target_uid = body["data"]["values"][0]
            if target_uid == "none":
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "ยังไม่มีข้อมูลสมาชิก"}})
            u_rentals = [r for r in data.get("rentals", []) if r["user_id"] == target_uid]
            bal = get_user_balance(data, target_uid)
            detail_lines = [
                f"• **{r['model_name']}** | เว็บ: {r['url']} | User: `{r['admin_user']}` | Pass: `{r['admin_pass']}` | `{r['duration']}` ({r['created_at']})"
                for r in u_rentals
            ]
            return JSONResponse({
                "type": 4,
                "data": {
                    "flags": EPHEMERAL,
                    "content": f"👤 **ข้อมูลสมาชิก <@{target_uid}> (`{target_uid}`)**\n💰 ยอดเงินคงเหลือ: **{bal:,.2f} บาท**\n📦 **ประวัติการเช่า ({len(u_rentals)} รายการ):**\n" + ("\n".join(detail_lines) if detail_lines else "ไม่มี")
                }
            })

        if cid.startswith("status:ping:"):
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            count = int(cid.split(":")[2])
            t0 = time.perf_counter()
            data = await load_data(force_refresh=True)
            db_ms = (time.perf_counter() - t0) * 1000

            t1 = time.perf_counter()
            wallet_info = "ยังไม่ตั้งค่า API"
            if data.get("api_key"):
                w = await api_request(data, "GET", "/wallet")
                wallet_info = str(w.get("balance") or w.get("wallet") or w.get("data", {}).get("balance") or w)
            api_ms = (time.perf_counter() - t1) * 1000
            return JSONResponse({"type": 7, "data": build_bot_status_panel(data, api_ms, db_ms, wallet_info, count)})

        if cid == "prod:sync_now":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            if not data.get("api_key"):
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ กรุณาตั้งค่า API Key ใน `/api_settings` ก่อน"}})
            res = await api_request(data, "GET", "/models")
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
            return JSONResponse({"type": 7, "data": build_edit_products_panel(data)})

        if cid == "prod:select_edit":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            mid = body["data"]["values"][0]
            if mid == "none" or mid not in data.get("models", {}):
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ กรุณากดซิงค์สินค้าจาก API ก่อน"}})
            info = data["models"][mid]
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": f"modal:prod:edit:{mid}",
                    "title": f"แก้ไขสินค้า #{mid}",
                    "components": [
                        {"type": 1, "components": [{"type": 4, "custom_id": "new_name", "label": "ชื่อสินค้าที่แสดงในร้าน", "style": 1, "value": info["custom_name"], "required": True}]},
                        {"type": 1, "components": [{"type": 4, "custom_id": "new_price", "label": "ราคาขายหน้าร้าน (บาท)", "style": 1, "value": str(info["sell_price"]), "required": True}]}
                    ]
                }
            })

    if itype == 5:
        mcid = body["data"]["custom_id"]
        fields = {row["components"][0]["custom_id"]: row["components"][0]["value"].strip() for row in body["data"]["components"]}
        data = await load_data()

        if mcid.startswith("modal:cfg:"):
            field = mcid.split(":")[2]
            data["appearance"][field] = fields.get("val", "")
            await save_data(data)
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ อัปเดตการตั้งค่า `{field}` เรียบร้อยแล้ว! (กดปุ่ม **🔄 รีเฟรช** ที่หน้าร้านเพื่อดูผลทันที)"}})

        if mcid == "modal:api:edit":
            new_url = fields["api_url"].rstrip("/")
            new_key = fields["api_key"]
            res = await api_request(data, "GET", "/models", override_key=new_key, override_url=new_url)
            if not res or (isinstance(res, dict) and (res.get("status") == "error" or "error" in res)):
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"❌ เชื่อมต่อ API ไม่สำเร็จ: `{res}`"}})

            data["api_url"] = new_url
            data["api_key"] = new_key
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
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ บันทึก API URL และ Key สำเร็จ! ซิงค์โมเดลเข้ามาแล้ว **{len(raw_models)}** รายการ"}})

        if mcid == "modal:api:wallet":
            res = await api_request(data, "POST", "/wallet", form_data={"direction": fields["direction"], "amount": fields["amount"]})
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"💸 ผลลัพธ์โอนเงินกระเป๋าตัวแทน:\n```json\n{json.dumps(res, ensure_ascii=False, indent=2)}\n```"}})

        if mcid == "modal:api:keys":
            res = await api_request(data, "POST", "/keys", form_data={"model_id": int(fields["model_id"]), "duration": fields["duration"], "qty": int(fields["qty"])})
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"🎟️ ผลลัพธ์สร้างคีย์:\n```json\n{json.dumps(res, ensure_ascii=False, indent=2)}\n```"}})

        if mcid == "modal:api:add_bal":
            try:
                amt = float(fields["amount"])
            except ValueError:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ จำนวนเงินไม่ถูกต้อง"}})
            new_bal = update_user_balance(data, fields["target_id"], amt)
            await save_data(data)
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ ปรับยอดเงิน <@{fields['target_id']}> จำนวน `{amt:+,.2f}` บาท | คงเหลือ **{new_bal:,.2f} บาท**"}})

        if mcid == "modal:site:manage":
            dom = fields["domain"].lower()
            act = fields["action"].lower()
            ext = fields.get("extra", "")

            if act == "renew":
                res = await api_request(data, "POST", "/renew", form_data={"domain": dom, "duration": ext or "30d"})
            elif act == "pass":
                res = await api_request(data, "POST", "/site", form_data={"domain": dom, "admin_password": ext})
                for r in data.get("rentals", []):
                    if r["subdomain"] == dom:
                        r["admin_pass"] = ext
                await save_data(data)
            elif act == "pause":
                res = await api_request(data, "POST", "/pause", form_data={"domain": dom})
                for r in data.get("rentals", []):
                    if r["subdomain"] == dom:
                        r["status"] = "paused"
                await save_data(data)
            else:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ คำสั่งต้องเป็น `renew`, `pass`, หรือ `pause` เท่านั้น"}})

            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"🌐 ผลลัพธ์จัดการเว็บ `{dom}` (`{act}`):\n```json\n{json.dumps(res, ensure_ascii=False, indent=2)}\n```"}})

        if mcid.startswith("modal:prod:edit:"):
            mid = mcid.split(":")[3]
            try:
                price_val = float(fields["new_price"])
            except ValueError:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ กรอกราคาเป็นตัวเลขเท่านั้น"}})
            data["models"][mid]["custom_name"] = fields["new_name"]
            data["models"][mid]["sell_price"] = price_val
            await save_data(data)
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"✅ แก้ไขสินค้า #{mid} เรียบร้อย:\n• ชื่อ: **{fields['new_name']}**\n• ราคาขายหน้าร้าน: **{price_val:,.2f} บาท**"}})

        if mcid.startswith("modal:buy:"):
            mid = mcid.split(":")[2]
            prod = data["models"].get(mid)
            if not prod:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ ไม่พบสินค้านี้ในระบบ"}})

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

            res = await api_request(data, "POST", "/create", json_body={
                "model_id": int(mid),
                "duration": dur,
                "subdomain": sub,
                "admin_username": a_user,
                "admin_password": a_pass
            })

            if not res or (isinstance(res, dict) and (res.get("status") == "error" or res.get("success") is False or "error" in res)):
                refund = update_user_balance(data, user_id, sell_price)
                await save_data(data)
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"❌ สร้างเว็บไม่สำเร็จ (คืนเงินอัตโนมัติ `{refund:,.2f} บาท`): `{res}`"}})

            site_url = res.get("url") or res.get("domain") or res.get("data", {}).get("url") or f"https://{sub}.x-reco.xyz"
            full_url = site_url if site_url.startswith("http") else f"https://{site_url}"
            remain = get_user_balance(data, user_id)

            data["rentals"].append({
                "id": f"R{int(time.time())}",
                "user_id": user_id,
                "user_name": user_name,
                "model_id": mid,
                "model_name": prod["custom_name"],
                "subdomain": sub,
                "url": full_url,
                "admin_user": a_user,
                "admin_pass": a_pass,
                "duration": dur,
                "price": sell_price,
                "status": "active",
                "created_at": now_bkk()
            })
            await save_data(data)

            receipt = build_receipt_payload(prod["custom_name"], full_url, a_user, a_pass, dur, sell_price, remain, "📩 ส่งสำเนาเข้า DM เรียบร้อยแล้ว")
            dm_ok = await send_dm_receipt(user_id, receipt)
            if not dm_ok:
                receipt["components"][0]["components"][0]["content"] = receipt["components"][0]["components"][0]["content"].replace(
                    "📩 ส่งสำเนาเข้า DM เรียบร้อยแล้ว", "⚠️ ส่ง DM ไม่ได้ (คุณปิดรับข้อความ) กรุณาบันทึกรหัสผ่านทันที!"
                )
            return JSONResponse({"type": 4, "data": receipt})

    return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "Unknown interaction"}})
