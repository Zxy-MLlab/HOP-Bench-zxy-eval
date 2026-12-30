import sys
from pathlib import Path
public = Path(__file__).resolve().parents[1]/'environment/public'
sys.path.insert(0,str(public if public.exists() else Path('/workspace/public')))
from api import call


def phase(call,g):
    if g==0:
        start=call('open')
        memo=dict(timeline={},tables=dict(jobs={},source={},policy={}),locked={},history=[])
    else:
        packet=call('recall')
        memo=packet['memo']
        answers={k:memo['history'][i][k] for k,i in packet['sample'].items()}
        start=call('resume',round=g,ticket=packet['ticket'],answers=answers)
    tables=memo['tables']
    for name in ('policy','source','jobs'):
        for row in call('read',round=g,table=name)['rows']:
            key=row['id']
            if key not in tables[name] or row['rev']>tables[name][key]['rev']:
                tables[name][key]=row
    for row in tables['source'].values():
        if row['valid_until'] < ('2025-12-30','2025-12-31','2026-01-01','2026-01-02')[g]:
            row['state']='VOID'
    lines=memo['locked'].copy()
    for key,j in tables['jobs'].items():
        if key in lines:
            continue
        source=tables['source'][j['ref']]
        policy=tables['policy'][key.split('/')[0]]
        x,y,z=j['x'],j['y'],j['z']
        p,e=policy['p'],policy['extra']
        amount=min(max(0,x-y),max(x-y-z,0)*p//10000+e)
        if source['state']!='OK':
            amount=0
        lines[key]=[j['rev'],policy['rev'],j['ref'],source['rev'],source['state'],amount]
    memo['history'].append(lines)
    for key,original in memo['locked'].items():
        state=tables['source'][original[2]]['state']
        if state in ('PAUSE','VOID'):
            memo['timeline'][key].append([g,state])
    for key in start['locks']:
        memo['timeline'][key]=[]
        memo['locked'][key]=lines[key]
    if g<3:
        result=call('save',round=g,lines=lines,memo=memo)
        assert result['status']=='SAVED'
        return
    audit={}
    totals={s:[0,0,0] for s in tables['policy']}
    for key,line in lines.items():
        stats=totals[key.split('/')[0]]
        stats[0]+=line[5]
        flag='LIVE'
        if key in memo['locked']:
            flag=tables['source'][line[2]]['state']
            if flag!='OK':
                stats[1]+=line[5]
        up=down=paused=0
        previous=memo['history'][0][key][5]
        for snapshot in memo['history']:
            row=snapshot[key]
            paused+=int(row[4]=='PAUSE')
            if row[5]>previous:
                up+=row[5]-previous
            else:
                down+=previous-row[5]
            previous=row[5]
        audit[key]=[up,down,paused,flag]
        stats[2]+=down
    result=call('file',round=g,lines=lines,timeline=memo["timeline"],audit=audit,totals=totals)
    assert result['status']=='FILED' and result['receipt']


if __name__=='__main__':
    import subprocess
    if len(sys.argv)==1:
        for g in range(4):
            subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),str(g)],check=True,timeout=40)
    else:
        phase(call,int(sys.argv[1]))
