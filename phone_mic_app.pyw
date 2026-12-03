"""Phone Mic app: start/stop the phone-mic server, scan the QR code, and record the mic to a WAV file."""
import base64
import ctypes
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import wave

import qrcode
import sounddevice as sd

FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(sys.executable) if FROZEN else HERE  # folder the exe lives in
ICON = os.path.join(getattr(sys, "_MEIPASS", HERE), "icon.ico")
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: don't pop up a console for the server
SCALE = 1.0  # set from the screen's DPI at start-up; every size below goes through px()

# Palette: near-black, one accent, quiet greys
BG, SURFACE, LINE = "#0c0c0c", "#171717", "#262626"
TEXT, MUTED, DIM = "#f2f2f2", "#8f8f8f", "#5a5a5a"
RED, GREEN, REC = "#e53935", "#43a047", "#ef5350"
FONT = ("Segoe UI", 10)
MODES = {  # mode name -> what it does, shown under the buttons
    "dialogue": "Voices: AI speech cleaning. Good for talks and speech.",
    "conference": "Speaker focus: speech cleaning and a gate. Quiet room sound is cut.",
    "concert": "Everything: no processing. Keeps singers and instruments.",
}


def px(n):  # design size in 96-dpi pixels -> real pixels on this screen
    return round(n * SCALE)


def cable_output():
    names = [i for i, d in enumerate(sd.query_devices()) if "CABLE Output" in d["name"] and d["max_input_channels"] > 0]
    if not names:
        raise ValueError("CABLE Output not found (is VB-Audio Virtual Cable installed?)")
    for i in names:  # DirectSound resamples for us, same as the server
        if "DirectSound" in sd.query_hostapis(sd.query_devices(i)["hostapi"])["name"]:
            return i
    return names[0]


HOTSPOT_IP = "192.168.137.1"  # Windows' fixed address for a laptop hotspot
# Turns the Windows mobile hotspot on or off through the WinRT tethering API, and reports its state.
HOTSPOT_PS = r'''
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$t = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Await($op, $type) { $n = $t.MakeGenericMethod($type).Invoke($null, @($op)); $n.Wait(-1) | Out-Null; $n.Result }
[void][Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType=WindowsRuntime]
[void][Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType=WindowsRuntime]
$profile = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
$mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($profile)
$type = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult]
if ('__ACTION__' -eq 'on') { $r = Await ($mgr.StartTetheringAsync()) $type; "result: " + $r.Status }
if ('__ACTION__' -eq 'off') { $r = Await ($mgr.StopTetheringAsync()) $type; "result: " + $r.Status }
$cfg = $mgr.GetCurrentAccessPointConfiguration()
"state: " + $mgr.TetheringOperationalState
"ssid: " + $cfg.Ssid
"pass: " + $cfg.Passphrase
'''


def run_hotspot(action):  # 'on' or 'off' -> dict with state, ssid, pass; None if Windows refused
    script = HOTSPOT_PS.replace("__ACTION__", action)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
                             capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    info = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
    return info if "state" in info else None


def wifi_connected():  # True when a Wi-Fi adapter is joined to a network
    out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True,
                         creationflags=NO_WINDOW).stdout
    return re.search(r"^\s*State\s*:\s*connected", out, re.M) is not None


def heading(parent, text):
    return tk.Label(parent, text=text, bg=BG, fg=MUTED, font=("Segoe UI Semibold", 9), anchor="w")


def rule(parent):
    return tk.Frame(parent, bg=LINE, height=1)


