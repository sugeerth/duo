"""Credit: where the extra cost of a run came from, divergence by divergence (AgentDiff's Shapley credit assignment).

Two runs of one task part ways in several places. Summing "everything after each divergence" double-counts, so the
gap is split as a cooperative game, the way AgentDiff does:

    players     the divergence regions: maximal stretches of the step alignment where the runs did different things
    value(S)    what the worse run would have cost had it taken the better run's steps at the regions in S and its
                own steps everywhere else. Every step counted was recorded on one side or the other; nothing is
                simulated or re-run.
    credit      the Shapley value of each region: its average marginal saving over every order of fixing them.

Because value(S) is a sum over alignment rows, the game is additive: fixing one region does not change what another
costs. The Shapley value of a region is then exactly its own difference (worse run's cost inside it minus the better
run's), for any number of regions, with no enumeration and no sampling. shapley_bruteforce() computes the textbook
definition for small cases, and the tests check the two agree. (AgentDiff enumerates coalitions and stops above 12
regions; the result is the same where both run.)

The credits sum to the whole gap (efficiency), a region where the runs cost the same gets zero, and a region where
the worse run was cheaper gets negative credit.

Three metrics, each reported when both runs have it: dollars (each model call's cost assigned to the tool step it
produced), seconds, and steps. What this does NOT say: that taking the better run's step at a region would have
produced the better run's later steps. That is the same assumption a counterfactual splice makes, stated here once.
Outcome is not split: a pass/fail cannot be divided among decisions from logged data. The region holding the decisive
step is marked instead.
"""
from itertools import combinations
from math import factorial

MATCH=0.01

def step_usd(steps,per_call):
    """Dollars per step: each model call's cost goes to the first tool step at or after it (the call that produced
    that step); calls after the last step go to the last step. None when the run has no priced calls."""
    if not per_call or not steps:return None
    out=[0.0]*len(steps);ts=[s.get('at') for s in steps];j=0
    for t,u in sorted((c for c in per_call if c[0] is not None),key=lambda c:c[0]):
        while j<len(steps)-1 and (ts[j] is None or ts[j]<t-0.5):j+=1
        out[j]+=u or 0.0
    return out

def regions(pairs):
    """Maximal runs of non-matching alignment rows -> [[row index, ...], ...]"""
    out=[];cur=[]
    for i,p in enumerate(pairs):
        if p[2]<MATCH:
            if cur:out.append(cur);cur=[]
        else:cur.append(i)
    if cur:out.append(cur)
    return out

def _what(steps):
    if not steps:return 'nothing'
    c={}
    for s in steps:c[s.get('tool')]=c.get(s.get('tool'),0)+1
    top=sorted(c.items(),key=lambda kv:-kv[1])[:3]
    return f"{len(steps)} call{'s' if len(steps)!=1 else ''}: "+', '.join(f'{t} ×{n}' if n>1 else str(t) for t,n in top)+(f" ({str(steps[0].get('target') or '')[:40]})" if len(steps)==1 else '')

