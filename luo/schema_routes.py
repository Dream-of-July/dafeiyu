"""Infer plans from the installed SDK. No network lookup, runtime-supplied
endpoint, parameter dictionary or response field list is ever trusted."""
from dataclasses import dataclass
import re
from .snow_catalog import ACTIONS
from . import qq_policy as policy

@dataclass(frozen=True)
class Route:
    access:str
    scope:str
    notice:str
    fields:tuple=()
    result:str=''
    write:bool=False
    @property
    def argument(self):
        return next((x for x in self.fields if x not in ('group_id','user_id','message_id')),'')

GROUP='当前群'
ANY='当前会话'
def denied(reason):
    return Route('reference','不执行',reason)

# Only these shapes have a trusted host binding. Optional fields are omitted.
TYPES={'group_id':{'number','ActionNumberInput'},'user_id':{'number','ActionNumberInput'},
       'message_id':{'number','ActionNumberInput','number | string'},
       'face_id':{'number'},'code':{'string'},'emoji_id':{'string'},'query':{'string'}}
def signature(params):
    if params=='无必填参数':return ()
    fields={}
    for f in params.split(' · '):
        key,sep,typ=f.partition(':')
        if not sep:return None
        if key.endswith('?'):continue
        if typ not in TYPES.get(key,()) or key in fields:return None
        fields[key]=typ
    if sum(x not in ('group_id','user_id','message_id') for x in fields)>1:return None
    return tuple(k for k in TYPES if k in fields)

# A return type is an output budget, not permission to read arbitrary JSON.
FACE={'SystemFaceInfo | null':'face','SystemFaceCatalogInfo':'packs','SystemFaceSearchInfo':'faces',
      'SuperFaceInfo':'super'}
STATS={'GroupFileSystemInfo':'files','GroupAdminSettings':'settings','QunAlbumListResult':'albums'}
# Each effect class has an explicit reviewed semantic and argument contract.
# No new setter is admitted merely because its parameter types look similar.
WRITES={
    'set_group_reaction':(('message_id','code'),'给本群本轮消息添加一个表情回应，其他群友可见。'),
    'set_msg_emoji_like':(('message_id','emoji_id'),'给本群本轮消息添加一个表情回应，其他群友可见。'),
    'send_like':(('user_id',),'给本群本轮互动者的 QQ 资料点赞一次，对方可能收到提醒。'),
    'mark_group_msg_as_read':(('message_id',),'将当前群本轮消息标为已读，可能改变未读计数。')
}
def infer(action):
    if type(action) is not str or action not in ACTIONS:return denied('目录中没有这个接口。')
    title,params,result=ACTIONS[action]
    access=policy.access(action)
    if re.search('未实现|占位',title):return denied('此版本标为未实现或占位。')
    if re.search('delete|^_?del_|^set_group_(?:ban|kick|admin|whole|leave)|^send_.*msg|^send_msg|request_decrypt|key|cookie|credential|csrf|packet|restart|exit|cache|token|login|^download|^upload|forward|qzone',action):
        return denied('涉及独立的发送、管理、账号或数据权限，不能从开发工具直接调用。')
    f=signature(params)
    if f is None:return denied('必填参数含未绑定的外部资源或复合对象，无法从当前会话安全构造。')
    if action in WRITES:
        need,notice=WRITES[action]
        if result!='EmptyData' or f!=need:return denied('接口参数或回执已变化，必须重新核对。')
        if 'group_id?:number' in params:f=('group_id',)+f
        return Route(access,GROUP,notice,f,'ack',True)
    if not action.startswith(('get_','_get_','fetch_','search_')):return denied('会改变平台状态或缺少可验证的只读约定。')
    if result in FACE and f in ((),('query',),('face_id',)):
        return Route(access,ANY,'仅查询系统表情，保留名称、编号和是否为超级表情。',f,FACE[result])
    if f==('group_id',) and action.startswith(('get_group_','_get_group_','get_qun_','get_essence_','get_ai_')):
        if result.endswith('[]') or result=='JsonArray':
            # A documented group list returns just its length. A newly indexed
            # group list with this shape works without adding a handler.
            return Route(access,GROUP,'只返回本群结果条数，不传递列表、成员资料或原文。',f,'count')
        if result in STATS:
            return Route(access,GROUP,
                         '只返回本群的数值或布尔摘要，不返回名称、下载链接或验证问题。',f,STATS[result])
        if result=='JsonObject' and action.startswith('get_group_'):
            return Route(access,GROUP,'只返回本群的人数或文件数量，不返回原始内容。',f,'stats')
    if f==('message_id',) and result=='MessageEmojiLikeInfo[]':
        return Route(access,GROUP,'仅统计本群当前消息的表情回应，不返回用户列表。',f,'reactions')
    if f==('group_id','user_id') and result=='GroupAdminPermissions':
        return Route(access,GROUP,'仅查看当前互动者在本群的两项管理权限，不改变权限。',f,'permissions')
    if f==('user_id',) and result=='JsonObject' and action=='get_stranger_info':
        return Route(access,GROUP,'仅核对当前互动者的 QQ 等级，不返回个人档案。',f,'level')
    return denied('无法限定到本轮对象，或回执没有可验证的摘要格式。')

