"""Loaded models, kept for the life of the process.

A one-shot script loads each model once, as before. model_worker.py keeps the process alive between jobs, so the
models stay on the GPU. Only one "big" model (Whisper-sized, about 3 GB) is kept at a time, so the Cohere worker
(about 4.3 GB) plus FuseAlign plus one big model still fit on a 12 GB card next to the desktop.
"""
_cache: dict = {}
_big: set = set()


def get(name: str, loader, big: bool = False):
    if name in _cache:
        return _cache[name]
    if big:
        old = [n for n in _cache if n in _big]
        for n in old:
            del _cache[n]
        if old:
            import gc
            import torch
            gc.collect()
            torch.cuda.empty_cache()
        _big.add(name)
    _cache[name] = loader()
    return _cache[name]
