"""SDK 目录的展示层：给模型（snow_docs）和工作台看的每个动作的档位、字段和说明。

档位只有一个来源：qq_policy.tier。这里不做授权，也不发请求。
"""
import re

from . import driver_runtime as dr, qq_policy as policy, sdk_shapes, snow_catalog

check = dr.check
_UNIMPLEMENTED = re.compile('未实现|占位|兼容 mock|不支持')
_KIND = (
    ('qzone', 'QQ 空间'), ('album', '群相册'), ('file|folder|stream|flash', '文件'),
    ('packet|login|cookie|clientkey|rkey|credential|csrf|decrypt|token|cache|device|exit|restart', '账号与设备'),
    ('face|emoji|reaction', '表情与回应'), ('poke|like|sign|todo', '互动与待办'),
    ('record|ptt|ai_|ocr|image|translate', '语音与图像'),
    ('admin|ban|shut|kick|permission|group_(?:leave|add|robot|member|anonymous|search)', '群管理与成员'),
    ('msg|forward|notice|send_|operation', '消息与公告'), ('group|qun', '群资料'),
    ('friend|stranger|contact|user', '联系人'), ('status|profile|nick', '资料与状态'))
# 宿主会替她补上的对象：字段名 → 代号（模型也可以直接写这些代号）。
_DEFAULTS = {'group_id': '$group', 'user_id': '$actor', 'message_id': '$message'}
_DEPENDENCY = {policy.FREE: '直接可用', policy.GRANT: '授权一次', policy.SEALED: '永不开放'}


def _known(action):
    return type(action) is str and action in snow_catalog.ACTIONS and action in sdk_shapes.SHAPES


def describe(action):
    """mode 现在就是 qq_policy 的档位：free / grant / sealed（目录外的名字为 unavailable）。"""
    if not _known(action):
        return dict(mode='unavailable', tier='', category='系统能力', notice='不在当前 SDK 定义中。',
                    inputs='无可填写参数', upstream=[])
    info = policy.describe(action)
    notice = info['note']
    if _UNIMPLEMENTED.search(snow_catalog.ACTIONS[action][0]):
        notice += '此服务版本可能没有实际实现。'
    category = next((name for pattern, name in _KIND if re.search(pattern, action)), '系统能力')
    declared = dr.shape(action)[0]
    inputs = ' · '.join(declared) or ('参数见文档' if action in sdk_shapes.OPEN_PARAMS else '无参数')
    return dict(mode=info['tier'], tier=info['tier'], category=category, notice=notice,
                inputs=inputs, upstream=[])


def template(action):
    """SDK 声明的完整参数与返回，加上策略档位。键名沿用旧版，供 extensions 和工作台使用。"""
    d = describe(action)
    known = _known(action)
    a = action if known else ''
    title, _, result = snow_catalog.ACTIONS[a] if known else ('', '', '')
    declared, outputs = dr.shape(a) if known else ({}, {})
    usable = d['tier'] in (policy.FREE, policy.GRANT)
    fills = d['tier'] == policy.FREE
    fields = []
    for raw, kind in declared.items():
        name = raw.rstrip('?')
        needed = not raw.endswith('?')
        default = '$group' if name == 'group_id' and usable else _DEFAULTS.get(name, '') if fills and needed else ''
        if action == 'set_group_card' and name == 'user_id':
            default = '$self'
        if fills and policy.FREE_WRITES.get(action) == 'person' and name in ('uin', 'target_uin'):
            default = '$actor'
        fields.append(dict(name=name, type=kind, required=needed and not default, declared_required=needed,
                           binding=default, editable=usable,
                           hint='不填则用当前会话' if default else kind))
    if not known:
        dependency = '服务不支持'
    elif action in policy.MODERATION:
        dependency = '群管流程'
    elif policy.FREE_WRITES.get(action) == 'own':
        dependency = '本账号'
    elif action in policy.FREE_WRITES or action in policy.PRIVATE_READS:
        dependency = '当前会话'
    else:
        dependency = _DEPENDENCY.get(d['tier'], '服务不支持')
    return dict(d, action=a, title=title, fields=fields, outputs=dict(outputs), result=result,
                dependency=dependency, write=bool(known and policy.is_write(a)),
                open_params=a in sdk_shapes.OPEN_PARAMS, version=snow_catalog.VERSION)


def integrity():
    """目录、类型声明和档位表三者一致性检查，返回各档数量。纯内存，不联网。"""
    check(set(sdk_shapes.SHAPES) == set(snow_catalog.ACTIONS), 'SDK 动作与类型目录不一致')
    explicit = policy.SEALED_ACTIONS | policy.GRANT_ACTIONS | set(policy.FREE_WRITES) | policy.MODERATION
    for action in snow_catalog.ACTIONS:
        t = template(action)
        check(t['mode'] in _DEPENDENCY, '动作没有档位')
        check(action in explicit or policy.is_read(action), '写入动作必须在档位表里明确列出')
        names = [f['name'] for f in t['fields']]
        check(len(set(names)) == len(names) and all(f['type'] for f in t['fields']), 'SDK 类型声明不完整')
        check(t['mode'] != policy.SEALED or not any(f['editable'] or f['binding'] for f in t['fields']),
              '封存动作不应有可填字段')
    return policy.counts()
