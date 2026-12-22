"""Discover joins between SDK reads without giving programs IDs or raw results."""
import re
from . import snow_tools as sdk
from .sdk_shapes import ITEMS

# Namespaces involving identities, account controls or unbound resources never qualify.
_PRIVATE=re.compile('user|member|group|friend|private|session|secret|token|packet|message|cookie|uid|uin|device|file|folder|notice|request|owner|link|url|login|invite|peer|key')
_NAME=re.compile(r'([a-z][a-z_]{1,22})_id')
_LOOKUP=re.compile(r'from\.([a-z_]{2,60})\.([0-9])\.([a-z_]{2,28})')

def paths(action,ins):
    if not action.startswith('get_'):return {}
    result={}
    for name,typ in ins.items():
        match=_NAME.fullmatch(name)
        if not match or _PRIVATE.search(match[1]) or typ not in ('string','ActionStringInput'):continue
        for source,fields in ITEMS.items():
            if source==action or source not in sdk.ACTIONS or not source.startswith('get_'):continue
            binding=sdk.route(source)
            if binding.access!='open' or binding.write or binding.fields not in (('group_id',),('message_id',)):continue
            if binding.fields[0] not in ins or not sdk.ACTIONS[source][2].endswith('[]'):continue
            field=name if name in fields else 'id'
            if fields.get(field)!='string' or match[1] not in source.split('_'):continue
            result.setdefault(name,[]).append('from.'+source+'.0.'+field)
    return result

def validate(declared,name,value):
    m=_LOOKUP.fullmatch(value)
    if not m or 'from.'+m[1]+'.0.'+m[3] not in declared[name]:
        raise ValueError('关联字段必须来自文档中同一群或同一条消息的只读列表')
    return m[1],int(m[2]),m[3]

def lineage(declared,params):
    return [(k,*validate(declared,k,params[k])) for k in declared if k in params]

def resolve(params,origins,read,room,uid,mid,guard):
    """Only the transport calls this. No extracted values cross the worker boundary."""
    if not origins:return params
    if len(origins)!=1:raise ValueError('一次只能关联一个资源')
    k,a,i,field=origins[0]
    if not guard():raise ValueError('授权已变化')
    key=sdk.route(a).fields[0]
    item=read(a,room,{key:params[key]},guard,extension=True)
    if type(item) is not list or i>=len(item) or type(item[i]) is not dict or not guard():
        raise ValueError('当前上下文没有对应资源')
    row=item[i]
    for name,v in [('group_id',room),('message_id',mid)]:
        if name in row and str(row[name])!=str(v):raise ValueError('关联资源范围不符')
    opaque=row.get(field)
    if type(opaque) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,96}',opaque):
        raise ValueError('资源标识无效')
    return {**params,k:opaque}

def proof(origins):
    return [(a,sdk.ACTIONS[a],ITEMS[a],repr(sdk.route(a))) for _,a,_,_ in origins]
