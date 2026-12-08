"""Compare completed V6 runs with identical traffic at 100-ms and 50-ms routing."""
import collections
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


def apply_snapshot(state, path):
    with path.open() as source:
        for line in source:
            src, dst, hop, own_if, next_if = map(int, line.split(','))
            state[src, dst] = (hop, own_if, next_if)


def route_path(state, src, dst):
    node, seen, path = src, set(), []
    while node != dst:
        if node in seen or (node, dst) not in state or state[node, dst][0] < 0:
            raise ValueError(f'Unavailable/cyclic route: {src} -> {dst}')
        seen.add(node)
        entry = state[node, dst]
        path.append((node, *entry))
        node = entry[0]
    return tuple(path)


def compare():
    temp = HERE / 'temp'
    selections = json.loads((temp / 'selected_analyses.json').read_text())
    runs, manifests, configs, frames, dirs, series = {}, {}, {}, {}, {}, {}
    for run in (temp / 'runs').glob('starlink*TcpHarpCubicV6*'):
        config = config_values(run)
        interval = int(config['dynamic_state_update_interval_ns']) // 1000000
        if interval not in (50, 100) or not (run / 'execution_manifest.json').is_file():
            continue
        manifest = json.loads((run / 'execution_manifest.json').read_text())
        if manifest.get('status') != 'success' or run.name not in selections:
            continue
        if str(interval) in runs:
            raise ValueError(f'Multiple completed V6 runs for {interval} ms; select explicitly before comparing')
        label = str(interval)
        runs[label], configs[label], manifests[label] = run, config, manifest
    if set(runs) != {'50', '100'}:
        raise ValueError('Need one completed, analyzed V6 run for each routing interval')
    differences = {key: [configs['100'].get(key), configs['50'].get(key)]
                   for key in configs['100'].keys() | configs['50'].keys()
                   if configs['100'].get(key) != configs['50'].get(key)}
    if set(differences) != {'dynamic_state_update_interval_ns', 'satellite_network_routes_dir'}:
        raise ValueError(f'Unexpected configuration differences: {differences}')
    if (runs['100']/'schedule.csv').read_bytes() != (runs['50']/'schedule.csv').read_bytes():
        raise ValueError('Flow schedules differ')
    for label, run in runs.items():
        raw = validate_completed_run(run)
        directory = temp / 'data' / selections[run.name]['data']
        dirs[label] = directory
        analysis = json.loads((directory / 'analysis_manifest.json').read_text())
        if analysis['input_sha256'] != input_hashes(run) or analysis['network_inputs'] != manifests[label]['network_inputs']:
            raise ValueError('Analysis provenance mismatch')
        validate_event_outputs(run, directory)
        frame = pd.read_csv(directory / 'flow_analysis.csv').set_index('flow_id').sort_index()
        if frame.acked_bytes.to_dict() != {int(row[0]): int(row[7]) for row in raw}:
            raise ValueError('ACKed-byte mismatch')
        frames[label] = frame
        series[label] = pd.read_csv(directory / 'total_goodput_per_second.csv')
    identity = ['source', 'target', 'source_city', 'target_city']
    if not frames['100'][identity].equals(frames['50'][identity]):
        raise ValueError('Flow identity mismatch')
    network = {label: value['network_inputs'] for label, value in manifests.items()}
    if network['100']['static_files_sha256'] != network['50']['static_files_sha256']:
        raise ValueError('Static topology differs')
    source = {label: value['source']['files_sha256'] for label, value in manifests.items()}
    changed_cpp = [key for key in source['100'].keys() | source['50'].keys()
                   if key.endswith(('.cc', '.h')) and source['100'].get(key) != source['50'].get(key)]
    if changed_cpp:
        raise ValueError(f'Simulator C++ source snapshots differ: {changed_cpp}')
    flow = frames['100'][identity].copy()
    metrics = ['goodput_mbps', 'rto_events', 'retransmission_events', 'rtt_median_ms', 'rtt_p95_ms',
               'forward_drop_observations', 'reverse_drop_observations', 'endpoint_handover_count']
    for metric in metrics:
        for label in ('100', '50'):
            flow[f'ms{label}_{metric}'] = frames[label][metric]
    flow['goodput_change_pct'] = (flow.ms50_goodput_mbps / flow.ms100_goodput_mbps - 1) * 100
    totals = {}
    for label, frame in frames.items():
        rates = frame.goodput_mbps.to_numpy()
        totals[label] = dict(goodput_mbps=float(rates.sum()), rto_events=int(frame.rto_events.sum()),
                             retransmission_events=int(frame.retransmission_events.sum()),
                             drop_observations=int((frame.forward_drop_observations+frame.reverse_drop_observations).sum()),
                             endpoint_handover_count=int(frame.endpoint_handover_count.sum()),
                             jain_fairness=float(rates.sum()**2 / (len(rates)*(rates**2).sum())),
                             mean_flow_rtt_median_ms=float(frame.rtt_median_ms.mean()),
                             mean_flow_rtt_p95_ms=float(frame.rtt_p95_ms.mean()))
    # Replay incremental files. Compare both the DATA and reverse ACK path for each flow.
    duration_s = int(configs['50']['simulation_end_time_ns']) // 1000000000
    route_dirs = {label: Path(network[label]['routes_dir']) for label in runs}
    states = {'100': {}, '50': {}}
    route_rows, change_rows = [], []
    previous = {'100': {}, '50': {}}
    counters = collections.defaultdict(collections.Counter)
    pairs = [(int(row.source), int(row.target)) for _, row in flow.iterrows()]
    for time in range(0, duration_s*1000000000, 50000000):
        apply_snapshot(states['50'], route_dirs['50']/f'fstate_{time}.txt')
        if time % 100000000 == 0:
            apply_snapshot(states['100'], route_dirs['100']/f'fstate_{time}.txt')
        for flow_id, pair in enumerate(pairs):
            for direction, (src, dst) in (('DATA', pair), ('ACK', pair[::-1])):
                key = (flow_id, direction)
                paths = {label: route_path(state, src, dst) for label, state in states.items()}
                counters[key]['ticks'] += 1
                counters[key]['different_ticks'] += paths['100'] != paths['50']
                if time % 100000000 == 0:
                    counters[key]['common_ticks'] += 1
                    counters[key]['different_common_ticks'] += paths['100'] != paths['50']
                for label, path in paths.items():
                    old = previous[label].get(key)
                    if old is not None and old != path:
                        counters[key][f'{label}_path_changes'] += 1
                    if old is not None and old[0][1] != path[0][1]:
                        counters[key][f'{label}_first_hop_changes'] += 1
                        change_rows.append(dict(interval_ms=int(label), flow_id=flow_id, direction=direction,
                                                time_s=time/1e9, old_satellite=old[0][1], new_satellite=path[0][1]))
                    previous[label][key] = path
    for (flow_id, direction), count in counters.items():
        route_rows.append(dict(flow_id=flow_id, direction=direction, **count,
                               different_time_s=count['different_ticks']*.05,
                               different_time_pct=count['different_ticks']/count['ticks']*100))
    changes = pd.DataFrame(change_rows)
    shifts = []
    used = set()
    for _, event in changes[changes.interval_ms==100].iterrows():
        candidates = changes[(changes.interval_ms==50) & (changes.flow_id==event.flow_id)
                             & (changes.direction==event.direction)
                             & (changes.old_satellite==event.old_satellite)
                             & (changes.new_satellite==event.new_satellite)]
        candidates = candidates[(candidates.time_s-event.time_s).abs() <= .100001]
        candidates = candidates[~candidates.index.isin(used)]
        if len(candidates):
            idx = (candidates.time_s-event.time_s).abs().idxmin()
            used.add(idx)
            shifts.append(float(changes.loc[idx, 'time_s']-event.time_s))
    route_stats = dict(first_hop_events_100=int((changes.interval_ms==100).sum()),
                       first_hop_events_50=int((changes.interval_ms==50).sum()),
                       matched_transitions=len(shifts),
                       transitions_advanced_50ms=sum(np.isclose(x, -.05) for x in shifts),
                       transitions_same_time=sum(np.isclose(x, 0) for x in shifts),
                       differing_paths_at_common_ticks=sum(c['different_common_ticks'] for c in counters.values()),
                       common_flow_direction_ticks=sum(c['common_ticks'] for c in counters.values()),
                       different_path_time_pct=float(np.mean([r['different_time_pct'] for r in route_rows])))
    route_stats['transitions_advanced_50ms'] = int(route_stats['transitions_advanced_50ms'])
    route_stats['transitions_same_time'] = int(route_stats['transitions_same_time'])
    console = (runs['50']/'logs_ns3/console.txt').read_text()
    decisions = collections.Counter()
    for line in console.splitlines():
        if 'HarpV6Decision' in line:
            for token in line.split():
                if token.startswith('classification='):
                    decisions[token.split('=',1)[1]] += 1
    summary = dict(runs={label: run.name for label, run in runs.items()}, config_differences=differences,
                   identical_schedule=True, identical_static_topology=True, changed_cpp_sources=changed_cpp,
                   simulation_seed=configs['50']['simulation_seed'], totals=totals,
                   goodput_change_pct=(totals['50']['goodput_mbps']/totals['100']['goodput_mbps']-1)*100,
                   improved_flows=int((flow.goodput_change_pct>0).sum()), routes=route_stats,
                   v6_decision_classifications_50ms=dict(decisions),
                   limitations=['One run per interval at one seed; not a statistical significance estimate.',
                                'Drop counts are trace observations, not unique lost packets or loss rate.',
                                'RTT aggregates are equal-weight means of per-flow quantiles.',
                                'V6 decision logging enabled only in the 50-ms run; binary hashes were not recorded.'])
    for number in range(1000):
        output = temp/('routing_50ms_vs_100ms'+(f'_{number}' if number else ''))
        try: output.mkdir();break
        except FileExistsError: continue
    flow.to_csv(output/'flow_comparison.csv')
    pd.DataFrame(route_rows).to_csv(output/'route_comparison.csv',index=False)
    changes.to_csv(output/'handover_times.csv',index=False)
    (output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    fig, axes = plt.subplots(2,2,figsize=(13,8),constrained_layout=True)
    colors={'100':'#36557c','50':'#d27b38'}
    x=np.arange(len(flow))
    for offset,label in ((-.2,'100'),(.2,'50')):
        axes[0,0].bar(x+offset,frames[label].goodput_mbps,.38,color=colors[label],label=f'{label} ms')
        axes[1,0].bar(x+offset,frames[label].rto_events,.38,color=colors[label],label=f'{label} ms')
        axes[0,1].plot(series[label].end_s,series[label].goodput_mbps.rolling(10,min_periods=1).mean(),color=colors[label],label=f'{label} ms')
        axes[1,1].plot(x,frames[label].rtt_median_ms,'o-',color=colors[label],label=f'{label} ms')
    axes[0,0].set(title='Mean goodput per flow',ylabel='Mbps')
    axes[0,1].set(title='Total goodput (10-second rolling mean)',xlabel='Time (s)',ylabel='Mbps')
    axes[1,0].set(title='Data RTO expirations',ylabel='Count')
    axes[1,1].set(title='RTT median per flow',ylabel='ms')
    for ax in (axes[0,0],axes[1,0],axes[1,1]): ax.set_xticks(x,[f'F{i}' for i in flow.index]);ax.set_xlabel('Flow')
    for ax in axes.flat:ax.legend(frameon=False);ax.grid(axis='y',alpha=.2);ax.set_axisbelow(True)
    fig.suptitle('HARP CUBIC V6 | Routing 100 ms vs 50 ms | Same 10 flows | 300 s',fontsize=13)
    fig.savefig(output/'comparison.png',dpi=160);fig.savefig(output/'comparison.pdf');plt.close(fig)
    print('OUTPUT',output)
    print(json.dumps(summary,indent=2))
    print(flow[['source_city','target_city','ms100_goodput_mbps','ms50_goodput_mbps','goodput_change_pct',
                'ms100_rto_events','ms50_rto_events']].to_string())
    return output


if __name__ == '__main__':
    compare()
