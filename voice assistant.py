"""
Voice Assistant - Beginner to Advanced
=======================================
Features:
  - Speech recognition (microphone input)
  - Text-to-speech responses
  - Time & date queries
  - Web search
  - Weather updates (via wttr.in, no API key needed)
  - Email sending (SMTP)
  - Reminders / alarms
  - Smart home stub (extensible)
  - Third-party API integration (OpenAI optional)
  - Customizable commands

Requirements:
  pip install SpeechRecognition pyttsx3 requests pyaudio

Optional (advanced NLP):
  pip install openai python-dotenv

Run:
  python voice_assistant.py
  python voice_assistant.py --text   # text-only mode (no microphone needed)
"""

import re
import sys
import time
import json
import queue
import smtplib
import logging
import argparse
import threading
import datetime
import webbrowser
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Optional

import requests

# ── Optional imports ──────────────────────────────────────────────────────────
try:
    import pyttsx3
    TTS_AVAILABLE = True
except ImportError:
    TTS_AVAILABLE = False
    print("[WARN] pyttsx3 not installed. Text-to-speech disabled.")

try:
    import speech_recognition as sr
    STT_AVAILABLE = True
except ImportError:
    STT_AVAILABLE = False
    print("[WARN] SpeechRecognition not installed. Using text input only.")

try:
    import openai
    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("VoiceAssistant")


# ══════════════════════════════════════════════════════════════════════════════
#  CONFIG  –  edit these values to personalise your assistant
# ══════════════════════════════════════════════════════════════════════════════
CONFIG = {
    "name": "Aria",                    # Assistant name
    "wake_word": "hey aria",           # Say this to wake the assistant
    "city": "New York",                # Default city for weather
    "email": {                         # SMTP settings for send-email feature
        "sender": "you@gmail.com",
        "password": "your_app_password",   # Use an App Password, not your real password
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
    },
    "openai_api_key": "",              # Optional – leave blank to skip NLP
    "custom_commands": {               # Add your own keyword → response pairs
        "who are you": "I am Aria, your personal voice assistant.",
        "tell me a joke": "Why don't scientists trust atoms? Because they make up everything!",
        "what can you do": (
            "I can tell you the time and date, search the web, give weather updates, "
            "send emails, set reminders, and answer general questions."
        ),
    },
}


# ══════════════════════════════════════════════════════════════════════════════
#  TEXT-TO-SPEECH ENGINE
# ══════════════════════════════════════════════════════════════════════════════
class Speaker:
    """Wraps pyttsx3 for thread-safe speech output."""

    def __init__(self):
        self._engine = None
        if TTS_AVAILABLE:
            try:
                self._engine = pyttsx3.init()
                self._engine.setProperty("rate", 170)
                voices = self._engine.getProperty("voices")
                # Prefer a female voice if available
                for v in voices:
                    if "female" in v.name.lower() or "zira" in v.name.lower():
                        self._engine.setProperty("voice", v.id)
                        break
            except Exception as exc:
                log.warning("TTS init failed: %s", exc)
                self._engine = None

    def say(self, text: str):
        print(f"\n🤖 {CONFIG['name']}: {text}\n")
        if self._engine:
            try:
                self._engine.say(text)
                self._engine.runAndWait()
            except Exception as exc:
                log.debug("TTS speak error: %s", exc)


# ══════════════════════════════════════════════════════════════════════════════
#  SPEECH RECOGNITION
# ══════════════════════════════════════════════════════════════════════════════
class Listener:
    """Captures microphone audio and converts to text via Google STT."""

    def __init__(self):
        self.recognizer = sr.Recognizer() if STT_AVAILABLE else None
        self.recognizer.pause_threshold = 0.8 if STT_AVAILABLE else None

    def listen(self, timeout: int = 5) -> Optional[str]:
        if not STT_AVAILABLE or self.recognizer is None:
            return None
        try:
            with sr.Microphone() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
                print("🎙️  Listening…")
                audio = self.recognizer.listen(source, timeout=timeout, phrase_time_limit=10)
            text = self.recognizer.recognize_google(audio)
            print(f"👤 You said: {text}")
            return text.lower()
        except sr.WaitTimeoutError:
            return None
        except sr.UnknownValueError:
            return None
        except sr.RequestError as exc:
            log.error("STT request error: %s", exc)
            return None


