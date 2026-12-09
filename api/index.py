# language: Python, file: api/index.py, runtime: Python 3.11+ (Vercel Serverless)
import os
import re
import json
import time
import asyncio
from urllib.parse import urlparse, quote
from datetime import datetime, timezone, timedelta
import httpx
from fastapi import FastAPI, Request, HTTPException, Query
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

# แยก Client สำหรับเว็บทั่วไป กับ Client สำหรับ Discord API (ป้องกัน Cloudflare 403)
web_client = httpx.AsyncClient(
    timeout=12.0,
    follow_redirects=True,
    headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 14; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    }
)

discord_client = httpx.AsyncClient(
    timeout=10.0,
    headers={
        "User-Agent": "DiscordBot (https://xreco-bot-zxoz.vercel.app, 1.0)",
        "Content-Type": "application/json"
    }
)

_DB_CACHE = None


def now_bkk() -> str:
    return datetime.now(BKK_TZ).strftime("%d/%m/%Y %H:%M:%S")


def default_db() -> dict:
    return {
        "strict_mode": False,
        "allowed_domains": [
            "linkvertise.com",
            "link-target.net",
            "link-hub.net",
            "direct-link.net",
            "loot-link.com",
            "loot-links.com",
            "lootdest.org",
            "lootdest.com",
            "work.ink",
            "workink.net",
            "keyrblx.com",
            "platoboost.com",
            "gateway.platoboost.com",
            "auth.platoboost.com",
            "rekonise.com",
            "sub2unlock.com",
            "sub2unlock.net",
            "boost.ink",
            "mboost.me",
            "flux.li",
            "mobile.codex.lol",
            "auth.platorelay.com"
        ],
        "auto_channel_id": "",
        "stats": {
            "total_bypassed": 0,
            "success_count": 0
        }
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
        r = await web_client.get(
            f"{UPSTASH_URL}/get/xreco_bypass_db",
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
        await web_client.post(
            f"{UPSTASH_URL}/set/xreco_bypass_db",
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            content=json.dumps(data, ensure_ascii=False)
        )
    except Exception:
        pass


# ==========================================
# 2. เอนจินบายพาสอัปเกรด (Multi-Node Fallback + Redirect Unwrapper)
# ==========================================
def extract_url(text: str) -> str:
    match = re.search(r"https?://[^\s<>\"']+", text.strip())
    return match.group(0) if match else ""


def is_url_allowed(url: str, data: dict) -> tuple[bool, str]:
    if not data.get("strict_mode", False):
        return True, "โหมดอิสระ (รองรับทุกลิงก์)"
    try:
        host = urlparse(url).netloc.lower().lstrip("www.")
        allowed = [d.lower().lstrip("www.") for d in data.get("allowed_domains", [])]
        for dom in allowed:
            if host == dom or host.endswith("." + dom):
                return True, dom
        return False, host
    except Exception:
        return False, "invalid_url"


async def resolve_redirects(url: str) -> str:
    try:
        r = await web_client.head(url, timeout=4.0)
        final_u = str(r.url)
        if final_u.startswith("http"):
            return final_u
    except Exception:
        pass
    return url


async def run_bypass_engine(raw_url: str) -> dict:
    t0 = time.perf_counter()
    target_url = await resolve_redirects(raw_url)
    encoded = quote(target_url, safe="")

    endpoints = [
        ("Solaris-V2", f"https://api.solar-x.top/api/v3/bypass?url={encoded}"),
        ("BypassVip-Core", f"https://api.bypass.vip/bypass?url={encoded}"),
        ("Delorean-Node", f"https://api.delorean.lol/v2/bypass?url={encoded}"),
        ("Zorara-Engine", f"https://api.zorara.online/api/bypass?url={encoded}"),
        ("Ace-Bypass", f"https://ace-bypass.com/api/bypass?url={encoded}")
    ]

    last_err = "ไม่สามารถดึงคีย์จากเซิร์ฟเวอร์ปลายทางได้"

    for node_name, api_endpoint in endpoints:
        try:
            r = await web_client.get(api_endpoint, timeout=7.5)
            if r.status_code != 200:
                continue
            js = r.json()

            result_val = (
                js.get("result")
                or js.get("key")
                or js.get("destination")
                or js.get("bypassed")
                or (js.get("data", {}).get("result") if isinstance(js.get("data"), dict) else None)
                or (js.get("data", {}).get("key") if isinstance(js.get("data"), dict) else None)
            )

            if result_val and isinstance(result_val, str) and len(result_val.strip()) > 2:
                clean_res = result_val.strip()
                if clean_res.startswith("http") and clean_res != target_url and any(
                    k in clean_res for k in ["platoboost", "keyrblx", "work.ink", "loot", "linkvertise", "flux.li"]
                ):
                    try:
                        r2 = await web_client.get(f"https://api.bypass.vip/bypass?url={quote(clean_res, safe='')}", timeout=5.0)
                        if r2.status_code == 200:
                            js2 = r2.json()
                            res2 = js2.get("result") or js2.get("key") or js2.get("destination")
                            if res2 and isinstance(res2, str) and len(res2.strip()) > 2:
                                clean_res = res2.strip()
                    except Exception:
                        pass

                elapsed = round(time.perf_counter() - t0, 2)
                return {
                    "success": True,
                    "result": clean_res,
                    "node": node_name,
                    "elapsed": elapsed
                }

            if js.get("message") or js.get("error"):
                last_err = str(js.get("message") or js.get("error"))
        except Exception as e:
            last_err = str(e)
            continue

    elapsed = round(time.perf_counter() - t0, 2)
    return {
        "success": False,
        "error": last_err,
        "elapsed": elapsed
    }


# ==========================================
# 3. Discord REST Helpers (ใช้ discord_client ที่มี DiscordBot User-Agent)
# ==========================================
async def discord_api(method: str, path: str, json_body: dict = None, token_override: str = None) -> dict:
    url = f"https://discord.com/api/v10{path}"
    tok = (token_override or DISCORD_BOT_TOKEN).strip()
    headers = {"Authorization": f"Bot {tok}"}
    try:
        if method == "POST":
            r = await discord_client.post(url, headers=headers, json=json_body)
        elif method == "PUT":
            r = await discord_client.put(url, headers=headers, json=json_body)
        elif method == "PATCH":
            r = await discord_client.patch(url, headers=headers, json=json_body)
        elif method == "DELETE":
            r = await discord_client.delete(url, headers=headers)
            return {"status": r.status_code}
        else:
            r = await discord_client.get(url, headers=headers)
        try:
            body_data = r.json()
        except Exception:
            body_data = r.text
        return {"status": r.status_code, "data": body_data}
    except Exception as e:
        return {"status": 500, "error": str(e)}


# ==========================================
# 4. โครงสร้าง UI Components V2 (ปุ่มทั้งหมดอยู่ใน Container 100%)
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


def build_bypass_panel(data: dict) -> dict:
    strict = data.get("strict_mode", False)
    mode_text = "🔒 **เฉพาะลิงก์ที่กำหนดเท่านั้น** (เปิดโหมดกรอง)" if strict else "🌐 **รองรับทุกลิงก์อัตโนมัติ** (ปิดโหมดกรอง)"
    domains_preview = ", ".join(data.get("allowed_domains", [])[:8])
    if len(data.get("allowed_domains", [])) > 8:
        domains_preview += f" *(+{len(data['allowed_domains']) - 8} เว็บ)*"

    items = [
        {
            "type": 10,
            "content": (
                f"## ⚡ แผงระบบบายพาสคีย์อัตโนมัติ (KEY BYPASS PRO)\n"
                f"ข้ามโฆษณาและดึงคีย์ตัวรัน (Delta / Codex / Arceus X / Fluxus ฯลฯ) อัตโนมัติ\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• **โหมดการทำงาน:** {mode_text}\n"
                f"• **ลิงก์ที่รองรับหลัก:** `{domains_preview}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"กดปุ่ม **🚀 เริ่มบายพาสคีย์** ด้านล่าง แล้ววางลิงก์ที่ต้องการข้ามได้เลย"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 3, "label": "🚀 เริ่มบายพาสคีย์", "custom_id": "bypass:open_modal"},
                {"type": 2, "style": 2, "label": "📋 ดูลิงก์ที่รองรับทั้งหมด", "custom_id": "bypass:view_domains"}
            ]
        }
    ]
    return wrap_container(items, color_int=16729344, ephemeral=False)


def build_supported_links_panel(data: dict) -> dict:
    strict = data.get("strict_mode", False)
    status_badge = "🟢 เปิดใช้งาน (รับเฉพาะลิงก์ที่กำหนดเท่านั้น)" if strict else "🔴 ปิดใช้งาน (บายพาสได้ทั้งลิงก์ที่กำหนดและทุกลิงก์ทั่วไป)"
    toggle_label = "🔴 ปิดโหมดกรอง (ให้รับได้ทุกลิงก์)" if strict else "🟢 เปิดโหมดกรอง (รับเฉพาะลิงก์ที่กำหนด)"
    toggle_style = 4 if strict else 3

    dom_list = data.get("allowed_domains", [])
    formatted_doms = "\n".join([f"• `{d}`" for d in dom_list[:25]]) if dom_list else "*ยังไม่มีรายการโดเมน*"

    items = [
        {
            "type": 10,
            "content": (
                f"## 🔗 จัดการลิงก์ที่รองรับการบายพาส (`/supported_links`)\n"
                f"**สถานะโหมดจำกัดลิงก์:** {status_badge}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"**รายการโดเมนที่กำหนดไว้ ({len(dom_list)} เว็บ):**\n"
                f"{formatted_doms}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"กดปุ่มด้านล่างเพื่อ **เปิด/ปิด โหมดจำกัดลิงก์** หรือ **เพิ่ม/ลบ โดเมนที่รองรับ**"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [
                {"type": 2, "style": toggle_style, "label": toggle_label, "custom_id": "links:toggle_strict"},
                {"type": 2, "style": 1, "label": "➕ เพิ่มลิงก์ที่รองรับ", "custom_id": "links:add_modal"},
                {"type": 2, "style": 2, "label": "🗑️ ลบลิงก์ออก", "custom_id": "links:remove_modal"}
            ]
        }
    ]
    return wrap_container(items, color_int=3447003, ephemeral=True)


def build_autobypass_guide_panel(channel_id: str, data: dict) -> dict:
    strict = data.get("strict_mode", False)
    rule_line = (
        "⚠️ **โหมดกรองเปิดอยู่:** รองรับเฉพาะลิงก์ที่แอดมินกำหนดไว้เท่านั้น"
        if strict else
        "✅ **โหมดอิสระ:** วางลิงก์อะไรก็ได้ ระบบจะจัดการบายพาสให้ทั้งหมด"
    )
    items = [
        {
            "type": 10,
            "content": (
                f"## 🤖 ห้องออโต้บายพาสคีย์อัตโนมัติ (AUTO BYPASS)\n"
                f"ห้องนี้ถูกตั้งค่าเป็นช่องรับลิงก์บายพาสอัตโนมัติแล้ว (<#{channel_id}>)\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"**📖 วิธีการใช้งาน:**\n"
                f"1. คัดลอกลิงก์รับคีย์จากตัวรันของคุณ (เช่น Linkvertise, Loot-Labs, Work.ink, Platoboost)\n"
                f"2. **ส่งลิงก์ลงในห้องนี้ได้เลยทันที** หรือกดปุ่มด้านล่าง\n"
                f"3. บอทจะลบข้อความลิงก์ แสดงสถานะกำลังบายพาส และส่งคีย์พร้อมปุ่มคัดลอกให้ทั้งในคอมและมือถือ\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{rule_line}"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 3, "label": "⚡ กดวางลิงก์บายพาสตรงนี้", "custom_id": "bypass:open_modal"}
            ]
        }
    ]
    return wrap_container(items, color_int=5793266, ephemeral=False)


def build_result_card(user_mention: str, result_text: str, node_name: str, elapsed: float, is_ephemeral: bool = True) -> dict:
    items = [
        {
            "type": 10,
            "content": (
                f"## ✅ บายพาสคีย์สำเร็จ! ({elapsed} วินาที)\n"
                f"👤 **ผู้ทำรายการ:** {user_mention} | ⚙️ **Node:** `{node_name}`\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📋 **ผลลัพธ์ / คีย์ของคุณ (แตะค้างหรือกดปุ่มมุมขวาเพื่อคัดลอกได้ทั้งคอมและมือถือ):**\n"
                f"```\n{result_text}\n```"
            )
        },
        {"type": 14, "spacing": 1},
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 1, "label": "🔄 บายพาสลิงก์อื่นต่อ", "custom_id": "bypass:open_modal"}
            ]
        }
    ]
    return wrap_container(items, color_int=5763719, ephemeral=is_ephemeral)


