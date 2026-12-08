"""Audit Beijing/New-York's matching 50-ms CUBIC/V6 runs without modifying results."""
import argparse
import collections
import json
from pathlib import Path
import re

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent


def at(array, seconds):
    index = np.searchsorted(array[:, 1], round(seconds*1e9), side='right') - 1
    return float(array[index, 2]) if index >= 0 else 0.


def cwnd_average(array, start, end):
    middle = array[(array[:, 1] > start*1e9) & (array[:, 1] < end*1e9)]
    times = np.r_[start*1e9, middle[:, 1], end*1e9]
    values = np.r_[at(array, start), middle[:, 2]]
    return float(np.sum(np.diff(times)*values) / ((end-start)*1e9) / 1380)


def diagnose(comparison):
    metadata = json.loads((comparison/'summary.json').read_text())
    if not metadata['provenance']['identical_schedule'] or not metadata['provenance']['identical_recorded_and_current_network']:
        raise ValueError('Comparison did not validate matching inputs')
    cases, windows, bins, seconds, decisions, rto_rows, evidence = {}, [], [], [], [], [], []
    special_windows = [(0,40), (40,50), (50,90), (90,120), (120,150), (150,190), (190,220), (220,260), (260,300)]
    for label, name in metadata['runs'].items():
        run = HERE/'temp/runs'/name
        directory = Path(metadata['analyses'][label])
        frame = pd.read_csv(directory/'flow_analysis.csv')
        own = frame[(frame.source_city=='Beijing') & (frame.target_city=='New-York-Newark')]
        if len(own) != 1:
            raise ValueError('Expected one Beijing/New-York flow')
        flow = int(own.iloc[0].flow_id)
        events = pd.read_csv(directory/'tcp_events.csv')
        drops = pd.read_csv(directory/'flow_drop_events.csv')
        progress = pd.read_csv(run/f'logs_ns3/tcp_flow_{flow}_progress.csv', header=None).to_numpy(np.int64)
        cwnd = pd.read_csv(run/f'logs_ns3/tcp_flow_{flow}_cwnd.csv', header=None).to_numpy(np.int64)
        own_events = events[events.flow_id==flow]
        own_drops = drops[drops.flow_id==flow]
        handovers = pd.read_csv(directory/'handover_events.csv')
        handovers = handovers[handovers.flow_id==flow]
        rtos = own_events[own_events.event=='data_rto']
        cases[label] = dict(run=run, data=directory, flow=flow, events=events, drops=drops,
                            progress=progress, cwnd=cwnd, frame=own.iloc[0].to_dict(), handovers=handovers)
        by_time = events[events.event.isin(['retransmission','data_rto'])].groupby('time_ns').flow_id.apply(lambda row: sorted(set(row))).to_dict()
        for line in (run/'logs_ns3/console.txt').read_text().splitlines():
            match = re.match(r'\+(\d+)\.(\d+)s HarpV6Decision (.*)', line)
            if not match:
                continue
            time = int(match[1])*1000000000 + int(match[2].ljust(9,'0'))
            fields = dict(token.split('=',1) for token in match[3].split() if '=' in token)
            if fields.get('classification')=='LATE_SIGNAL_EXPIRED' and 'recovery_time_ns' in fields:
                candidates = by_time.get(int(fields['recovery_time_ns']), [])
                method = 'unique_original_recovery_time'
            else:
                candidates = by_time.get(time, [])
                method = 'unique_same_timestamp_tcp_event'
            mapped = candidates[0] if len(candidates)==1 else None
            fields.update(run=label, time_ns=time, time_s=time/1e9, flow_id=mapped,
                          candidate_flows=json.dumps(candidates), mapping=method if mapped is not None else 'unassigned')
            # A decision timestamp is not a flow ID; keep unknown records explicitly.
            if mapped==flow:
                retrans = own_events[(own_events.time_ns==time) & (own_events.event=='retransmission')]
                seqs = retrans.seq.unique()
                losses = own_drops[(own_drops.flow_direction=='forward') & own_drops.seq.isin(seqs)
                                   & (own_drops.time_ns<time) & (own_drops.time_ns>=time-2e9)]
                fields['same_sequence_data_drops_previous2s'] = len(losses)
                fields['same_sequence_full_queue_drops_previous2s'] = int((losses.device_queue_packets>=250).sum())
                for _, lost in losses.iterrows():
                    item = lost.to_dict()
                    item.update(run=label, matched_kind=fields['classification'], matched_time_s=time/1e9)
                    evidence.append(item)
            decisions.append(fields)
        for _, event in rtos.iterrows():
            time = int(event.time_ns)
            losses = own_drops[(own_drops.flow_direction=='forward') & (own_drops.seq==event.seq)
                               & (own_drops.time_ns<time) & (own_drops.time_ns>=time-5e9)]
            retrans = own_events[(own_events.event=='retransmission') & (own_events.seq==event.seq)
                                & (own_events.time_ns<time) & (own_events.time_ns>=time-5e9)]
            row = dict(run=label, flow_id=flow, time_s=time/1e9, seq=int(event.seq),
                       rto_s=event.rto_ns/1e9, same_seq_data_drop_previous5s=len(losses),
                       same_seq_full_queue_drop_previous5s=int((losses.device_queue_packets>=250).sum()),
                       same_seq_retransmit_previous5s=len(retrans),
                       last_drop_s=float(losses.time_ns.max()/1e9) if len(losses) else None)
            rto_rows.append(row)
            for _, lost in losses.iterrows():
                item = lost.to_dict();item.update(run=label, matched_kind='RTO', matched_time_s=time/1e9)
                evidence.append(item)
        def interval(start,end):
            event = own_events[(own_events.time_ns>=start*1e9)&(own_events.time_ns<end*1e9)]
            lost = own_drops[(own_drops.time_ns>=start*1e9)&(own_drops.time_ns<end*1e9)]
            delivered = at(progress,end)-at(progress,start)
            return dict(run=label,start_s=start,end_s=end,acked_bytes=int(delivered),
                        goodput_mbps=delivered*8/(end-start)/1e6,cwnd_time_weighted_segments=cwnd_average(cwnd,start,end),
                        rto_events=int((event.event=='data_rto').sum()),
                        retransmission_events=int((event.event=='retransmission').sum()),
                        forward_drop_observations=int((lost.flow_direction=='forward').sum()),
                        reverse_drop_observations=int((lost.flow_direction=='reverse').sum()))
        windows.extend(interval(a,b) for a,b in special_windows)
        bins.extend(interval(a,a+10) for a in range(0,300,10))
        seconds.extend(interval(a,a+1) for a in range(300))
    flow = cases['V6']['flow']
    if cases['CUBIC']['flow'] != flow:
        raise ValueError('Flow IDs differ')
    times = pd.DataFrame(windows)
    ten = pd.DataFrame(bins)
    # Confirm the window accounting exactly explains the run's delivered-byte difference.
    for label in cases:
        assert int(times[times.run==label].acked_bytes.sum())==int(cases[label]['frame']['acked_bytes'])
    deficit = int(cases['CUBIC']['frame']['acked_bytes']-cases['V6']['frame']['acked_bytes'])
    dec = pd.DataFrame(decisions)
    own_decisions = dec[dec.flow_id==flow].copy()
    protective = own_decisions[own_decisions.classification.isin(['HANDOVER_GAP_SAFE','HANDOVER_GAP_SAFE_FOLLOWUP','LATE_SIGNAL_SAFE_UPDATE'])]
    # Shared-link drop observations give evidence of competing traffic and queue bursts,
    # not proof that the link is persistently saturated or that other flows caused the deficit.
    bottlenecks=[]
    for label,case in cases.items():
        util = pd.read_csv(case['run']/'logs_ns3/isl_utilization.csv',header=None,
                           names=['source','target','start_ns','end_ns','utilization'])
        for a,b,src,dst in [(50,90,929,951),(90,120,841,863),(190,220,928,950)]:
            dr=case['drops'];lost=dr[(dr.from_node==src)&(dr.peer_node==dst)&(dr.time_ns>=a*1e9)&(dr.time_ns<b*1e9)]
            u=util[(util.source==src)&(util.target==dst)]
            duration=(np.minimum(u.end_ns,b*1e9)-np.maximum(u.start_ns,a*1e9)).clip(lower=0)
            average=float((duration*u.utilization).sum()/((b-a)*1e9))
            for (other,direction),rows in lost.groupby(['flow_id','flow_direction']):
                bottlenecks.append(dict(run=label,start_s=a,end_s=b,source=src,target=dst,flow_id=int(other),
                                        direction=direction,drop_observations=len(rows),
                                        full_queue_observations=int((rows.device_queue_packets>=250).sum()),
                                        link_mean_utilization=average))
    for version in range(1000):
        output=HERE/'temp'/('beijing_ny_diagnosis'+(f'_{version}' if version else ''))
        try:output.mkdir();break
        except FileExistsError:continue
    times.to_csv(output/'time_windows.csv',index=False)
    ten.to_csv(output/'ten_second_windows.csv',index=False)
    dec.to_csv(output/'all_v6_decisions.csv',index=False)
    own_decisions.to_csv(output/'beijing_v6_decisions.csv',index=False)
    pd.DataFrame(rto_rows).to_csv(output/'rto_audit.csv',index=False)
    pd.DataFrame(evidence).to_csv(output/'same_sequence_drop_evidence.csv',index=False)
    pd.DataFrame(bottlenecks).to_csv(output/'shared_bottleneck_observations.csv',index=False)
    key_windows=[]
    for a,b in special_windows:
        c=times[(times.run=='CUBIC')&(times.start_s==a)].iloc[0]
        v=times[(times.run=='V6')&(times.start_s==a)].iloc[0]
        key_windows.append(dict(start_s=a,end_s=b,cubic_goodput_mbps=float(c.goodput_mbps),v6_goodput_mbps=float(v.goodput_mbps),
                                cubic_cwnd_segments=float(c.cwnd_time_weighted_segments),v6_cwnd_segments=float(v.cwnd_time_weighted_segments),
                                cubic_rto=int(c.rto_events),v6_rto=int(v.rto_events),
                                deficit_bytes=int(c.acked_bytes-v.acked_bytes)))
    summary=dict(flow_id=flow,runs=metadata['runs'],comparison=str(comparison),
                 total_deficit_bytes=deficit,goodput_change_pct=(cases['V6']['frame']['goodput_mbps']/cases['CUBIC']['frame']['goodput_mbps']-1)*100,
                 flow_totals={label:case['frame'] for label,case in cases.items()},windows=key_windows,
                 v6_decision_classifications=dict(collections.Counter(own_decisions.classification)),
                 protective_decisions=protective.replace({np.nan:None}).to_dict('records'),
                 all_decision_count=len(dec),unassigned_decisions=int(dec.flow_id.isna().sum()),
                 conclusions=['The largest low-goodput window (90–120 s) contains no F1 RTO in either run.',
                              'F1 time-weighted CWND remains lower for extended periods in V6; RTT changes are small.',
                              'F1 has two mapped protection decisions, at 40.729576768 and 49.036816809 s.',
                              'The first protected retransmission has same-sequence full-queue loss evidence; the second has no matching DATA queue-drop observation.',
                              'Normal-loss reductions after the second protection include same-sequence full-queue evidence.',
                              'All five V6 RTOs have same-sequence full-queue drop evidence; an extra RTO occurs at 177.098672186 s.'],
                 limitations=['Single seed and one run per algorithm.',
                              'Decision logs lack socket/flow IDs. Attribution uses unique exact TCP-event times or original recovery timestamps; unknowns are retained.',
                              'No controlled intervention isolates F1 protection from other V6 flows sharing its links; a causal fraction of the deficit cannot be assigned.',
                              'Queue drops are trace observations, not a packet-loss probability; a full queue at a drop does not imply sustained link saturation.',
                              'Absence of a matching DATA queue-drop observation does not prove no loss or no reordering.'])
    (output/'summary.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False)+'\n')
    fig,axes=plt.subplots(2,2,figsize=(13,8),constrained_layout=True)
    colors={'CUBIC':'#36557c','V6':'#d27b38'}
    for label,case in cases.items():
        points=pd.DataFrame(seconds);points=points[points.run==label]
        axes[0,0].plot(points.end_s,points.goodput_mbps.rolling(5,min_periods=1).mean(),color=colors[label],label=label)
        axes[0,1].plot(points.end_s,points.cwnd_time_weighted_segments.rolling(5,min_periods=1).mean(),color=colors[label],label=label)
        grid=np.arange(48,52,.002)
        curve=[at(case['cwnd'],t)/1380 for t in grid]
        axes[1,1].step(grid,curve,where='post',color=colors[label],label=label)
    grid=np.arange(0,301)
    gap=[(at(cases['CUBIC']['progress'],t)-at(cases['V6']['progress'],t))/1e6 for t in grid]
    axes[1,0].plot(grid,gap,color='#5b426b');axes[1,0].axhline(0,color='gray',linewidth=.7)
    for ax in (axes[0,0],axes[0,1],axes[1,0]):
        for t in cases['V6']['handovers'].time_s:ax.axvline(t,color='gray',alpha=.25,linewidth=.7)
        for a,b in ((90,120),(190,220)):ax.axvspan(a,b,color='#d79c76',alpha=.12)
        ax.set_xlabel('Time (s)')
    for t in protective.time_s:axes[0,1].axvline(t,color='green',linestyle=':',alpha=.7)
    for t in (49.036816809,50.181696858,50.472382349):axes[1,1].axvline(t,color='gray',linestyle=':',alpha=.65)
    axes[0,0].set(title='F1 goodput (5-second rolling mean)',ylabel='Mbps')
    axes[0,1].set(title='F1 CWND (time-weighted, 5-second rolling mean)',ylabel='1380-byte segments')
    axes[1,0].set(title='Cumulative delivered-byte deficit of V6',ylabel='CUBIC minus V6 (MB)')
    axes[1,1].set(title='CWND after ACK-path handover at 48.95 s',xlabel='Time (s)',ylabel='1380-byte segments')
    for ax in axes.flat:ax.grid(axis='y',alpha=.2);ax.set_axisbelow(True)
    for ax in (axes[0,0],axes[0,1],axes[1,1]):ax.legend(frameon=False)
    fig.suptitle('Beijing -> New York | F1 | Same 50-ms routing | CUBIC vs HARP V6',fontsize=13)
    fig.savefig(output/'diagnosis.png',dpi=160);fig.savefig(output/'diagnosis.pdf');plt.close(fig)
    print('OUTPUT',output)
    print(json.dumps({key:summary[key] for key in ('total_deficit_bytes','goodput_change_pct','windows','v6_decision_classifications','unassigned_decisions')},indent=2))
    return output


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--comparison',type=Path,default=HERE/'temp/cubic_v6_comparison_1')
    args=parser.parse_args()
    diagnose(args.comparison)
