import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from room import Turn


class BufferedPlaybackTests(unittest.IsolatedAsyncioTestCase):
    def make_turn(self):
        turn = Turn.__new__(Turn)
        head = SimpleNamespace(played=asyncio.Event())
        turn.room = SimpleNamespace(
            name=lambda h: "test head", cue=lambda h, text: 0, blinks_silently=lambda h: False,
            heads={}, _pose=lambda *a, **k: False, _unpose=lambda *a: None,
            ai=SimpleNamespace(memory=lambda: "test", tts_rate=24000))
        turn.responder = head
        turn.audio = asyncio.Queue()
        turn.cancelled = threading.Event()
        turn.relay = turn.deep = turn.unison = turn.song = False
        turn.checking = None
        turn.recital = []
        turn.answer = ["First.", "Second."]
        turn.heard = ""
        turn.times = {}
        turn.t0 = time.monotonic()
        return turn

    async def test_audio_starts_with_the_first_piece(self):
        turn = self.make_turn()
        reply = SimpleNamespace(begin=AsyncMock(), write=AsyncMock(), end=AsyncMock())
        await turn.audio.put((b"first", "First."))
        playing = asyncio.create_task(turn.play(lambda head: reply))
        try:
            for _ in range(10):
                if reply.begin.await_count:
                    break
                await asyncio.sleep(0)
            reply.begin.assert_awaited_once()
            await turn.audio.put((b"second", "Second."))
            await turn.audio.put(None)
            self.assertEqual(await playing, "First. Second.")
            self.assertEqual([c.args[0] for c in reply.write.await_args_list],
                             [b"first", b"second"])
            reply.end.assert_awaited_once()
        finally:
            if not playing.done():
                playing.cancel()
                await asyncio.gather(playing, return_exceptions=True)

    async def test_cancelled_reply_stops(self):
        turn = self.make_turn()
        reply = SimpleNamespace(begin=AsyncMock(), write=AsyncMock(), end=AsyncMock())
        await turn.audio.put((b"first", "First."))
        playing = asyncio.create_task(turn.play(lambda head: reply))
        try:
            for _ in range(10):
                if reply.begin.await_count:
                    break
                await asyncio.sleep(0)
            turn.cancelled.set()
            await turn.audio.put(None)
            await playing
            self.assertEqual([c.args[0] for c in reply.write.await_args_list], [b"first"])
        finally:
            if not playing.done():
                playing.cancel()
                await asyncio.gather(playing, return_exceptions=True)

    async def test_waits_for_the_addressed_check(self):
        for said_to_us in (True, False):
            turn = self.make_turn()
            verdict = threading.Event()

            def check():
                verdict.wait(2)
                if not said_to_us:
                    turn.cancel()
            turn.checking = threading.Thread(target=check)
            turn.checking.start()
            reply = SimpleNamespace(begin=AsyncMock(), write=AsyncMock(), end=AsyncMock())
            await turn.audio.put((b"first", "First."))
            await turn.audio.put(None)
            playing = asyncio.create_task(turn.play(lambda head: reply))
            await asyncio.sleep(0.05)
            reply.begin.assert_not_awaited()  # the audio's ready, the verdict isn't
            verdict.set()
            self.assertEqual(await playing, "First. Second." if said_to_us else "")
            self.assertEqual(reply.begin.await_count, int(said_to_us))

    async def test_empty_reply_never_starts(self):
        turn = self.make_turn()
        await turn.audio.put(None)
        send_reply = unittest.mock.Mock()
        self.assertEqual(await turn.play(send_reply), "")
        send_reply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
