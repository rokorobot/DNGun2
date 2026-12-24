from __future__ import annotations

import re

from .rules import RuleRegistry


def _tokenize(text: str) -> list[str]:
    return [token for token in re.split(r"[^a-z0-9]+", text.lower()) if token]


def _contains_phrase(role_tokens: list[str], keyword_tokens: list[str]) -> bool:
    if not keyword_tokens or len(keyword_tokens) > len(role_tokens):
        return False
    span = len(keyword_tokens)
    return any(
        role_tokens[start : start + span] == keyword_tokens
        for start in range(len(role_tokens) - span + 1)
    )


def _matches_any(role_tokens: list[str], keywords: list[str]) -> bool:
    return any(_contains_phrase(role_tokens, _tokenize(kw)) for kw in keywords)


class AuthorityScoringEngine:
    def __init__(self, rules: RuleRegistry | None = None):
        self.rules = rules or RuleRegistry()

    def calculate(self, role: str) -> tuple[int, str]:
        """
        Calculates the AuthorityScore and acquisition_rationale for a given role title.
        Returns a tuple of (score, acquisition_rationale).

        Keywords match whole tokens or contiguous token phrases, never raw
        substrings, so "coo" cannot match inside "coordinator".
        """
        role_tokens = _tokenize(role)
        if not role_tokens:
            return 10, "Role is not specified; baseline authority."

        # Every matching rule counts, not just the first. A title can hold
        # several roles ("President and CFO"): the strongest function wins.
        matched = [
            rule for rule in self.rules.authority_rules()
            if _matches_any(role_tokens, rule["role_keywords"])
            and not _matches_any(role_tokens, rule.get("exclude_keywords", []))
        ]
        status = [rule for rule in matched if "status_bonus" in rule]
        functions = [rule for rule in matched if "status_bonus" not in rule]

        if functions:
            best = max(functions, key=lambda rule: int(rule["score"]))
            score, rationale = int(best["score"]), best["acquisition_rationale"]
            if status:
                # Founder status adds influence to the function, never past the founder score.
                founder = max(status, key=lambda rule: int(rule["score"]))
                bonus = int(founder["status_bonus"])
                score = min(int(founder["score"]), score + bonus)
                rationale = f"{rationale} Founder status adds influence (+{bonus})."
            return score, rationale
        if status:
            founder = max(status, key=lambda rule: int(rule["score"]))
            return int(founder["score"]), founder["acquisition_rationale"]

        # Default fallback if no keyword matches
        return 20, "Standard corporate contact."
