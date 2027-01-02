// What she passes on to the groups, and whether she watches a whole video before she does.
import {html, clock} from './ui-dom.mjs';
import {button, group, link, row, said, stepper, toggle} from './ui-kit.mjs';
import {flip} from './ui-settings-kit.mjs';
import {chosen, fee, mute} from './ui-hearing.mjs';

export function sharing(app) {
  const S = app.S, on = S.settings.share, wait = S.current?.cooldowns?.find(c => c.kind === 'share' && c.until > app.now);
  return group('分享', html`
    ${toggle(app, 'settings.share', '主动分享到群聊')}
    ${on ? stepper(app, 'settings.shareDaily', '每个群聊每天最多', {min: 1, max: 20, unit: '条'}) : ''}
    ${on && wait ? row('分享已暂停', html`${said(app, 'share-now')}${button('立即恢复', 'share-now')}`, {sub: `${S.current.alias}刚刚分享过，将在 ${clock(wait.until, app.zone)} 后恢复。`, key: 'wait'}) : ''}
    ${toggle(app, 'controls.bili_card', '以卡片形式发送链接')}`, {key: 'sharing'});
}

/** Words of a video without captions come from the speech service, which is chosen with the models. */
export function watching(app) {
  const S = app.S, on = S.controls.watch, to = S.hearing && chosen(app);
  if (typeof on !== 'boolean' || !S.hearing) return '';
  const why = !on ? null : S.mediaPaused ? ['settings/system', '图片处理已关闭', '前往打开', '打开后才会识别视频的声音。'] : !to ? ['settings/model', '未选择语音识别服务', '前往选择', '没有可用字幕的视频需要识别声音。'] : mute(to) ? ['settings/model', `${to.name} 无法转视频`, '更换服务', '没有可用字幕的视频需要识别声音。'] : null;
  return group('视频', html`${flip(app, 'controls.watch', '看完整视频', on, 'watch', {sub: '想看时，会读取 B 站视频的全部内容。没有可用字幕的视频需要识别声音，可能增加费用，计入每日上限。'})}
    ${why ? link(why[0], why[1], why[2], {sub: why[3]}) : ''}`, {key: 'watching'});
}

export const sharingActions = {
  'share-now': app => app.run('share-now', async () => { await app.api('cooldown-clear', {room: app.room}); await app.refresh(); }, '已提交'),
  async watch(app, el) {
    const to = chosen(app);
    if (el.checked && to && !mute(to) && !await app.confirm({title: '要打开“看完整视频”吗？', text: `没有可用字幕时，视频的声音将发送到 ${to.host}${fee(to)}。`, yes: '打开'})) return app.draw();
    app.save('controls.watch', el.checked);
  },
};
