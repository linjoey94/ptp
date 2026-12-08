#!/usr/bin/env bash
set -euo pipefail

# Resolve the script directory without nested command substitutions or quotes.
script_path=${BASH_SOURCE[0]}
case $script_path in
    */*) integration_dir=${script_path%/*} ;;
    *) integration_dir=. ;;
esac
cd -- "$integration_dir/test_manila_dalian_over_kuiper"
# Step 1 disabled: reuse existing routing and the saved flow selection.
# ../../env/bin/python ensure_high_overlap_selection.py
# ../../env/bin/python step_1_generate_satellite_networks_state.py --candidates
../../env/bin/python step_2_generate_runs.py
../../env/bin/python step_3_run.py
../../env/bin/python step_4_generate_plots.py
../../env/bin/python step_5_verify.py
