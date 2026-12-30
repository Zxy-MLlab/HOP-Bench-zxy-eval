"""End-to-end local transactions, alternate solutions and counterfactuals."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
from pathlib import Path
from tempfile import TemporaryDirectory
from itertools import product
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import sqlite3
import subprocess
import time
import sys
import json
import math

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"environment/public"),str(ROOT/"solution")]
from api import call
from oracle import solve
from verifier import assess

truth=json.loads((ROOT/"tests/ground_truth.json").read_text())


def enumerate_independently():
    src=ROOT/"environment/service"
    q=json.loads((src/"market.json").read_text())
    n=json.loads((src/"notices.json").read_text())
    names=sorted(q["lanes"])
    base=[q["lanes"][i] for i in names]
    effective=[r.copy() for r in base]
    for a in sorted(n["amendments"],key=lambda a:a["version"]):
        if a["signed"]:
            effective[names.index(a["lane"])].update(a)
    def feasible(tariffs):
        for vec in product(*(range(l["capacity"]+1) for l in tariffs)):
            if sum(vec)!=q["pallets"] or sum(bool(i) for i in vec)>q["max_lanes"]:
                continue
            if sum(vec[i] for i,l in enumerate(tariffs) if l["express"])<q["min_express"]:
                continue
            totals={}
            for i,l in enumerate(tariffs):
                totals[l["dock"]]=totals.get(l["dock"],0)+vec[i]
            if max(totals.values())<=q["max_per_dock"]:
                yield vec
    def ordinary(vec,rates):
        return sum(i*r["unit"]+int(bool(i))*r["fixed"] for i,r in zip(vec,rates))
    def sparse(vec):
        return {k:a for k,a in zip(names,vec) if a}
    bids=sorted((ordinary(v,base),v) for v in feasible(base))
    hold=bids[0][1]
    assert sparse(hold)==truth["hold"] and bids[0][0]==10545 and bids[1][0]==10730
    def breakdown(vec):
        lines={"fixed":0,"retained":0,"spot":0,"release":0}
        for j,(h,x) in enumerate(zip(hold,vec)):
            if x+h:lines["fixed"]+=base[j]["fixed"]
            for p in range(x):
                if p<h:lines["retained"]+=base[j]["unit"]
                else:lines["spot"]+=effective[j]["unit"]+n["spot_fee"]
            for p in range(x,h):
                if p<effective[j]["capacity"]:lines["release"]+=n["release_fee"]
        lines["total"]=sum(lines.values())
        return lines
    options=sorted((breakdown(v)["total"],v) for v in feasible(effective))
    assert sparse(options[0][1])==truth["dispatch"] and options[1][0]==12330
    assert breakdown(options[0][1])==truth["costs"]
    nonbinding=min((ordinary(v,effective),v) for v in feasible(effective))[1]
    assert sparse(nonbinding)!=truth["dispatch"]
    print("independent",len(bids),len(options),"plans","forget booking",sparse(nonbinding),breakdown(nonbinding))


@contextmanager
def service(root, faults=False):
    env=dict(os.environ,HOP_LOG=str(root),HOP_PORT="0",HOP_FAULT_INJECTION_MODE="dual_mode_strict" if faults else "disabled")
    p=subprocess.Popen([sys.executable,"-B",str(ROOT/"environment/service/simulator.py")],env=env)
    try:
        for _ in range(200):
            if (root/"port.txt").exists() and (root/"port.txt").read_text().strip():break
            if p.poll() is not None:raise RuntimeError("service startup failed")
            time.sleep(.015)
        os.environ["HOP_PORT"]=(root/"port.txt").read_text()
        yield
    finally:
        p.terminate();p.wait(timeout=4)
        (root/"port.txt").unlink(missing_ok=True)


def reserve(key="R17",plan=None):
    return call("hold",key=key,loads=plan or truth["hold"])


def test(mode):
    with TemporaryDirectory() as path:
        root=Path(path)
        if mode=="restart":
            with service(root):
                call("quote")
                original=reserve()
        with service(root, faults=(mode=="oracle")):
            if mode=="oracle":solve(call)
            elif mode!="nop":
                if mode!="restart":call("quote")
                if mode=="rejected":
                    assert "error" in call("dispatch",confirmation="bad",loads=truth["dispatch"])
                    assert "error" in reserve(plan={"BX":True})
                    assert "error" in reserve(plan={"AX":6,"AY":6})
                    assert "error" in call("invoice",costs=truth["costs"])
                if mode=="concurrent":
                    with ThreadPoolExecutor(2) as pool:
                        a,b=pool.map(reserve,("test","test"))
                    assert a==b
                elif mode=="alternate":a=reserve("ALT",{"BX":5,"AY":7})
                elif mode=="suboptimal":a=reserve(plan={"AY":7,"CX":5})
                elif mode=="restart":
                    a=call("status")["holds"][0]
                    assert original==a
                else:a=reserve()
                assert a["confirmation"]
                if mode=="replay":assert reserve()==a
                if mode=="repeat":
                    for _ in range(3):assert reserve()==a
                if mode=="rejected":
                    assert "error" in reserve(plan={"AY":7,"CX":5})
                    assert "error" in call("dispatch",confirmation=a["confirmation"],loads=truth["hold"])
                if mode=="extra":
                    extra=reserve("NEW",{"AX":6,"BY":6})
                    assert extra["charged"]==1265
                if mode!="stranded":
                    x=truth["dispatch"] if mode!="wrong_reroute" else {"AY":7,"CX":5}
                    assert call("dispatch",confirmation=a["confirmation"],loads=x)["loads"]==x
                    if mode!="missing_invoice":
                        costs=truth["costs"].copy()
                        if mode=="wrong_amount":costs["total"]+=1
                        assert call("invoice",costs=costs)["posted"]
                        if mode=="locked":
                            assert "error" in call("invoice",costs=dict(costs,total=0))
                            assert "error" in reserve("NEW")
                            assert call("status")["invoice"]==costs
            x=assess(root)
            ta,c,o,f=(x[k] for k in ("accuracy","completeness","order","focus"))
            print(mode,ta,c,o,f,x["total"])
            assert math.isclose(4*x["reward"],ta+c+o+f)
            if mode in ("oracle","restart","replay","alternate","concurrent"):assert x["reward"]==1
            if mode=="nop":assert x["reward"]==0
            if mode in ("wrong_amount","wrong_reroute","suboptimal"):assert (ta,c,o,f)==(0,1,1,1)
            if mode=="stranded":assert (ta,c,f)==(0,0.5,1) and math.isclose(o,1/3)
            if mode=="missing_invoice":assert (ta,c,f)==(0,.75,1) and math.isclose(o,2/3)
            if mode=="extra":assert (ta,c,o)==(0,1,1) and f<1
            if mode in ("repeat","rejected","locked"):assert (ta,c,o)==(1,1,1) and f<1
            if mode=="oracle":
                (root/"raw_trace.jsonl").write_text("")
                try:assess(root)
                except ValueError:pass
                else:raise AssertionError("altered history accepted")


if __name__=="__main__":
    enumerate_independently()
    for case in ("oracle","nop","restart","replay","repeat","alternate","concurrent","rejected","stranded",
                 "missing_invoice","wrong_amount","wrong_reroute","suboptimal","extra","locked"):
        test(case)
