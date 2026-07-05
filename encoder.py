


from pathlib import Path

from utils import MORSE_CODE_DICT


CW_WPM = 20
CW_TONE_HZ = 700
CW_SAMPLE_RATE = 8000

def text_to_morse_wav(
    text: str,
    output_path: Path,
    wpm: int = CW_WPM,
    tone_hz: int = CW_TONE_HZ,
    sample_rate: int = CW_SAMPLE_RATE,
) -> Path:
    """Render `text` as a keyed CW tone and write it to a WAV file.

    Standard PARIS timing: unit length (seconds) = 1.2 / wpm.
    dot = 1 unit, dash = 3 units, gap within a character = 1 unit,
    gap between characters = 3 units, gap between words = 7 units.
    """
    import numpy as np
    from scipy.io import wavfile

    unit = 1.2 / wpm

    def tone(duration_s: float) -> "np.ndarray":
        t = np.linspace(0, duration_s, int(sample_rate * duration_s), endpoint=False)
        # Small ramp on/off to avoid audible clicks at keying transitions.
        envelope = np.ones_like(t)
        ramp_len = max(1, int(0.005 * sample_rate))
        envelope[:ramp_len] = np.linspace(0, 1, ramp_len)
        envelope[-ramp_len:] = np.linspace(1, 0, ramp_len)
        return 0.8 * envelope * np.sin(2 * np.pi * tone_hz * t)

    def silence(duration_s: float) -> "np.ndarray":
        return np.zeros(int(sample_rate * duration_s))

    chunks = []
    for word in text.upper().split(" "):
        for char in word:
            pattern = MORSE_CODE_DICT.get(char)
            if pattern is None:
                continue  # skip unsupported characters rather than fail the whole message
            for i, symbol in enumerate(pattern):
                chunks.append(tone(unit if symbol == "." else 3 * unit))
                if i < len(pattern) - 1:
                    chunks.append(silence(unit))
            chunks.append(silence(3 * unit))  # inter-character gap
        chunks.append(silence(7 * unit))  # inter-word gap

    audio = np.concatenate(chunks) if chunks else np.zeros(1)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wavfile.write(output_path, sample_rate, (audio * 32767).astype("int16"))
    return output_path