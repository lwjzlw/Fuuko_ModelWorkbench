"""Team tools available only in a host-bound project run."""
from project_team import SCHEMA
SPECS={'project_team':[SCHEMA]}

def available(native):
    return bool(getattr(native,'request',{}).get('team_context')) and native.mode=='full'

def call(native,name,arguments):
    import team_client
    request=native.request
    if request.get('team_bridge'): return team_client.remote_call(request['team_bridge'],arguments)
    return team_client.call(request,native.emit,arguments,getattr(native,'_tool_call_id','') or None)