# ══════════════════════════════════════════════════════════════════════════════
#  REMINDER SYSTEM
# ══════════════════════════════════════════════════════════════════════════════
class ReminderManager:
    def __init__(self, speaker: Speaker):
        self.speaker = speaker
        self._reminders: list[dict] = []
        self._lock = threading.Lock()
        t = threading.Thread(target=self._checker, daemon=True)
        t.start()

    def add(self, message: str, seconds: int):
        fire_at = datetime.datetime.now() + datetime.timedelta(seconds=seconds)
        with self._lock:
            self._reminders.append({"message": message, "fire_at": fire_at})
        log.info("Reminder set for %s: %s", fire_at.strftime("%H:%M:%S"), message)

    def _checker(self):
        while True:
            now = datetime.datetime.now()
            with self._lock:
                due = [r for r in self._reminders if r["fire_at"] <= now]
                self._reminders = [r for r in self._reminders if r["fire_at"] > now]
            for r in due:
                self.speaker.say(f"Reminder: {r['message']}")
            time.sleep(1)


# ══════════════════════════════════════════════════════════════════════════════
#  SKILL HANDLERS
# ══════════════════════════════════════════════════════════════════════════════

def get_time() -> str:
    now = datetime.datetime.now()
    return f"The current time is {now.strftime('%I:%M %p')}."


def get_date() -> str:
    today = datetime.date.today()
    return f"Today is {today.strftime('%A, %B %d, %Y')}."


def get_weather(city: str = CONFIG["city"]) -> str:
    """Uses wttr.in — no API key required."""
    try:
        url = f"https://wttr.in/{city.replace(' ', '+')}?format=3"
        resp = requests.get(url, timeout=5)
        if resp.status_code == 200:
            return resp.text.strip()
        return f"Sorry, I couldn't fetch weather for {city}."
    except requests.RequestException:
        return "Network error while fetching weather."


def web_search(query: str) -> str:
    """Opens a DuckDuckGo search in the default browser."""
    url = f"https://duckduckgo.com/?q={requests.utils.quote(query)}"
    webbrowser.open(url)
    return f"I've opened a web search for: {query}"


def send_email(to: str, subject: str, body: str) -> str:
    cfg = CONFIG["email"]
    try:
        msg = MIMEMultipart()
        msg["From"] = cfg["sender"]
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))
        with smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"]) as server:
            server.starttls()
            server.login(cfg["sender"], cfg["password"])
            server.send_message(msg)
        return f"Email sent to {to}."
    except Exception as exc:
        return f"Failed to send email: {exc}"


