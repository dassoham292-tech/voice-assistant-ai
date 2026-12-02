# Voice assistant

Listens on the microphone, transcribes with ElevenLabs, replies with Gemini, and speaks the reply with ElevenLabs.

## screenshots

### The Dashboard

<img width="1151" height="847" alt="The landing page" src="https://github.com/user-attachments/assets/970cecc8-0d80-45a8-860c-905a067c3d3d" />


### All the conversations are stored, but get deleted after closing the website

<img width="1145" height="846" alt="The previous conversations" src="https://github.com/user-attachments/assets/6443fc20-0583-4dd5-a5c5-4bc6ca9a120b" />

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
