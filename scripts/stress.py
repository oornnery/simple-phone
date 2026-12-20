"""Stress: many calls at once on one machine, each with a WAV, AMD and a
two-way recording. Not part of the fast suite; CI runs it once.

    python scripts/stress.py [--calls 60] [--seconds 10] [--rounds 2]

Exits with 1 when a call fails, gets the wrong AMD verdict, loses audio or
leaves an incomplete recording, or when the phone takes too long to close.
"""

import argparse
import asyncio
import resource
import tempfile
import time
import wave
from pathlib import Path

from simple_phone import AsyncPhone, Limits
from simple_phone.media import noise, save_wav

PACKETS_PER_SECOND = 50
CLOSE_LIMIT = 10  # seconds


async def one_call(phone, uri, seconds, recording):
    """What went wrong in the call, or None."""
    async with phone.call(uri) as call:
        await call.record(recording, mix="stereo")
        amd = await call.amd(timeout=seconds)
        await asyncio.sleep(seconds)
    report = await call.ended(timeout=10)
    with wave.open(str(recording)) as wav:
        recorded = wav.getnframes() / wav.getframerate()
    received = report.stats.rx_packets
    if amd.result != "machine":
        return f"AMD said {amd.result}: {amd.reason}"
    if received < seconds * PACKETS_PER_SECOND * 0.9:
        return f"only {received} packets received in {seconds} s"
    if recorded < seconds * 0.9:
        return f"only {recorded:.1f} s recorded in {seconds} s"
    return None


async def stress(calls, seconds, rounds, folder):
    greeting = save_wav(folder / "greeting.wav", noise(4))
    failures = []
    phone = AsyncPhone(
        server="127.0.0.1",
        user="1001",
        register=False,
        media="wav",
        wav=str(greeting),
        rtp_range=calls * 2 + 20,
        limits=Limits(max_calls=calls, calls_per_second=20),
    )
    async with phone:
        far = await phone.account(user="1002")
        far.on(AsyncPhone.Incoming)(lambda e: e.call.answer())
        for number in range(1, rounds + 1):
            started, cpu = time.monotonic(), time.process_time()
            results = await asyncio.gather(
                *(
                    one_call(phone, far.uri, seconds, folder / f"{i}.wav")
                    for i in range(calls)
                ),
                return_exceptions=True,
            )
            bad = [repr(r) if isinstance(r, Exception) else r for r in results if r]
            failures += bad
            elapsed = time.monotonic() - started
            load = (time.process_time() - cpu) / elapsed
            memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
            print(
                f"round {number}: {calls - len(bad)}/{calls} calls good,"
                f" {elapsed:.0f} s, {load:.0%} of a core, peak {memory} MB"
            )
        closing = time.monotonic()
    closing = time.monotonic() - closing
    print(f"closed in {closing:.1f} s")
    if closing > CLOSE_LIMIT:
        failures.append(f"closing took {closing:.1f} s")
    return failures


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--calls", type=int, default=60)
    parser.add_argument("--seconds", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        failures = asyncio.run(
            stress(args.calls, args.seconds, args.rounds, Path(folder))
        )
    for failure in failures:
        print("FAILED:", failure)
    raise SystemExit(bool(failures))


if __name__ == "__main__":
    main()
