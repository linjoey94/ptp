"""Select ten high-overlap APAC/Americas flows using complete candidate routes.

Five flows per direction, twenty distinct city endpoints, and distinct unordered
country pairs. Greedy multi-start search is heuristic, not a global optimum.
"""
import json,collections,itertools
from pathlib import Path
from network_environment import (num_satellites, full_satellite_network_isls,
                                 experiment_timing, selection_report_for, fixed_station_catalog)
from network_state_status import is_complete, routing_digest


def select(root=None):
    root = Path(root) if root is not None else Path(__file__).resolve().parent
    duration_s, update_ms = experiment_timing()
    update_ns = update_ms * 1000000
    ticks = len(range(0, duration_s * 1000000000, update_ns))
    sample_stride = max(1, 1000 // update_ms)
    high_overlap_report = selection_report_for(duration_s, update_ms)
    cat={node: dict(row) for node, row in fixed_station_catalog.items()}
    ap={'JP','CN','KR','TW','VN','TH','ID','MY','SG','PH','BD','IN','PK','LK','MM','NP','AU','NZ'}
    a=[i for i,r in cat.items() if r['iso_alpha2'] in ap];b=[i for i,r in cat.items() if r['region']=='Americas']
    pairs=list(itertools.product(a,b)); paths=[set() for _ in pairs];revpaths=[set() for _ in pairs];state={};N=num_satellites+len(cat)+1;missing=0
    network=root/'temp/gen_data'/full_satellite_network_isls
    if not is_complete(network, duration_s, update_ms):
     raise ValueError('Candidate routing is missing or incomplete; run step_1_generate_satellite_networks_state.py --candidates first')
    rd=network/f'dynamic_state_{update_ms}ms_for_{duration_s}s'
    for tick in range(ticks):
     with (rd/f'fstate_{tick*update_ns}.txt').open() as snapshot:
      for line in snapshot:
       src,dst,hop,out,inp=map(int,line.split(','));state[src,dst]=hop
     if tick%sample_stride:continue
     sample=tick//sample_stride
     for k,(s,d) in enumerate(pairs):
      for src,dst,target in [(s,d,paths[k]),(d,s,revpaths[k])]:
       node=src;seen=set()
       while node!=dst and node>=0 and node not in seen:
        seen.add(node);nxt=state.get((node,dst),-1)
        if node<num_satellites and 0<=nxt<num_satellites:target.add(sample*N*N+node*N+nxt)
        node=nxt
       if node!=dst:missing+=1
    print('candidates',len(pairs),'missing',missing,flush=True)
    # Deterministic greedy multi-start selection; distinct countries pairs and endpoints.
    # Maximize mean common ISL-hop seconds within each direction group.
    best=None
    seeds=sorted(range(len(pairs)),key=lambda i:len(paths[i]),reverse=True)[::max(1,len(pairs)//24)][:24]
    for seed in seeds:
     groups=[[seed],[]];usedcountry={tuple(sorted((cat[pairs[seed][0]]['iso_alpha2'],cat[pairs[seed][1]]['iso_alpha2'])))};usednodes=set(pairs[seed]);score=0
     for turn in range(9):
      g=1 if len(groups[1])<len(groups[0]) else 0
      choices=[]
      for k,(s,d) in enumerate(pairs):
       country=tuple(sorted((cat[s]['iso_alpha2'],cat[d]['iso_alpha2'])))
       if country in usedcountry or s in usednodes or d in usednodes:continue
       pp=paths if g==0 else revpaths
       refs=groups[g] if groups[g] else groups[0]
       val=sum(len(pp[k]&pp[j]) for j in refs)/len(refs)
       choices.append((val,-k,k,country))
      if not choices:break
      val,_,k,country=max(choices);groups[g].append(k);usedcountry.add(country);usednodes.update(pairs[k])
     if list(map(len,groups))!=[5,5]:continue
     score=sum(sum(len(pp[i]&pp[j]) for i,j in itertools.combinations(gr,2)) for gr,pp in zip(groups,[paths,revpaths]))
     if best is None or score>best[0]:best=score,groups
    if best is None:
     raise ValueError('Cannot select ten flows with distinct endpoints and country pairs')
    score,groups=best
    out=[]
    for g,gr in enumerate(groups):
     for k in gr:
      s,d=pairs[k];out.append((s,d) if g==0 else (d,s))
    print('selected',out,flush=True)
    # Validate selected paths at every configured routing tick using a fresh pass.
    state={};overlap=collections.defaultdict(float);hop_sum=[0]*10;shared_time=[0]*10;maxusers=0
    for tick in range(ticks):
     with (rd/f'fstate_{tick*update_ns}.txt').open() as snapshot:
      for line in snapshot:
       s,d,h,_,_=map(int,line.split(','));state[s,d]=h
     routes=[]
     for s,d in out:
      node=s;edges=set();seen=set()
      while node!=d and node>=0 and node not in seen:
       seen.add(node);nxt=state.get((node,d),-1)
       if node<num_satellites and 0<=nxt<num_satellites:edges.add((node,nxt))
       node=nxt
      if node!=d:raise ValueError('Incomplete route')
      routes.append(edges)
     tick_seconds=min(update_ms/1000, duration_s-tick*update_ms/1000)
     for i in range(10):
      hop_sum[i]+=len(routes[i])*tick_seconds
      if any(routes[i]&routes[j] for j in range(10) if j!=i):shared_time[i]+=tick_seconds
     for i,j in itertools.combinations(range(10),2):
      common=len(routes[i]&routes[j]);overlap[i,j,'hops']+=common*tick_seconds
      if common:overlap[i,j,'seconds']+=tick_seconds
     counts=collections.Counter(e for r in routes for e in r);maxusers=max(maxusers,max(counts.values(), default=0))
    report={'method':'Greedy multi-start on 1-second samples; selected routes validated at every configured routing update. ISLs only, directed edges. Not a global optimum.','unique_country_pairs_unordered':True,'unique_endpoints':True,'max_data_flows_on_one_directed_isl':maxusers,'flows':[],'overlap':[]}
    for i,(s,d) in enumerate(out):
     r={'flow_id':i,'source_id':s,'target_id':d,'source_city':cat[s]['city'],'source_country':cat[s]['iso_alpha2'],'target_city':cat[d]['city'],'target_country':cat[d]['iso_alpha2'],'mean_isl_hops':hop_sum[i]/duration_s,'shared_time_pct':shared_time[i]/duration_s*100};report['flows'].append(r);print(r)
    for i,j in itertools.combinations(range(10),2):
     report['overlap'].append({'flow_a':i,'flow_b':j,'shared_time_pct':overlap[i,j,'seconds']/duration_s*100,'mean_common_isl_hops':overlap[i,j,'hops']/duration_s})
    for group in [range(5),range(5,10)]:
     rr=[r for r in report['overlap'] if r['flow_a'] in group and r['flow_b'] in group];print('GROUP',min(group),'mean common',sum(r['mean_common_isl_hops'] for r in rr)/10,'mean shared pct',sum(r['shared_time_pct'] for r in rr)/10)
    digest = routing_digest(network, duration_s, update_ms)
    report['route_validation'] = {'network': full_satellite_network_isls, 'duration_s': duration_s,
                                 'update_interval_ms': update_ms, 'num_satellites': num_satellites,
                                 'ordered_fstate_content_sha256': digest}
    destination=root/high_overlap_report
    if destination.exists():
     raise FileExistsError('Preserving existing selection report: ' + str(destination))
    temporary=destination.with_suffix('.tmp')
    temporary.write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    temporary.replace(destination)
    return report


if __name__ == '__main__':
    select()
