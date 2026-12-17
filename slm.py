"""Optional small-language-model reranker.

The SLM never generates text. It only scores the handful of sentence
variants the keyboard/n-gram lattice proposes for *uncertain* words, so it
cannot hallucinate a rewrite. It also knows modern words (pytorch, ollama...)
that the 2006 web n-grams don't, which cuts false positives.
"""
import os
import time

for _k, _v in (("HF_HUB_DISABLE_PROGRESS_BARS", "1"), ("HF_HUB_DISABLE_SYMLINKS_WARNING", "1"),
               ("HF_HUB_DISABLE_TELEMETRY", "1"), ("TRANSFORMERS_VERBOSITY", "error")):
    os.environ.setdefault(_k, _v)


def _load(cls, name, **kw):
    try:  # no network call when the model is already cached
        return cls.from_pretrained(name, local_files_only=True, **kw)
    except OSError:
        return cls.from_pretrained(name, **kw)  # first run: download


class SLMReranker:
    def __init__(self, cfg, log=print):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        from transformers.utils import logging as hf_logging

        hf_logging.disable_progress_bar()

        self.torch = torch
        self.weight = float(cfg.get("weight", 1.0))
        self.ngram_weight = float(cfg.get("ngram_weight", 0.0))
        self.modes = set(cfg.get("modes", ["smash", "auto"]))
        self.beam = int(cfg.get("beam", 24))
        self.per_token = int(cfg.get("per_token", 3))
        # how fast the SLM gets its full say as context words appear (see Corrector._slm_rerank)
        self.context_tau = float(cfg.get("context_tau", 1.5))
        dev = cfg.get("device", "auto")
        if dev == "auto":
            dev = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = dev
        if dev == "cpu":
            torch.set_num_threads(max(1, min(8, (os.cpu_count() or 4) // 2)))
        t0 = time.perf_counter()
        name = cfg.get("model", "HuggingFaceTB/SmolLM2-135M")
        import paths
        bundled = paths.res("models", name.rstrip("/").split("/")[-1])
        if os.path.isdir(bundled):  # packaged app ships the model: no download, no network
            name = bundled
        self.tok = _load(AutoTokenizer, name)
        dtype = torch.float16 if dev == "cuda" else torch.float32
        self.model = _load(AutoModelForCausalLM, name, dtype=dtype).to(dev).eval()
        self.bos = self.tok.bos_token_id if self.tok.bos_token_id is not None else self.tok.eos_token_id
        self.pad = self.tok.pad_token_id if self.tok.pad_token_id is not None else self.tok.eos_token_id
        log(f"SLM {name} on {dev} loaded in {time.perf_counter() - t0:.1f}s")

    def nll(self, items, batch=32):
        """Negative log-likelihood (nats) of each item, cached and batched by length.
        An item is a text, or (text, spans): tokens overlapping a (start, end)
        character span are left out of the sum (still read as context)."""
        if not hasattr(self, "_cache"):
            self._cache = {}
        items = [(it, ()) if isinstance(it, str) else (it[0], tuple(it[1])) for it in items]
        todo = sorted({it for it in items if it not in self._cache}, key=lambda it: len(it[0]))
        for i in range(0, len(todo), batch):
            chunk = todo[i:i + batch]
            for it, v in zip(chunk, self._nll(chunk)):
                self._cache[it] = v
        if len(self._cache) > 20000:
            self._cache.clear()
        return [self._cache[it] for it in items]

    def _nll(self, items):
        torch = self.torch
        enc = [self.tok(t, add_special_tokens=False, return_offsets_mapping=True) for t, _ in items]
        ids = [[self.bos] + e["input_ids"] for e in enc]
        L = max(len(x) for x in ids)
        inp = torch.full((len(ids), L), self.pad, dtype=torch.long)
        mask = torch.zeros((len(ids), L), dtype=torch.long)
        score = torch.zeros((len(ids), L - 1))  # which predicted tokens count
        for i, (x, e, (_, spans)) in enumerate(zip(ids, enc, items)):
            inp[i, : len(x)] = torch.tensor(x)
            mask[i, : len(x)] = 1
            for j, (a, b) in enumerate(e["offset_mapping"]):
                if not any(a < y and b > s for s, y in spans):
                    score[i, j] = 1.0
        inp, mask, score = inp.to(self.device), mask.to(self.device), score.to(self.device)
        with torch.inference_mode():
            logits = self.model(input_ids=inp, attention_mask=mask).logits[:, :-1].float()
            logp = torch.log_softmax(logits, -1).gather(-1, inp[:, 1:, None]).squeeze(-1)
            nll = -(logp * score).sum(1)
        return nll.tolist()