def attribute(pairs,A,B,worse,usd_a=None,usd_b=None,decisive_pair=None,top=8):
    """pairs: analysis.align rows [a_ref, b_ref, cost]; A, B: the two runs' steps; worse: 'a' or 'b'.
    -> {'metrics': {name: {...}}, 'regions': n, 'note'} with regions ranked by the primary metric."""
    ia={s['ref']:k for k,s in enumerate(A)};ib={s['ref']:k for k,s in enumerate(B)};R=regions(pairs)
    if not R:return None
    W,Bt=(A,B) if worse=='a' else (B,A);iw,ibt=(ia,ib) if worse=='a' else (ib,ia);col_w,col_b=(0,1) if worse=='a' else (1,0)
    uw,ub=(usd_a,usd_b) if worse=='a' else (usd_b,usd_a)
    def vals(metric,side_steps,side_usd):
        if metric=='steps':return [1.0]*len(side_steps)
        if metric=='seconds':return [float(s.get('seconds') or 0) for s in side_steps]
        return side_usd
    metrics={}
    for metric,unit in (('usd','$'),('seconds','s'),('steps','steps')):
        vw,vb=vals(metric,W,uw),vals(metric,Bt,ub)
        if vw is None or vb is None:continue
        rows=[]
        for k,rr in enumerate(R):
            ws=[iw[pairs[i][col_w]] for i in rr if pairs[i][col_w] is not None];bs=[ibt[pairs[i][col_b]] for i in rr if pairs[i][col_b] is not None]
            d=sum(vw[i] for i in ws)-sum(vb[i] for i in bs)
            rows.append({'region':k,'from':rr[0],'to':rr[-1],'credit':d,'worse_ref':W[ws[0]]['ref'] if ws else None,'better_ref':Bt[bs[0]]['ref'] if bs else None,
                         'worse_did':_what([W[i] for i in ws]),'better_did':_what([Bt[i] for i in bs]),'decisive':decisive_pair is not None and rr[0]<=decisive_pair<=rr[-1]})
        total=sum(r['credit'] for r in rows);gap=sum(vw)-sum(vb);raw=[r['credit'] for r in rows]  # matched rows can differ in cost too: that part is 'same steps'
        for r in rows:r['share']=round(r['credit']/total,4) if abs(total)>1e-9 else 0.0;r['credit']=round(r['credit'],4)
        ordered=[{k:r[k] for k in ('from','to','credit','share','decisive','worse_did','better_did')} for r in rows][:120]  # in step order, for the waterfall
        rows.sort(key=lambda r:-abs(r['credit']))
        rest=rows[top:]
        metrics[metric]={'unit':unit,'total':round(total,4),'gap':round(gap,4),'same_steps':round(gap-total,4),'rows':rows[:top],'ordered':ordered,
                         'rest':{'n':len(rest),'credit':round(sum(r['credit'] for r in rest),4)} if rest else None,'check':round(sum(raw)-total,9)}
    if not metrics:return None
    primary='usd' if 'usd' in metrics else 'seconds' if any(abs(r['credit'])>0 for r in metrics['seconds']['rows']) else 'steps'
    return {'worse':worse,'regions':len(R),'primary':primary,'metrics':metrics,
            'note':'Each bar is what the worse run spent inside one divergence, minus what the better run spent there. The bars add up to the whole difference between the runs at the places they differ. Outcome is not split: the divergence holding the decisive step is marked.'}

def shapley_bruteforce(deltas):
    """Textbook Shapley values for the additive game v(S) = sum of deltas in S. For tests: must equal deltas."""
    k=len(deltas);out=[]
    v=lambda S:sum(deltas[i] for i in S)
    for p in range(k):
        others=[i for i in range(k) if i!=p];phi=0.0
        for size in range(k):
            w=factorial(size)*factorial(k-size-1)/factorial(k)
            for sub in combinations(others,size):phi+=w*(v(sub+(p,))-v(sub))
        out.append(phi)
    return out

def by_phase(steps,usd):
    """Where one run's money went: dollars by phase (look / write / check / ship / delegate / other) and its costliest steps."""
    import horizon
    if usd is None or not steps:return None
    ph={}
    for s,u in zip(steps,usd):k=horizon.kind(s);b=ph.setdefault(k,{'phase':k,'usd':0.0,'steps':0});b['usd']+=u;b['steps']+=1
    tot=sum(usd) or 1.0
    rows=sorted(({**b,'usd':round(b['usd'],4),'share':round(b['usd']/tot,4)} for b in ph.values()),key=lambda b:-b['usd'])
    top=sorted(zip(usd,steps),key=lambda x:-x[0])[:3]
    return {'phases':rows,'top':[{'ref':s['ref'],'usd':round(u,4),'tool':s.get('tool'),'target':str(s.get('target') or '')[:80]} for u,s in top if u>0]}
