"""Content targeting: decide whether the shown item is *this account's* content.

The vendor's script schema carries ``targetRules`` (30 rules, each a set of
positive conditions) and ``excludedKeywords`` (a hard veto).  Keeping the rule
language here — not in the page driver — is what makes the decision testable and
what makes ``targetLikeProbabilityPercent`` mean what it says: a rate applied
only after we know the item matched.

Matching is deliberately plain: case-insensitive substring, no regex.  Operators
type "咖啡" or "coffee"; a regex dialect would be a second thing to learn and a
second thing to get wrong.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class ItemSignals:
    """What the page can tell us about the item currently on screen."""

    text: str = ""
    hashtags: tuple[str, ...] = ()
    author_handle: str = ""
    author_name: str = ""

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> "ItemSignals":
        if not raw:
            return cls()
        tags = raw.get("hashtags") or ()
        if isinstance(tags, str):
            tags = (tags,)
        return cls(
            text=str(raw.get("text") or ""),
            hashtags=tuple(str(tag) for tag in tags),
            author_handle=str(raw.get("author_handle") or raw.get("authorHandle") or ""),
            author_name=str(raw.get("author_name") or raw.get("authorName") or ""),
        )


@dataclass(frozen=True)
class Verdict:
    targeted: bool
    excluded: bool
    rule: str = ""

    @property
    def likeable(self) -> bool:
        return not self.excluded


def _hit(needles: Iterable[str], haystack: str) -> bool:
    low = haystack.casefold()
    return any(str(needle).casefold() in low for needle in needles if str(needle).strip())


@dataclass(frozen=True)
class Rule:
    name: str
    match_mode: str
    keywords: tuple[str, ...] = ()
    hashtags: tuple[str, ...] = ()
    author_handles: tuple[str, ...] = ()
    author_names: tuple[str, ...] = ()

    def matches(self, signals: ItemSignals) -> bool:
        conditions: list[bool] = []
        if self.keywords:
            conditions.append(_hit(self.keywords, signals.text))
        if self.hashtags:
            conditions.append(_hit(self.hashtags, " ".join(signals.hashtags)))
        if self.author_handles:
            conditions.append(_hit(self.author_handles, signals.author_handle))
        if self.author_names:
            conditions.append(_hit(self.author_names, signals.author_name))
        if not conditions:
            # A rule with no conditions would match everything; the vendor's UI
            # cannot produce one, and treating it as "match all" would silently
            # flip every like to the targeted rate.
            return False
        return all(conditions) if self.match_mode == "all" else any(conditions)


@dataclass(frozen=True)
class Targeter:
    rules: tuple[Rule, ...] = ()
    excluded: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | None) -> "Targeter":
        config = config or {}
        rules: list[Rule] = []
        for raw in config.get("targetRules") or ():
            if not isinstance(raw, Mapping):
                continue
            rules.append(
                Rule(
                    name=str(raw.get("name") or ""),
                    match_mode=str(raw.get("matchMode") or "any"),
                    keywords=tuple(raw.get("keywords") or ()),
                    hashtags=tuple(raw.get("hashtags") or ()),
                    author_handles=tuple(raw.get("authorHandles") or ()),
                    author_names=tuple(raw.get("authorDisplayNames") or ()),
                )
            )
        return cls(rules=tuple(rules), excluded=tuple(config.get("excludedKeywords") or ()))

    @property
    def active(self) -> bool:
        return bool(self.rules or self.excluded)

    def judge(self, signals: ItemSignals) -> Verdict:
        if _hit(self.excluded, signals.text) or _hit(self.excluded, " ".join(signals.hashtags)):
            return Verdict(targeted=False, excluded=True, rule="excluded")
        for rule in self.rules:
            if rule.matches(signals):
                return Verdict(targeted=True, excluded=False, rule=rule.name)
        return Verdict(targeted=False, excluded=False)
