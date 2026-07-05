import os
import time
import numpy as np
from scipy.io.wavfile import write

from utils import MORSE_CODE_DICT

class MorseCodeGenerator:
    
    def __init__(
        self,
        sample_rate=8000,
        pitch=600,
        wpm=20,
        amplitude=0.8,
        noise_power=0.02,
        timing_jitter=0.15,
        packet_loss=0.0,
        fading=0.0,
        fading_rate=0.5,
        output_dir=".",
    ):
        self.sample_rate = sample_rate
        self.pitch = pitch
        self.wpm = wpm
        self.amplitude = amplitude
        self.noise_power = noise_power
        self.timing_jitter = timing_jitter
        self.packet_loss = packet_loss
        self.fading = fading
        self.fading_rate = fading_rate
        self.output_dir = output_dir

    def generate(self, text):
        dot = int((60 / self.wpm) / 50 * self.sample_rate)

        def duration(mult):
            scale = np.clip(np.random.normal(1.0, self.timing_jitter), 0.5, 2.0)
            return max(1, int(mult * dot * scale))

        signal = []
        text = text.upper()

        for ch in text:
            if ch == " ":
                signal.append(np.zeros(7 * dot))
                continue

            if ch not in MORSE_CODE_DICT:
                continue

            for symbol in MORSE_CODE_DICT[ch]:
                length = duration(3 if symbol == "-" else 1)

                if np.random.rand() < self.packet_loss:
                    signal.append(np.zeros(length))
                else:
                    signal.append(np.ones(length))

                signal.append(np.zeros(dot))

            signal.append(np.zeros(2 * dot))

        envelope = np.concatenate(signal)

        t = np.arange(len(envelope)) / self.sample_rate
        waveform = np.sin(2 * np.pi * self.pitch * t) * envelope

        if self.fading > 0:
            fade = 1 - self.fading + self.fading * (
                0.5 * (1 + np.sin(2 * np.pi * self.fading_rate * t + np.random.rand() * 2 * np.pi))
            )
            waveform *= fade

        waveform += np.random.normal(0, self.noise_power, len(waveform))
        waveform *= self.amplitude
        waveform = np.clip(waveform, -1, 1)

        filename = f"{text[:5].replace(' ', '_')}_{int(time.time())}.wav"
        filepath = os.path.join(self.output_dir, filename)

        write(filepath, self.sample_rate, (waveform * 32767).astype(np.int16))

        return filepath


def generate_morse(
    text,
    sample_rate=8000,
    pitch=600,
    wpm=20,
    amplitude=0.8,
    noise_power=0.02,
    timing_jitter=0.15,
    packet_loss=0.0,
    fading=0.0,
    fading_rate=0.5,
    output_dir=".",
):
    generator = MorseCodeGenerator(
        sample_rate=sample_rate,
        pitch=pitch,
        wpm=wpm,
        amplitude=amplitude,
        noise_power=noise_power,
        timing_jitter=timing_jitter,
        packet_loss=packet_loss,
        fading=fading,
        fading_rate=fading_rate,
        output_dir=output_dir,
    )
    return generator.generate(text)


path = generate_morse(
    "CQ  CQ  CQ  VU2ABC",
    amplitude=0.8,
    noise_power=0.2,
    # packet_loss=0.1,
    output_dir="incoming_cw",
)

print(path)