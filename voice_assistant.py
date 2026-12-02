"""Voice assistant: mic -> ElevenLabs speech-to-text -> Gemini -> ElevenLabs speech.

Copy .env.example to .env and fill in the keys, then: python voice_assistant.py
Speak after "Listening...", pause when finished. Say "bye" or press Ctrl+C to quit.
"""

import io
import os
import re
import sys
import wave
import time
import xml.etree.ElementTree as ET
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
import numpy as np
import requests
try:
    import sounddevice as sd
except (ImportError, OSError):  # no PortAudio (e.g. Vercel); the web server doesn't need it
    sd = None

RATE = 16000
FRAME_MS = 30
MAX_SECONDS = 20
START_TIMEOUT = 8
SILENCE_SECONDS = 0.9
QUIT = {"quit", "exit", "goodbye", "good bye", "bye"}
SYSTEM = (
    "You are a voice assistant. Reply in plain spoken sentences, usually one or two. "
    "No markdown, lists, or emoji. If you are unsure, say so briefly."
)

class ApiError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def env(name, default):
    """Env var, falling back to default when unset OR empty."""
    return (os.environ.get(name) or "").strip() or default

def load_env(path=None):
    path = Path(path) if path else Path(__file__).with_name(".env")
    if not path.exists():
        return
    with open(path, encoding="utf-8-sig") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:]
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] in "\"'":
                quote = value[0]
                end = value.find(quote, 1)
                if end != -1 and (end == len(value) - 1 or value[end + 1 :].lstrip().startswith("#")):
                    value = value[1:end]
                else:
                    value = value.split(" #", 1)[0].strip()
            else:
                value = value.split(" #", 1)[0].strip()
            if not os.environ.get(key):
                os.environ[key] = value


def need(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Missing {name}. Copy .env.example to .env and set it.")
    return value


def rms(chunk):
    return float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))


def get_threshold():
    """Use VOICE_THRESHOLD if set, otherwise measure room noise for ~0.6s."""
    raw = (os.environ.get("VOICE_THRESHOLD") or "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            sys.exit("VOICE_THRESHOLD must be a number, e.g. 600.")
    frame = int(RATE * FRAME_MS / 1000)
    levels = []
    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=frame) as stream:
        for _ in range(int(0.6 / (FRAME_MS / 1000))):
            chunk, _ = stream.read(frame)
            levels.append(rms(chunk))
    return max(300.0, 3 * float(np.mean(levels)))


def record(threshold):
    """Record one utterance. Returns int16 mono samples, or None on timeout."""
    frame = int(RATE * FRAME_MS / 1000)
    step = FRAME_MS / 1000
    silence_need = int(SILENCE_SECONDS / step)
    start_need = int(START_TIMEOUT / step)
    max_frames = int(MAX_SECONDS / step)
    min_loud = 3                      # loud frames in a row before it counts as speech
    preroll = deque(maxlen=10)        # ~300 ms kept from before speech starts
    frames, speaking, quiet, waited, loud_run = [], False, 0, 0, 0

    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=frame) as stream:
        while len(frames) < max_frames:
            chunk, _ = stream.read(frame)
            chunk = chunk.copy()
            loud = rms(chunk) >= threshold
            if not speaking:
                preroll.append(chunk)
                loud_run = loud_run + 1 if loud else 0
                if loud_run >= min_loud:
                    speaking, quiet = True, 0
                    frames.extend(preroll)
                else:
                    waited += 1
                    if waited >= start_need:
                        return None
                continue
            frames.append(chunk)
            if loud:
                quiet = 0
            else:
                quiet += 1
                if quiet >= silence_need:
                    break
        else:
            print("(hit the time limit, cutting off)")
    return np.concatenate(frames) if frames else None


def wav_bytes(samples):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(RATE)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


def api_error(response, label):
    if response.ok:
        return
    detail = response.text[:300].replace("\n", " ")
    status = response.status_code
    if status == 400 and "API_KEY_INVALID" in response.text:
        status = 401
    raise ApiError(f"{label} failed ({response.status_code}): {detail}", status)


def post(url, label, retries=1, **kwargs):
    """POST with one retry on network errors, 429 and 5xx."""
    for attempt in range(retries + 1):
        try:
            response = requests.post(url, timeout=60, **kwargs)
        except requests.RequestException:
            if attempt == retries:
                raise
            time.sleep(1.5)
            continue
        if response.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            time.sleep(1.5)
            continue
        api_error(response, label)
        return response


def transcribe_audio(data, api_key, filename="speech.wav", mime="audio/wav"):
    response = post(
        "https://api.elevenlabs.io/v1/speech-to-text",
        "Speech-to-text",
        headers={"xi-api-key": api_key},
        files={"file": (filename, data, mime)},
        data={
            "model_id": env("ELEVENLABS_STT_MODEL", "scribe_v2"),
            "timestamps_granularity": "none",
            "tag_audio_events": "false",
        },
    )
    try:
        return (response.json().get("text") or "").strip()
    except ValueError:
        raise ApiError("Speech-to-text returned invalid JSON")


def transcribe(samples, api_key):
    return transcribe_audio(wav_bytes(samples), api_key)


TOOLS = [
    {
        "functionDeclarations": [
            {
                "name": "get_weather",
                "description": "Get current live weather for a city or location.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"location": {"type": "STRING", "description": "City name, e.g. Tokyo or New York"}},
                    "required": ["location"],
                },
            },
            {
                "name": "search_news",
                "description": "Search recent and real-time news, sports scores, stocks, or current events.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"query": {"type": "STRING", "description": "Search query"}},
                    "required": ["query"],
                },
            },
        ]
    }
]


