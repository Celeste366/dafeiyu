// How much she may spend on learning. Everyday words outside, the raw numbers only in the folded details.
import {html, num} from './ui-dom.mjs';
import {button, fold, link, row, said, stepper, tech} from './ui-kit.mjs';
import {flip, later, pick, soon} from './ui-settings-kit.mjs';
import {midnight} from './ui-skill-logic.mjs';
import {forge, ws} from './ui-skill-work.mjs';

const USUAL = 2000000, MOST = 20000000;
const share = n => `默认值的 ${n / USUAL < .1 ? Math.round(n / USUAL * 1000) / 10 : Math.round(n / USUAL * 100)}%`;
/** Offered amounts. Anything else set before is shown as a share of the usual one. */
const DAILY = [[0, '不分配'], [USUAL / 2, '默认值的一半'], [USUAL, '默认值'], [USUAL * 2, '默认值的 2 倍'], [USUAL * 5, '默认值的 5 倍'], [MOST, '默认值的 10 倍']];

function dev(app) {
  const {settings: s = {}, budget: b = {}} = app.ws, daily = s.dev_tokens ?? USUAL, base = daily || USUAL, used = b.limit ? Math.min(100, Math.round(b.used / b.limit * 100)) : 0;
  const more = [[0, '不增加'], [Math.round(base / 2), '半天的额度'], [base, '一天的额度'], [base * 2, '两天的额度']].filter(([v]) => v <= MOST);
  return html`<div class="spend" data-key="spend"><div class="bar-track ${used >= 90 ? 'warn' : ''}"><i style="width:${used}%"></i></div>
      <p class="sub">${b.limit ? `今日已用 ${used}%，${midnight(app)} 重置。` : '未分配额度，无法学习新能力。'}日记和群友印象也使用此额度。</p></div>
    ${flip(app, 'dev.on', '学习新能力', s.dev_enabled !== false, 'dev-switch', {sub: '根据你的要求制作新工具或改进自身功能。'})}
    ${pick(app, 'dev.daily', '每日额度', DAILY, daily, 'dev-daily', {unusual: share})}
    ${pick(app, 'dev.bonus', '今日临时额度', more, b.bonus || 0, 'dev-bonus', {sub: '仅今天有效。', unusual: share})}
    ${stepper(app, 'dev.steps', '单个任务的步骤上限', {min: 5, max: 200, step: 5, unit: '步', sub: '达到上限后任务将暂停，可再次尝试。', value: soon(app, 'dev.steps', s.dev_max_steps ?? 40)})}`;
}

/** Today's extra tries for small tools. Only offered once the daily ones are used up. */
function extra(app, f) {
  const studio = f.extension?.studio, cap = [20, 100].includes(studio?.maxCeiling) ? studio.maxCeiling : 10, had = studio?.bonus || 0, to = Math.min(cap, f.used + 5);
  const can = studio && f.enabled && !f.reason && f.limit > 0 && f.used >= f.limit + had && f.used < cap;
  if (!can && !had) return '';
  return row(had ? `今日已增加 ${had} 次` : '今日次数已用完', html`${said(app, 'forge.bonus')}<span class="acts">${had ? button('撤销', 'forge-bonus', 0) : ''}${can ? button(`增加 ${to - f.used} 次`, 'forge-bonus', to, {cls: 'go'}) : ''}</span>`, {key: 'forge.bonus', sub: '仅适用于从工作台提交的任务，仅今天有效。'});
}
function tools(app) {
  const f = app.S.forge;
  if (!f || typeof f.enabled !== 'boolean' || !Number.isInteger(f.limit)) return '';
  return html`<h3 class="spend-part">工具</h3>
    ${flip(app, 'forge.on', '制作和使用工具', f.enabled, 'forge-switch', {sub: '包括自制工具、联网搜索和 QQ 操作。'})}
    ${stepper(app, 'forge.limit', '每日尝试次数上限', {min: 0, max: 100, unit: '次', sub: `今日已尝试 ${f.used} 次。${f.limit ? '' : '设为 0 时不制作新工具，已有工具仍可使用。'}`, value: soon(app, 'forge.limit', f.limit)})}
    ${extra(app, f)}`;
}

export const budget = app => html`<section class="group" data-key="budget"><div class="card">${fold('学习额度', html`${dev(app)}${tools(app)}${link('settings/system', '单次回复的查询限制', '', {sub: '可在“维护”的“高级”中更改。'})}
  ${tech([['今日已用', num(app.ws.budget?.used)], ['今日上限', num(app.ws.budget?.limit)], ['剩余', num(app.ws.budget?.remaining)], ['临时额度', num(app.ws.budget?.bonus)], ['模型调用', app.ws.budget?.calls]])}`, {key: 'budget'})}</div></section>`;

export const budgetActions = {
  /** Every stepper on this page. The rest of the app saves settings itself. */
  step(app, el) {
    const key = el.dataset.arg, value = Number(el.dataset.to);
    const send = {'dev.steps': async v => { const {message, ...out} = await app.api('ws-dev-config', {dev_max_steps: v, open: []}); app.ws = {...app.ws, ...out}; },
      'forge.limit': async v => { app.S = await app.api('forge-config', {room: app.room, enabled: app.S.forge.enabled, limit: v}); }}[key];
    return send ? later(app, key, value, send) : app.save(key, value);
  },
  'dev-switch': (app, el) => ws(app, 'dev.on', 'ws-dev-config', {dev_enabled: el.checked}, el.checked ? '已打开' : '已关闭'),
  'dev-daily': (app, el) => ws(app, 'dev.daily', 'ws-dev-config', {dev_tokens: Number(el.value)}, '已保存'),
  'dev-bonus': (app, el) => ws(app, 'dev.bonus', 'ws-bonus', {tokens: Number(el.value)}, Number(el.value) ? '已增加' : '已撤销'),
  async 'forge-switch'(app, el) {
    const enabled = el.checked;
    if (!enabled && !await app.confirm({title: '要关闭“制作和使用工具”吗？', text: '自制工具、联网搜索和 QQ 操作将停止，进行中的任务将取消。', yes: '关闭', bad: true})) return app.draw();
    return forge(app, 'forge.on', 'forge-config', {enabled, limit: app.S.forge.limit}, enabled ? '已打开' : '已关闭');
  },
  'forge-bonus': (app, el) => forge(app, 'forge.bonus', 'forge-bonus', {ceiling: Number(el.dataset.arg)}, Number(el.dataset.arg) ? '已增加' : '已撤销'),
};
