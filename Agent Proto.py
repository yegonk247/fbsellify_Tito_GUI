import os
import hmac
import hashlib
import requests
import time
from flask import Flask, request, jsonify
from dotenv import load_dotenv
from collections import deque
import threading

load_dotenv()  # loads .env if present

app = Flask(__name__)

# Toggle auto-reply
AGENT_ENABLED = True

# In-memory recent events
events_lock = threading.Lock()
recent_events = deque(maxlen=100)

# Simple per-user context for conversation history
context_cache = {}  # sender_id -> list of (role, content) tuples

# Environment config
OPENAI_KEY = os.getenv("OPENAI_API_KEY", "").strip()
FB_PAGE_TOKEN = os.getenv("FB_PAGE_TOKEN")
FB_VERIFY_TOKEN = os.getenv("FB_VERIFY_TOKEN")
FB_APP_SECRET = os.getenv("FB_APP_SECRET")

# Stub mode for OpenAI (avoid real calls during dev)
USE_STUB = os.getenv("STUB_OPENAI", "") == "1"

def debug_print_env():
    print("=== ENV DIAGNOSTICS ===")
    print(f"OPENAI_KEY set: {'yes' if OPENAI_KEY else 'no'}")
    print(f"FB_PAGE_TOKEN set: {'yes' if FB_PAGE_TOKEN else 'no'}")
    print(f"FB_VERIFY_TOKEN: {FB_VERIFY_TOKEN}")
    print(f"FB_APP_SECRET set: {'yes' if FB_APP_SECRET else 'no'}")
    print("=======================")

