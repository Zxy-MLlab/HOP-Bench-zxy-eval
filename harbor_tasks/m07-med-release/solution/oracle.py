"""DP over remaining vans. No private data or fixture answers."""
from functools import lru_cache

def plan(snapshot):
    old=snapshot['submitted'][-1]['dispatch'] if snapshot['submitted'] else {}
    rows=sorted(snapshot['jobs'].items())
    vans=snapshot['vans']

    @lru_cache(None)
    def best(i,available,budget):
        if i==len(rows):
            return 0,0,0,0,()
        key,row=rows[i]
        result=[]
        for van in available+('~',):
            used=van!='~'
            cost=0
            if used:
                if row['need'] not in vans[van]['modes']:continue
                cost=vans[van]['fees'].get(row['zone'])
                if cost is None or cost>budget:continue
            rank,count,moves,amount,tail=best(i+1,tuple(x for x in available if x!=van),budget-cost)
            moved=key in old and old[key]!=(van if used else None)
            result.append((rank-row['value']*used,count-used,moves+moved,amount+cost,(van,)+tail))
        return min(result)
    rank,count,moved,spent,path=best(0,tuple(sorted(vans)),snapshot['budget'])
    selected={key:(van if van!='~' else None) for (key,_),van in zip(rows,path)}
    notify=sorted(key for key in old.keys()|selected.keys() if old.get(key)!=selected.get(key))
    return dict(version=snapshot['version'],dispatch=selected,benefit=-rank,expense=spent,notify=notify)

def solve(call):
    for v in range(3):
        data=call('board')
        assert data['version']==v
        p=plan(data)
        assert call('stage',**p)['accepted']
        result=call('release')
        assert result['ready']==(v==2)
    return result
if __name__=='__main__':
    import sys
    sys.path.insert(0,'/workspace/public')
    from api import call
    solve(call)
