"""Phone Mic: receives mic audio from a phone browser and plays it into a virtual cable for OBS.

Run:  py server.py --list            (show output devices)
      py server.py --device "CABLE Input"
Then open http://<this PC's LAN IP>:8080 on the phone.
"""
import argparse
import shutil
import socket
import subprocess
from pathlib import Path

import numpy as np
import sounddevice as sd
from aiohttp import WSMsgType, web
from gtcrn_denoise import GtcrnDenoiser

PAGE = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
RATE = 48000
MAX_BACKLOG = RATE * 2 * 0.4  # keep at most ~400 ms queued so latency stays low
buf = bytearray()
MODE = "concert"  # set by --mode: dialogue, conference or concert (no processing)
enhancer = GtcrnDenoiser()  # GTCRN speech model (ONNX), used by dialogue and conference


def gate(block):  # conference: mute quiet blocks so room sound between speakers drops out
    # shortcut: fixed threshold (~-47 dBFS), make it adjustable if quiet speakers get cut
    return block if np.abs(block).mean() > 150 else np.zeros_like(block)


def denoise(data):
    out = np.frombuffer(enhancer.process(data), dtype=np.int16)
    if MODE == "conference":  # gate in 10 ms blocks
        out = np.concatenate([gate(out[i:i + 480]) for i in range(0, len(out), 480)]) if len(out) else out
    return out.tobytes()


def play(outdata, frames, _time, _status):
    need = frames * 2  # mono int16
    data = bytes(buf[:need])
    del buf[:need]
    outdata[:] = data.ljust(need, b"\0")  # silence when the phone stalls


MANIFEST = ('{"name": "Phone Mic", "short_name": "Phone Mic", "start_url": "/", "display": "standalone",'
            ' "background_color": "#111111", "theme_color": "#111111",'
            ' "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}')
ICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="22" fill="#111"/>'
        '<rect x="38" y="16" width="24" height="44" rx="12" fill="#2e7d32"/>'
        '<path d="M26 50a24 24 0 0 0 48 0" fill="none" stroke="#2e7d32" stroke-width="6"/>'
        '<line x1="50" y1="74" x2="50" y2="84" stroke="#2e7d32" stroke-width="6"/></svg>')


async def index(_request):
    return web.Response(text=PAGE, content_type="text/html")


async def manifest(_request):
    return web.Response(text=MANIFEST, content_type="application/manifest+json")


async def icon(_request):
    return web.Response(text=ICON, content_type="image/svg+xml")


async def ws(request):
    sock = web.WebSocketResponse()
    await sock.prepare(request)
    async for msg in sock:
        if msg.type == WSMsgType.BINARY:
            buf.extend(msg.data if MODE == "concert" else denoise(msg.data))
            if len(buf) > MAX_BACKLOG:
                del buf[: len(buf) - int(MAX_BACKLOG)]
    return sock


def find_device(name):
    # Same device shows up under MME, DirectSound and WASAPI; DirectSound resamples for us.
    matches = [i for i, d in enumerate(sd.query_devices())
               if name in d["name"] and d["max_output_channels"] > 0]
    for i in matches:
        if "DirectSound" in sd.query_hostapis(sd.query_devices(i)["hostapi"])["name"]:
            return i
    return matches[0] if matches else name


def lan_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("8.8.8.8", 80))  # no packet is sent; just picks the LAN interface
        return s.getsockname()[0]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--list", action="store_true", help="list output devices and exit")
    p.add_argument("--device", default="CABLE Input", help="output device name (substring)")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--ip", default=None, help="address to show the phone (the app passes the hotspot address)")
    p.add_argument("--usb", action="store_true",
                   help="phone connected by USB cable (USB debugging on): tunnel with adb")
    p.add_argument("--mode", choices=["dialogue", "conference", "concert"], default="concert",
                   help="dialogue: speech cleaning (GTCRN); conference: + gate for the speaker; concert: no processing")
    a = p.parse_args()
    global MODE
    MODE = a.mode

    if a.list:
        for i, d in enumerate(sd.query_devices()):
            if d["max_output_channels"] > 0:
                print(i, d["name"], "|", sd.query_hostapis(d["hostapi"])["name"])
        return

    stream = sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16",
                                device=find_device(a.device), callback=play, blocksize=960)
    stream.start()
    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/ws", ws), web.get("/manifest.json", manifest),
                    web.get("/icon.svg", icon)])
    if a.usb:
        adb = shutil.which("adb") or "adb"  # adb must be on PATH (Android SDK platform-tools)
        subprocess.run([adb, "reverse", f"tcp:{a.port}", f"tcp:{a.port}"], check=True)
        print(f"USB mode: on the phone open http://localhost:{a.port}  -> playing into '{a.device}'", flush=True)
    else:
        print(f"Open on phone: http://{a.ip or lan_ip()}:{a.port}  -> playing into '{a.device}'", flush=True)  # app reads this line
    web.run_app(app, host="0.0.0.0", port=a.port, print=None)


if __name__ == "__main__":
    main()