def ask_openai(prompt: str) -> str:
    """Fall back to OpenAI GPT for general knowledge questions."""
    if not OPENAI_AVAILABLE or not CONFIG["openai_api_key"]:
        return "I don't have an answer for that. Try searching the web."
    try:
        client = openai.OpenAI(api_key=CONFIG["openai_api_key"])
        response = client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=[
                {"role": "system", "content": f"You are {CONFIG['name']}, a helpful voice assistant. Be concise."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=200,
        )
        return response.choices[0].message.content.strip()
    except Exception as exc:
        return f"AI error: {exc}"


# ══════════════════════════════════════════════════════════════════════════════
#  NATURAL LANGUAGE PARSER  (rule-based, no external dependency)
# ══════════════════════════════════════════════════════════════════════════════

def parse_reminder(text: str) -> Optional[tuple[str, int]]:
    """
    Parses patterns like:
      "remind me to call mom in 10 minutes"
      "set a reminder for 30 seconds – take a break"
    Returns (message, seconds) or None.
    """
    pattern = r"remind(?:er)?(?:\s+me)?(?:\s+to)?\s+(.+?)\s+in\s+(\d+)\s+(second|minute|hour)s?"
    m = re.search(pattern, text)
    if not m:
        return None
    msg, amount, unit = m.group(1), int(m.group(2)), m.group(3)
    multiplier = {"second": 1, "minute": 60, "hour": 3600}[unit]
    return msg, amount * multiplier


def parse_email(text: str) -> Optional[dict]:
    """
    Looks for patterns like:
      "send email to alice@example.com subject Hello body How are you"
    """
    to_m = re.search(r"to\s+(\S+@\S+\.\S+)", text)
    sub_m = re.search(r"subject\s+(.+?)\s+body", text)
    body_m = re.search(r"body\s+(.+)$", text)
    if to_m and body_m:
        return {
            "to": to_m.group(1),
            "subject": sub_m.group(1) if sub_m else "No Subject",
            "body": body_m.group(1),
        }
    return None


def parse_weather(text: str) -> Optional[str]:
    """Extracts city from 'weather in <city>'."""
    m = re.search(r"weather(?:\s+in)?\s+(.+)", text)
    return m.group(1).strip() if m else None


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN ASSISTANT
# ══════════════════════════════════════════════════════════════════════════════

class VoiceAssistant:
    def __init__(self, text_mode: bool = False):
        self.text_mode = text_mode or not STT_AVAILABLE
        self.speaker = Speaker()
        self.listener = Listener()
        self.reminders = ReminderManager(self.speaker)
        self.custom_cmds = {k.lower(): v for k, v in CONFIG["custom_commands"].items()}

    # ── Input ──────────────────────────────────────────────────────────────────
    def get_input(self) -> Optional[str]:
        if self.text_mode:
            try:
                raw = input("👤 You: ").strip()
                return raw.lower() if raw else None
            except (EOFError, KeyboardInterrupt):
                return "exit"
        return self.listener.listen()

    # ── Response dispatcher ────────────────────────────────────────────────────
    def respond(self, text: str) -> str:
        text = text.lower().strip()

        # --- Greetings ---
        if any(w in text for w in ("hello", "hi", "hey", "good morning", "good evening")):
            hour = datetime.datetime.now().hour
            greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
            return f"{greeting}! I'm {CONFIG['name']}. How can I help you?"

        # --- Time / Date ---
        if "time" in text and "weather" not in text:
            return get_time()
        if any(w in text for w in ("date", "today", "day is it")):
            return get_date()

        # --- Weather ---
        city = parse_weather(text)
        if city or "weather" in text:
            return get_weather(city or CONFIG["city"])

        # --- Reminder ---
        reminder = parse_reminder(text)
        if reminder:
            msg, secs = reminder
            self.reminders.add(msg, secs)
            unit = "seconds" if secs < 60 else "minutes" if secs < 3600 else "hours"
            val = secs if secs < 60 else secs // 60 if secs < 3600 else secs // 3600
            return f"Reminder set! I'll remind you to {msg} in {val} {unit}."

        # --- Email ---
        if "send email" in text or "send an email" in text:
            email_data = parse_email(text)
            if email_data:
                return send_email(**email_data)
            return "Please say: send email to <address> subject <subject> body <message>"

        # --- Web search ---
        for prefix in ("search for", "search", "look up", "find", "google"):
            if text.startswith(prefix):
                query = text[len(prefix):].strip()
                return web_search(query)

        # --- Open website ---
        if text.startswith("open "):
            site = text[5:].strip()
            url = f"https://{site}" if not site.startswith("http") else site
            webbrowser.open(url)
            return f"Opening {site}."

        # --- Custom commands ---
        for cmd, response in self.custom_cmds.items():
            if cmd in text:
                return response

        # --- Exit ---
        if any(w in text for w in ("bye", "goodbye", "exit", "quit", "stop", "shut down")):
            return "__EXIT__"

        # --- Fallback: OpenAI / generic ---
        return ask_openai(text)

    # ── Main loop ──────────────────────────────────────────────────────────────
    def run(self):
        self.speaker.say(
            f"Hello! I'm {CONFIG['name']}, your voice assistant. "
            f"{'Type' if self.text_mode else 'Say'} something to get started, "
            f"or {'type' if self.text_mode else 'say'} 'exit' to quit."
        )
        while True:
            user_input = self.get_input()
            if not user_input:
                continue
            response = self.respond(user_input)
            if response == "__EXIT__":
                self.speaker.say(f"Goodbye! Have a great day!")
                sys.exit(0)
            self.speaker.say(response)


# ══════════════════════════════════════════════════════════════════════════════
#  ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Voice Assistant")
    parser.add_argument(
        "--text", action="store_true",
        help="Use keyboard input instead of microphone (useful for testing)"
    )
    args = parser.parse_args()

    assistant = VoiceAssistant(text_mode=args.text)
    try:
        assistant.run()
    except KeyboardInterrupt:
        print("\n👋 Assistant stopped.")
