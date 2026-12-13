"""Display policies for already scored generated candidates; no inference."""

import math

GEN_RANK = 10
POLICIES = ("off", "rime-second", "rime-second-and-short")


def keep_generated(scores, own_scores, letters, mode, limit):
    """Return the retained generated indices in score order."""
    ordered = sorted(range(len(scores)), key=lambda i: -scores[i])
    own = sorted(own_scores, reverse=True)
    if mode == "second" and ordered:
        return [i for i in ordered if scores[i] >= scores[ordered[0]] - limit]
    if mode == "rime2" and len(own) >= 2:
        return [i for i in ordered if scores[i] >= own[1] - limit]
    if mode == "short1" and len(own) == 1 and letters < 9:
        return [i for i in ordered if scores[i] >= own[0] - limit]
    return ordered[:1] if mode == "shortcap" and letters < 9 else ordered


def display_indices(scores, own_scores, letters, policy):
    """Runtime policies selected from the offline comparisons."""
    keep = keep_generated(scores, own_scores, letters, "rime2", 0) if policy != "off" else list(range(len(scores)))
    if policy == "rime-second-and-short" and len(own_scores) == 1:
        return keep_generated(scores, own_scores, letters, "short1", 14)
    return keep


def joint_generated(own_scores, lm, beta, penalty, most, letters, policy):
    """Positions and candidate indices in the joint list. Rime comes first on ties."""
    generated_scores = [value - beta * math.log1p(GEN_RANK) - penalty for value in lm]
    best = sorted(display_indices(generated_scores, own_scores, letters, policy),
                  key=lambda i: -generated_scores[i])[:most]
    joint = sorted([(score, True, i) for i, score in enumerate(own_scores)]
                   + [(generated_scores[i], False, i) for i in best], reverse=True)
    return [(position, i) for position, (_, rime, i) in enumerate(joint) if not rime]
