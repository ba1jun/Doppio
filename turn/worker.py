"""Local speech boundary worker. Only processes PCM received over inherited pipes."""

import base64
import hashlib
import importlib.util
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import onnxruntime as ort

DIR = Path(__file__).resolve().parent.parent / "var/turns"
PRINT = threading.Lock()


class Silero:
    def __init__(self):
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1
        self.model = ort.InferenceSession(
            str(DIR / "silero_vad.onnx"), opts, providers=["CPUExecutionProvider"]
        )
        self.reset()

    def reset(self):
        self.context = np.zeros((1, 64), np.float32)
        self.state = np.zeros((2, 1, 128), np.float32)

    def __call__(self, samples):
        if samples.size != 512:
            raise ValueError("Silero expects 32 ms at 16 kHz")
        audio = np.concatenate([self.context, samples.reshape(1, -1)], axis=1)
        output, self.state = self.model.run(
            None, {"input": audio, "state": self.state, "sr": np.array(16000, np.int64)}
        )
        self.context = audio[:, -64:]
        return float(output[0, 0])


def load_vox(device):
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    import torch
    from safetensors.torch import load_file

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    if device == "auto":
        device = (
            "cuda"
            if torch.cuda.is_available()
            else "mps"
            if torch.backends.mps.is_available()
            else "cpu"
        )
    path = DIR / "vox"
    code = path / "voxturn.py"
    if (
        hashlib.sha256(code.read_bytes()).hexdigest()
        != "cb2c280b63e87a43336a3207496560c4e167ab01c58a4d4f6c637eab06125474"
    ):
        raise ValueError("VoxTurn module hash mismatch")
    spec = importlib.util.spec_from_file_location("voxturn", code)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    model = mod.VoxTurn(json.loads((path / "questions.json").read_text()), backbone=str(DIR / "base"))
    missing, extra = model.load_state_dict(load_file(path / "voxturn-v1.safetensors"), strict=False)
    if extra or any("lora_" in key or key.startswith(("adapter.", "head.")) for key in missing):
        raise ValueError("Incompatible VoxTurn checkpoint")
    model.eval().requires_grad_(False)
    model.llm = model.llm.merge_and_unload()
    model.llm.config.use_cache = False
    if device == "mps":
        model.encoder.half()
        model.llm.half()
        model.adapter.half()
    elif device == "cpu":
        model.float()
    model.to(device)
    return model


def score(model, samples, lang):
    start = time.monotonic()
    result = model.predict(samples, questions=["eot", "invalid"], lang=lang)
    return {
        "eot": result["eot"]["yes"],
        "invalid": result["invalid"]["yes"],
        "vox_ms": round((time.monotonic() - start) * 1000, 2),
    }


def respond(index, **fields):
    with PRINT:
        print(json.dumps({"id": index, **fields}, allow_nan=False), flush=True)


def run(device):
    vad = Silero()
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(load_vox, device)

        def predict(index, samples, lang):
            try:
                respond(index, **score(future.result(), samples, lang))
            except Exception as exc:
                respond(index, error=type(exc).__name__)

        for line in sys.stdin.buffer:
            data = json.loads(line)
            index = data["id"]
            kind = data["op"]
            if kind == "reset":
                vad.reset()
                respond(index, ready=True)
                continue
            raw = base64.b64decode(data["audio"], validate=True)
            samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            if kind == "vad":
                respond(index, vad=vad(samples))
            elif kind == "vox" and 0 < samples.size <= 128000:
                executor.submit(predict, index, samples, data["lang"])
            else:
                raise ValueError("Invalid detector request")


if __name__ == "__main__":
    if sys.argv[1] == "check":
        print("silence", Silero()(np.zeros(512, np.float32)))
        model = load_vox(sys.argv[2] if len(sys.argv) > 2 else "auto")
        print("device", model.head.weight.device)
        for _ in range(4):
            print(score(model, np.zeros(128000, np.float32), "en"))
    else:
        run(sys.argv[1])