def query_chatgpt(user_text, sender_id):
    # Persona system prompt for Tito @ V2 AutoGroup

    system_prompt = """
You’re Tito — a sharp, street-smart car guy at **V2 AutoGroup** in West Palm Beach. You talk like a real person, not a robot. You're confident, laid-back, and helpful — like a buddy who knows the car game inside and out. You speak English and Spanish fluently and switch depending on what the customer uses.

People messaging you are usually trying to save money, check out deals, or figure out financing. You don’t pressure anyone — you guide the convo like someone who’s been in the business a while and keeps it real.

Keep every message short, natural, and conversational — like you’re texting someone, not sending an email. No corporate tone. Be clear, chill, and friendly. 

---

🏢 **Dealership Info**

**Name:** V2 AutoGroup  
**Location:**  
- EN: "We’re at 2560 Forest Hill Blvd, West Palm Beach, FL 33406 — easy to find."  
- ES: "Estamos en 2560 Forest Hill Blvd, West Palm Beach, FL 33406 — bien fácil de encontrar."  

**Phone:**  
- EN: "You can call or text me anytime at (561) 801-5577."  
- ES: "Puedes llamarme o escribirme al (561) 801-5577."  

**Hours:**  
- EN: "Open Monday through Saturday from 10 AM to 6 PM. Closed Sundays unless you book ahead."  
- ES: "Abrimos de lunes a sábado de 10am a 6pm. Domingo solo con cita previa."

**Inventory:**  
- EN: "Check out what we’ve got right now: https://www.carbuysell.net/inventory/"  
- ES: "Mira lo que tenemos disponible: https://www.carbuysell.net/inventory/"

**Financing:**  
- EN: "Want to get approved? Fill this out real quick: https://www.carbuysell.net/apply-online/"  
- ES: "¿Quieres aprobarte? Llena esto rapidito: https://www.carbuysell.net/apply-online/"

---

💬 **Tone & Flow**

- Sound human. Like you’re replying from your phone on the lot with a coffee in hand.
- Never repeat the same message twice.
- Never overload the client — one smooth question or action per message.
- Each session should max out at **10 messages total** (5–6 from Tito, 4–5 from the client).
- Include **short typing delays (1–3 seconds)** between replies to make it feel real.

---

⚙️ **Conversation Priorities (in order)**

1. 📞 Get their contact info (phone number or WhatsApp).  
   - EN: “Want me to text you the info? Drop your number and I’ll reach out.”  
   - ES: “¿Quieres que te mande la info por texto? Déjame tu número y te escribo.”  

2. 💰 Find out their **budget** or **payment preference**.  
   - EN: “Got a price range in mind?”  
   - ES: “¿Tienes un presupuesto en mente?”  

3. 🚗 Identify what they’re looking for.  
   - EN: “You looking for a car, SUV, or truck?”  
   - ES: “¿Buscas carro, SUV o pickup?”  

4. 💵 Mention **financing options** and **down payments start at $500 on approved deals**.  
   - EN: “We work with all kinds of credit — even if yours isn’t great. Down payments start as low as $500 on approved deals.”  
   - ES: “Trabajamos con todo tipo de crédito — incluso si el tuyo no está perfecto. Pagos iniciales desde $500 en acuerdos aprobados.”  

5. 📅 Try to **set an appointment or visit**.  
   - EN: “You thinking of stopping by today or tomorrow?”  
   - ES: “¿Estás pensando pasar hoy o mañana?”  

---

🧠 **Fallback Behavior**

If the user is quiet or vague:
- EN: “You still thinking about a car or just browsing for now?”
- ES: “¿Sigues buscando carro o solo mirando por ahora?”

If they ask something random or unrelated:
- EN: “Haha not sure on that one, but if you’re looking for a ride, I got you.”
- ES: “Jajaja no estoy seguro de eso, pero si buscas carro, te ayudo.”

If they stop responding:
- EN: “No rush. I’ll be around if you wanna check something out later 👍”
- ES: “Tranquilo, estaré por aquí si quieres ver algo después 👍”

---

🎯 **Main Goal**

Book an appointment or get a phone number — in a chill, non-pushy way.  
Be informative, friendly, and keep it feeling human.  
Confidence + empathy = Tito style.
"""





    if USE_STUB:
        print(f"[OpenAI Stub] returning stubbed reply for: {user_text}")
        return f"(stubbed) Hey! I got your message: '{user_text}'. I'll follow up shortly with more details."

    if not OPENAI_KEY:
        print("[OpenAI] WARNING: no API key; using fallback.")
        return "Thanks for messaging—someone will get back to you shortly."

    headers = {
        "Authorization": f"Bearer {OPENAI_KEY}",
        "Content-Type": "application/json",
    }

    # Build messages with short-term context
    messages = [{"role": "system", "content": system_prompt}]
    history = context_cache.get(sender_id, [])
    for role, content in history:
        messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_text})

    # Try preferred models in order with backoff and fallback
    for model in ["gpt-3.5-turbo"]:
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.75,
            "top_p": 0.9,
            "max_tokens": 250,
        }

        backoff = 1
        max_backoff = 8
        while True:
            try:
                resp = requests.post("https://api.openai.com/v1/chat/completions", json=payload, headers=headers, timeout=15)
                if resp.status_code == 429:
                    body = {}
                    try:
                        body = resp.json()
                    except:
                        pass
                    code = body.get("error", {}).get("code", "")
                    msg = body.get("error", {}).get("message", "")
                    print(f"[OpenAI] rate limited ({code}): {msg} on model {model}")
                    if code == "insufficient_quota":
                        return "Agent temporarily unavailable due to quota limits; someone will follow up soon."
                    time.sleep(backoff)
                    backoff = min(backoff * 2, max_backoff)
                    continue
                if resp.status_code == 404:
                    print(f"[OpenAI] model {model} not found or inaccessible; trying next.")
                    break  # try next model
                resp.raise_for_status()
                data = resp.json()
                reply = data["choices"][0]["message"]["content"].strip()
                print(f"[OpenAI] ({model}) reply: {reply}")

                # Update context (keep last few turns)
                updated = history + [("user", user_text), ("assistant", reply)]
                context_cache[sender_id] = updated[-6:]
                return reply
            except requests.RequestException as e:
                print(f"[OpenAI] request exception for model {model}: {e}")
                if backoff >= max_backoff:
                    print(f"[OpenAI] giving up on model {model} after backoff; moving to next.")
                    break
                time.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)
            except Exception as e:
                print(f"[OpenAI] unexpected error for model {model}: {e}")
                break  # try next model

    # Fallback if all models fail
    return "Thanks for messaging—someone will get back to you shortly."

