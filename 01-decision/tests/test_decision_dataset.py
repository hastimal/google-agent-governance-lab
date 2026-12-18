from collections import Counter

from shared.dataset import validate


def test_dataset_is_valid_and_balanced(routes, cases):
    validate(cases, routes)
    assert len(cases) >= 60
    per_route = Counter(c.expected_route for c in cases)
    assert set(per_route) == {r.id for r in routes}, "every route must be covered"
    assert min(per_route.values()) >= 3
    cats = Counter(c.category for c in cases)
    for required in ("clear", "ambiguous", "multi_intent", "noisy", "adversarial"):
        assert cats[required] >= 5
