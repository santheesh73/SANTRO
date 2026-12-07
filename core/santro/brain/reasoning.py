"""Hide a model's reasoning ("thinking") from the reply.

Santro asks Ollama for no thinking (``think: false``), but some models think anyway. Qwen's
"Thinking" releases (Ollama's ``qwen3:4b`` now points at Qwen3-4B-Thinking-2507) always reason
first. Their chat template opens the ``<think>`` block itself, so the streamed content is the
reasoning, then ``</think>``, then the answer. Without this filter the reasoning would be shown,
spoken and learned by the memory writer.

:class:`ReasoningFilter` sits on the text stream:

* ``<think>`` at the very start: drop everything up to the matching ``</think>``.
* ``hold=True`` (the model is unknown, or known to think anyway): keep the text back until
  ``</think>`` arrives (drop what came before it) or the stream ends (then it was all reply).
* ``hold=False`` (the model is known to answer directly): pass text straight through.

:class:`LLMClient` holds a model's first reply only if :func:`may_think` says it could reason
(Qwen3 without "instruct", DeepSeek-R1, QwQ, gpt-oss, anything named "think"). It then learns from
that reply whether ``</think>`` appeared, and holds only models that do. Other models always stream.
"""

from __future__ import annotations

OPEN = "<think>"
CLOSE = "</think>"
_THINKERS = ("qwen3", "deepseek-r1", "qwq", "gpt-oss", "think")


def may_think(model: str) -> bool:
    """Could this model reason before answering even with thinking switched off?"""
    name = model.lower()
    return any(t in name for t in _THINKERS) and "instruct" not in name


class ReasoningFilter:
    def __init__(self, *, hold: bool) -> None:
        self._hold = hold
        self._buffer = ""
        self._state = "start"  # start | thinking | holding | passing
        self.saw_reasoning = False

    def feed(self, text: str) -> str:
        """The part of ``text`` that is safe to show now (may be empty)."""
        if self._state == "passing":
            return text
        self._buffer += text
        if self._state == "start":
            head = self._buffer.lstrip()
            if head.startswith(OPEN):
                self._state = "thinking"
            elif OPEN.startswith(head):
                return ""  # empty so far, or a partial "<think"
            elif self._hold:
                self._state = "holding"
            else:
                self._state = "passing"
                out, self._buffer = self._buffer, ""
                return out
        if CLOSE in self._buffer:
            self.saw_reasoning = True
            self._state = "passing"
            out = self._buffer.split(CLOSE, 1)[1].lstrip()
            self._buffer = ""
            return out
        return ""

    def finish(self) -> str:
        """What is left at the end of the stream."""
        rest, self._buffer = self._buffer, ""
        if self._state == "thinking":
            self.saw_reasoning = True
            return ""  # ran out while thinking: there is no answer
        # "start" here means only whitespace or a partial "<think" came: nothing to show.
        return rest if self._state == "holding" else ""
