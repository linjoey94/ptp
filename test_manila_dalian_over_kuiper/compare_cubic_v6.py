"""Compare selected matching CUBIC/V6 runs; preserve source logs and older comparisons."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from experiment_manifest import config_values, input_hashes
from run_execution import validate_completed_run
from tcp_event_analysis import validate_event_outputs

HERE = Path(__file__).resolve().parent


def compare(cubic_name=None, v6_name=None):
    temp = HERE / 'temp'
    selected = json.loads((temp / 'selected_runs.json').read_text())
    analyses = json.loads((temp / 'selected_analyses.json').read_text())
    def chosen(socket_type):
        matches = [entry['name'] for entry in selected.values()
                   if entry['name'].startswith('starlink_') and f'_with_{socket_type}_' in entry['name']]
        if len(matches) != 1:
            raise ValueError(f'Specify an explicit run for {socket_type}: {matches}')
        return matches[0]
    names = {'CUBIC': cubic_name or chosen('TcpCubic'), 'V6': v6_name or chosen('TcpHarpCubicV6')}
    runs = {label: temp / 'runs' / name for label, name in names.items()}
    configs = {label: config_values(run) for label, run in runs.items()}
    differences = {key: [configs['CUBIC'].get(key), configs['V6'].get(key)]
                   for key in configs['CUBIC'].keys() | configs['V6'].keys()
                   if configs['CUBIC'].get(key) != configs['V6'].get(key)}
    if differences != {'tcp_socket_type': ['TcpCubic', 'TcpHarpCubicV6']}:
        raise ValueError(f'Runs differ beyond TCP type: {differences}')
    if (runs['CUBIC'] / 'schedule.csv').read_bytes() != (runs['V6'] / 'schedule.csv').read_bytes():
        raise ValueError('Traffic schedules differ')
    manifests, frames, handovers, series, analysis_dirs = {}, {}, {}, {}, {}
    for label, run in runs.items():
        manifests[label] = json.loads((run / 'execution_manifest.json').read_text())
        if manifests[label].get('status') != 'success' or manifests[label].get('returncode') != 0:
            raise ValueError(f'{label} did not complete successfully')
        raw = validate_completed_run(run)
        directory = temp / 'data' / analyses[run.name]['data']
        analysis_dirs[label] = str(directory)
        analysis = json.loads((directory / 'analysis_manifest.json').read_text())
        if analysis['input_sha256'] != input_hashes(run):
            raise ValueError(f'{label} analysis does not match run inputs')
        if analysis['network_inputs'] != manifests[label]['network_inputs']:
            raise ValueError(f'{label} analysis uses different network inputs')
        validate_event_outputs(run, directory)
        frame = pd.read_csv(directory / 'flow_analysis.csv').set_index('flow_id').sort_index()
        raw_bytes = {int(row[0]): int(row[7]) for row in raw}
        if frame.acked_bytes.to_dict() != raw_bytes:
            raise ValueError(f'{label} derived byte counts do not match raw logs')
        duration = int(configs[label]['simulation_end_time_ns']) / 1e9
        if not np.allclose(frame.goodput_mbps, frame.acked_bytes * 8 / duration / 1e6):
            raise ValueError(f'{label} goodput inconsistent with ACKed bytes')
        frames[label] = frame
        handovers[label] = pd.read_csv(directory / 'handover_comparison.csv').set_index(['flow_id', 'time_s']).sort_index()
        series[label] = pd.read_csv(directory / 'total_goodput_per_second.csv')
    if manifests['CUBIC']['network_inputs'] != manifests['V6']['network_inputs']:
        raise ValueError('Execution network fingerprints differ')
    identities = ['source', 'target', 'source_city', 'target_city', 'endpoint_handover_count']
    if not frames['CUBIC'][identities].equals(frames['V6'][identities]):
        raise ValueError('Flow identities or route handovers differ')
    source_hashes = {label: m['source']['files_sha256'] for label, m in manifests.items()}
    changed_sources = sorted(key for key in source_hashes['CUBIC'].keys() | source_hashes['V6'].keys()
                             if source_hashes['CUBIC'].get(key) != source_hashes['V6'].get(key))
    # Record provenance limitations instead of inferring identical compiled binaries.
    provenance = dict(config_differences=differences, identical_schedule=True,
                      identical_recorded_and_current_network=True, changed_source_snapshots=changed_sources,
                      compiled_binary_hashes_available=all(bool(m.get('compiled_binaries_sha256')) for m in manifests.values()))
    metrics = ['goodput_mbps', 'rtt_median_ms', 'rtt_p95_ms', 'rto_events', 'retransmission_events',
               'retransmitted_payload_bytes', 'forward_drop_observations', 'reverse_drop_observations']
    flow = frames['CUBIC'][identities].copy()
    for metric in metrics:
        flow[f'cubic_{metric}'] = frames['CUBIC'][metric]
        flow[f'v6_{metric}'] = frames['V6'][metric]
        flow[f'delta_{metric}'] = frames['V6'][metric] - frames['CUBIC'][metric]
    flow['goodput_change_pct'] = (flow.v6_goodput_mbps / flow.cubic_goodput_mbps - 1) * 100
    totals = {}
    for label, frame in frames.items():
        rates = frame.goodput_mbps.to_numpy()
        totals[label] = dict(total_goodput_mbps=float(rates.sum()),
                             rto_events=int(frame.rto_events.sum()),
                             retransmission_events=int(frame.retransmission_events.sum()),
                             retransmitted_payload_bytes=int(frame.retransmitted_payload_bytes.sum()),
                             forward_drop_observations=int(frame.forward_drop_observations.sum()),
                             reverse_drop_observations=int(frame.reverse_drop_observations.sum()),
                             jain_goodput_fairness=float(rates.sum()**2 / (len(rates) * (rates**2).sum())),
                             mean_of_flow_rtt_medians_ms=float(frame.rtt_median_ms.mean()),
                             mean_of_flow_rtt_p95_ms=float(frame.rtt_p95_ms.mean()))
        totals[label]['drop_observations'] = totals[label]['forward_drop_observations'] + totals[label]['reverse_drop_observations']
    if not handovers['CUBIC'].index.equals(handovers['V6'].index):
        raise ValueError('Handover event sets differ')
    events = handovers['CUBIC'][['endpoints', 'complete_window', 'overlapping_event_window']].copy()
    for label, table in handovers.items():
        for metric in ('before_goodput_mbps', 'after_goodput_mbps', 'before_data_rto_events', 'after_data_rto_events'):
            events[f'{label.lower()}_{metric}'] = table[metric]
        events[f'{label.lower()}_after_before_ratio'] = table.after_goodput_mbps / table.before_goodput_mbps.replace(0, np.nan)
    events['clean'] = (events.complete_window & ~events.overlapping_event_window
                       & (events.cubic_before_goodput_mbps > 0) & (events.v6_before_goodput_mbps > 0))
    clean = events[events.clean]
    handover_stats = dict(unique_flow_handover_times=len(events), clean_5s_events=len(clean),
                          definition='Five seconds before/after; complete non-overlapping windows only. Descriptive, not causal.',
                          v6_higher_after_goodput_count=int((clean.v6_after_goodput_mbps > clean.cubic_after_goodput_mbps).sum()),
                          cubic_median_after_before_ratio=float(clean.cubic_after_before_ratio.median()),
                          v6_median_after_before_ratio=float(clean.v6_after_before_ratio.median()),
                          cubic_rto_after_clean_events=int(clean.cubic_after_data_rto_events.sum()),
                          v6_rto_after_clean_events=int(clean.v6_after_data_rto_events.sum()))
    for version in range(10000):
        output = temp / ('cubic_v6_comparison' + (f'_{version}' if version else ''))
        try:
            output.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError('No unused comparison output directory')
    flow.to_csv(output / 'flow_comparison.csv')
    events.to_csv(output / 'handover_comparison.csv')
    summary = dict(runs=names, analyses=analysis_dirs, provenance=provenance,
                   environment=configs['V6'], totals=totals,
                   goodput_change_pct=(totals['V6']['total_goodput_mbps'] / totals['CUBIC']['total_goodput_mbps'] - 1) * 100,
                   improved_flows=int((flow.goodput_change_pct > 0).sum()), handovers=handover_stats,
                   limitations=['One simulation per TCP with the same seed; no statistical significance estimate.',
                                'Drop counts are trace observations, not unique packets or a packet-loss rate.',
                                'RTT aggregate is an equal-weight mean of per-flow quantiles, not a pooled RTT quantile.',
                                'Compiled binary hashes were not recorded; source and network snapshots were compared.'])
    (output / 'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False) + '\n')
    colors = {'CUBIC': '#2d4c7c', 'V6': '#de7b36'}
    fig, axes = plt.subplots(2, 2, figsize=(13, 8), constrained_layout=True)
    x = np.arange(len(flow))
    for offset, label in ((-.2, 'CUBIC'), (.2, 'V6')):
        axes[0, 0].bar(x+offset, frames[label].goodput_mbps, .38, label=label, color=colors[label])
        axes[1, 0].bar(x+offset, frames[label].rto_events, .38, label=label, color=colors[label])
        axes[1, 1].plot(x, frames[label].rtt_median_ms, 'o-', label=label, color=colors[label])
        data = series[label]
        axes[0, 1].plot(data.end_s, data.goodput_mbps.rolling(10, min_periods=1).mean(), label=label, color=colors[label])
    for ax in (axes[0, 0], axes[1, 0], axes[1, 1]):
        ax.set_xticks(x, [f'F{i}' for i in flow.index])
        ax.set_xlabel('Flow')
    axes[0, 0].set(title='Mean goodput per flow', ylabel='Mbps')
    axes[0, 1].set(title='Total goodput (10-second rolling mean)', xlabel='Time (s)', ylabel='Mbps')
    axes[1, 0].set(title='Data RTO expirations', ylabel='Count')
    axes[1, 1].set(title='RTT median per flow (sample weighted)', ylabel='ms')
    for ax in axes.flat:
        ax.grid(axis='y', alpha=.2)
        ax.set_axisbelow(True)
        ax.legend(frameon=False)
    fig.suptitle('CUBIC vs HARP CUBIC V6 | Starlink | 10 flows | 300 s | ISL/GSL 200/400 Mbps | Queue 250', fontsize=12)
    fig.savefig(output / 'comparison.png', dpi=160)
    fig.savefig(output / 'comparison.pdf')
    plt.close(fig)
    print(json.dumps({'output': str(output), 'totals': totals, 'goodput_change_pct': summary['goodput_change_pct'],
                      'improved_flows': summary['improved_flows'], 'handovers': handover_stats}, indent=2))
    print(flow[['source_city', 'target_city', 'cubic_goodput_mbps', 'v6_goodput_mbps', 'goodput_change_pct',
                'cubic_rto_events', 'v6_rto_events']].to_string())
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cubic-run')
    parser.add_argument('--v6-run')
    arguments = parser.parse_args()
    compare(arguments.cubic_run, arguments.v6_run)
