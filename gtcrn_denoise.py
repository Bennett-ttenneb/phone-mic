"""Speech enhancement with GTCRN (MIT, Xiaobin Rong) run through ONNX Runtime.

The model works at 16 kHz on 512-sample STFT frames (sqrt-Hann window, hop 256), so the 48 kHz
phone audio is resampled down before it and back up after. Everything keeps state between chunks.
"""
import os

import numpy as np
import onnxruntime as ort

MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "gtcrn_simple.onnx")
N_FFT, HOP = 512, 256
WIN = np.sqrt(np.hanning(N_FFT + 1)[:-1]).astype(np.float32)  # periodic sqrt-Hann, as in upstream infer.py
TAPS = 63
H = np.sinc(2 * 0.15 * (np.arange(TAPS) - (TAPS - 1) / 2)) * np.hamming(TAPS)  # low-pass at ~7.2 kHz (48 kHz rate)
H = (H / H.sum()).astype(np.float32)


class GtcrnDenoiser:
    def __init__(self):
        self.sess = ort.InferenceSession(MODEL, providers=["CPUExecutionProvider"])
        self.state = {"conv_cache": np.zeros((2, 1, 16, 16, 33), np.float32),
                      "tra_cache": np.zeros((2, 3, 1, 1, 16), np.float32),
                      "inter_cache": np.zeros((2, 1, 33, 16), np.float32)}
        self.down_hist = np.zeros(TAPS - 1, np.float32)
        self.up_hist = np.zeros(TAPS - 1, np.float32)
        self.count = 0  # input samples seen, to keep the 3:1 decimation phase
        self.pend = np.zeros(0, np.float32)  # 16 kHz samples waiting for a hop
        self.prev = np.zeros(HOP, np.float32)  # previous hop, first half of the next frame
        self.ola = np.zeros(N_FFT, np.float32)  # overlap-add accumulator

    def process(self, data):  # int16 bytes at 48 kHz in, int16 bytes at 48 kHz out
        x = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768
        if len(x) == 0:
            return b""
        xs = np.concatenate([self.down_hist, x])
        self.down_hist = xs[-(TAPS - 1):]
        y = np.convolve(xs, H, "valid")
        y16 = y[(-self.count) % 3::3]
        self.count += len(x)
        self.pend = np.concatenate([self.pend, y16])
        outs = []
        while len(self.pend) >= HOP:
            block, self.pend = self.pend[:HOP], self.pend[HOP:]
            outs.append(self._frame(np.concatenate([self.prev, block])))
            self.prev = block
        out16 = np.concatenate(outs) if outs else np.zeros(0, np.float32)
        up = np.zeros(len(out16) * 3, np.float32)  # zero-stuff to 48 kHz, then low-pass
        up[::3] = out16
        us = np.concatenate([self.up_hist, up])
        self.up_hist = us[-(TAPS - 1):]
        out = np.convolve(us, H, "valid") * 3
        return (np.clip(out, -1, 1) * 32767).astype(np.int16).tobytes()

    def _frame(self, frame):  # one 512-sample frame in, one 256-sample hop out
        spec = np.fft.rfft(frame * WIN)
        mix = np.stack([spec.real, spec.imag], -1).astype(np.float32)[None, :, None, :]
        enh, *new = self.sess.run(None, {"mix": mix, **self.state})
        self.state = dict(zip(["conv_cache", "tra_cache", "inter_cache"], new))
        time = np.fft.irfft(enh[0, :, 0, 0] + 1j * enh[0, :, 0, 1], N_FFT).astype(np.float32) * WIN
        self.ola += time
        block = self.ola[:HOP].copy()
        self.ola = np.concatenate([self.ola[HOP:], np.zeros(HOP, np.float32)])
        return block
