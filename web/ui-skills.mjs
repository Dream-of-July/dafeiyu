// 能力: what she is learning, what she can do, what she may do, and the record. Each part lives in its own file.
import {html, attr} from './ui-dom.mjs';
import {follow} from './ui-skill-work.mjs';
import {budgetActions} from './ui-skill-budget.mjs';
import {jobActions, learning} from './ui-skill-jobs.mjs';
import {known, knownActions} from './ui-skill-known.mjs';
import {grantActions, grants} from './ui-skill-grants.mjs';
import {past, pastActions} from './ui-skill-history.mjs';

const PARTS = {active: ['正在学', learning, 'skills'], known: ['她会的', known, 'skills/known'], grants: ['权限', grants, 'skills/grants'], history: ['记录', past, 'skills/history']};
const tabs = (here, cls) => html`<nav class="tabs-in ${cls}" aria-label="能力分类">${Object.entries(PARTS).map(([id, [name, , hash]]) => html`<a href="#${hash}"${attr('aria-current', id === here, 'page')}>${name}</a>`)}</nav>`;

export default {
  title: '能力',
  enter: app => app.workshop(),
  view(app) {
    const here = PARTS[app.route.part] ? app.route.part : 'active';
    return {title: '能力', tools: tabs(here, 'bar'), body: html`<div class="page skills" data-key="${here}">${tabs(here, 'top')}${PARTS[here][1](app)}</div>`};
  },
  painted: app => { follow(app); },
  actions: {...jobActions, ...budgetActions, ...knownActions, ...grantActions, ...pastActions},
};