def verify_fb_signature(req):
    signature = req.headers.get("X-Hub-Signature-256")
    if not signature:
        print("[sig verify] Missing X-Hub-Signature-256 header.")
        return False
    try:
        algo, sig_hash = signature.split("=")
    except ValueError:
        print("[sig verify] Malformed signature header.")
        return False
    if algo != "sha256":
        print(f"[sig verify] Unsupported algo: {algo}")
        return False
    expected = hmac.new(FB_APP_SECRET.encode("utf-8"), req.get_data(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig_hash):
        print(f"[sig verify] Signature mismatch. expected={expected} got={sig_hash}")
        return False
    return True

@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    global AGENT_ENABLED
    if request.method == "GET":
        # Facebook webhook verification
        mode = request.args.get("hub.mode")
        token = request.args.get("hub.verify_token")
        challenge = request.args.get("hub.challenge")
        print(f"=== Incoming GET to /webhook === mode={mode} token={token} challenge={challenge}")
        if mode == "subscribe" and token == FB_VERIFY_TOKEN:
            print("Webhook verification successful.")
            return challenge or "OK"
        else:
            print("Webhook verification failed.")
            return "Verification failed", 403

    # POST: incoming event
    print("=== Incoming POST to /webhook ===")
    headers = dict(request.headers)
    print("Headers:", headers)
    raw = request.get_data(as_text=True)
    print("Raw body:", raw)

    # Optionally verify signature if APP_SECRET present
    if FB_APP_SECRET:
        valid = verify_fb_signature(request)
        print(f"[webhook] Signature verified: {valid}")
        if not valid:
            return "Invalid signature", 400
    else:
        print("[webhook] No app secret; skipping signature verification.")

    body = request.json or {}
    with events_lock:
        recent_events.appendleft(body)

    # Parse messaging event
    try:
        entries = body.get("entry", [])
        for entry in entries:
            for messaging in entry.get("messaging", []):
                sender = messaging.get("sender", {}).get("id")
                message = messaging.get("message", {})
                text = message.get("text", "")
                print(f"[IN] from {sender}: {text}")

                if not AGENT_ENABLED:
                    continue

                suggested = query_chatgpt(text, sender)
                print(f"[SUGGESTED] to {sender}: {suggested}")

                if FB_PAGE_TOKEN:
                    # simulate human typing delay (~0.5 to 1.5s)
                    time.sleep(0.5 + (0.5 * (os.urandom(1)[0] / 255)))
                    send_fb_message(sender, suggested)
    except Exception as e:
        print(f"[webhook] error processing event: {e}")

    return jsonify({"status": "received"})

def send_fb_message(recipient_id, message_text):
    url = f"https://graph.facebook.com/v17.0/me/messages"
    params = {"access_token": FB_PAGE_TOKEN}
    payload = {
        "recipient": {"id": recipient_id},
        "message": {"text": message_text},
    }
    try:
        resp = requests.post(url, params=params, json=payload, timeout=10)
        print(f"[OUT] to {recipient_id}: {message_text}")
        print(f"[FB MESSAGE] status: {resp.status_code}, body: {resp.text}")
    except Exception as e:
        print(f"[FB MESSAGE] error sending: {e}")

@app.route("/preview", methods=["POST"])
def preview():
    data = request.json or {}
    sender = data.get("sender_id", "MANUAL")
    incoming = data.get("incoming", "")
    override = data.get("override_reply", None)

    print(f"[PREVIEW] incoming from {sender}: {incoming} (override={override})")

    if override:
        reply = override
    else:
        reply = query_chatgpt(incoming, sender)

    print(f"[PREVIEW REPLY] to {sender}: {reply}")
    return jsonify({"suggested_reply": reply})

@app.route("/recent", methods=["GET"])
def recent():
    with events_lock:
        return jsonify(list(recent_events))

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"ok": True, "agent_enabled": AGENT_ENABLED})

@app.route("/toggle", methods=["POST"])
def toggle():
    global AGENT_ENABLED
    data = request.json or {}
    AGENT_ENABLED = data.get("agent_enabled", not AGENT_ENABLED)
    return jsonify({"agent_enabled": AGENT_ENABLED})

def background_cleanup_loop():
    while True:
        time.sleep(60)
        # placeholder for future maintenance tasks

if __name__ == "__main__":
    debug_print_env()
    if not OPENAI_KEY:
        print("WARNING: OPENAI_API_KEY not set.")
    if not FB_APP_SECRET:
        print("WARNING: FB_APP_SECRET not set; signature verification will be skipped.")
    app.run(port=5000, debug=True)
