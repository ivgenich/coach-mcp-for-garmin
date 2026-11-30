"""Shared pieces of the cloud notebook's scripts (lab/cloud/). Standard library at import time: the ML packages
(torch, transformers, trl, peft) are imported inside the functions that need them, so the data preparation, the
reward function and every --dry-run work on the Mac with plain Python.

  read_jsonl / write_jsonl
  sft_records(rows)       TRL conversational prompt-completion records: {"prompt": [system, user],
                          "completion": [assistant]} (the loss is on the completion only)
  grpo_records(rows)      {"prompt": [system, user], "case_id", "expected_json"}: the extra columns reach the
                          reward function as keyword arguments
  make_reward_func(cases) the GRPO reward: lab/reward.py on every completion
  setup_mlflow(dir)       a local MLflow file store (no server); False when mlflow is not installed
  load_model / make_generate   transformers model loading and chat generation (notebook only)
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

LAB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAB not in sys.path:
    sys.path.insert(0, LAB)

import prompting   # noqa: E402
import reward as rw   # noqa: E402


def read_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: str, rows: Iterable[Mapping[str, Any]]) -> int:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += 1
    return n


def load_cases(data_dir: str) -> Dict[str, Any]:
    import build_dataset as bd
    return bd.load_cases(os.path.join(data_dir, "cases.jsonl"))


def sft_records(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [{"prompt": prompting.messages(r), "completion": [{"role": "assistant", "content": prompting.target(r)}]}
            for r in rows]


def grpo_records(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [{"prompt": prompting.messages(r), "case_id": r["case_id"],
             "expected_json": json.dumps(r["expected"], ensure_ascii=False)} for r in rows]


def make_reward_func(cases: Mapping[str, Any]) -> Callable[..., List[float]]:
    """reward_funcs entry for TRL's GRPOTrainer: called with the batch's prompts, completions and dataset columns
    (case_id, expected_json); returns one float per completion."""
    def plan_edit_reward(prompts: Any = None, completions: Sequence[Any] = (), case_id: Sequence[str] = (),
                         expected_json: Sequence[str] = (), **_: Any) -> List[float]:
        return [rw.reward(cases[c], prompting.as_text(comp), json.loads(e))
                for comp, c, e in zip(completions, case_id, expected_json)]
    return plan_edit_reward


def setup_mlflow(mlruns_dir: str, experiment: str = "plan-edit") -> bool:
    """Point MLflow at a local file store (the owner downloads the folder at the end). False without mlflow."""
    try:
        import mlflow   # type: ignore
    except ImportError:
        return False
    uri = "file:" + os.path.abspath(mlruns_dir)
    os.environ["MLFLOW_TRACKING_URI"] = uri
    os.environ.setdefault("MLFLOW_EXPERIMENT_NAME", experiment)
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment(experiment)
    return True


def precision() -> Dict[str, Any]:
    """bf16 where the GPU has it (A100, L4, RTX 30xx+), else fp16 mixed precision on fp32 weights (T4, P100)."""
    import torch   # type: ignore
    if torch.cuda.is_available() and torch.cuda.is_bf16_supported():
        return {"dtype": torch.bfloat16, "bf16": True, "fp16": False}
    return {"dtype": torch.float32, "bf16": False, "fp16": torch.cuda.is_available()}


def load_model(path: str, adapter: Optional[str] = None, four_bit: bool = False):
    """(model, tokenizer) for generation: a model id or folder, an optional LoRA adapter on top, optionally 4-bit
    (bitsandbytes; for the 7-8B paraphraser on a 16 GB GPU)."""
    import torch   # type: ignore
    from transformers import AutoModelForCausalLM, AutoTokenizer   # type: ignore
    tok = AutoTokenizer.from_pretrained(path)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    kwargs: Dict[str, Any] = {"device_map": "auto"}
    if four_bit:
        from transformers import BitsAndBytesConfig   # type: ignore
        kwargs["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                                           bnb_4bit_compute_dtype=torch.float16)
    else:
        kwargs["torch_dtype"] = precision()["dtype"] if torch.cuda.is_available() else torch.float32
    model = AutoModelForCausalLM.from_pretrained(path, **kwargs)
    if adapter:
        from peft import PeftModel   # type: ignore
        model = PeftModel.from_pretrained(model, adapter)
    model.eval()
    return model, tok


def make_generate(model: Any, tok: Any, max_new_tokens: int = 192, temperature: float = 0.0
                  ) -> Callable[[Sequence[Sequence[Mapping[str, str]]]], List[str]]:
    """batch_generate(list of chat message lists) -> replies (greedy by default)."""
    import torch   # type: ignore

    def batch_generate(batch: Sequence[Sequence[Mapping[str, str]]]) -> List[str]:
        texts = [tok.apply_chat_template(list(m), tokenize=False, add_generation_prompt=True) for m in batch]
        enc = tok(texts, return_tensors="pt", padding=True).to(model.device)
        with torch.no_grad():
            out = model.generate(**enc, max_new_tokens=max_new_tokens, do_sample=temperature > 0,
                                 temperature=temperature if temperature > 0 else None, top_p=None, top_k=None,
                                 pad_token_id=tok.pad_token_id)
        return [tok.decode(o[enc["input_ids"].shape[1]:], skip_special_tokens=True) for o in out]
    return batch_generate
