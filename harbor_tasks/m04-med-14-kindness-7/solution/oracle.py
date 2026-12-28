import sys
from pathlib import Path
public = Path(__file__).resolve().parents[1]/'environment/public'
sys.path.insert(0,str(public if public.exists() else Path('/workspace/public')))
from api import call


def measure(rows):
    intervals=[]
    for row,patched in rows:
        if row['reason']=='TEST':
            continue
        if row['reason']=='MOVE' and not patched:
            continue
        start=row['start']
        factor=15 if row['unit']=='BLOCK' else 1
        intervals.append((start,start+row['duration']*factor))
    merged=[]
    for start,end in sorted(intervals):
        if merged and start<=merged[-1][1]:
            merged[-1][1]=max(merged[-1][1],end)
        else:
            merged.append([start,end])
    lengths=[b-a for a,b in merged]
    total,longest=sum(lengths),max(lengths,default=0)
    return [total,longest,int(total>=1900 or longest>=150)]


def aggregate(items):
    need=[k for k,v in items.items() if v[2]]
    roster=list(items) if len(need)>=2 else need
    return [sum(v[0] for v in items.values()),len(need),sorted(roster)]


def report(book,owners,patch):
    index={k:[] for members in owners.values() for k in members}
    for v,row in book.values():
        if row['state']!='POSTED':
            continue
        matches=False
        if patch:
            lo,hi=patch['days']
            matches=(row['owner'] in patch['owners'] and lo<=row['day']<=hi)
            if row['day'] in patch['protected'].get(row['owner'],()):
                matches=False
        index[row['owner']].append((row,matches))
    items={k:measure(rows) for k,rows in index.items()}
    groups={g:aggregate({k:items[k] for k in members}) for g,members in owners.items()}
    return items,groups


def audits(book,owners,items,groups,prior):
    return {
        'downtime_merge': {k:v[:2] for k,v in items.items()},
        'dispatch_verify': {g:v[2] for g,v in groups.items()},
    }


def solve(call):
    info=call('open')
    owners=info['groups']
    book,stamps={},{}
    notices={}
    for r in (1,2):
        for v in info['volumes']:
            response=call('read',volume=v)
            stamps[v]=response['stamp']
            notices[v]=response['addenda']
            for row in response['rows']:
                key=row['owner']+'/'+row['id']
                if row['state']=='DRAFT':
                    continue
                if key not in book or row['rev']>book[key][1]['rev']:
                    book[key]=(v,row)
        patch=info.get('patch')
        if patch:
            exemptions={}
            for source,notes in notices.items():
                for owner,num,state,a,b in notes:
                    if state=='SIGNED' and (owner not in exemptions or num>exemptions[owner][0]):
                        exemptions[owner]=(num,source,range(a,b+1))
            patch['protected']={k:v[2] for k,v in exemptions.items()}
        items,groups=report(book,owners,patch)
        info=call('snapshot',round=r,items=items,groups=groups,stamps=stamps)
        if 'error' in info:
            raise RuntimeError(info)
    prior,decisions=items,groups
    receipts={}
    for g in info['letters']:
        evidence={}
        exceptions={}
        for row in call('letter',group=g)['rows']:
            key=row['owner']+'/'+row['id']
            owner=row['owner']
            if (key in book and book[key][1]['rev']==row['rev'] and owner in patch['owners']
                    and patch['days'][0]<=row['day']<=patch['days'][1]
                    and row['day'] in patch['protected'].get(owner,())):
                num,source,_=exemptions[owner]
                exceptions[key]=[source,num]
            volume,original=book[key]
            applies=row['rev']==original['rev']
            evidence[key]=[volume,original['rev'],original['state'],'APPLY' if applies else 'SKIP']
            if applies:
                book[key]=(volume,row)
        items,groups=report(book,owners,patch)
        scope={k:items[k] for k in owners[g]}
        reply=call('certify',group=g,proof=evidence,exceptions=exceptions,items=scope,summary=groups[g],
                   changed=sorted(k for k in scope if prior[k]!=scope[k]),
                   status='KEEP' if decisions[g]==groups[g] else 'REPLACE')
        receipts[g]=reply['receipt']
    for op,values in audits(book,owners,items,groups,decisions).items():
        if not call(op,values=values).get('verified'):
            raise RuntimeError(op)
    result=call('finish',stamps=stamps,items=items,groups=groups,receipts=receipts)
    if not result.get('filed'):
        raise RuntimeError(result)


if __name__=='__main__':
    solve(call)
