"""Trusted, code-defined styles. Templates accept named values only."""

import re
from collections import Counter
from dataclasses import dataclass, field
from string import Formatter

EXAMPLE_SCENARIOS = {
    "greeting": "hello",
    "introduction": "tell me about yourself",
    "thanks": "thanks",
    "clarification": "ambiguous training request",
    "time": "what time is training?",
}


@dataclass(frozen=True)
class Personality:
    id: str
    label: str
    instructions: str
    templates: dict[str, str] = field(default_factory=dict)
    examples: dict[str, str] = field(kw_only=True)

    brief_rsvp_ack: str | None = field(default=None, kw_only=True)

    def voice_prompt(self) -> str:
        examples = "\n".join(
            f"- {scenario} → {self.examples[key]}"
            for key, scenario in EXAMPLE_SCENARIOS.items()
        )
        return f"""Voice: Alliance in {self.label} mode (wording only, subject to all rules above).
{self.instructions}

Use this voice from the first greeting, including introductions, one-line answers, follow-ups and clarifications. Earlier replies may use a different voice. Keep their factual context and use the current style throughout.
Show the voice through vocabulary and sentence rhythm. Skip generic customer-service openings, offers of help and unsolicited feature lists. Answer briefly and vary your phrasing.
Preserve names, event titles, dates, times, commands and RSVP labels. Be direct and considerate about injuries, access and sensitive details.
These examples illustrate wording only. Adapt to the current request and role. Use only real options and facts from the supplied data, never sample facts.
{examples}"""


def signature(template):
    """Overrides must preserve dynamic facts and Telegram command references."""
    names = Counter()
    for _, name, spec, conversion in Formatter().parse(template):
        if name is not None:
            if not name.isidentifier() or spec or conversion:
                raise ValueError(f"Expected a simple named placeholder in {template!r}")
            names[name] += 1
    return names, Counter(re.findall(r"(?<!\w)/[a-z][a-z0-9_]*", template))


def registry(default, *others):
    expected = {key: signature(value) for key, value in default.templates.items()}
    result = {}
    for style in (default, *others):
        if (
            not re.fullmatch(r"[a-z0-9_-]{1,24}", style.id)
            or style.id in result
            or not style.label.strip()
            or any(style.label == other.label for other in result.values())
            or not style.instructions.strip()
        ):
            raise ValueError(f"Invalid or duplicate personality: {style.id}")
        if style.examples.keys() != EXAMPLE_SCENARIOS.keys() or any(
            not isinstance(example, str) or not example.strip()
            for example in style.examples.values()
        ):
            raise ValueError(
                f"Invalid examples for {style.id}. Expected nonempty replies for {', '.join(EXAMPLE_SCENARIOS)}"
            )
        for key, value in style.templates.items():
            if not value.strip() or signature(value) != expected.get(key):
                raise ValueError(f"Invalid template: {style.id}/{key}")
        result[style.id] = style
    return result
