"""Compare paired five-second post-handover goodput, without rerunning simulation."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from experiment_manifest import config_values, input_hashes
from run_execution import validate_completed_run

HERE = Path(__file__).resolve().parent
WINDOW_NS = 5_000_000_000


def compare(comparison):
    metadata = json.loads((comparison / 'summary.json').read_text())
    tables, directories, runs = {}, {}, {}
    for label in ('CUBIC', 'V6'):
        run = HERE / 'temp/runs' / metadata['runs'][label]
        validate_completed_run(run)
        directory = Path(metadata['analyses'][label])
        manifest = json.loads((directory / 'analysis_manifest.json').read_text())
        if manifest['input_sha256'] != input_hashes(run):
            raise ValueError(f'{label} analysis input mismatch')
        directories[label], runs[label] = directory, run
        tables[label] = pd.read_csv(directory / 'handover_comparison.csv').set_index(['flow_id', 'time_s']).sort_index()
    if (runs['CUBIC'] / 'schedule.csv').read_bytes() != (runs['V6'] / 'schedule.csv').read_bytes():
        raise ValueError('Flow schedules differ')
    if not tables['CUBIC'].index.equals(tables['V6'].index):
        raise ValueError('Handover event sets differ')
    first, second = (config_values(runs[label]) for label in ('CUBIC', 'V6'))
    if first['dynamic_state_update_interval_ns'] != second['dynamic_state_update_interval_ns']:
        raise ValueError('Routing intervals differ')
    if first['satellite_network_routes_dir'] != second['satellite_network_routes_dir']:
        raise ValueError('Routing directories differ')
    duration = int(first['simulation_end_time_ns'])
    if duration != int(second['simulation_end_time_ns']):
        raise ValueError('Durations differ')
    rows = tables['CUBIC'][['endpoints', 'complete_window', 'overlapping_event_window']].copy()
    event_ns = np.rint(rows.index.get_level_values('time_s').to_numpy() * 1e9).astype(np.int64)
    rows['post5_complete'] = (event_ns + WINDOW_NS <= duration)
    isolated = []
    for (flow, time), ns in zip(rows.index, event_ns):
        times = event_ns[rows.index.get_level_values('flow_id') == flow]
        isolated.append(not np.any((np.abs(times - ns) > 0) & (np.abs(times - ns) < WINDOW_NS)))
    rows['post5_isolated'] = isolated
    for label in ('CUBIC', 'V6'):
        delivered = {}
        for flow in rows.index.get_level_values('flow_id').unique():
            array = pd.read_csv(runs[label] / f'logs_ns3/tcp_flow_{flow}_progress.csv',
                                header=None, usecols=[1, 2], dtype=np.int64).to_numpy()
            def acked(time):
                index = np.searchsorted(array[:, 0], time, side='right') - 1
                return int(array[index, 1]) if index >= 0 else 0
            for own_flow, time in rows.index:
                if own_flow != flow:
                    continue
                ns = int(round(time * 1e9))
                delivered[own_flow, time] = acked(ns + WINDOW_NS) - acked(ns) if ns + WINDOW_NS <= duration else np.nan
        rows[f'{label.lower()}_acked_bytes_after5'] = pd.Series(delivered)
        rows[f'{label.lower()}_goodput_mbps_after5'] = rows[f'{label.lower()}_acked_bytes_after5'] * 8 / 5 / 1e6
        eligible = rows.complete_window
        if not np.allclose(rows.loc[eligible, f'{label.lower()}_goodput_mbps_after5'],
                           tables[label].loc[eligible, 'after_goodput_mbps']):
            raise ValueError('Recomputed post-handover goodput does not match stored analysis')
    rows['delta_mbps'] = rows.v6_goodput_mbps_after5 - rows.cubic_goodput_mbps_after5
    rows['winner'] = np.where(~rows.post5_complete, 'excluded',
                               np.where(rows.delta_mbps > 1e-9, 'V6',
                                        np.where(rows.delta_mbps < -1e-9, 'CUBIC', 'tie')))
    masks = {
        'all_complete_post5': rows.post5_complete,
        'isolated_post5': rows.post5_complete & rows.post5_isolated,
        'previous_strict_before_after5': rows.complete_window & ~rows.overlapping_event_window,
    }
    groups, per_flow = {}, []
    for name, mask in masks.items():
        selected = rows[mask]
        groups[name] = dict(events=len(selected), v6_wins=int((selected.winner == 'V6').sum()),
                            cubic_wins=int((selected.winner == 'CUBIC').sum()), ties=int((selected.winner == 'tie').sum()),
                            v6_win_pct=float((selected.winner == 'V6').mean() * 100),
                            cubic_mean_window_goodput_mbps=float(selected.cubic_goodput_mbps_after5.mean()),
                            v6_mean_window_goodput_mbps=float(selected.v6_goodput_mbps_after5.mean()),
                            mean_goodput_change_pct=float((selected.v6_goodput_mbps_after5.mean() /
                                                          selected.cubic_goodput_mbps_after5.mean() - 1) * 100))
        for flow, group in selected.groupby(level=0):
            per_flow.append(dict(filter=name, flow_id=int(flow), events=len(group),
                                 v6_wins=int((group.winner == 'V6').sum()),
                                 cubic_wins=int((group.winner == 'CUBIC').sum()), ties=int((group.winner == 'tie').sum()),
                                 cubic_mean_goodput_mbps=float(group.cubic_goodput_mbps_after5.mean()),
                                 v6_mean_goodput_mbps=float(group.v6_goodput_mbps_after5.mean())))
    identities = pd.read_csv(directories['V6'] / 'flow_analysis.csv')[['flow_id', 'source_city', 'target_city']]
    flows = pd.DataFrame(per_flow).merge(identities, on='flow_id', validate='many_to_one')
    for version in range(1000):
        output = HERE / 'temp' / ('post_handover_5s_comparison' + (f'_{version}' if version else ''))
        try:
            output.mkdir()
            break
        except FileExistsError:
            continue
    rows.reset_index().merge(identities, on='flow_id', validate='many_to_one').to_csv(output / 'events.csv', index=False)
    flows.to_csv(output / 'per_flow.csv', index=False)
    summary = dict(runs=metadata['runs'], routing_interval_ms=int(first['dynamic_state_update_interval_ns']) // 1_000_000,
                   event_definition='One event per flow and handover time; simultaneous source/destination handovers merged.',
                   metric='ACKed-byte increment over (handover time, handover time + 5 s], converted to Mbps.',
                   filters=dict(all_complete_post5='Post window must finish by simulation end; earlier-than-5s handovers allowed.',
                                isolated_post5='Additionally exclude events with another same-flow handover less than 5 s away in either direction.',
                                previous_strict_before_after5='Previous analysis filter: complete pre/post 5 s and no same-flow handover within 10 s.'),
                   groups=groups, excluded_incomplete_post5=int((~rows.post5_complete).sum()),
                   notes=['Goodput means are equal-weight event-window averages, not network-wide total throughput.',
                          'Wins include ties in the denominator and are descriptive, not a significance test.',
                          'Events share flows and traffic; a higher post-window goodput does not isolate the causal effect of V6 protection.'])
    (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print('OUTPUT', output)
    print(json.dumps(groups, indent=2))
    print('BEIJING', flows[(flows.flow_id == 1) & (flows['filter'] == 'all_complete_post5')].to_dict('records'))
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--comparison', type=Path, default=HERE / 'temp/cubic_v6_comparison_1')
    args = parser.parse_args()
    compare(args.comparison)