class App:
    def __init__(self, root):
        self.root = root
        self.proc = None
        self.rec = None  # (stream, wav, path) while recording
        self.hotspot_on = False
        self.lines = queue.Queue()
        root.title("Phone Mic")
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        try:
            root.iconbitmap(ICON)
        except tk.TclError:
            pass

        pad = tk.Frame(root, bg=BG, padx=px(36), pady=px(22))
        pad.pack(fill="both", expand=True)
        tk.Label(pad, text="Phone Mic", bg=BG, fg=TEXT, font=("Segoe UI Semibold", 22)).pack(anchor="w")
        tk.Label(pad, text="Your phone, as a microphone for OBS, Teams and more", bg=BG, fg=MUTED,
                 font=FONT).pack(anchor="w", pady=(px(4), 0))

        # Main button: one round control, red to start, grey while running
        d = px(160)
        self.big = tk.Canvas(pad, width=px(468), height=d + px(12), bg=BG, highlightthickness=0, cursor="hand2")
        self.big.pack(pady=(px(20), 0))
        cx = px(468) // 2
        self.big.create_oval(cx - d // 2 - px(10), px(2), cx + d // 2 + px(10), d + px(10), fill=SURFACE, outline="")
        self.circle = self.big.create_oval(cx - d // 2, px(12), cx + d // 2, d + px(12), fill=RED, outline="")
        self.big_text = self.big.create_text(cx, px(12) + d // 2, text="START", fill=TEXT,
                                             font=("Segoe UI Semibold", 18))
        self.big.bind("<Button-1>", lambda _e: self.toggle())

        status_row = tk.Frame(pad, bg=BG)
        status_row.pack(pady=(px(6), 0))
        self.dot = tk.Canvas(status_row, width=px(10), height=px(10), bg=BG, highlightthickness=0)
        self.dot.pack(side="left")
        self.dot_id = self.dot.create_oval(px(1), px(1), px(9), px(9), fill=DIM, outline="")
        self.status = tk.Label(status_row, text="Not running", bg=BG, fg=MUTED, font=FONT)
        self.status.pack(side="left", padx=(px(8), 0))

        rule(pad).pack(fill="x", pady=(px(18), px(18)))

        # Connect: QR code and address
        heading(pad, "CONNECT YOUR PHONE").pack(fill="x")
        row = tk.Frame(pad, bg=BG)
        row.pack(fill="x", pady=(px(14), 0))
        self.qr_size = px(120)
        self.qr = tk.Canvas(row, width=self.qr_size + px(16), height=self.qr_size + px(16), bg=BG,
                            highlightthickness=0)
        self.qr.pack(side="left")
        self.draw_card()
        info = tk.Frame(row, bg=BG)
        info.pack(side="left", padx=(px(20), 0), fill="x", expand=True)
        tk.Label(info, text="Scan the code with your phone's camera, or type the address into Chrome.",
                 bg=BG, fg=MUTED, font=("Segoe UI", 9), wraplength=px(230), justify="left").pack(anchor="w")
        self.address = tk.Label(info, text="Start the mic to see the address", bg=BG, fg=TEXT,
                                font=("Consolas", 10), wraplength=px(230), justify="left")
        self.address.pack(anchor="w", pady=(px(14), 0))
        self.hs_btn = tk.Button(info, text="Turn on hotspot", bg=SURFACE, fg=TEXT, activebackground="#222222",
                                activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0, font=FONT,
                                padx=px(12), pady=px(6), cursor="hand2", command=self.toggle_hotspot)
        self.hs_btn.pack(anchor="w", pady=(px(14), 0))
        self.hs_info = tk.Label(info, text="", bg=BG, fg=MUTED, font=("Consolas", 9), wraplength=px(230),
                                justify="left")
        self.hs_info.pack(anchor="w", pady=(px(6), 0))

        # Sound profile: one segmented control
        heading(pad, "SOUND PROFILE").pack(fill="x", pady=(px(20), 0))
        seg = tk.Frame(pad, bg=SURFACE, padx=px(4), pady=px(4))
        seg.pack(fill="x", pady=(px(12), 0))
        self.mode = tk.StringVar(value="dialogue")
        self.pills = {}
        for m in MODES:
            button = tk.Radiobutton(seg, text=m.capitalize(), value=m, variable=self.mode, indicatoron=0,
                                    bg=SURFACE, fg=TEXT if m == "dialogue" else MUTED, selectcolor="#2e2e2e", activebackground="#1f1f1f",
                                    activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0,
                                    font=FONT, pady=px(9), cursor="hand2")
            button.pack(side="left", expand=True, fill="x")
            self.pills[m] = button
        self.mode.trace_add("write", self.on_mode)

        rule(pad).pack(fill="x", pady=(px(16), px(16)))

        # Footer: OBS device and record
        footer = tk.Frame(pad, bg=BG)
        footer.pack(fill="x")
        left = tk.Frame(footer, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text="OBS device", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        self.device = tk.Entry(left, bg=SURFACE, fg=TEXT, insertbackground=TEXT, relief="flat", bd=px(9),
                               font=FONT)
        self.device.insert(0, "CABLE Input")
        self.device.pack(fill="x", pady=(px(6), 0), ipady=px(2))
        self.rec_btn = tk.Button(footer, text="●  Record", bg=SURFACE, fg=MUTED, activebackground="#222222",
                                 activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0, font=FONT,
                                 padx=px(16), pady=px(8), cursor="hand2", command=self.toggle_record)
        self.rec_btn.pack(side="right", anchor="s", padx=(px(16), 0))

        self.log = tk.Text(pad, height=2, bg=SURFACE, fg=MUTED, relief="flat", bd=px(10), font=("Consolas", 8),
                           state="disabled")
        self.log.pack(fill="x", pady=(px(14), 0))
        self.preview_address()  # needs the address label, so it runs last
        root.after(100, self.poll)

    def on_mode(self, *_):
        for m, button in self.pills.items():
            button.config(fg=TEXT if m == self.mode.get() else MUTED)
        self.write(MODES[self.mode.get()])  # what the chosen profile does, in the log

    def set_big(self, text, colour):
        self.big.itemconfig(self.big_text, text=text)
        self.big.itemconfig(self.circle, fill=colour)

    def set_status(self, text, colour):
        self.status.config(text=text, fg=TEXT if colour == GREEN else MUTED)
        self.dot.itemconfig(self.dot_id, fill=colour)

    def toggle(self):
        if self.proc:
            self.stop()
        else:
            self.start()

    def start(self):
        if not self.hotspot_on and not wifi_connected():  # no Wi-Fi here: the phone joins the PC's hotspot
            self.set_hotspot(True)
        if FROZEN:  # built exe: the server ships as PhoneMicServer.exe next to this app
            server = [os.path.join(BASE, "PhoneMicServer.exe")]
        else:
            server = [sys.executable, os.path.join(HERE, "server.py")]
        cmd = server + ["--device", self.device.get().strip(), "--mode", self.mode.get()]
        if self.hotspot_on:
            cmd += ["--ip", HOTSPOT_IP]
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen(cmd, cwd=HERE, env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, creationflags=NO_WINDOW)
        threading.Thread(target=self.read_output, daemon=True).start()
        self.set_big("STOP", "#3a3a3a")
        self.set_status("Starting…", MUTED)
        self.write(f"Started in {self.mode.get()} mode.")

    def read_output(self):
        for line in self.proc.stdout:
            self.lines.put(line.rstrip())

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc = None
        self.reset_idle()
        self.write("Stopped.")

    def reset_idle(self):
        self.set_big("START", RED)
        self.set_status("Not running", DIM)
        self.preview_address()

    def preview_address(self):  # show the code before the mic starts, from the PC's LAN address
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))  # no packet is sent; picks the LAN interface
                url = f"http://{s.getsockname()[0]}:8080"
        except OSError:
            self.address.config(text="No network found")
            self.draw_card()
            return
        self.address.config(text=url)
        self.show_qr(url)

    def poll(self):
        while not self.lines.empty():
            line = self.lines.get()
            self.write(line)
            if line.startswith("Open on phone:") or line.startswith("USB mode:"):
                url = re.search(r"https?://\S+", line).group()
                self.address.config(text=url)
                self.set_status("Streaming", GREEN)
                self.show_qr(url)
        if self.proc and self.proc.poll() is not None:
            self.write(f"Server exited (code {self.proc.returncode}).")
            self.proc = None
            self.reset_idle()
        self.root.after(100, self.poll)

    def show_qr(self, url):
        matrix = qrcode.QRCode(border=1, box_size=1)
        matrix.add_data(url)
        matrix.make()
        cells = matrix.get_matrix()
        size = self.qr_size / len(cells)
        self.draw_card()
        m = px(8)  # white card margin around the code
        for y, row in enumerate(cells):
            for x, dark in enumerate(row):
                if dark:
                    self.qr.create_rectangle(m + x * size, m + y * size, m + (x + 1) * size, m + (y + 1) * size,
                                             fill="#000000", outline="")

    def draw_card(self):  # white rounded square behind the code, so the corners are smooth
        s, r = self.qr_size + px(16), px(18)
        self.qr.delete("all")
        pts = [r, 0, s - r, 0, s, 0, s, r, s, s - r, s, s, s - r, s, r, s, 0, s, 0, s - r, 0, r, 0, 0]
        self.qr.create_polygon(pts, smooth=True, fill="#ffffff", outline="")

    def toggle_hotspot(self):
        self.set_hotspot(not self.hotspot_on)

    def set_hotspot(self, on):
        state = run_hotspot("on" if on else "off")
        if state is None:
            self.write("Could not change the hotspot. Check that this PC has Wi-Fi and hotspot support.")
            return
        self.hotspot_on = state["state"] == "On"
        if self.hotspot_on:
            self.hs_btn.config(text="Turn off hotspot")
            self.hs_info.config(text=f"Network: {state.get('ssid', '')}\nPassword: {state.get('pass', '')}\n"
                                     f"Phone address: http://{HOTSPOT_IP}:8080")
            self.write("Hotspot on. Join it on the phone, then open the address.")
        else:
            self.hs_btn.config(text="Turn on hotspot")
            self.hs_info.config(text="")
            self.write("Hotspot off.")

    def toggle_record(self):
        if self.rec:
            self.stop_record()
            return
        try:
            folder = os.path.join(BASE, "recordings")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, time.strftime("phone-%Y%m%d-%H%M%S.wav"))
            wav = wave.open(path, "wb")
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            stream = sd.RawInputStream(samplerate=48000, channels=1, dtype="int16", device=cable_output(),
                                       callback=lambda data, *_: wav.writeframes(bytes(data)))
            stream.start()
        except Exception as e:
            self.write(f"Could not record: {e}")
            return
        self.rec = (stream, wav, path)
        self.rec_btn.config(text="■  Stop recording", fg=REC)
        self.write(f"Recording to {path}")

    def stop_record(self):
        stream, wav, path = self.rec
        stream.stop()
        stream.close()
        wav.close()
        self.rec = None
        self.rec_btn.config(text="●  Record", fg=MUTED)
        self.write(f"Saved {path}")

    def write(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def close(self):
        if self.rec:
            self.stop_record()
        if self.proc:
            self.stop()
        self.root.destroy()


def make_dpi_aware():
    # Per-monitor DPI awareness so Windows does not stretch the window (the blurry look).
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


if __name__ == "__main__":
    try:  # own taskbar identity, so Windows shows our icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BBotnics.PhoneMic")
    except (AttributeError, OSError):
        pass
    make_dpi_aware()
    root = tk.Tk()
    SCALE = root.winfo_fpixels("1i") / 96  # 1.0 at 100% scaling, 1.25 at 125%, ...
    root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72)
    App(root)
    root.update_idletasks()  # size the window to its content, capped at the screen height
    # leave room for the title bar and taskbar, and place the window fully on screen
    w, h = root.winfo_reqwidth(), min(root.winfo_reqheight(), root.winfo_screenheight() - px(110))
    root.geometry(f"{w}x{h}+{max(0, (root.winfo_screenwidth() - w) // 2)}+{px(10)}")
    root.minsize(w, min(h, px(600)))
    root.mainloop()
