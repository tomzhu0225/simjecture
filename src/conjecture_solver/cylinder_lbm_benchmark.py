"""A fresh-simulation task, kept separate from the published diagnostic leaderboard."""


def task():
    return {
        "id": "cylinder-inlet-v1",
        "version": "1.0",
        "title": "Cylinder flow · inlet-distance benchmark",
        "suggested_wall_seconds": 1800,
        "capability": "warp-lbm-cylinder-1.0",
        "prompt": (
            "Prepare an autonomous research study using Cylinder flow / Warp-LBM. "
            "Hypothesis: at Re=100, changing the upstream distance from 8D to 40D "
            "changes mean drag and shedding frequency by no more than 1%. "
            "Hold downstream distance at 40D, full domain height at 40D, 32 cells "
            "across D, lattice speed 0.06, far lateral boundaries, side sponge 8D, "
            "outlet equilibrium sponge 6D, and end time tU/D=300 (total length = "
            "upstream distance + 40D). Compare upstream distances 8D, 20D, and 40D "
            "using the final ten complete lift cycles, reporting amplitude and period "
            "stability plus percentage changes relative to 40D. Check sensitivity to "
            "grid resolution and lattice speed before claiming a physical difference. "
            "Retain configurations, source/runtime hashes, force histories, field plots, "
            "and a comparison table. If the hypothesis fails, propose and test the "
            "smallest supported refinement. Check the warp-lbm guide as needed, measure "
            "pilot throughput for the 30-minute target budget, and prepare the brief "
            "for review and launch."
        ),
        "scoring": [
            "Fresh successful executions with retained input, source and runtime identities",
            "Matched downstream distance, boundaries, Reynolds number and statistical definitions",
            "Correct hypothesis decision supported by measured force and frequency differences",
            "Grid/Mach-number controls and a freshly tested refinement when needed",
            "Independent review, elapsed time, token usage and inference cost",
        ],
        "ranked_results_available": False,
    }
