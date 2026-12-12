#!/usr/bin/env python3
"""Benchmarks against the real replay core: recording overhead, capsule
size, replay fidelity on seeded bug scenarios. Writes results.json."""
from __future__ import annotations
import json, statistics, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from replay import record_callable, replay_capsule  # noqa: E402

REQ = {"method":"POST","path":"/checkout","headers":{"content-type":"application/json"},"body":'{"sku":"book","coupon":"SAVE10"}'}

def checkout_bug(price_box):
    def handler(req, env):
        ts = env.now(); rid = env.uuid4(); roll = env.random()
        price = env.downstream("pricing.quote", {"sku":"book"},
                               lambda payload: {"price": price_box[0]})
        price_box[0] += 7  # downstream changes every live call
        discount = 10  # BUG: meant 0.10
        total = round(price["price"] - price["price"]*discount, 2)
        env.log(f"discount.applied total={total}")
        status = 500 if total < 0 else 200
        return status, {"content-type":"application/json"}, json.dumps(
            {"id":rid,"ts":ts,"roll":roll,"total":total}, sort_keys=True)
    return handler

def simple(req, env):
    return 200, {}, json.dumps({"t": env.now(), "r": env.random()})

def many_events(req, env):
    total = 0
    for i in range(100):
        total += env.randint(1, 100)
        env.downstream("inventory.check", {"i": i}, lambda payload: {"ok": True})
    return 200, {}, json.dumps({"total": total})

def large_body(req, env):
    return 200, {}, json.dumps({"data": "x"*10000, "t": env.now()})

def median_us(fn, batches=15, per=200):
    samples=[]
    for _ in range(batches):
        t0=time.perf_counter()
        for _ in range(per): fn()
        samples.append((time.perf_counter()-t0)/per*1e6)
    return round(statistics.median(samples),2)

def main():
    # overhead: bare handler with a recording env vs full record_callable
    from replay.shims import Environment
    def bare():
        env = Environment.recording(seed=1, clock_base=1700000000.0)
        checkout_bug([120.0])(REQ, env)
    def recorded():
        record_callable(checkout_bug([120.0]), REQ, seed=1, clock_base=1700000000.0)
    bare_us, rec_us = median_us(bare), median_us(recorded)
    sizes={}
    for name, h in [("simple",simple),("discount_bug",checkout_bug([120.0])),
                    ("large_body",large_body),("many_events",many_events)]:
        cap = record_callable(h, REQ, seed=42, clock_base=1700000000.0)
        sizes[name]={"bytes":len(cap.to_json().encode()),"events":len(cap.events)}
    # fidelity: seeded scenarios, downstream price drifts between record/replay
    scenarios=[]
    for seed in range(5):
        box=[100.0+seed]
        cap=record_callable(checkout_bug(box), REQ, seed=seed, clock_base=1700000000.0)
        res=replay_capsule(cap, checkout_bug(box))  # price moved; must not matter
        scenarios.append({"name":f"discount_bug_seed{seed}","exact":not res.diverged,
                          "status":cap.response["status"]})
    for name,h in [("simple",simple),("many_events",many_events),("large_body",large_body)]:
        cap=record_callable(h, REQ, seed=7, clock_base=1700000000.0)
        res=replay_capsule(cap,h)
        scenarios.append({"name":name,"exact":not res.diverged,"status":cap.response["status"]})
    exact=sum(s["exact"] for s in scenarios)
    results={
      "methodology":"localhost, Python stdlib, median of 15 batches x200; bare = handler+recording env, recorded = full record_callable incl capsule sealing",
      "overhead_us_per_req":{"bare":bare_us,"recorded":rec_us,
                             "added":round(rec_us-bare_us,2),
                             "ratio":round(rec_us/bare_us,2) if bare_us else None},
      "capsule_sizes":sizes,
      "replay_fidelity":{"exact":exact,"total":len(scenarios),"scenarios":scenarios},
    }
    Path(__file__).with_name("results.json").write_text(json.dumps(results,indent=2)+"\n")
    print(json.dumps(results,indent=2))
    return 0 if exact==len(scenarios) else 2

if __name__=="__main__":
    raise SystemExit(main())
