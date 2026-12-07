"""Shared pieces of the cloud notebook's scripts (lab/cloud/). Standard library at import time: the ML packages
(torch, transformers, trl, peft) are imported inside the functions that need them, so the data preparation, the
reward function and every --dry-run work on the Mac with plain Python.

  read_jsonl / write_jsonl
  sft_records(rows)       TRL conversational prompt-completion records: {"prompt": [system, user],
                          "completion": [assistant], "chat_template_kwargs"} (the loss is on the completion only)
  grpo_records(rows)      {"prompt": [system, user], "case_id", "expected_json"}: the extra columns reach the
                          reward function as keyword arguments
  make_reward_func(cases) the GRPO reward: lab/reward.py on every completion
  setup_mlflow(dir)       a local MLflow file store (no server); False when mlflow is not installed
  load_model / make_generate   transformers model loading and chat generation (notebook only)

CHAT_TEMPLATE_KWARGS goes to every apply_chat_template call (SFT through the per-row "chat_template_kwargs"
column, GRPO through GRPOConfig.chat_template_kwargs, generation here): enable_thinking=False makes Qwen3's
hybrid models answer without a <think> block; templates that do not use the variable ignore it.

Checked against the docs of TRL 1.19.0, transformers 5.24.1 and PEFT 0.22.0 (late November 2026), not run.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

LAB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAB not in sys.path:
    sys.path.insert(0, LAB)

import prompting  # noqa: E402
import reward as rw  # noqa: E402

CHAT_TEMPLATE_KWARGS: Dict[str, Any] = {"enable_thinking": False}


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
    """TRL's SFTTrainer reads the optional "chat_template_kwargs" column per row (TRL 1.19 sft_trainer.py)."""
    return [
        {
            "prompt": prompting.messages(r),
            "completion": [{"role": "assistant", "content": prompting.target(r)}],
            "chat_template_kwargs": dict(CHAT_TEMPLATE_KWARGS),
        }
        for r in rows
    ]


def grpo_records(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "prompt": prompting.messages(r),
            "case_id": r["case_id"],
            "expected_json": json.dumps(r["expected"], ensure_ascii=False),
        }
        for r in rows
    ]


def make_reward_func(cases: Mapping[str, Any]) -> Callable[..., List[float]]:
    """reward_funcs entry for TRL's GRPOTrainer: called with the batch's prompts, completions and dataset columns
    (case_id, expected_json); returns one float per completion."""

    def plan_edit_reward(
        prompts: Any = None,
        completions: Sequence[Any] = (),
        case_id: Sequence[str] = (),
        expected_json: Sequence[str] = (),
        **_: Any,
    ) -> List[float]:
        return [
            rw.reward(cases[c], prompting.as_text(comp), json.loads(e))
            for comp, c, e in zip(completions, case_id, expected_json)
        ]

    return plan_edit_reward


def setup_mlflow(mlruns_dir: str, experiment: str = "plan-edit") -> bool:
    """Point MLflow at a local file store (the owner downloads the folder at the end). False without mlflow.
    The experiment is $MLFLOW_EXPERIMENT_NAME when set (the notebook's smoke run uses "plan-edit-smoke"). MLflow
    3.7+ defaults to sqlite; newer 3.x refuse a file: URI unless MLFLOW_ALLOW_FILE_STORE=true (set here)."""
    os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")
    try:
        import mlflow  # type: ignore[import-not-found]
    except ImportError:
        return False
    uri = "file:" + os.path.abspath(mlruns_dir)
    experiment = os.environ.get("MLFLOW_EXPERIMENT_NAME") or experiment
    os.environ["MLFLOW_TRACKING_URI"] = uri
    os.environ["MLFLOW_EXPERIMENT_NAME"] = experiment
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment(experiment)
    return True


@contextlib.contextmanager
def mlflow_run(enabled: bool, run_name: str, params: Mapping[str, Any]) -> Iterator[None]:
    """One MLflow run around a training: our own settings as params, then transformers' MLflowCallback
    (report_to=["mlflow"]) logs the trainer's arguments and metrics into this active run instead of opening a
    second one."""
    if not enabled:
        yield
        return
    import mlflow  # type: ignore[import-not-found]

    with mlflow.start_run(run_name=run_name):
        mlflow.log_params({k: str(v) for k, v in params.items()})
        yield


def precision() -> Dict[str, Any]:
    """bf16 where the GPU has it (RTX 30xx/40xx, A5000, L4, A100), else fp16 weights with fp16 mixed precision
    (T4). The LoRA weights stay fp32 either way: PEFT's get_peft_model upcasts fp16/bf16 adapters
    (autocast_adapter_dtype=True, its default, which TRL keeps outside DeepSpeed ZeRO-3)."""
    import torch  # type: ignore[import-not-found]

    if torch.cuda.is_available() and torch.cuda.is_bf16_supported():
        return {"dtype": torch.bfloat16, "bf16": True, "fp16": False}
    if torch.cuda.is_available():
        return {"dtype": torch.float16, "bf16": False, "fp16": True}
    return {"dtype": torch.float32, "bf16": False, "fp16": False}


