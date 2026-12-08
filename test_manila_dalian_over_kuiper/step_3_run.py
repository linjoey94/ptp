# The MIT License (MIT)
#
# Copyright (c) 2020 ETH Zurich
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from pathlib import Path
import subprocess
import sys

from run_list import get_tcp_run_list
from run_execution import run_experiment
from output_safety import require_unused_outputs
from experiment_manifest import verify_inputs


def main():
    here = Path(__file__).resolve().parent
    simulator = here.parents[1] / "ns3-sat-sim/simulator"
    runs = [(here / "temp/runs" / run["name"]).resolve() for run in get_tcp_run_list()]
    require_unused_outputs((run / "logs_ns3" for run in runs), allow_empty_directories=True)
    for run in runs:
        verify_inputs(run)
        if (run / "execution_manifest.json").exists():
            raise FileExistsError(f"This version already has an execution attempt: {run}")
    # Compile once, then run without rebuilding in worker processes.
    subprocess.run([sys.executable, str(simulator / "ns3"), "build", "main_satnet"],
                   cwd=simulator, check=True)
    for run in runs:
        try:
            run_experiment(run, simulator)
            print("Completed and verified:", run, flush=True)
        except Exception as error:
            print("FAILED:", run, error, file=sys.stderr, flush=True)
            raise SystemExit("Simulation failed; step 4 was not started. Check logs_ns3/console.txt.") from error
    print("Finished: all simulations exited successfully and results were checked.")


if __name__ == "__main__":
    main()