def build_bot_status_panel(data: dict, db_ping_ms: float, api_ping_ms: float, reset_count: int = 0) -> dict:
    strict = "เปิด (เฉพาะลิงก์ที่กำหนด)" if data.get("strict_mode") else "ปิด (รับทุกลิงก์)"
    auto_ch = f"<#{data['auto_channel_id']}>" if data.get("auto_channel_id") else "ยังไม่ตั้งค่า"
    stats = data.get("stats", {})

    items = [
        {
            "type": 10,
            "content": (
                f"## 📡 ข้อมูลบอท & สถานะระบบบายพาส (`/bot_status`)\n"
                f"• **สถานะการทำงาน:** `ONLINE (Serverless HTTP + Auto-Bypass)`\n"
                f"• **ปิงเอนจินบายพาส:** `{api_ping_ms:.1f} ms`\n"
                f"• **ปิงฐานข้อมูล (Upstash):** `{db_ping_ms:.1f} ms`\n"
                f"• **โหมดกรองลิงก์:** `{strict}` ({len(data.get('allowed_domains', []))} โดเมน)\n"
                f"• **ห้องออโต้บายพาส:** {auto_ch}\n"
                f"• **บายพาสสำเร็จสะสม:** `{stats.get('success_count', 0)} / {stats.get('total_bypassed', 0)} ครั้ง`\n"
                f"• **รอบรีเฟรช:** `#{reset_count}` | **เวลา:** `{now_bkk()}`"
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


# ==========================================
# 5. Endpoints ซิงค์คำสั่ง (รองรับกรอก App ID / Token ใหม่บนหน้าเว็บ)
# ==========================================
@app.get("/")
async def health():
    return {
        "status": "online",
        "service": "Key Bypass Pro Bot",
        "configured_app_id": DISCORD_APP_ID[:6] + "..." if len(DISCORD_APP_ID) > 6 else "missing",
        "upstash_ok": UPSTASH_URL.startswith("http")
    }


@app.get("/sync", response_class=HTMLResponse)
async def sync_panel():
    return """<!DOCTYPE html>
<html lang="th"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>Key Bypass Bot Sync (Fix 403)</title>
<style>
  *{box-sizing:border-box}
  body{background:#0d0f14;color:#f1f5f9;font-family:sans-serif;display:flex;justify-content:center;align-items:center;min-height:100vh;margin:0;padding:16px}
  .card{width:100%;max-width:460px;background:#161922;border:1px solid #2a2f3d;border-radius:16px;padding:24px}
  h2{color:#22c55e;margin:0 0 8px}
  p{font-size:13px;color:#94a3b8;margin:0 0 16px;line-height:1.4}
  label{display:block;font-size:12px;color:#cbd5e1;margin-bottom:6px;font-weight:700}
  input{width:100%;background:#0d0f14;border:1px solid #334155;color:#fff;padding:12px;border-radius:10px;font-size:14px;margin-bottom:12px;outline:none}
  input:focus{border-color:#22c55e}
  button{width:100%;padding:14px;border:none;border-radius:10px;font-size:15px;font-weight:700;cursor:pointer;margin-bottom:10px}
  .btn-sync{background:#22c55e;color:#052e16}
  .btn-reset{background:#ef4444;color:#fff}
  .btn-check{background:#3b82f6;color:#fff}
  pre{background:#090b0f;padding:12px;border-radius:10px;font-size:12px;color:#38bdf8;white-space:pre-wrap;word-break:break-all;max-height:260px;overflow-y:auto;margin-top:8px}
</style></head><body><div class="card">
  <h2>⚡ Key Bypass Command Sync</h2>
  <p>หากเปลี่ยนบอทตัวใหม่แล้วขึ้น 403 ให้วาง <b>Application ID</b> และ <b>Bot Token</b> ของบอทตัวใหม่ด้านล่างนี้แล้วกดซิงค์ได้เลย (ถ้าเว้นว่างจะใช้ค่าจาก Vercel)</p>
  
  <label>🆔 Discord Application ID (บอทตัวใหม่)</label>
  <input type="text" id="appId" placeholder="วาง Application ID ที่นี่..." />
  
  <label>🔑 Discord Bot Token (บอทตัวใหม่)</label>
  <input type="password" id="botToken" placeholder="วาง Bot Token ที่นี่..." />

  <button class="btn-sync" onclick="run('/register_commands')">🔄 ซิงค์คำสั่งใหม่ทั้งหมด (4 คำสั่ง)</button>
  <button class="btn-reset" onclick="run('/reset_commands')">🗑️ ล้างคำสั่งเก่าทั้งหมด (Reset)</button>
  <button class="btn-check" onclick="run('/')">📡 เช็คสถานะบอท</button>
  <pre id="out">พร้อมทำงาน... ใส่ ID/Token ของบอทใหม่แล้วกดปุ่มสีเขียวได้เลย</pre>
</div><script>
  async function run(path){
    const out=document.getElementById('out');
    const appId=document.getElementById('appId').value.trim();
    const token=document.getElementById('botToken').value.trim();
    out.textContent='⏳ กำลังเชื่อมต่อ Discord API...';
    const qs=new URLSearchParams();
    if(appId) qs.set('app_id', appId);
    if(token) qs.set('token', token);
    const fullUrl = qs.toString() ? `${path}?${qs.toString()}` : path;
    try{
      const r=await fetch(fullUrl);
      const d=await r.json();
      out.textContent=JSON.stringify(d,null,2);
    }catch(e){
      out.textContent='❌ Error: '+e.message;
    }
  }
</script></body></html>"""


@app.get("/reset_commands")
async def reset_commands(
    app_id: str = Query(default=""),
    token: str = Query(default="")
):
    target_app = app_id.strip() or DISCORD_APP_ID
    target_tok = token.strip() or DISCORD_BOT_TOKEN
    res = await discord_api("PUT", f"/applications/{target_app}/commands", json_body=[], token_override=target_tok)
    return {
        "status": res.get("status"),
        "used_app_id": target_app,
        "message": "ล้างคำสั่งเก่าทั้งหมดเรียบร้อย" if res.get("status") == 200 else "เกิดข้อผิดพลาด (เช็ค ID และ Token)",
        "discord_response": res.get("data")
    }


@app.get("/register_commands")
async def register_commands(
    app_id: str = Query(default=""),
    token: str = Query(default="")
):
    target_app = app_id.strip() or DISCORD_APP_ID
    target_tok = token.strip() or DISCORD_BOT_TOKEN
    commands_payload = [
        {
            "name": "bypass_panel",
            "description": "สร้างแผงบายพาสคีย์อัตโนมัติ (มีปุ่มกดบายพาสใน Embed)",
            "type": 1,
            "default_member_permissions": "8"
        },
        {
            "name": "supported_links",
            "description": "กำหนดลิงก์ที่รองรับการบายพาส และเปิด/ปิดโหมดจำกัดลิงก์",
            "type": 1,
            "default_member_permissions": "8"
        },
        {
            "name": "auto_bypass",
            "description": "ตั้งค่าห้องออโต้บายพาส วางลิงก์ปุ๊บลบข้อความและส่งคีย์ให้อัตโนมัติ",
            "type": 1,
            "default_member_permissions": "8",
            "options": [
                {
                    "name": "channel",
                    "description": "เลือกห้องที่ต้องการเปิดระบบออโต้บายพาส",
                    "type": 7,
                    "channel_types": [0],
                    "required": True
                }
            ]
        },
        {
            "name": "bot_status",
            "description": "ดูข้อมูลบอท สถานะระบบบายพาส และวัดปิงเซิร์ฟเวอร์",
            "type": 1,
            "default_member_permissions": "8"
        }
    ]
    res = await discord_api("PUT", f"/applications/{target_app}/commands", json_body=commands_payload, token_override=target_tok)
    return {
        "status": res.get("status"),
        "used_app_id": target_app,
        "registered_count": len(commands_payload) if res.get("status") == 200 else 0,
        "discord_response": res.get("data")
    }


@app.post("/auto_bypass_hook")
async def auto_bypass_hook(request: Request):
    body = await request.json()
    channel_id = str(body.get("channel_id", ""))
    message_id = str(body.get("message_id", ""))
    content = str(body.get("content", ""))
    author = body.get("author", {})
    if author.get("bot"):
        return {"ignored": "bot_message"}

    data = await load_data()
    if not channel_id or channel_id != str(data.get("auto_channel_id", "")):
        return {"ignored": "not_auto_channel"}

    url = extract_url(content)
    if not url:
        return {"ignored": "no_url"}

    user_id = str(author.get("id", ""))
    user_mention = f"<@{user_id}>" if user_id else "สมาชิก"

    if message_id:
        await discord_api("DELETE", f"/channels/{channel_id}/messages/{message_id}")

    allowed, info_dom = is_url_allowed(url, data)
    if not allowed:
        err_card = wrap_container([{
            "type": 10,
            "content": (
                f"## ❌ ลิงก์นี้ไม่ได้รับอนุญาตในโหมดกรอง\n"
                f"👤 {user_mention} โดเมน `{info_dom}` ไม่อยู่ในรายการลิงก์ที่รองรับ\n"
                f"*(แอดมินสามารถปิดโหมดกรองใน `/supported_links` เพื่อให้รับได้ทุกลิงก์)*"
            )
        }], color_int=15548997, ephemeral=False)
        await discord_api("POST", f"/channels/{channel_id}/messages", err_card)
        return {"status": "blocked_domain"}

    loading_card = wrap_container([{
        "type": 10,
        "content": (
            f"## ⏳ กำลังบายพาสให้ รอสักครู่...\n"
            f"👤 **ผู้ทำรายการ:** {user_mention}\n"
            f"🔗 **ลิงก์:** `{url[:70]}...`\n"
            f"⚙️ ระบบกำลังเจาะข้ามโฆษณาและดึงคีย์อัตโนมัติ..."
        )
    }], color_int=16705372, ephemeral=False)
    sent_res = await discord_api("POST", f"/channels/{channel_id}/messages", loading_card)
    sent_msg_id = sent_res.get("data", {}).get("id") if isinstance(sent_res.get("data"), dict) else None

    res = await run_bypass_engine(url)
    data["stats"]["total_bypassed"] = data["stats"].get("total_bypassed", 0) + 1

    if res["success"]:
        data["stats"]["success_count"] = data["stats"].get("success_count", 0) + 1
        await save_data(data)
        final_card = build_result_card(user_mention, res["result"], res["node"], res["elapsed"], is_ephemeral=False)
    else:
        await save_data(data)
        final_card = wrap_container([{
            "type": 10,
            "content": (
                f"## ❌ บายพาสไม่สำเร็จ ({res['elapsed']} วินาที)\n"
                f"👤 **ผู้ทำรายการ:** {user_mention}\n"
                f"• **สาเหตุ:** `{res['error']}`\n"
                f"• ลองตรวจสอบว่าลิงก์ยังไม่หมดอายุแล้วส่งใหม่อีกครั้ง"
            )
        }], color_int=15548997, ephemeral=False)

    if sent_msg_id:
        await discord_api("PATCH", f"/channels/{channel_id}/messages/{sent_msg_id}", final_card)
    else:
        await discord_api("POST", f"/channels/{channel_id}/messages", final_card)

    return {"status": "done", "success": res["success"]}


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
    user_mention = f"<@{user_id}>" if user_id else "ผู้ใช้"
    perms = int(body.get("member", {}).get("permissions", "0"))
    is_admin = (user_id in ADMIN_IDS) or ((perms & 0x8) == 0x8)

    if itype == 2:
        cmd = body["data"]["name"]
        data = await load_data()

        if not is_admin:
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้นที่ใช้คำสั่งนี้ได้"}})

        if cmd == "bypass_panel":
            return JSONResponse({"type": 4, "data": build_bypass_panel(data)})

        if cmd == "supported_links":
            return JSONResponse({"type": 4, "data": build_supported_links_panel(data)})

        if cmd == "auto_bypass":
            options = body["data"].get("options", [])
            target_ch = str(options[0]["value"]) if options else str(body.get("channel_id", ""))
            data["auto_channel_id"] = target_ch
            await save_data(data)

            guide_payload = build_autobypass_guide_panel(target_ch, data)
            await discord_api("POST", f"/channels/{target_ch}/messages", guide_payload)

            return JSONResponse({
                "type": 4,
                "data": {
                    "flags": EPHEMERAL,
                    "content": f"✅ ตั้งค่าห้องออโต้บายพาสเป็น <#{target_ch}> และส่งกล่องแนะนำวิธีใช้งานเรียบร้อยแล้ว!"
                }
            })

        if cmd == "bot_status":
            t0 = time.perf_counter()
            data = await load_data(force_refresh=True)
            db_ms = (time.perf_counter() - t0) * 1000

            t1 = time.perf_counter()
            try:
                await web_client.get("https://api.bypass.vip/", timeout=3.0)
            except Exception:
                pass
            api_ms = (time.perf_counter() - t1) * 1000

            return JSONResponse({"type": 4, "data": build_bot_status_panel(data, db_ms, api_ms, 1)})

    if itype == 3:
        cid = body["data"]["custom_id"]
        data = await load_data()

        if cid == "bypass:open_modal":
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": "modal:bypass_submit",
                    "title": "⚡ บายพาสคีย์อัตโนมัติ",
                    "components": [
                        {
                            "type": 1,
                            "components": [{
                                "type": 4,
                                "custom_id": "target_url",
                                "label": "วางลิงก์ที่ต้องการบายพาสที่นี่",
                                "style": 1,
                                "placeholder": "https://linkvertise.com/... หรือลิงก์รับคีย์ตัวรัน",
                                "required": True
                            }]
                        }
                    ]
                }
            })

        if cid == "bypass:view_domains":
            strict = data.get("strict_mode", False)
            mode_str = "🔒 เปิดโหมดกรอง (รับเฉพาะลิงก์ในรายการ)" if strict else "🌐 ปิดโหมดกรอง (รับทุกลิงก์อัตโนมัติ)"
            doms = ", ".join([f"`{d}`" for d in data.get("allowed_domains", [])])
            return JSONResponse({
                "type": 4,
                "data": {
                    "flags": EPHEMERAL,
                    "content": f"**สถานะปัจจุบัน:** {mode_str}\n\n**รายการโดเมนที่กำหนดไว้:**\n{doms}"
                }
            })

        if cid == "links:toggle_strict":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            data["strict_mode"] = not data.get("strict_mode", False)
            await save_data(data)
            return JSONResponse({"type": 7, "data": build_supported_links_panel(data)})

        if cid == "links:add_modal":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": "modal:links_add",
                    "title": "เพิ่มลิงก์/โดเมนที่รองรับ",
                    "components": [
                        {
                            "type": 1,
                            "components": [{
                                "type": 4,
                                "custom_id": "domains",
                                "label": "ใส่ชื่อโดเมน (คั่นด้วยลูกน้ำ , หากใส่หลายเว็บ)",
                                "style": 2,
                                "placeholder": "เช่น linkvertise.com, work.ink, lootdest.org",
                                "required": True
                            }]
                        }
                    ]
                }
            })

        if cid == "links:remove_modal":
            if not is_admin:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ เฉพาะแอดมินเท่านั้น"}})
            return JSONResponse({
                "type": 9,
                "data": {
                    "custom_id": "modal:links_remove",
                    "title": "ลบลิงก์/โดเมนออกจากรายการ",
                    "components": [
                        {
                            "type": 1,
                            "components": [{
                                "type": 4,
                                "custom_id": "domain",
                                "label": "พิมพ์ชื่อโดเมนที่ต้องการลบออก",
                                "style": 1,
                                "placeholder": "เช่น work.ink",
                                "required": True
                            }]
                        }
                    ]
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
            try:
                await web_client.get("https://api.bypass.vip/", timeout=3.0)
            except Exception:
                pass
            api_ms = (time.perf_counter() - t1) * 1000
            return JSONResponse({"type": 7, "data": build_bot_status_panel(data, db_ms, api_ms, count)})

    if itype == 5:
        mcid = body["data"]["custom_id"]
        fields = {row["components"][0]["custom_id"]: row["components"][0]["value"].strip() for row in body["data"]["components"]}
        data = await load_data()

        if mcid == "modal:links_add":
            raw_list = [x.strip().lower().replace("https://", "").replace("http://", "").split("/")[0] for x in fields["domains"].split(",") if x.strip()]
            added = []
            for d in raw_list:
                if d and d not in data["allowed_domains"]:
                    data["allowed_domains"].append(d)
                    added.append(d)
            await save_data(data)
            return JSONResponse({
                "type": 4,
                "data": {
                    "flags": EPHEMERAL,
                    "content": f"✅ เพิ่มโดเมนที่รองรับเรียบร้อย: `{', '.join(added) if added else 'ไม่มีรายการใหม่ (มีอยู่แล้ว)'}`"
                }
            })

        if mcid == "modal:links_remove":
            target_d = fields["domain"].lower().replace("https://", "").replace("http://", "").split("/")[0]
            if target_d in data["allowed_domains"]:
                data["allowed_domains"].remove(target_d)
                await save_data(data)
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"🗑️ ลบโดเมน `{target_d}` ออกจากรายการแล้ว"}})
            return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": f"❌ ไม่พบโดเมน `{target_d}` ในรายการ"}})

        if mcid == "modal:bypass_submit":
            raw_input = fields["target_url"]
            url = extract_url(raw_input)
            if not url:
                return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "❌ รูปแบบลิงก์ไม่ถูกต้อง กรุณาวางลิงก์ที่ขึ้นต้นด้วย `http://` หรือ `https://`"}})

            allowed, info_dom = is_url_allowed(url, data)
            if not allowed:
                return JSONResponse({
                    "type": 4,
                    "data": {
                        "flags": EPHEMERAL,
                        "content": f"❌ **ลิงก์นี้ไม่ได้รับอนุญาต!**\nขณะนี้แอดมินเปิดโหมดกรองเฉพาะลิงก์ที่กำหนดไว้ (ไม่รองรับ `{info_dom}`)"
                    }
                })

            interaction_token = body["token"]
            app_id = body["application_id"]

            async def background_bypass():
                res = await run_bypass_engine(url)
                db_latest = await load_data()
                db_latest["stats"]["total_bypassed"] = db_latest["stats"].get("total_bypassed", 0) + 1

                if res["success"]:
                    db_latest["stats"]["success_count"] = db_latest["stats"].get("success_count", 0) + 1
                    await save_data(db_latest)
                    payload = build_result_card(user_mention, res["result"], res["node"], res["elapsed"], is_ephemeral=True)
                else:
                    await save_data(db_latest)
                    payload = wrap_container([{
                        "type": 10,
                        "content": (
                            f"## ❌ บายพาสไม่สำเร็จ ({res['elapsed']} วินาที)\n"
                            f"• **สาเหตุ:** `{res['error']}`\n"
                            f"• ลองตรวจสอบลิงก์หรือลองกดบายพาสใหม่อีกครั้ง"
                        )
                    }], color_int=15548997, ephemeral=True)

                webhook_edit_url = f"https://discord.com/api/v10/webhooks/{app_id}/{interaction_token}/messages/@original"
                await discord_client.patch(webhook_edit_url, json=payload)

            asyncio.create_task(background_bypass())
            return JSONResponse({"type": 5, "data": {"flags": EPHEMERAL}})

    return JSONResponse({"type": 4, "data": {"flags": EPHEMERAL, "content": "Unknown interaction"}})
