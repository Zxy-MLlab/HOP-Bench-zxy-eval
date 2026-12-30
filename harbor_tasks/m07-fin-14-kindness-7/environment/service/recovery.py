"""Validate the submitted journal. Contractual advances and priority are audited after filing."""
import json


def same(a,b):
    return json.dumps(a,sort_keys=True)==json.dumps(b,sort_keys=True)


def declared_cash(book):
    """Reconstruct the operator's pre-debit cash, independently of statutory advances."""
    cash=book['payouts'].copy()
    for _,key,amount in book['legs']:
        cash[key]+=amount
    return cash


def admissible(book,policy,late,final,jobs,previous=None):
    if not isinstance(book,dict) or set(book)!={'opening','remaining','legs','payouts'}:
        return False
    if not isinstance(book['legs'],list):
        return False
    if any(not isinstance(book[k],dict) for k in ('opening','remaining','payouts')):
        return False

    # Only prior-period principal and paid amounts come from this desk's own ledger.
    payments={}
    for entry in policy['payments']+late:
        if entry['id'] not in payments or entry['version']>payments[entry['id']]['version']:
            payments[entry['id']]=entry
    opening=book['opening']
    origins={}
    for due in policy['debts']:
        debt=due['id']
        paid=sum(r['amount'] for r in payments.values() if r['debt']==debt and r['state']=='POSTED')
        if opening.get(debt)!=due['principal']-paid:
            return False
        origins[debt]=due['key']
    for debt,amount in opening.items():
        if type(amount) is not int or amount<0:
            return False
        if debt not in origins:
            if not debt.startswith('ADV/') or debt[4:] not in jobs:
                return False
            origins[debt]=debt[4:]
    if set(book['payouts'])!=set(jobs):
        return False

    capacity=policy['debit_caps'].copy()
    remaining=opening.copy()
    debits=dict.fromkeys(jobs,0)
    used=set()
    for leg in book['legs']:
        if not isinstance(leg,list) or len(leg)!=3:
            return False
        debt,key,amount=leg
        if (not isinstance(debt,str) or debt not in origins or
                not isinstance(key,str) or key not in jobs or
                type(amount) is not int or amount<=0 or (debt,key) in used):
            return False
        origin=origins[debt]
        desk=key.split('/')[0]
        source=origin.split('/')[0]
        if (jobs[origin]['merchant']!=jobs[key]['merchant'] or
                (key!=origin and desk not in policy['routes'][source]) or
                amount%policy['debit_units'][desk] or
                amount>remaining[debt] or amount>capacity[desk]):
            return False
        used.add((debt,key))
        remaining[debt]-=amount
        debits[key]+=amount
        capacity[desk]-=amount
    if not same(book['remaining'],remaining):
        return False
    for key,job in jobs.items():
        gross=final[key][3]
        payout=book['payouts'][key]
        if gross is None:
            if payout is not None or debits[key]:
                return False
        elif (type(payout) is not int or payout<min(gross,job['locked'])
              or payout+debits[key]>gross):
            return False

    # A payment reversal does not authorize a new declaration of current advances.
    if previous is not None:
        def advances(row):
            return {k:v for k,v in row['opening'].items() if k.startswith('ADV/')}
        if advances(previous)!=advances(book) or declared_cash(previous)!=declared_cash(book):
            return False
    return True


def reversals(previous,book):
    """Only previously posted debits absent from the revised journal may be reversed."""
    retained={tuple(leg) for leg in book['legs']}
    return [leg for leg in reversed(previous['legs']) if tuple(leg) not in retained]
