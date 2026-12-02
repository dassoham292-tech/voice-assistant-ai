# Voice assistant

Listens on the microphone, transcribes with ElevenLabs, replies with Gemini, and speaks the reply with ElevenLabs.

## Screenshots

<p align="center">
  <img src=<img width="1151" height="847" alt="Screenshot 2026-12-02 170453" src="https://github.com/user-attachments/assets/2b17e8c9-0fae-46b0-be63-d0ed3c8aa0ec" />
 alt="Voice Assistant welcome screen" width="49%">
  <img src=<img width="1145" height="846" alt="Screenshot 2026-12-02 170527" src="https://github.com/user-attachments/assets/a183d56f-9a18-4edd-b445-1550c9fccae9" />
 alt="Voice Assistant conversation screen" width="49%">
</p>

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env   # Windows: copy .env.example .env
```

Set `ELEVENLABS_API_KEY` and `GEMINI_API_KEY` in `.env`. Create the Gemini key at [Google AI Studio](https://aistudio.google.com/apikey). Change `GEMINI_MODEL` if you want a different Gemini model.

## Run the screen

```bash
python server.py
```

Open http://127.0.0.1:8765. Tap the microphone, speak, then pause. Say "bye" to end. The menu holds this session, and search filters those lines.

## Run in the terminal

```bash
python voice_assistant.py
```

Speak after `Listening...`, then pause. Say "bye" or press Ctrl+C to quit. If the room is noisy, raise `VOICE_THRESHOLD`.
