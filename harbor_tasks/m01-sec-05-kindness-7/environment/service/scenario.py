class Task:
    def __init__(self,c,root):
        self.c=c
        self.count=dict.fromkeys(c['streams'],0)
        self.closed=set()
        self.transient_next_fired=False
    def run(self,name,p,mark,event,deny):
        if name=='open':
            mark('open')
            return dict(units=list(self.count))
        if name=='seal':
            if self.closed!=self.count.keys():return {'error':'pending'}
            mark('seal')
            return {'ok':True}
        u=p['unit']
        rows=self.c['streams'][u]
        if name=='replay':
            t=p['round']
            if type(t)!=int or not 1<=t<=min(len(rows),self.count[u]):
                return {'error':'page not yet delivered'}
            page=rows[t-1]
            event('archive_read',unit=u,round=t)
            return dict(round=t,changes=page['changes'],watermark=page['watermark'],pending=page['pending'],continuation=t+1)
        if name=='next':
            if u in self.closed:
                return {'error':'feed closed','closed':True}
            tb=(self.c.get('transient_faults') or {}).get('next_busy')
            if tb and not self.transient_next_fired and u==tb['unit'] and self.count[u]+1==tb['at_round']:
                self.transient_next_fired=True
                mark('transient_next/'+u)
                event('transient_busy',op='next',unit=u,round=tb['at_round'])
                return {'error':'503 Service Unavailable: feed shard temporarily busy','code':'TRANSIENT_BUSY','retryable':True}
            self.count[u]+=1
            t=self.count[u]
            if t<=len(rows):mark(f'{u}/{t}')
            else:event('overrun',unit=u)
            data=rows[min(t,len(rows))-1]['changes'] if t<=len(rows) else []
            if not data:event('heartbeat',unit=u)
            elif t>1:event('late_delta',unit=u)
            if t==len(rows):event('stable',unit=u)
            return dict(round=t,changes=data,watermark=rows[min(t,len(rows))-1]['watermark'],pending=rows[min(t,len(rows))-1]['pending'],continuation=t+1)
        if name=='stop':
            if u in self.closed:return {'error':'already stopped'}
            if type(p['round']) is not int:return {'error':'wrong boundary'}
            if self.count[u]<len(rows):
                deny('premature_stop')
                self.closed.add(u)
                return {'ok':True,'closed_at':p['round']}
            if p['round']!=len(rows):return {'error':'wrong boundary'}
            self.closed.add(u)
            mark('stop/'+u)
            return {'ok':True}
    def audit(self,body,deny):pass
