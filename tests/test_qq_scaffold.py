"""Synthetic SDK calls only. No QQ connection or runtime data."""
import json,unittest
from catalog_mode import COUNTS, EXTENDED, requires_sdk
from luo import qq_policy as policy,qq_scaffold as q,snow_catalog as sdk


class Contracts(unittest.TestCase):
    def test_inventory(self):
        counts=q.integrity()
        self.assertEqual(counts['total'],sum(v for k,v in counts.items() if k!='total'))
        self.assertEqual(set(counts),{'total','free','grant','sealed'})
        self.assertEqual(len(sdk.ACTIONS),COUNTS['total'])
        for a in sdk.ACTIONS:
            d=q.describe(a)
            t=q.template(a)
            self.assertEqual(t['action'],a)
            self.assertEqual(json.loads(json.dumps(t)),t)
            self.assertEqual({f['name'] for f in t['fields']} & {k.rstrip('?') for k in q.sdk_shapes.SHAPES[a][0]},
                             {k.rstrip('?') for k in q.sdk_shapes.SHAPES[a][0]})
            # 展示的档位与实际策略同源。
            self.assertEqual(d['mode'],policy.tier(a))
            self.assertEqual((t['mode'],t['tier'],t['write']),(d['mode'],d['mode'],policy.is_write(a)))
            self.assertTrue(all(type(d[k]) is str and d[k] for k in ('category','inputs','notice')))
            self.assertTrue(all(type(t[k]) is str and t[k] for k in ('title','dependency','version')))
            self.assertEqual(d['upstream'],[])
        for a in ('get_cookies','get_credentials','send_packet','get_clientkey','get_login_info','bot_exit',
                  'request_decrypt_key','.handle_quick_operation','set_restart'):
            self.assertEqual(q.describe(a)['mode'],'sealed' if a in sdk.ACTIONS else 'unavailable',a)
            self.assertFalse(any(f['editable'] for f in q.template(a)['fields']))
        for a in ('set_group_admin','set_group_kick','reply_qzone_public_feed','set_group_whole_ban',
                  'set_friend_add_request','set_qzone_ban','delete_group_file','set_group_name'):
            self.assertEqual(q.describe(a)['mode'],'grant' if a in sdk.ACTIONS else 'unavailable',a)
        for a in ('send_group_msg','send_private_msg','group_poke','friend_poke','set_group_ban','delete_msg',
                  'send_like','download_file','get_file','get_private_file_url','get_friend_msg_history','get_group_member_list'):
            self.assertEqual(q.describe(a)['mode'],'free' if a in sdk.ACTIONS else 'unavailable',a)
        self.assertEqual(q.describe('not_in_sdk')['mode'],'unavailable')
        self.assertEqual(q.template('not_in_sdk')['action'],'')
        if EXTENDED:
            self.assertIn('没有实际实现',q.describe('get_recent_contact')['notice'])

    def test_fields_show_what_the_host_fills(self):
        fields={f['name']:f for f in q.template('set_group_card')['fields']}
        self.assertEqual((fields['group_id']['binding'],fields['user_id']['binding']),('$group','$self'))
        self.assertTrue(fields['card']['editable'] and not fields['card']['binding'])
        fields={f['name']:f for f in q.template('get_group_member_info')['fields']}
        self.assertEqual((fields['group_id']['binding'],fields['user_id']['binding']),('$group','$actor'))
        self.assertFalse(fields['user_id']['required'])
        self.assertTrue(fields['user_id']['declared_required'])
        # 管理类动作的对象必须明确填写。
        fields={f['name']:f for f in q.template('set_group_kick')['fields']}
        self.assertEqual((fields['user_id']['binding'],fields['user_id']['required']),('',True))
        self.assertEqual(q.template('set_group_ban')['dependency'],'群管流程')
        self.assertEqual(q.template('send_group_msg')['dependency'],'当前会话')
        self.assertEqual(q.template('set_group_kick')['dependency'],'授权一次')
        self.assertEqual(q.template('get_group_member_list')['dependency'],'直接可用')

    @requires_sdk
    def test_extended_actor_bindings(self):
        for action,name in [('set_friends_category','uin'),('like_qzone','target_uin'),('unlike_qzone','target_uin')]:
            field=next(f for f in q.template(action)['fields'] if f['name']==name)
            self.assertEqual((field['binding'],field['required']),('$actor',False))
        self.assertEqual(q.template('set_online_status')['dependency'],'本账号')

if __name__=='__main__':unittest.main()
