"""OneBot 11 public API, transcribed from botuniverse/onebot-11 api/public.md.

A trailing ? marks a parameter that can be omitted. Conditional targets and
alternative spellings are indicated in the title. The last two calls are
common extensions, not part of the public API.
"""
VERSION = 'OneBot 11'
SOURCE = 'https://raw.githubusercontent.com/botuniverse/onebot-11/master/api/public.md'
SPEC_DIGEST = '3d77b1dfa1f9f3dc537cf6029ec14fbd579176d433da3e7f34413028a6ef5264'
ACTIONS = {}
SHAPES = {}
ITEMS = {}
OPEN_PARAMS = ()


def _add(name, title, params='', output='', *, items=None):
    def fields(names):
        return dict(pair.split(':') for pair in names.split())

    inputs = fields(params)
    if items is not None:
        ITEMS[name] = fields(items)
        outputs, result = {'root': 'Array'}, 'object[]'
    else:
        outputs = fields(output)
        result = 'object' if outputs else 'EmptyData'
    ACTIONS[name] = (title, ' · '.join(params.split()) or '无必填参数', result)
    SHAPES[name] = (inputs, outputs)


_group = 'group_id:number'
_member = _group + ' user_id:number'
_send = ' message:message auto_escape?:boolean'
_mid = 'message_id:number'
_group_details = _group + ' group_name:string member_count:number max_member_count:number'
_member_details = (_member + ' nickname:string card:string sex:string age:number area:string'
                   ' join_time:number last_sent_time:number level:string role:string unfriendly:boolean'
                   ' title:string title_expire_time:number card_changeable:boolean')

_add('send_private_msg', '给指定用户发消息', 'user_id:number' + _send, _mid)
_add('send_group_msg', '往指定群发消息', _group + _send, _mid)
_add('send_msg', '按用户号或群号选定收件方并发送', 'message_type?:string user_id?:number group_id?:number' + _send, _mid)
_add('delete_msg', '按消息编号撤回', _mid)
_add('get_msg', '按编号查一条消息', _mid,
     'time:number message_type:string message_id:number real_id:number sender:object message:message')
_add('get_forward_msg', '按转发编号读取消息节点', 'id:string', 'message:message')
_add('send_like', '给好友的资料点赞', 'user_id:number times?:number')
_add('set_group_kick', '移出群成员，可拒绝再次加入', _member + ' reject_add_request?:boolean')
_add('set_group_ban', '指定成员禁言时长，零秒解禁', _member + ' duration?:number')
_add('set_group_anonymous_ban', '用匿名对象或标记禁言，标记也可写作 flag',
     _group + ' anonymous?:object anonymous_flag?:string flag?:string duration?:number')
_add('set_group_whole_ban', '切换全群禁言', _group + ' enable?:boolean')
_add('set_group_admin', '授予或取消群管理员身份', _member + ' enable?:boolean')
_add('set_group_anonymous', '允许或关闭匿名发言', _group + ' enable?:boolean')
_add('set_group_card', '填写或清空成员名片', _member + ' card?:string')
_add('set_group_name', '给群改名', _group + ' group_name:string')
_add('set_group_leave', '离开群，群主可选择解散', _group + ' is_dismiss?:boolean')
_add('set_group_special_title', '更新成员头衔和有效期', _member + ' special_title?:string duration?:number')
_add('set_friend_add_request', '同意或拒绝好友申请', 'flag:string approve?:boolean remark?:string')
_add('set_group_add_request', '处理入群申请或邀请，sub_type 与 type 二选一',
     'flag:string sub_type?:string type?:string approve?:boolean reason?:string')
_add('get_login_info', '查看当前账号的身份', output='user_id:number nickname:string')
_add('get_stranger_info', '用用户号查看基础资料', 'user_id:number no_cache?:boolean',
     'user_id:number nickname:string sex:string age:number')
_add('get_friend_list', '列出好友和备注', items='user_id:number nickname:string remark:string')
_add('get_group_info', '查看群名、人数和容量', _group + ' no_cache?:boolean', _group_details)
_add('get_group_list', '列出已加入的群', items=_group_details)
_add('get_group_member_info', '查一位成员在群内的资料', _member + ' no_cache?:boolean', _member_details)
_add('get_group_member_list', '列出指定群的成员', _group, items=_member_details)
_add('get_group_honor_info', '按类别查看群荣誉', _group + ' type:string',
     _group + ' current_talkative:object talkative_list:Array performer_list:Array legend_list:Array'
     ' strong_newbie_list:Array emotion_list:Array')
_add('get_cookies', '读取指定域的会话数据', 'domain?:string', 'cookies:string')
_add('get_csrf_token', '读取请求校验值', output='token:number')
_add('get_credentials', '一起读取会话数据和请求校验值', 'domain?:string', 'cookies:string csrf_token:number')
_add('get_record', '按格式转换语音文件', 'file:string out_format:string', 'file:string')
_add('get_image', '查找收到的图片文件', 'file:string', 'file:string')
_add('can_send_image', '确认图片发送能力', output='yes:boolean')
_add('can_send_record', '确认语音发送能力', output='yes:boolean')
_add('get_status', '查看连接和服务健康情况', output='online:boolean good:boolean')
_add('get_version_info', '查询服务及协议版本', output='app_name:string app_version:string protocol_version:string')
_add('set_restart', '安排服务重启', 'delay?:number')
_add('clean_cache', '释放服务缓存')

_add('get_group_msg_history', '按群翻查历史消息', _group + ' message_seq?:number count?:number', 'messages:Array')
_add('group_poke', '在群里戳一戳指定成员', _member)
