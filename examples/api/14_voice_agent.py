"""A voice agent that answers the phone: it listens (Whisper), decides what to
say, and speaks (Piper), and the caller can interrupt it.

    pip install 'simple-phone[tts,stt]'
    python 14_voice_agent.py       # SIP port 5072; Ctrl+C quits

Call sip:1002@127.0.0.1:5072 from a softphone. reply() is where your model
goes: it gets the whole conversation and returns the next sentence.
"""

import asyncio
import contextlib

from simple_phone import AsyncPhone, PhoneError
from simple_phone.media import PiperTTS, WhisperSTT

GREETING = "Hello, this is the bakery. How can I help you?"
NOTHING_HEARD = "Are you still there?"
GOODBYE = "Thank you for calling. Goodbye."


async def reply(conversation):
    """The agent's next sentence, or None to end the call. Replace this with a
    call to a language model; `conversation` is [(who, text), ...]."""
    text = conversation[-1][1].lower()
    if any(word in text for word in ("bye", "thank", "that's all")):
        return None
    if any(word in text for word in ("open", "close", "hour", "time")):
        return "We are open every day, from seven in the morning to eight at night."
    if "order" in text or "cake" in text:
        return "I can note that down. What would you like, and for which day?"
    return "I understand. Is there anything else?"


async def agent(event):
    call = event.call
    conversation = [("agent", GREETING)]
    await call.answer()
    with contextlib.suppress(PhoneError):  # the caller may hang up at any time
        await call.say(GREETING, interrupt=True)
        silences = 0
        while silences < 2:
            heard = await call.listen(timeout=10)
            if not heard:
                silences += 1
                await call.say(NOTHING_HEARD, interrupt=True)
                continue
            silences = 0
            conversation.append(("caller", heard))
            answer = await reply(conversation)
            if answer is None:
                break
            conversation.append(("agent", answer))
            await call.say(answer, interrupt=True)
        await call.say(GOODBYE)
        await call.hangup()
    for who, text in conversation:
        print(f"{who:>6}: {text}")


async def main():
    tts, stt = PiperTTS(), WhisperSTT("base")  # downloaded the first time
    await tts.load()
    await stt.load()
    phone = AsyncPhone(
        server="127.0.0.1",
        user="1002",
        register=False,
        local_port=5072,
        tts=tts,
        stt=stt,
    )
    async with phone:
        phone.on(AsyncPhone.Incoming)(agent)
        print("Agent at", phone.uri, "(Ctrl+C quits)")
        await phone.serve()


with contextlib.suppress(KeyboardInterrupt):
    asyncio.run(main())