def argument(route,value):
    name=route.argument
    if not name:
        if value is not None:raise ValueError('不接受额外参数')
        return None
    if name=='query':
        if type(value) is str and re.fullmatch(r'[\u3400-\u9fffA-Za-z]{1,12}',value):return value
    elif type(value) in (str,int) and re.fullmatch(r'0|[1-9][0-9]{0,4}',str(value)):
        return int(value) if name=='face_id' else str(value)
    raise ValueError('表情参数无效')

def values(route,room,uid,mid,arg):
    if route.access=='reference' or (not room and route.scope==GROUP):raise ValueError('会话不适用')
    result={}
    val=argument(route,arg)
    for name in route.fields:
        if name=='message_id':
            if not re.fullmatch(r'-?[1-9][0-9]{0,15}',str(mid)):raise ValueError('缺少本轮消息')
            result[name]=int(mid)
        elif name in ('group_id','user_id'):
            x=uid if name=='user_id' else room
            if type(x) is not str or not re.fullmatch(r'[1-9][0-9]{0,19}',x):raise ValueError('账号格式错误')
            result[name]=int(x)
        else:result[name]=val
    return result

# Fixed effects cannot be changed by the generated program or the turn's tool arguments.
FIXED={'send_like':{'times':1},'set_group_reaction':{'is_set':True},'set_msg_emoji_like':{'set':True}}

def bound(action,room,uid,mid,arg):
    fields=values(infer(action),room,uid,mid,arg)
    return {**fields,**FIXED.get(action,{})}

def _face(row):
    if type(row) is not dict:raise ValueError()
    sid,title=row.get('q_sid'),row.get('q_des')
    if type(sid) is not str or not re.fullmatch(r'[0-9]{1,5}',sid):raise ValueError()
    face={'face_id':sid}
    if type(title) is str and re.fullmatch(r'[/\u3400-\u9fffA-Za-z ]{1,18}',title):face['name']=title
    if type(row.get('is_super')) is bool:face['is_super']=row['is_super']
    return face

def summarize(route,data,room,uid):
    kind=route.result
    if not kind:raise ValueError('缺少回执格式')
    if kind=='ack' and (data is None or data=={}):return {'confirmed':True}
    if kind=='count' and type(data) is list:return {'count':len(data)}
    if kind=='reactions' and type(data) is list:
        return {'reactions':sum(x['count'] for x in data[:128] if type(x) is dict and type(x.get('count')) is int and 0<=x['count']<=100000)}
    if kind=='face' and data is None:return {'found':False}
    if type(data) is not dict:raise ValueError('不符合接口返回类型')
    if 'group_id' in data and str(data['group_id'])!=room:raise ValueError('群不匹配')
    if 'user_id' in data and str(data['user_id'])!=uid:raise ValueError('互动者不匹配')
    if kind=='permissions' and not ('user_id' in data and 'group_id' in data):raise ValueError('缺少权限归属')
    if kind=='face':return _face(data)
    if kind=='faces' and type(data.get('faces')) is list:return {'faces':[_face(x) for x in data['faces'][:6]]}
    if kind=='packs' and type(data.get('packs')) is list:
        return {'packs':len(data['packs']),'faces':sum(len(x['emojis']) for x in data['packs'][:128] if type(x) is dict and type(x.get('emojis')) is list)}
    if kind=='albums' and type(data.get('album_list')) is list:return {'count':len(data['album_list'])}
    if kind=='stats':
        counts={k:len(data[k]) for k in ('files','folders') if type(data.get(k)) is list}
        if counts:return counts
    allowed={'stats':('member_count','max_member_count'),'files':('file_count','limit_count','total_space','used_space'),
             'permissions':('recall_member_message','kick_member'),'level':('level',),'super':('is_super',),
             'settings':('allow_member_upload_album','allow_member_temporary_session','allow_member_create_group','new_member_history_visible')}
    out={k:data[k] for k in allowed.get(kind,()) if k in data and (
        type(data[k]) is bool if kind in ('super','permissions','settings') else type(data[k]) is int and 0<=data[k]<=2**52)}
    if not out:raise ValueError('回执缺少可用字段')
    return out
