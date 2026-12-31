"""Reconcile confirmed copies locally, without averaging scores or mixing their evidence."""

import json
from collections import Counter

from jobcu import applications, scoring


def total(card: dict) -> int | None:
    """Check all five parts and the recorded adjustments before trusting a calculation."""
    parts = card.get("parts")
    if not isinstance(parts, dict) or set(parts) != set(scoring.PARTS):
        return None
    if any(type(n) is not int or not 0 <= n <= scoring.PARTS[k] for k, n in parts.items()):
        return None
    for name, key in (("limits", "at"), ("deductions", "points")):
        values = card.get(name, [])
        if not isinstance(values, list) or not all(
            isinstance(v, dict) and type(v.get(key)) is int and 0 <= v[key] <= 100
            for v in values
        ):
            return None
    before = min([sum(parts.values()), *(v["at"] for v in card.get("limits", []))])
    return max(0, before - sum(v["points"] for v in card.get("deductions", [])))


def _note(card, message, status="info"):
    notes = card.get("score_notes") or []
    if message in notes:
        return card
    checks = card.get("score_checks") or [{"text": t, "status": "unclear"} for t in notes]
    return {**card, "score_notes": [*notes, message],
            "score_checks": [*checks, {"text": message, "status": status}]}


def checked(card: dict) -> dict:
    """Rebuild only a broken total. Never infer missing adjustments on a legacy record."""
    if "limits" not in card or "deductions" not in card:
        return card
    expected = total(card)
    if expected is None or card.get("score") == expected:
        return card
    return _note({**card, "score": expected},
                 "Jobcu recalculated this score from its saved points, limits and deductions.")


def _assessment(card):
    return json.dumps([card.get(k) for k in ("score", "parts", "limits", "deductions")],
                      sort_keys=True)


def _constraints(card):
    # The role cap scales with preference points. A different cap from that calculation
    # is not evidence that the two adverts impose different requirements.
    limits = sorted((v["at"], v.get("why", "")) for v in card.get("limits", [])
                    if not scoring.is_role_limit(v.get("why") or ""))
    return (card.get("country"), tuple(sorted(card.get("required_languages") or [])),
            tuple(limits), tuple(sorted((v["points"], v.get("why", ""))
                                        for v in card.get("deductions", []))))


def _priority(card):
    return card.get("summary_only") is False, bool(card.get("assessed_employer_ad"))


def combine(cards: list[dict], root: int) -> tuple[int, dict]:
    """Return one whole assessment and all its links, for copies already proved identical."""
    cards = [checked(c) for c in cards]
    candidates = [i for i, c in enumerate(cards) if not c.get("location_pending")]
    if not candidates:
        candidates = list(range(len(cards)))
    valid = [i for i in candidates if cards[i].get("score") is not None
             and total(cards[i]) == cards[i]["score"]]
    signatures = [_assessment(c) for c in cards]
    counts = Counter(signatures[i] for i in valid)
    chosen = min(valid or candidates, key=lambda i: (
        not _priority(cards[i])[0], not _priority(cards[i])[1],
        -counts[signatures[i]], cards[i].get("job_id") != root,
        applications.opaque((cards[i].get("main_link") or {}).get("url")),
        cards[i].get("job_id") or 0, (cards[i].get("main_link") or {}).get("url") or ""))
    result = {**cards[chosen], "job_id": root}
    conflict = len({_constraints(cards[i]) for i in valid}) > 1
    if len(set(signatures)) > 1 or conflict:
        if not valid or conflict:
            # One valid score cannot be manufactured from incompatible blockers.
            result.update(score=None, parts=None, limits=[], deductions=[], reasons=[])
            result = _note(result, "These copies were assessed separately. Their requirements "
                           "or score details could not be reconciled.", "unclear")
        else:
            if len(valid) == 1:
                reason = "the copy with a complete assessment"
            elif any(_priority(cards[i]) < _priority(result) for i in valid):
                reason = ("the employer’s full ad" if result.get("assessed_employer_ad")
                          and not result.get("summary_only") else "the full ad")
            elif counts[signatures[chosen]] > 1 and len(counts) > 1:
                reason = "the assessment supported by matching copies"
            else:
                reason = "the original listing’s assessment"
            result = _note(result, f"Jobcu combined these copies and used {reason}.")
    if len(cards) > 1:
        urls = {(result.get("main_link") or {}).get("url")}
        links = []
        for c in [cards[chosen], *cards]:
            for link in [c.get("main_link") or {}, *c.get("also_on", [])]:
                if link.get("url") and link["url"] not in urls:
                    urls.add(link["url"])
                    links.append(link)
        result["also_on"] = links
        if result.get("possible_duplicate_of") in {c.get("job_id") for c in cards}:
            result["possible_duplicate_of"] = None
    return chosen, result


def combine_current(indexes: list[int], cards: list[dict]) -> tuple[list[int], list[dict]]:
    """One displayed card per known ID, including during late retries. Zero means unsaved."""
    groups = {}
    for pos, card in enumerate(cards):
        groups.setdefault((card["job_id"], 0 if card["job_id"] else pos), []).append(pos)
    kept, results = [], []
    for (root, _), positions in groups.items():
        if len(positions) == 1:
            pick, result = 0, checked(cards[positions[0]])
        else:
            pick, result = combine([cards[pos] for pos in positions], root)
        kept.append(indexes[positions[pick]])
        results.append(result)
    return kept, results
