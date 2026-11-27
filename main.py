import os
import sys
import time
import json
import base64
from email.mime.text import MIMEText
from datetime import datetime
from dotenv import load_dotenv
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from openai import OpenAI

load_dotenv()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
GOOGLE_TOKEN_JSON = os.getenv("GOOGLE_TOKEN_JSON")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL_SECONDS", "300"))

if not OPENAI_API_KEY:
    print("FATAL: OPENAI_API_KEY bulunamadı!", flush=True)
    sys.exit(1)

ai_client = OpenAI(api_key=OPENAI_API_KEY)

def get_gmail_service():
    creds = None
    if GOOGLE_TOKEN_JSON:
        token_data = json.loads(GOOGLE_TOKEN_JSON)
        creds = Credentials.from_authorized_user_info(token_data)
    elif os.path.exists("token.json"):
        with open("token.json", "r", encoding="utf-8") as f:
            token_data = json.load(f)
        creds = Credentials.from_authorized_user_info(token_data)
    else:
        raise FileNotFoundError("Google OAuth token (GOOGLE_TOKEN_JSON veya token.json) bulunamadı!")

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as e:
            print(f"Token yenileme hatası: {e}", flush=True)

    return build("gmail", "v1", credentials=creds)

def get_email_body(payload):
    body = ""
    if "parts" in payload:
        for part in payload["parts"]:
            if part.get("mimeType") == "text/plain":
                data = part.get("body", {}).get("data", "")
                if data:
                    body = base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
                    break
            elif "parts" in part:
                body = get_email_body(part)
                if body:
                    break
    else:
        data = payload.get("body", {}).get("data", "")
        if data:
            body = base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
    return body.strip()

def analyze_email_with_ai(sender, subject, snippet, body):
    content_to_analyze = body[:2000] if body else snippet[:1000]

    prompt = f"""
Sen Furkan'ın akıllı e-posta asistanısın.
Furkan: E-ticaret girişimcisi (FurkiStoree - dijital ürünler) ve AI otomasyon geliştiricisi (fermion.ai).
Konuşma tonu: Samimi, rahat ama saygılı, net ve doğrudan.

Aşağıdaki e-postayı analiz et ve JSON formatında yanıt ver:
Gönderen: {sender}
Konu: {subject}
İçerik: {content_to_analyze}

Kategoriler:
- "A": Gereksiz / Promosyonel / Newsletter / Otomatik bildirim / Sosyal medya bildirimi
- "B": Bilgilendirme / Makbuz / Fatura (önemli ama yanıt gerekmiyor)
- "C": Önemli / Yanıt Bekliyor (bireysel soru, iş birliği, müşteri talebi, aksiyon gerektiren)

İstenen JSON formatı:
{{
    "kategori": "A" | "B" | "C",
    "gerekce": "Kısa açıklama",
    "taslak_yanit": "Eğer kategori 'C' ise Furkan adına yazılmış 2-4 cümlelik samimi ve profesyonel yanıt taslağı, aksi halde null"
}}
"""
    try:
        response = ai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0.3
        )
        return json.loads(response.choices[0].message.content)
    except Exception as e:
        print(f"AI Analiz Hatası: {e}", flush=True)
        return {"kategori": "B", "gerekce": "Analiz başarısız, güvenli kategori B", "taslak_yanit": None}

def create_draft_reply(service, msg_id, thread_id, to_addr, orig_subject, reply_body):
    try:
        subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"
        message = MIMEText(reply_body)
        message["to"] = to_addr
        message["subject"] = subject
        message["In-Reply-To"] = msg_id
        message["References"] = msg_id

        raw_msg = base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8")
        draft_body = {
            "message": {
                "raw": raw_msg,
                "threadId": thread_id
            }
        }
        draft = service.users().drafts().create(userId="me", body=draft_body).execute()
        print(f"   ✍️ Taslak oluşturuldu (Draft ID: {draft.get('id')})", flush=True)
        return True
    except Exception as e:
        print(f"   ❌ Taslak oluşturma hatası: {e}", flush=True)
        return False

def mark_as_read(service, msg_id):
    try:
        service.users().messages().modify(
            userId="me",
            id=msg_id,
            body={"removeLabelIds": ["UNREAD"]}
        ).execute()
        return True
    except Exception as e:
        print(f"   ❌ Okundu işaretleme hatası ({msg_id}): {e}", flush=True)
        return False

def run_cycle():
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n[{now_str}] 🔄 Okunmamış e-postalar kontrol ediliyor...", flush=True)

    try:
        service = get_gmail_service()
    except Exception as e:
        print(f"Gmail servisi başlatılamadı: {e}", flush=True)
        return

    try:
        results = service.users().messages().list(userId="me", q="is:unread", maxResults=15).execute()
        messages = results.get("messages", [])
    except Exception as e:
        print(f"Mail listeleme hatası: {e}", flush=True)
        return

    if not messages:
        print("   ✅ Yeni okunmamış e-posta yok.", flush=True)
        return

    print(f"   📥 {len(messages)} adet okunmamış e-posta bulundu.", flush=True)

    for idx, msg_meta in enumerate(messages, 1):
        msg_id = msg_meta["id"]
        try:
            msg = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
        except Exception as e:
            print(f"   Mail detay alma hatası ({msg_id}): {e}", flush=True)
            continue

        thread_id = msg.get("threadId")
        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        sender = headers.get("from", "")
        subject = headers.get("subject", "(Konusuz)")
        snippet = msg.get("snippet", "")
        body = get_email_body(msg.get("payload", {}))

        print(f"[{idx}/{len(messages)}] 📩 {subject[:45]} | Gönderen: {sender[:30]}", flush=True)
        analiz = analyze_email_with_ai(sender, subject, snippet, body)
        kategori = analiz.get("kategori", "B")
        gerekce = analiz.get("gerekce", "")
        taslak = analiz.get("taslak_yanit")

        if kategori == "A":
            print(f"   🗑️ Kategori A (Promosyon): {gerekce} -> Okundu yapılıyor", flush=True)
            mark_as_read(service, msg_id)
        elif kategori == "B":
            print(f"   📋 Kategori B (Bilgilendirme): {gerekce} -> Okundu yapılıyor", flush=True)
            mark_as_read(service, msg_id)
        elif kategori == "C":
            print(f"   ✍️ Kategori C (Önemli/Yanıt): {gerekce}", flush=True)
            if taslak:
                create_draft_reply(service, msg_id, thread_id, sender, subject, taslak)
            mark_as_read(service, msg_id)

def main():
    print("=" * 60, flush=True)
    print("🚀 E-POSTA ASİSTANI (GMAIL AI BOT) 7/24 ÇALIŞMAYA BAŞLADI", flush=True)
    print(f"⏱️ Kontrol aralığı: {CHECK_INTERVAL} saniye", flush=True)
    print("=" * 60, flush=True)

    while True:
        try:
            run_cycle()
        except Exception as e:
            print(f"Döngü beklenmeyen hata: {e}", flush=True)

        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    main()
