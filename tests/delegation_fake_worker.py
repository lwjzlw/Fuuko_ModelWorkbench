"""Stand-in worker used only by synthetic delegation host tests; no model IO."""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from delegation_client import call


def emit(kind,**values):
    print(json.dumps({'type':kind,**values},ensure_ascii=False),flush=True)


def main():
    request=json.load(sys.stdin)
    if request.get('delegation_depth'):
        package=request['messages'][0]['content']
        if 'CHILD_HANG' in package:
            emit('status',text='SYNTHETIC_CHILD_STARTED')
            time.sleep(30)
            return
        if 'CHILD_FAIL' in package:
            emit('error',text='SYNTHETIC_CHILD_FAILURE')
            return
        payload={'package':package,'depth':request['delegation_depth'],'mode':request['mode'],
                 'broker_present':'plugin_broker' in request,'elevated':request.get('elevated',False),
                 'native_turns':request.get('native_turns',[]),'delegation_enabled':request.get('delegation_enabled')}
        emit('result',text=json.dumps(payload,ensure_ascii=False))
        return
    command=request['messages'][-1]['content']
    args={'task':'Inspect explicit synthetic material','context':'EXPLICIT_SENTINEL '+command,
          'max_steps':3,'timeout_seconds':30}
    try:
        result=call(request,emit,'delegate_task',args,'synthetic-call-1',1)
        if command == 'REPLAY':
            repeated=call(request,emit,'delegate_task',args,'synthetic-call-1',1)
            result['same_replay']=result['id']==repeated['id']
        emit('result',text=json.dumps(result,ensure_ascii=False))
    except RuntimeError as error:
        emit('error',text=str(error))
    except Exception as error:
        emit('result',text=json.dumps({'exception':str(error),'code':getattr(error,'code',type(error).__name__)},ensure_ascii=False))


if __name__ == '__main__':
    main()
