"""A minimal server for the heads: listens, decides when someone finished
talking, and answers through a Responder (brain.py).

    python server.py --echo        # plays back what it heard (start here)
    python server.py --beep        # beeps after each utterance
    python server.py --pipeline    # your STT -> brain -> TTS (my_pipeline.py)

Heads on the same network find it over mDNS (_robohead._tcp); no address to
type in. Test without hardware: `python fake_device.py` in another terminal.
"""

import argparse
import asyncio
import logging
import socket
import time
from pathlib import Path

from websockets.asyncio.server import ServerConnection, serve

import protocol
from audio import save_wav
from brain import Beep, Echo, Responder
from head import Head

log = logging.getLogger("starter")


async def converse(head: Head, responder: Responder, save: Path | None, drive: bool):
    """One head's whole session: each utterance in, a reply out."""
    async for utterance in head.utterances():
        rate = head.hello.mic_rate
        if drive and not (head.driving_jaw or head.driving_eyes):
            await head.take_over(jaw=True, eyes=False)
        if save:
            save_wav(save / time.strftime(f"{head.name.replace(':', '')}-%Y%m%d-%H%M%S.wav"), utterance, rate)
        started = time.monotonic()
        try:
            # Responders may block (network calls, models): keep the loop free.
            reply = await asyncio.to_thread(responder.respond, utterance, rate, head.name)
        except Exception:
            log.exception("%s: responder failed", head.name)
            reply = None
        if reply is None:
            # Nothing to say: the head is still listening, so carry on.
            head.listening = True
            head.endpointer.reset()
            continue
        log.info("%s: reply ready in %.2f s", head.name, time.monotonic() - started)
        await head.say(*reply)


def lan_ip() -> str:
    """The address other machines on the LAN reach us at (sends nothing)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]


async def advertise(port: int):
    """Announce the server over mDNS so heads find it by themselves."""
    from zeroconf import IPVersion
    from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf
    ip = lan_ip()
    info = AsyncServiceInfo(protocol.MDNS_TYPE, f"Head server ({socket.gethostname()}).{protocol.MDNS_TYPE}",
                            addresses=[socket.inet_aton(ip)], port=port,
                            properties={"path": "/ws", "protocol": str(protocol.PROTOCOL)})
    zc = AsyncZeroconf(ip_version=IPVersion.V4Only)
    await zc.async_register_service(info)
    log.info("advertising %s at %s:%d", protocol.MDNS_TYPE, ip, port)
    return zc


def make_responder(args) -> Responder:
    if args.pipeline:
        from my_pipeline import make_pipeline
        return make_pipeline()
    return Beep() if args.beep else Echo()


async def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--echo", action="store_true", help="play back what it heard (the default)")
    mode.add_argument("--beep", action="store_true", help="beep after each utterance")
    mode.add_argument("--pipeline", action="store_true", help="answer with my_pipeline.py")
    p.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)
    p.add_argument("--drive", action="store_true", help="move the jaw from the server, for heads that allow it")
    p.add_argument("--save", type=Path, metavar="DIR", help="save each utterance as a WAV here")
    p.add_argument("--no-mdns", action="store_true", help="don't advertise on the LAN")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    responder = make_responder(args)

    async def handler(ws: ServerConnection):
        log.info("head connected from %s", ws.remote_address[0])
        await converse(Head(ws), responder, args.save, args.drive)
        log.info("head from %s disconnected", ws.remote_address[0])

    async with serve(handler, "0.0.0.0", args.port, max_size=2 ** 20):
        log.info("listening on ws://0.0.0.0:%d/ws (%s)", args.port, type(responder).__name__)
        zc = None if args.no_mdns else await advertise(args.port)
        try:
            await asyncio.Future()
        finally:
            if zc:
                await zc.async_close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
