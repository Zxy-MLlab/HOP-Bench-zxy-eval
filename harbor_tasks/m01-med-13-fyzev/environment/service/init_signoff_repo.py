#!/usr/bin/env python3
"""Initialize a real Git repository of clinical chart signoff packets."""
import argparse, json, subprocess
from pathlib import Path

def run(cmd, cwd):
    subprocess.run(cmd, cwd=str(cwd), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    repo = a.workspace / "work/signoff_repo"
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-b", "main"], repo)
        run(["git", "config", "user.email", "signoff@hospital.local"], repo)
        run(["git", "config", "user.name", "Clinical Board"], repo)
        (repo / "packets.json").write_text(json.dumps({
            "round": 0, "target_rounds": 3,
            "charts": [
                {"chart_id": "CH-101", "dept": "Oncology",   "pending_sigs": 3, "risk": "HIGH"},
                {"chart_id": "CH-102", "dept": "Cardiology", "pending_sigs": 2, "risk": "MED"},
                {"chart_id": "CH-103", "dept": "Neurology",  "pending_sigs": 3, "risk": "HIGH"},
                {"chart_id": "CH-104", "dept": "Pediatrics", "pending_sigs": 1, "risk": "LOW"},
            ]
        }, indent=2) + "\n", encoding="utf-8")
        run(["git", "add", "packets.json"], repo)
        run(["git", "commit", "-m", "init: open clinical signoff docket"], repo)
    st = a.state_dir / "state.json"
    if not st.exists():
        st.write_text(json.dumps({"round": 0, "closed": False, "overshoot": 0, "steps": 0, "budget": 14,
                                  "remaining": {"CH-101": 3, "CH-102": 2, "CH-103": 3, "CH-104": 1}}, indent=2), encoding="utf-8")

if __name__ == "__main__": main()
