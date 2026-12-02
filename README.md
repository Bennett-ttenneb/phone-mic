# Phone Mic for OBS

Turns your phone's microphone into an OBS audio input. The phone sends audio over Wi-Fi to this PC, the PC plays it into VB-Audio Virtual Cable, and OBS listens to that cable.

## One-time setup

1. Install VB-Audio Virtual Cable (already present on this PC).
2. Install the Python packages:

```powershell
py -m pip install -r requirements.txt
```

## Each stream

1. Start the server:

```powershell
py server.py
```

It prints the address to open, for example `http://192.168.1.20:8080`.

2. On the phone (same Wi-Fi as the PC), open that address and tap **Start mic**.
3. In OBS: **Sources → + → Audio Input Capture**, device **CABLE Output (VB-Audio Virtual Cable)**.
4. Keep the phone screen on and plugged in while streaming.

Other commands:

```powershell
py server.py --list                  # show output devices
py server.py --device "CABLE Input"  # pick a different output by name
```

## Phone Mic app (window)

Open `dist\PhoneMic.exe` (or the desktop shortcut). Pick a mode, then press **START MIC**. The window shows the phone address and a QR code to scan. **Record** saves the mic to a WAV file in `recordings`. Press **STOP** when you're done.

Modes:
- **Dialogue:** AI speech cleaning (GTCRN). For talks and voices.
- **Conference:** speech cleaning plus a gate that silences quiet room sound between speakers.
- **Concert:** no processing, keeps singers and instruments as they are.

Speech cleaning runs `models/gtcrn_simple.onnx` (GTCRN, MIT licence) through ONNX Runtime.

Command line equivalent: `py server.py --mode dialogue` (the default is `concert`).

## USB mode (no Wi-Fi needed)

1. On the phone: Settings → About phone → tap **Build number** 7 times. Then Settings → Developer options → enable **USB debugging**.
2. Plug the phone into the PC with a data cable and tap **Allow** on the "Allow USB debugging?" prompt.
3. Start the server with USB mode:

```powershell
py server.py --usb
```

4. On the phone, open `http://localhost:8080` in Chrome and tap **Start mic**. Localhost is a secure address, so no Chrome flag is needed.
5. OBS setup is the same as above.

USB mode uses `adb reverse` to forward the phone's port 8080 to the PC. Keep the cable connected while streaming.

## Phone browser needs a secure page

Browsers only allow microphone access on `https://` or `localhost`. For a LAN address on Android Chrome:

1. Open `chrome://flags/#unsafely-treat-insecure-origin-as-secure`.
2. Set it to **Enabled**, add `http://<PC address>:8080` (for example `http://192.168.1.20:8080`), then relaunch Chrome.

iPhone Safari does not offer this flag. That needs HTTPS, which this version does not set up.

## Notes

- Expected delay is roughly 0.3–0.5 s. The server drops audio beyond 0.4 s of backlog to keep latency down, so a very bad Wi-Fi link causes dropouts rather than lag.
- The phone page turns off browser echo cancellation, noise suppression and auto-gain. Adjust levels in OBS.
- The phone's sample rate should be 48000 Hz. The page warns if it is not.
- If the phone's screen locks, the audio stops.
