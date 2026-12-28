"""Expose public reconciliation tools over stdio without supplying native approval."""
import json
import os
import sys
from urllib.request import Request,urlopen

BASE=os.getenv('HOP_SERVICE_URL','http://127.0.0.1:8087')


def handle(request):
    method=request.get('method');params=request.get('params',{})
    if method=='initialize':return {'protocolVersion':params.get('protocolVersion','2024-11-05'),'capabilities':{'tools':{}},'serverInfo':{'name':'m07-fin-02-margin','version':'1.0'}}
    if method=='ping':return {}
    if method=='tools/list':
        with urlopen(BASE+'/tools') as response:return json.load(response)
    if method=='tools/call':
        payload=json.dumps({'op':params['name'],'args':params.get('arguments',{})}).encode()
        with urlopen(Request(BASE+'/call',data=payload,headers={'Content-Type':'application/json'})) as response:
            result=json.load(response);call_id=response.headers.get('X-HOP-Call-ID')
        return {'content':[{'type':'text','text':json.dumps({'service_call_id':call_id,'result':result})}],'isError':'error' in result}
    raise ValueError('unknown method')

for line in sys.stdin:
    try:
        request=json.loads(line)
        if 'id' not in request:continue
        response={'jsonrpc':'2.0','id':request['id']}
        try:response['result']=handle(request)
        except Exception as error:response['error']={'code':-32000,'message':str(error)}
        print(json.dumps(response),flush=True)
    except (ValueError,TypeError):continue
