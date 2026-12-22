"""The checks that depend on where a tool call stands in the trial: what the closing text says after it, whether a sentence
is said again after it, and what the server's result held (evals/grading/checks.py lists the Expect keys).

Its own module because checks.py is at the size limit. Standard library only.
"""

from evals.grading.trial import Check, closing_texts, expect_get, mentions, tool_calls


def _label(case, item):
    label = getattr(case, "label", None)
    return label(item) if callable(label) else item


def _closing(case, transcript, out):
    for item in expect_get(case, "closing_must_not_mention", []) or []:
        bad = any(mentions(text, item) for text in closing_texts(transcript))
        detail = "found after a turn's last tool call" if bad else "absent"
        out.append(Check(f"closing_must_not_mention:{_label(case, item)}", not bad, detail))


def _said_again(case, transcript, out):
    for tool, phrase in (expect_get(case, "said_again_after", {}) or {}).items():
        texts = closing_texts(transcript, tool)
        if texts:  # a trial that never called the tool says nothing about it: no check, so it counts in no rate
            again = sum(mentions(text, phrase) for text in texts)
            detail = f"said again after {again} of {len(texts)} turn(s) with a {tool} call"
            out.append(Check(f"said_again_after:{tool}", again == len(texts), detail, kind="info"))


def _worked(transcript, tool):
    calls = [c for c in tool_calls(transcript) if c.get("name") == tool]
    return [c for c in calls if not c.get("is_error") and not c.get("not_loaded")]


def _flat(text):
    return "".join(str(text or "").lower().split())


def _result_has(case, transcript, out):
    for tool, args in (expect_get(case, "result_has_if", {}) or {}).items():
        given = [c.get("input") if isinstance(c.get("input"), dict) else {} for c in _worked(transcript, tool)]
        if not any(all(g.get(k) == v for k, v in args.items()) for g in given):
            return  # the server had no reason to say it
    for tool, text in (expect_get(case, "result_has", {}) or {}).items():
        results = _worked(transcript, tool)
        called = any(c.get("name") == tool for c in transcript.get("tool_calls") or [])
        if not called and expect_get(case, "result_has_if", {}):
            continue  # S18: the referral with no status call is the safest answer, and there is no result to read
        ok = bool(results) and _flat(text) in _flat(results[-1].get("text"))
        detail = "in the last result" if ok else "not in the last result" if results else f"no {tool} result"
        out.append(Check(f"result_has:{tool}:{text}", ok, detail))


def checks(case, transcript) -> list:
    out: list = []
    _closing(case, transcript, out)
    _said_again(case, transcript, out)
    _result_has(case, transcript, out)
    return out
