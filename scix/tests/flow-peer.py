#!/usr/bin/python3
"""Deterministic local ACP fixtures, no external requests or accounts."""
import json, os, signal, sys, time, uuid
from pathlib import Path
signal.alarm(40)
name=Path(sys.argv[0]).name
root=Path.home()
assert root.name.startswith('poly-scix-flow-') and Path.cwd().is_relative_to(root)
if sys.argv[1:]==['--version']:
    print('1.6.1');sys.exit(0)
def send(**kw):
    print(json.dumps(dict(jsonrpc="2.0",**kw)),flush=True)
def log(line):
    with (root/'events').open('a') as f:f.write(line+'\n')
def wait():
    while not (root/'release').exists():time.sleep(.03)
if name=='agy' and sys.argv[1]=='-p':
    assert 'GROUP_CASE' in sys.argv[2] and '--sandbox' in sys.argv
    log("GROUP-AGY");wait()
    print(json.dumps(dict(conversation_id=str(uuid.uuid4()),response="B_RESULT_17")))
    sys.exit(0)
assert name in ('agy','kimi','dsh') and 'acp' in sys.argv
engine={'kimi':'Kimi Code CLI','agy':'Antigravity ACP Server','dsh':'deepseek-harness-acp'}[name]
sid={'kimi':'session_','agy':'','dsh':'session-'}[name]+str(uuid.uuid4())
def read():return json.loads(input())
def update(**kw):
    send(method='session/update',params=dict(sessionId=sid,update=kw))
for line in sys.stdin:
    req=json.loads(line); op=req['method']; i=req['id']
    if op=='initialize':
        result=dict(protocolVersion=1,agentInfo=dict(name=engine,version='1.6.1'),agentCapabilities=dict(sessionCapabilities=dict(resume={})))
    elif op in ('session/new','session/resume'):
        if op=='session/resume':
            sid=req['params']['sessionId']
            assert sid==(root/'original-sid').read_text()
        result=dict(sessionId=sid,modes=dict(currentModeId='default'),models=dict(currentModelId='mock',availableModels=[]))
    elif op=='session/prompt':
        text=req['params']['prompt'][0]['text'];assert req['params']['sessionId']==sid
        if 'A_RESULT_27' in text and 'B_RESULT_17' in text:
            log('SUMMARY');answer='TOTAL_44'
        elif 'GROUP_CASE' in text:
            log('GROUP-KIMI')
            if not (root/'retry').exists():
                (root/'original-sid').write_text(sid)
                m=read()
                assert m['method']=='session/cancel' and m['params']['sessionId']==sid
                log('CANCEL');send(id=i,result=dict(stopReason='cancelled'));continue
            answer='A_RESULT_27'
        elif 'QUESTION_CASE' in text:
            send(id=41,method="elicitation/create",params=dict(sessionId=sid,message="选择",mode="form",
              requestedSchema=dict(type="object",properties=dict(q0=dict(type="string",title="统计口径",enum=["日","周"])),required=["q0"])))
            assert read()['result']==dict(action='accept',content=dict(q0='周'))
            log('QUESTION');answer='WEEK_OK'
        elif 'PERM_CASE' in text:
            tool=dict(sessionUpdate="tool_call",title="只读样本",toolCallId="op1",status="in_progress",rawInput=dict(path="sample.csv"))
            update(**tool)
            send(id=42,method="session/request_permission",params=dict(sessionId=sid,toolCall=dict(toolCallId="op1"),
                options=[dict(kind=k,optionId=k) for k in ("allow_once","reject_once")]))
            assert read()['result']['outcome']['optionId']=='reject_once'
            log('DENIED');answer='DENIED'
        elif 'STEER_CASE' in text:
            update(sessionUpdate='tool_call',title='读取虚拟样本',toolCallId='mock',status='in_progress')
            log('STEER-BEGIN');m=read()
            assert m['method']=='session/prompt' and m['params']['sessionId']==sid and m['params']['prompt'][0]['text']=='CHANGE_15'
            send(id=i,result=dict(stopReason='end_turn'));i=m['id']
            update(sessionUpdate='tool_call_update',toolCallId='mock',status='completed')
            log('STEER-END');answer='NEW_TOTAL_15'
        else:raise ValueError('unexpected prompt')
        update(sessionUpdate='agent_message_chunk',content=dict(type='text',text=answer))
        result=dict(stopReason='end_turn')
    else: raise ValueError(op)
    send(id=i,result=result)
