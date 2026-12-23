"""Прерывание озвучки шипением «ш-ш-ш» (без распознавания слов, без нейросети).

Идея: Vosk понимает слова, а шипение - не слово. Поэтому считаем простые признаки звука (numpy):
  rms    - громкость блока (тихий фон не считаем);
  hf     - доля энергии в полосе 3.5-10 кГц от всей энергии 100 Гц-10 кГц (у «ш-ш-ш» >= 0.7, у голоса обычно < 0.4);
  flat   - «шумовость» полосы (шум близок к 1, гласные с гармониками - к 0).
Срабатывает, когда признаки набирают HOLD_SEC секунд (короткие паузы между «ш-ш-ш» допускаются). Включается ТОЛЬКО пока ассистент говорит.
Ограничение: звук из колонок (шипящие в речи ассистента) тоже попадает в микрофон. Лучше с наушниками или
микрофоном рядом; порог hiss_ratio подбирается пробой:  python hiss_detect.py  (говорите, потом шипите).
По умолчанию выключено: settings.json -> hiss_stop = true.
"""
import sys
import time

import numpy as np

HF_LO, HF_HI = 3500.0, 10000.0     # полоса шипения, Гц
ALL_LO, ALL_HI = 100.0, 10000.0    # «вся» полоса, Гц
MIN_RMS = 250.0                    # тише этого блок не учитываем (int16)
FLAT_MIN = 0.35                    # минимальная «шумовость» полосы (0..1)
HOLD_SEC = 0.5                     # сколько секунд шипения набрать
GAP_SEC = 0.2                      # паузы между «ш-ш-ш» не длиннее этого не сбрасывают счёт


def features(block: bytes, rate: int):
    """-> (rms, hf, flat) для блока int16 mono."""
    a = np.frombuffer(block, dtype=np.int16).astype(np.float64)
    if a.size < 256:
        return 0.0, 0.0, 0.0
    rms = float(np.sqrt(np.mean(a * a)))
    if rms < 1e-9:
        return 0.0, 0.0, 0.0
    p = np.abs(np.fft.rfft(a * np.hanning(a.size))) ** 2
    f = np.fft.rfftfreq(a.size, 1.0 / rate)
    hi = min(ALL_HI, rate / 2.0 - 1.0)
    allm = (f >= ALL_LO) & (f <= hi)
    hfm = (f >= HF_LO) & (f <= min(HF_HI, hi))
    tot = float(p[allm].sum())
    if tot <= 0 or not hfm.any():
        return rms, 0.0, 0.0
    hf = float(p[hfm].sum()) / tot
    bands = np.array([c.mean() for c in np.array_split(p[hfm], 16)])   # сглаживаем: шипение ровное по полосам
    bands = bands + 1e-3 * bands.mean() + 1e-12                        # узкие провалы спектра не обнуляют оценку
    flat = float(np.exp(np.mean(np.log(bands))) / np.mean(bands))
    return rms, hf, flat


class HissDetector:
    def __init__(self, rate: int, ratio: float = 0.7):
        self.rate = int(rate)
        self.ratio = float(ratio)
        self.held = 0.0
        self.gap = 0.0

    def reset(self):
        self.held = 0.0
        self.gap = 0.0

    def is_hiss(self, block: bytes):
        rms, hf, flat = features(block, self.rate)
        return rms >= MIN_RMS and hf >= self.ratio and flat >= FLAT_MIN, (rms, hf, flat)

    def feed(self, block: bytes) -> bool:
        """Подать блок звука. True - шипение держится достаточно долго (после этого счётчик сбрасывается)."""
        ok, _ = self.is_hiss(block)
        sec = len(block) / 2.0 / self.rate
        if ok:
            self.held += sec
            self.gap = 0.0
        else:
            self.gap += sec
            if self.gap > GAP_SEC:
                self.held = 0.0
        if self.held >= HOLD_SEC:
            self.reset()
            return True
        return False


def make(rate: int):
    """Детектор по настройкам (settings.json: hiss_stop, hiss_ratio) или None, если выключено."""
    try:
        import settings
        if not settings.get("hiss_stop"):
            return None
        return HissDetector(rate, float(settings.get("hiss_ratio")))
    except Exception:
        return None


# ---------------- проба: python hiss_detect.py ----------------
def _record(sd, device, rate, sec):
    x = sd.rec(int(sec * rate), samplerate=rate, channels=1, dtype="int16", device=device)
    sd.wait()
    return x.tobytes()


def _blocks(raw, rate, size=8000):
    for i in range(0, len(raw) // 2 - size + 1, size):
        yield raw[i * 2:(i + size) * 2]


def probe():
    import sounddevice as sd
    device = None
    try:
        import settings
        name = (settings.get("mic_name") or "").lower()
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and name and name in d["name"].lower():
                device = i
                break
    except Exception:
        pass
    rate = int(sd.query_devices(device, "input")["default_samplerate"])
    print(f"Микрофон: {sd.query_devices(device, 'input')['name']}, {rate} Гц")
    res = {}
    for key, msg in (("speech", "1) ГОВОРИТЕ обычным голосом 6 секунд (можно со словами «шесть», «счастье»)..."),
                     ("hiss", "2) ШИПИТЕ «ш-ш-ш» непрерывно 6 секунд...")):
        input(msg + " Enter - начать ")
        raw = _record(sd, device, rate, 6)
        v = [features(b, rate) for b in _blocks(raw, rate)]
        res[key] = v
        for rms, hf, flat in v:
            print(f"   rms={rms:7.0f}  hf={hf:4.2f}  flat={flat:4.2f}")
    sp = [h for r, h, f in res["speech"] if r >= MIN_RMS]
    hs = [h for r, h, f in res["hiss"] if r >= MIN_RMS]
    if not sp or not hs:
        print("Мало громких блоков: говорите/шипите громче или ближе к микрофону.")
        return 1
    sp_max, hs_med = float(np.percentile(sp, 95)), float(np.median(hs))
    print(f"\nголос: hf до {sp_max:.2f} (95%), шипение: hf около {hs_med:.2f}")
    if hs_med - sp_max < 0.1:
        print("Разделение слабое: шипение не отличается от голоса. Попробуйте ближе к микрофону или наушники.")
        return 1
    rec = round((sp_max + hs_med) / 2, 2)
    print(f"Рекомендуемый hiss_ratio: {rec}. В settings.json: \"hiss_stop\": true, \"hiss_ratio\": {rec}")
    return 0


if __name__ == "__main__":
    sys.exit(probe())
