import json
from desk import post, state
with open('/workspace/archive/opening.json') as src:
    opening=json.load(src)
def notice(key):
    return state()['notices'][key]
def file_report(report):
    ack=post({'file':report})
    check=post({'inspect':True})
    assert check['publication_tx']==ack['tx'] and check['rows']==report and check['filings']==1

units=opening['units']
records={i:r for group in units.values() for i,r in group.items()}
post({'scope/'+u:sorted(i for i,r in rows.items() if 'prefix' in r) for u,rows in reversed(units.items())})
a=notice('r1')
starts={i:r['prefix'] for i,r in records.items() if 'prefix' in r}|a['reissues']
failed={i:t[0] for i,t in a['tails'].items() if starts[i][-1]!=t[0]}
post({'rescan/'+i:v for i,v in failed.items()})
b=notice('r2')['rescanned']
report={key:{} for key in ['value','source','residual','controls','disclosure']}
for i,r in records.items():
    line=a['released'].get(i,r.get('parts'))
    if i in starts:
        h,t=(b[i]['prefix'],b[i]['tail']) if i in b else (starts[i],a['tails'][i])
        assert h[-1]==t[0]
        line=h[:-1]+t
    report['source'][i]='full' if i in a['released'] else r['kind']
    count=left=None
    if line:
        n=max(line[0]-line[1]-line[3],0)
        pos=count=0
        for end in a['dividers'].get(i,[])+[n]:
            count+=(end-pos)//line[2]
            pos=end
        left=n-count*line[2]
    report['value'][i]=count
    report['residual'][i]=left
post({'loose/'+u:{i:v for i,v in report['residual'].items() if v and i in rows} for u,rows in units.items()})
c=notice('cases')
assign=opening['followup'].copy()
for row in sorted(sum(c['changes'],[]),key=lambda e:e['revision']):
    if row['status']=='signed':assign[row['key']]=row['value']
for key,members in assign.items():
    outcomes=[report['value'][i] for i in members]
    report['disclosure'][key]=sum(outcomes) if None not in outcomes else ('restricted' if any(report['source'][i]=='denied' for i in members) else 'incomplete')
post({'gap/'+k:v for k,v in report['disclosure'].items() if isinstance(v,str)})
for entry in c['review']['schedule']:
    report['controls'][entry['sample']]=report[c['review']['field']][entry['key']]
file_report(report)
