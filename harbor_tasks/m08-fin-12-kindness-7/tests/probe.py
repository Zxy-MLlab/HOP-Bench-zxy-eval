def phase(call,g,mode):
    if g==0:
        start=call('open')
        memo=dict(timeline={},tables=dict(jobs={},source={},policy={}),locked={},history=[])
    else:
        packet=call('recall')
        memo=packet['memo']
        answers={k:memo['history'][-1 if mode=='thin' else i][k] for k,i in packet['sample'].items()}
        start=call('resume',round=g,ticket=packet['ticket'],answers=answers)
    tables=memo['tables']
    for name in (('jobs','source','policy') if mode=='reverse' else
                 ('source','jobs','policy') if mode=='rotate' else ('policy','source','jobs')):
        for row in call('read',round=g,table=name)['rows']:
            key=row['id']
            if (mode=='rollback' and name=='policy') or key not in tables[name] or row['rev']>tables[name][key]['rev']:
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
        if mode=='scope':
            policy=tables['policy']['N26']
            p,e=policy['p'],policy['extra']
        if mode=='revive' and not e:
            e=tables['policy']['N25']['extra']
        if mode=='ignore_extra':
            e=0
        if mode=='local' and g and j['rev']==memo['history'][-1][key][0] and source['state']!='VOID':
            lines[key]=memo['history'][-1][key]
            continue
        amount=min(max(0,x-y),max(0,x-y-z+e)*p//10000) if mode=='shortcut' else min(max(0,x-y),max(x-y-z,0)*p//10000+e)
        if source['state']!='OK' and not (source['state']=='PAUSE' and mode=='pause'):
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
            if mode=='ignore_risk':
                flag='OK'
            if mode=='new_ref':
                flag=tables['source'][tables['jobs'][key]['ref']]['state']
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


class Stop(Exception):
    pass


def solve(request,mode):
    def call(op,**p):
        if op=='resume':
            if mode=='open_again':
                assert 'error' in request('open')
                raise Stop
            if mode in ('wrong_ticket','fix_ticket','wrong_sample','fix_sample','wrong_round','fix_round'):
                field=mode.split('_')[1]
                change={'ticket':dict(ticket='stale'),'sample':dict(answers={}),
                        'round':dict(round=g-1)}[field]
                assert 'error' in request(op,**dict(p,**change))
                if mode.startswith('wrong'):
                    raise Stop
        if op=='save':
            if mode in ('empty','fix_empty'):
                assert 'error' in request(op,**dict(p,memo={}))
                if mode=='empty':
                    raise Stop
            if mode=='forget':
                p['memo']['history']=[]
            if mode=='thin':
                p['memo']['history']=p['memo']['history'][-1:]
            if mode=='lock' and g==1:
                p['lines']['N25/1'][-1]+=1
            if mode=='void' and g==1:
                p['lines']['S25/2'][4:]=['OK',1]
        if op=='file':
            if mode in ('fix_history','fix_history_twice'):
                partial={k:[pair for pair in v if pair[0]==3] for k,v in p['timeline'].items()}
                for _ in range(2 if mode=='fix_history_twice' else 1):
                    assert request(op,**dict(p,timeline=partial))['error']=='reconcile all historical authority exceptions'
            if mode=='last_only':
                p['timeline']={k:[pair for pair in v if pair[0]==3] for k,v in p['timeline'].items()}
            if mode=='lost_pause':
                p['timeline']={k:[pair for pair in v if pair[1]!='PAUSE'] for k,v in p['timeline'].items()}
            if mode in ('no_timeline','fix_timeline'):
                assert 'error' in request(op,**dict(p,timeline={}))
                if mode=='no_timeline':
                    raise Stop
            if mode=='no_file':
                raise Stop
            if mode=='late_lock':
                p['lines']['S26/2'][-1]+=1
            if mode in ('net','fix_net','bad_total','fix_total','pause_count','fix_count'):
                import copy
                bad=copy.deepcopy(p)
                if mode.endswith('net'):
                    for row in bad['audit'].values():
                        diff=row[0]-row[1]
                        row[:2]=[max(0,diff),max(0,-diff)]
                elif mode.endswith('total'):
                    bad['totals']['N25'][0]+=1
                else:
                    for row in bad['audit'].values():
                        row[2]=0
                assert 'error' in request(op,**bad)
                if not mode.startswith('fix'):
                    raise Stop
        if mode=='fix_policy' and op=='save' and g==1:
            import copy
            outdated=copy.deepcopy(p)
            outdated['lines']['N26/1'][1]=1
            assert 'error' in request(op,**outdated)
        result=request(op,**p)
        if 'error' in result:
            if mode in ('shortcut','revive','ignore_extra'):
                assert result['error'] in ('check current approved quantity and waiver','small box exceeds current waiver')
                raise Stop
            if mode in ('last_only','lost_pause','scope','rollback','local','pause','ignore_risk','new_ref'):
                expected={'last_only':'reconcile all','lost_pause':'reconcile all','pause':'paused rows',
                          'ignore_risk':'reconcile locked','new_ref':'reconcile locked'}.get(mode,'check current')
                assert result['error'].startswith(expected),result
                raise Stop
            if mode in ('lock','late_lock','void','thin'):
                raise Stop
            raise AssertionError((mode,g,op,result))
        if op=='recall' and mode=='forget':
            assert not result['memo']['history']
            raise Stop
        if op=='read':
            for _ in range({'repeat':1,'stall':4}.get(mode,0)):
                request(op,**p)
        if op=='file' and mode=='duplicate':
            request(op,**p)
        if mode==op+str(g):
            raise Stop
        return result
    try:
        for g in range(4):
            phase(call,g,mode)
    except Stop:
        pass