def plain_generation_config(model: Any) -> None:
    """Replace the model's generation defaults (Qwen ships temperature/top_p/top_k and, for Qwen2.5, a
    repetition_penalty of 1.05-1.1, which penalises every digit already in the plan summary) with a bare config
    that keeps only the special tokens. transformers (4.50+) fills the fields of a passed GenerationConfig that
    are left at the global defaults from the model's own config, so this also keeps those defaults out of TRL's
    GRPO sampling."""
    from transformers import GenerationConfig  # type: ignore[import-not-found]

    old = model.generation_config
    model.generation_config = GenerationConfig(
        eos_token_id=old.eos_token_id, bos_token_id=old.bos_token_id, pad_token_id=old.pad_token_id
    )


def lora_config(r: int) -> Any:
    """LoRA on every linear layer (PEFT: "all-linear" leaves the output layer out)."""
    from peft import LoraConfig  # type: ignore[import-not-found]

    return LoraConfig(r=r, lora_alpha=2 * r, lora_dropout=0.05, target_modules="all-linear", task_type="CAUSAL_LM")


def save_adapter_and_merged(trainer: Any, tok: Any, out: str) -> None:
    """<out>/adapter (the LoRA, small: goes into results.zip) and <out>/merged (base + LoRA, the next stage's
    model; left out of results.zip)."""
    trainer.save_model(os.path.join(out, "adapter"))
    merged = trainer.accelerator.unwrap_model(trainer.model).merge_and_unload()
    merged.config.use_cache = True  # the trainers turn the KV cache off while training
    plain_generation_config(merged)
    merged.save_pretrained(os.path.join(out, "merged"))
    tok.save_pretrained(os.path.join(out, "merged"))


def load_model(path: str, adapter: Optional[str] = None, four_bit: bool = False):
    """(model, tokenizer) for generation: a model id or folder, an optional LoRA adapter on top, optionally 4-bit
    (bitsandbytes; only for a 7-8B paraphraser on a 16 GB GPU)."""
    from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]

    tok = AutoTokenizer.from_pretrained(path)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    dtype = precision()["dtype"]
    kwargs: Dict[str, Any] = {"device_map": "auto", "dtype": dtype}
    if four_bit:
        from transformers import BitsAndBytesConfig  # type: ignore[import-not-found]

        kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=dtype
        )
    model = AutoModelForCausalLM.from_pretrained(path, **kwargs)
    if adapter:
        from peft import PeftModel  # type: ignore[import-not-found]

        model = PeftModel.from_pretrained(model, adapter)
    if model.generation_config.pad_token_id is None:
        model.generation_config.pad_token_id = tok.pad_token_id
    plain_generation_config(model)
    model.eval()
    return model, tok


def make_generate(
    model: Any, tok: Any, max_new_tokens: int = 192, temperature: float = 0.0, top_p: float = 1.0, top_k: int = 0
) -> Callable[[Sequence[Sequence[Mapping[str, str]]]], List[str]]:
    """batch_generate(list of chat message lists) -> replies (greedy by default; sampling when temperature > 0).
    The chat template gets CHAT_TEMPLATE_KWARGS, as in SFT and GRPO, so the three see the same prompt text."""
    import torch  # type: ignore[import-not-found]
    from transformers import GenerationConfig  # type: ignore[import-not-found]

    base = model.generation_config
    fields: Dict[str, Any] = {
        "max_new_tokens": max_new_tokens,
        "do_sample": temperature > 0,
        "repetition_penalty": 1.0,
        "eos_token_id": base.eos_token_id,
        "pad_token_id": tok.pad_token_id,
    }
    if temperature > 0:
        fields.update(temperature=temperature, top_p=top_p, top_k=top_k)
    gen_config = GenerationConfig(**fields)

    def batch_generate(batch: Sequence[Sequence[Mapping[str, str]]]) -> List[str]:
        texts = [
            tok.apply_chat_template(list(m), tokenize=False, add_generation_prompt=True, **CHAT_TEMPLATE_KWARGS)
            for m in batch
        ]
        # the template already holds the special tokens: do not let the tokenizer add a second BOS
        enc = tok(texts, return_tensors="pt", padding=True, add_special_tokens=False).to(model.device)
        with torch.no_grad():
            out = model.generate(**enc, generation_config=gen_config)
        return [tok.decode(o[enc["input_ids"].shape[1] :], skip_special_tokens=True) for o in out]

    return batch_generate
