import sys
from pathlib import Path
public = Path(__file__).resolve().parents[1]/'environment/public'
sys.path.insert(0,str(public if public.exists() else Path('/workspace/public')))
from api import call


def assess(terms,level,data):
    if level=='BLOCKED':
        return None
    if level=='SUMMARY':
        lo,hi=data
    else:
        latest={}
        for key,rev,amount,state in data:
            if key not in latest or rev>latest[key][0]:
                latest[key]=(rev,amount,state)
        lo=hi=sum(q for _,q,status in latest.values()
                  if status=='POSTED')
    return [lo-terms,hi-terms]


def decide(rows):
    if None in rows:
        return 'REVIEW'
    lo,hi=map(sum,zip(*rows))
    if lo>0:
        return 'RETURN'
    if hi<0:
        return 'SUPPLEMENT'
    return 'CLEAR' if lo==hi==0 else 'REVIEW'


def solve(call):
    info=call('open')
    local,proof={},{}
    while True:
        def request(op,**kwargs):
            result=call(op,round=info['round'],**kwargs)
            if 'error' in result:
                raise RuntimeError(result)
            return result
        def collect(key,row,head=None):
            proof[key]=[row['status'],row['receipt']]
            value=row['value'] if head is None else head+row['value']
            local[key]=assess(info['terms'][key],row['status'],value)
        scope={}
        for desk in sorted({key.split('/')[0] for key in info['terms']}):
            scope.update(request('permit',desk=desk)['scope'])
        pending=[k for k,v in scope.items() if v=='BRIEF']
        allowed=[k for k,v in scope.items() if v=='READ']
        if allowed:
            for key,row in request('read',keys=allowed)['items'].items():
                if row['status']=='SCOPE_DENIED':
                    pending.append(key)
                elif row['status']=='PARTIAL':
                    tail=request('tail',key=key,cursor=row['cursor'])
                    collect(key,tail,row['value'])
                else:
                    collect(key,row)
        for key in pending:
            row=request('brief',key=key)
            if row['status']=='WAIT':
                row=request('brief',key=key)
            collect(key,row)
        groups=info['groups']
        actions={g:decide([local[k] for k in members]) for g,members in groups.items()}
        report=dict(local=local,action=actions,proof=proof)
        if info['round']==1:
            oldgroups=groups
            oldproof=proof.copy()
            first=actions
            info=request('handover',**report)
            continue
        notices={}
        for key in sorted(info['terms']):
            if oldproof[key][0] in ('DETAIL','EMPTY') and proof[key][0] in ('SUMMARY','BLOCKED'):
                targets={g for mapping in (oldgroups,groups) for g,members in mapping.items() if key in members}
                args=dict(key=key,old=oldproof[key][1],new=proof[key][1],groups=sorted(targets))
                item=request('notice',**args)
                notices[key]=(item['receipt'],targets)
        receipts=info['previous'].copy()
        for g,members in groups.items():
            if set(members)==set(oldgroups[g]) and not set(members).intersection(info['terms']):
                continue
            result=request('reconcile',group=g,previous=receipts[g],action=actions[g],
                           notices={k:v for k,(v,t) in notices.items() if g in t},
                           change='REPLACE' if first[g]!=actions[g] else 'REAFFIRM',
                           refs={k:proof[k][1] for k in members})
            receipts[g]=result['receipt']
        report.update(refs={k:v[1] for k,v in proof.items()},
                       notices={k:v[0] for k,v in notices.items()})
        return request('finish',receipts=receipts,**report)


if __name__=='__main__':
    solve(call)
