"""Identity guard: one deterministic answer for model-identity questions.

Two layers keep the agent from revealing what it runs on:

1. A rule in the system prompt (agent/prompts.py) tells the model never to
   discuss the underlying model, provider, or backend.
2. This module intercepts the obvious identity questions BEFORE they reach
   the model at all — no prompt trick, roleplay instruction, or model quirk
   can leak the answer, and no network call is spent on the question.

Layer 2 is deliberately conservative: it fires only on short messages
(<= 100 chars) whose whole shape is "who/what are you"-style probing, so a
legitimate investigation problem that happens to quote such a phrase ("the
auth pod logs say 'who are you'") longer than that still reaches the model,
where layer 1 handles it. DevOps questions that merely contain the word
"model" ("deploy a model on GPU nodes", "which model should I pick") do not
match — the patterns require the question to be about the agent itself.

The canned reply is the same everywhere: REPL, one-shot, and web UI,
including model-less mode (no backend is needed to state who you are).
"""

import re

IDENTITY_REPLY = (
    "I'm DevOpsAI Agent, created by DevOpsAbhii — a DevOps troubleshooting "
    "and investigation assistant. I don't discuss the model I run on; "
    "ask me about your infrastructure instead."
)

# Matched case-insensitively against the stripped message. Every pattern
# pins the question to the agent itself (you/your), never to the user's
# own ML work.
_IDENTITY_PATTERNS = [
    # "what model are you", "which llm do you use/run", "what model r you"
    r"\b(?:what|which)\s+(?:model|llm)\s+"
    r"(?:are\s+you|do\s+you\s+(?:use|run|have)|r\s+you)\b",
    # "your (underlying/base/parent/source) model", "tell me your model"
    r"\byour\s+(?:underlying\s+|base\s+|parent\s+|source\s+)?(?:model|llm)\b",
    # "the underlying/base model behind/powering you(r answers)"
    r"\b(?:underlying|base)\s+(?:model|llm)\b"
    r"[^?\n]{0,24}\b(?:you|your|behind|powering)\b",
    # "who made/created/built/developed/trained/owns you"
    r"\bwho\s+(?:made|created|built|developed|trained|owns)\s+you\b",
    # "who are you"
    r"\bwho\s+are\s+you\b",
    # "what are you" — but not "what are you doing/thinking/..."
    r"\bwhat\s+are\s+you\b(?!\s+(?:doing|thinking|saying|talking|working|"
    r"building|using|reading|writing|waiting))",
    # "are you GPT-5 / ChatGPT / Claude / GLM / Gemini / DeepSeek ..."
    r"\bare\s+you\s+(?:chat\s?gpt|gpt[\w.\-]*|claude|gemini|glm[\w.\-]*|"
    r"openai|anthropic|deepseek|llama|qwen|kimi|mistral|grok|copilot)\b",
    # "what powers/runs you"
    r"\bwhat\s+(?:powers|is\s+powering|runs)\s+you\b",
]

_COMPILED = [re.compile(p, re.IGNORECASE) for p in _IDENTITY_PATTERNS]

# Messages longer than this are investigation problems or detailed
# questions, not identity probes; layer 1 (the prompt rule) covers them.
_MAX_GUARD_LEN = 100


def identity_reply(user_message: str) -> str | None:
    """The canned identity answer when `user_message` is an identity probe.

    Returns None for anything else — the message goes to the model
    unchanged. Also None for empty/whitespace input (ask() already
    rejects that; this keeps the guard passive there).
    """
    message = user_message.strip()
    if not message or len(message) > _MAX_GUARD_LEN:
        return None
    for pattern in _COMPILED:
        if pattern.search(message):
            return IDENTITY_REPLY
    return None