def run_tool(name, args):
    try:
        if name == "get_weather":
            loc = (args.get("location") or "").strip()
            if not loc:
                return "No location provided."
            r = requests.get(f"https://wttr.in/{quote(loc)}?format=%l:+%C,+%t,+humidity+%h,+wind+%w", timeout=10)
            return r.text.strip() if r.ok and r.text.strip() else "Weather lookup failed."
        if name == "search_news":
            query = (args.get("query") or "").strip()
            if not query:
                return "No query provided."
            r = requests.get(
                "https://news.google.com/rss/search",
                params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=10,
            )
            if not r.ok:
                return "News search failed."
            root = ET.fromstring(r.text)
            items = [
                f"{it.findtext('title', '').strip()} ({it.findtext('pubDate', '').strip()})"
                for it in root.findall(".//item")[:5]
                if it.findtext("title")
            ]
            return "\n".join(items) if items else "No recent news found."
    except Exception as exc:
        return f"Tool error: {exc}"
    return f"Unknown tool: {name}"


def complete(messages, api_key):
    model = env("GEMINI_MODEL", "gemini-3.5-flash-lite")
    now = datetime.now().astimezone().strftime("%A, %Y-%m-%d %H:%M %Z")
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    system = f"{system}\nCurrent local date and time: {now}."
    contents = [
        {
            "role": "model" if m["role"] == "assistant" else "user",
            "parts": [{"text": m["content"]}],
        }
        for m in messages
        if m["role"] != "system"
    ]
    for _ in range(3):
        response = post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            "Gemini",
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": contents,
                "tools": TOOLS,
                "generationConfig": {"temperature": 0.7, "maxOutputTokens": 2048},
            },
        )
        try:
            data = response.json()
        except ValueError:
            raise ApiError("Gemini returned invalid JSON")

        candidates = data.get("candidates") or []
        if not candidates:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "unknown")
            raise ApiError(f"Gemini gave no answer (blocked: {reason})")
        candidate = candidates[0]
        model_content = candidate.get("content") or {}
        parts = model_content.get("parts") or []
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if calls:
            contents.append(model_content)
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                **({"id": c["id"]} if "id" in c else {}),
                                "name": c["name"],
                                "response": {"result": run_tool(c["name"], c.get("args") or {})},
                            }
                        }
                        for c in calls
                    ],
                }
            )
            continue
        text = "".join(part.get("text", "") for part in parts).strip()
        if not text:
            raise ApiError(f"Gemini returned empty text (finishReason: {candidate.get('finishReason')})")
        return text
    raise ApiError("Gemini did not produce a final text answer")


def synthesize(text, api_key, voice_id, output_format="pcm_16000"):
    response = post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        "Text-to-speech",
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        params={"output_format": output_format},
        json={
            "text": text,
            "model_id": env("ELEVENLABS_TTS_MODEL", "eleven_flash_v2_5"),
        },
    )
    if not response.content:
        raise ApiError("Text-to-speech returned no audio")
    return response.content


def speak(text, api_key, voice_id):
    raw = synthesize(text, api_key, voice_id, "pcm_16000")
    samples = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16)
    if samples.size == 0:
        raise ApiError("Text-to-speech returned no audio")
    sd.play(samples, RATE)
    sd.wait()
    time.sleep(0.4)  # let room echo / Bluetooth lag die down before listening again


def is_quit(text):
    cleaned = re.sub(r"[^a-z\s]", "", text.lower()).strip()
    return cleaned in QUIT


def main():
    if sd is None:
        sys.exit("sounddevice / PortAudio is not available on this machine.")
    load_env()
    el_key = need("ELEVENLABS_API_KEY")
    llm_key = need("GEMINI_API_KEY")
    voice = env("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")
    try:
        threshold = get_threshold()
    except sd.PortAudioError as exc:
        sys.exit(f"Can't open the microphone: {exc}")
    messages = [{"role": "system", "content": SYSTEM}]
    print("Voice assistant ready. Speak after the prompt. Say 'bye' or Ctrl+C to quit.\n")

    while True:
        try:
            print("Listening...")
            samples = record(threshold)
            if samples is None:
                print("(no speech)\n")
                continue
            heard = transcribe(samples, el_key)
            if not heard:
                print("(couldn't make out the words)\n")
                continue
            print(f"You: {heard}")
            if is_quit(heard):
                print("Assistant: Goodbye.")
                try:
                    speak("Goodbye.", el_key, voice)
                except Exception:
                    pass
                break
            user_msg = {"role": "user", "content": heard}
            reply = complete(messages + [user_msg], llm_key)
            messages.extend([user_msg, {"role": "assistant", "content": reply}])
            del messages[1:-10]
            print(f"Assistant: {reply}\n")
            speak(reply, el_key, voice)
        except KeyboardInterrupt:
            sd.stop()
            print("\nStopped.")
            break
        except ApiError as exc:
            if exc.status in (401, 403):
                sys.exit(f"{exc}\nCheck your API key in .env.")
            print(f"Error: {exc}\n")
        except sd.PortAudioError as exc:
            sys.exit(f"Audio device problem: {exc}\nCheck your mic/speakers.")
        except (requests.RequestException, ValueError) as exc:
            print(f"Error: {exc}\n")


if __name__ == "__main__":
    main()
