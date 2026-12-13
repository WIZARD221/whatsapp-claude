#!/usr/bin/env python3
"""Transcribe a voice note locally with the Hebrew-tuned Whisper model in ./models.
Usage: uv run transcribe.py <audio file> [--lang he|en|auto] [--engine auto|ct2|torch]
Prints JSON: {"language": ..., "text": ..., "avg_logprob": ..., "engine": ...}

Two engines run the same model: ct2 (faster-whisper, the default) and torch (PyTorch + transformers, slower).
auto uses torch when ct2 cannot be loaded, which happens on Windows 11 when Smart App Control blocks
ctranslate2's DLL. `setup.py` installs the torch engine only when ct2 does not load.
"""
import argparse, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "models", "ivrit-whisper-large-v3-turbo-ct2")
MODEL_TORCH = os.environ.get("INBOX_TORCH_MODEL") or os.path.join(HERE, "models", "ivrit-whisper-large-v3-turbo-hf")
RATE = 16000


def with_ct2(audio, lang):
    from faster_whisper import WhisperModel
    model = WhisperModel(MODEL, device="cpu", compute_type="int8")
    segments, info = model.transcribe(audio, language=lang, beam_size=5, vad_filter=True, condition_on_previous_text=False)
    segs = list(segments)
    return {"language": info.language, "language_prob": round(info.language_probability, 2),
            "duration": round(info.duration, 1), "text": " ".join(s.text.strip() for s in segs).strip(),
            "avg_logprob": round(sum(s.avg_logprob for s in segs) / len(segs), 2) if segs else None}


def read_audio(path):
    """Any audio file as 16 kHz mono float32."""
    import av
    import numpy as np
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    parts = []
    with av.open(path) as f:
        for frame in f.decode(audio=0):
            parts += [r.to_ndarray().reshape(-1) for r in resampler.resample(frame)]
    parts += [r.to_ndarray().reshape(-1) for r in resampler.resample(None)]
    return np.concatenate(parts).astype(np.float32) / 32768.0 if parts else np.zeros(0, np.float32)


def chunks(samples):
    """Pieces of at most 30 seconds (what Whisper reads at once), cut where the last 5 seconds are quietest."""
    import numpy as np
    while len(samples) > 30 * RATE:
        step = RATE // 10
        window = np.abs(samples[25 * RATE:30 * RATE]).reshape(-1, step).mean(axis=1)
        cut = 25 * RATE + int(window.argmin()) * step + step // 2
        yield samples[:cut]
        samples = samples[cut:]
    yield samples


def with_torch(audio, lang):
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor
    samples = read_audio(audio)
    out = {"language": lang, "language_prob": None, "duration": round(len(samples) / RATE, 1), "text": "", "avg_logprob": None}
    if len(samples) < RATE // 10 or float(abs(samples).max()) < 1e-3:       # silence makes Whisper invent words
        return out
    processor = WhisperProcessor.from_pretrained(MODEL_TORCH)
    model = WhisperForConditionalGeneration.from_pretrained(MODEL_TORCH).float().eval()
    texts, logprobs = [], []
    with torch.inference_mode():
        for chunk in chunks(samples):
            features = processor(chunk, sampling_rate=RATE, return_tensors="pt").input_features
            if out["language"] is None:
                token = model.detect_language(features)[0]
                out["language"] = processor.tokenizer.decode(token).strip("<|>")
            g = model.generate(features, language=out["language"], task="transcribe", num_beams=1, do_sample=False,
                               return_dict_in_generate=True, output_scores=True)
            scores = model.compute_transition_scores(g.sequences, g.scores, normalize_logits=True)[0]
            logprobs += [x for x in scores.tolist() if x > float("-inf")]
            texts.append(processor.batch_decode(g.sequences, skip_special_tokens=True)[0].strip())
    out["text"] = " ".join(t for t in texts if t)
    out["avg_logprob"] = round(sum(logprobs) / len(logprobs), 2) if logprobs else None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--lang", default="auto")
    ap.add_argument("--engine", choices=["auto", "ct2", "torch"], default="auto")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")                # Windows pipes default to a legacy code page
    lang = None if a.lang == "auto" else a.lang
    engine = a.engine
    if engine == "auto":
        engine = "ct2"
        try:
            import faster_whisper  # noqa: F401  (loads ctranslate2's DLL)
        except (ImportError, OSError) as e:
            if not os.path.isdir(MODEL_TORCH):
                sys.exit("faster-whisper cannot be loaded (%s) and the torch engine is not installed; run setup.py again" % e)
            print("faster-whisper cannot be loaded (%s); using torch" % e, file=sys.stderr)
            engine = "torch"
    out = (with_ct2 if engine == "ct2" else with_torch)(a.audio, lang)
    out["engine"] = engine
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
