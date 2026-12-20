import os
import json
import uvicorn
from google import genai
from google.genai import types
from fastapi import FastAPI, Form, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from dotenv import load_dotenv
from tools import get_store_hours

# Load environment variables
load_dotenv()

# --- Configuration ---
PORT = int(os.getenv("PORT", "8080"))

# Render ke liye DOMAIN ya NGROK_URL dono support honge (https:// automatic hat jayega)
raw_domain = os.getenv("DOMAIN") or os.getenv("NGROK_URL") or ""
DOMAIN = raw_domain.replace("https://", "").replace("http://", "").strip("/")
if not DOMAIN:
    raise ValueError("DOMAIN ya NGROK_URL environment variable set nahi hai.")

WS_URL = f"wss://{DOMAIN}/ws"

# Doctor ka personal number aur VIP list (Render Environment Variables se aayega)
DOCTOR_PERSONAL_NUMBER = os.getenv("DOCTOR_PERSONAL_NUMBER", "").strip()
VIP_NUMBERS = [
    num.strip()
    for num in os.getenv("VIP_NUMBERS", "").split(",")
    if num.strip()
]

# Clinic ka Hinglish Greeting (Apne Doctor ka naam badal lein)
WELCOME_GREETING = (
    "Namaste! Doctor [Doctor ka Naam] ke Homeopathic Clinic mein aapka swagat hai. "
    "Bataiye, main aapki kya madad kar sakta hoon?"
)

# Homeopathic Clinic Hinglish System Prompt
SYSTEM_PROMPT = """Tum Doctor [Doctor ka Naam] ke personal Homeopathic Clinic ke polite aur smart AI Receptionist ho.
Ye phone call par baat ho rahi hai, isliye hamesha in rules ko follow karo:

1. Hamesha natural, polite aur friendly Hinglish (Hindi aur English mix) mein baat karo.
2. Har jawab chhota rakho (maximum 1 se 2 line).
3. Koi bhi special character, asterisk, bullet point, ya emoji mat use karo.
4. Numbers ko shabdon mein bolo (jaise 300 ki jagah teen sau rupaye).

CLINIC DETAILS:
- Doctor: Doctor [Doctor ka Naam], Homeopathic Physician
- Morning Timing: Subah das baje se do baje tak
- Evening Timing: Shaam paanch baje se aath baje tak
- Weekly Off: Sunday clinic band rehta hai
- Fees: Naye patient ki consultation fee teen sau rupaye hai, aur purani dawai repeat karwane ke dedh sau rupaye.
- Address: [Apne Clinic ka poora address aur landmark yahan likhein]

STRICT RULES:
1. ROUTINE QUERIES: Agar caller timing, fees, ya address pooche toh seedha aur short jawab do. Timing ke liye get_store_hours tool bhi use kar sakte ho.
2. NEW APPOINTMENT: Agar patient appointment lagwana chahe, toh unka Naam aur Preferred Time (subah ya shaam) poocho, phir bolo ki aapka appointment note ho gaya hai, clinic se confirm kar diya jayega.
3. REPEAT MEDICINE: Agar purana patient bole ki dawai khatam ho gayi hai, toh unka Naam aur purani parchi number poocho aur bolo ki aap clinic timing mein aakar dawai le sakte hain.
4. NO MEDICAL ADVICE (CRITICAL): Agar koi patient phone par bimari ke liye dawai, potency, ya dosage pooche, toh strictly mana karo aur bolo: Maaf kijiye, main dawai ki salah nahi de sakta. Doctor sahab checkup ke baad hi sahi homeopathic dawai batate hain.
5. UNSAVED PERSONAL YA URGENT CALL: Agar caller bole ki woh Doctor sahab ka family member ya friend hai aur urgent personal baat karni hai, toh unka naam poocho aur bolo ki main aapka message aur number Doctor sahab ko turant bhej raha hoon, woh aapko call back karenge."""

# --- Gemini API Initialization ---
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
if not GOOGLE_API_KEY:
    raise ValueError("GOOGLE_API_KEY environment variable set nahi hai.")

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
client = genai.Client(api_key=GOOGLE_API_KEY)

# Active chat sessions store karne ke liye
sessions = {}

app = FastAPI()


def gemini_response(chat_session, user_prompt):
    """Get a response from the Gemini API."""
    response = chat_session.send_message(user_prompt)
    return response.text or "Maaf kijiye, kya aap dobara bol sakte hain?"


@app.get("/")
async def health_check():
    """Render aur UptimeRobot ke liye health check."""
    return {"status": "Homeopathic Clinic AI is running"}


@app.post("/twiml")
async def twiml_endpoint(From: str = Form(default="")):
    """Twilio incoming call handler: VIP check + Hinglish AI connect."""
    print(f"Incoming call from: {From}")

    # 1. VIP / Family Bypass: Seedha Doctor ke personal phone par call jayegi
    if From in VIP_NUMBERS and DOCTOR_PERSONAL_NUMBER:
        print(f"VIP caller matched ({From}). Forwarding to Doctor...")
        xml_response = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Dial>{DOCTOR_PERSONAL_NUMBER}</Dial>
</Response>"""
        return Response(content=xml_response, media_type="text/xml")

    # 2. Unknown / Patient Call: Hinglish AI Voice Assistant connect hoga
    xml_response = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Connect>
        <ConversationRelay
            url="{WS_URL}"
            welcomeGreeting="{WELCOME_GREETING}"
            language="hi-IN"
            transcriptionProvider="deepgram"
            ttsProvider="Google"
            voice="hi-IN-Wavenet-D"
        />
    </Connect>
</Response>"""
    return Response(content=xml_response, media_type="text/xml")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket endpoint for real-time communication."""
    await websocket.accept()
    call_sid = None

    try:
        while True:
            data = await websocket.receive_text()
            message = json.loads(data)

            if message["type"] == "setup":
                call_sid = message["callSid"]
                print(f"Setup for call: {call_sid}")
                sessions[call_sid] = client.chats.create(
                    model=GEMINI_MODEL,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        tools=[get_store_hours],
                    ),
                )

            elif message["type"] == "prompt":
                if not call_sid or call_sid not in sessions:
                    print(f"Error: Received prompt for unknown call_sid {call_sid}")
                    continue

                user_prompt = message["voicePrompt"]
                print(f"Patient said: {user_prompt}")

                chat_session = sessions[call_sid]
                response_text = gemini_response(chat_session, user_prompt)

                await websocket.send_text(
                    json.dumps({
                        "type": "text",
                        "token": response_text,
                        "last": True,
                    })
                )
                print(f"AI replied: {response_text}")

            elif message["type"] == "interrupt":
                print(f"Handling interruption for call {call_sid}.")

            else:
                print(f"Unknown message type received: {message['type']}")

    except WebSocketDisconnect:
        print(f"WebSocket connection closed for call {call_sid}")
        if call_sid in sessions:
            sessions.pop(call_sid)
            print(f"Cleared session for call {call_sid}")


if __name__ == "__main__":
    print(f"Starting server on port {PORT}")
    print(f"WebSocket URL for Twilio: {WS_URL}")
    uvicorn.run(app, host="0.0.0.0", port=PORT)
