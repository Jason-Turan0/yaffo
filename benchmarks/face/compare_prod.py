"""Compare verified test-set labels with what production had assigned.

Usage: ./venv/bin/python compare_prod.py [--testset DIR]
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from facebench.testset import DEFAULT_TESTSET, NOT_A_FACE, STRANGER, UNSURE, load_testset

SIM_BANDS = [(0.35, "<0.35"), (0.45, "0.35-0.45"), (0.55, "0.45-0.55"), (9.0, ">=0.55")]


def outcome(prod_person: str | None, truth: str) -> str:
    if prod_person is None:
        return {STRANGER: "ignored, is stranger", NOT_A_FACE: "ignored, not a face",
                UNSURE: "ignored, unsure"}.get(truth, "ignored, IS FAMILY")
    if truth == prod_person:
        return "assigned, correct"
    return {STRANGER: "assigned, is stranger", NOT_A_FACE: "assigned, not a face",
            UNSURE: "assigned, unsure"}.get(truth, "assigned, WRONG PERSON")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    ts = load_testset(ap.parse_args().testset)
    print(f"excluded: {ts.excluded or 'none'}; unreliable dates: {[i.id for i in ts.photos if i.date_unreliable]}")

    for kind, items in (("PHOTOS", ts.photos), ("VIDEOS", ts.videos)):
        out, conf, bands, missed = Counter(), Counter(), defaultdict(Counter), Counter()
        for item in items:
            for f in item.faces:
                if f.prod is None:
                    missed[f.identity] += 1
                    continue
                o = outcome(f.prod.assigned, f.identity)
                out[o] += 1
                if "WRONG" in o or "FAMILY" in o:
                    conf[(f.prod.assigned or "ignored", f.identity)] += 1
                if f.prod.assigned:
                    s = f.prod.similarity or 0.0
                    band = next(name for hi, name in SIM_BANDS if s < hi)
                    bands[band]["ok" if o == "assigned, correct" else "bad"] += 1
        print(f"\n== {kind}: production vs verified")
        for k, v in out.most_common():
            print(f"  {k:<24}{v:>5}")
        print("  assigned accuracy by similarity:")
        for _, name in SIM_BANDS:
            c = bands[name]
            if c:
                print(f"    {name:<10} {c['ok']}/{c['ok'] + c['bad']} ({100 * c['ok'] / (c['ok'] + c['bad']):.0f}%)")
        print("  production -> truth:", ", ".join(f"{a}->{b} {n}" for (a, b), n in conf.most_common(12)))
        if missed:
            print("  added in review (detector misses):", dict(missed))

    tp = fp = fn = 0
    fn_people = Counter()
    for v in ts.videos:
        prod = {f.prod.assigned for f in v.faces if f.prod and f.prod.assigned}
        tp += len(prod & v.present); fp += len(prod - v.present); fn += len(v.present - prod)
        fn_people.update(v.present - prod)
    print(f"\n== VIDEO people per clip (truth inferred from face labels)")
    print(f"  precision {tp / (tp + fp):.0%}  recall {tp / (tp + fn):.0%}  "
          f"({tp} found, {fp} wrongly listed, {fn} missed: {dict(fn_people.most_common())})")
    print(f"  clips with strangers: {sum(v.strangers_present for v in ts.videos)}/{len(ts.videos)}")


if __name__ == "__main__":
    main()
