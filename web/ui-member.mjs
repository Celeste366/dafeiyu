// One person: what she thinks of them and remembers about them. Used beside a chat and on the memory page.
import {html, attr, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, empty, fold, group, picture, said, text, waiting} from './ui-kit.mjs';

const LISTS = {into: ['爱好', 3, 10], jokes: ['群内梗', 2, 16]};
const LINES = {with_her: ['和她的关系', 24], now: ['近况', 20], note: ['备注', 80]};
const ROLE = {owner: '群主', admin: '管理员', 群主: '群主', 管理员: '管理员'};
const pic = src => typeof src === 'string' && /^\/(?:media\/[a-f0-9]{64}|demo-icon\/[0-9]\.svg)$/i.test(src) ? src : '';

/** Read one person. Only the last one asked for is shown. */
export async function openMember(app, room, speaker) {
  const m = app.ui.member = {room, speaker, data: null, error: ''};
  app.draw();
  try { m.data = await app.api('member', {room, speaker}); } catch (e) { m.error = e.message; }
  if (app.ui.member === m) app.draw();
}
async function change(app, key, route, body, done) {
  const m = app.ui.member;
  return app.run(key, async () => {
    const out = await app.api(route, {room: m.room, speaker: m.speaker, ...body});
    if (app.ui.member === m) m.data = {...m.data, ...out};
  }, done);
}

function impression(app, c) {
  const lines = [];
  for (const [field, [label]] of Object.entries(LISTS)) if (c[field]?.length) lines.push(html`<div class="row"><span class="main"><small>${label}</small><span class="chips">${c[field].map(x => html`<span class="chip">${x}<button type="button" data-do="card-drop" data-arg="${field}" data-value="${x}" aria-label="删除“${x}”">${icon('close')}</button></span>`)}</span></span></div>`);
  for (const [field, [label]] of Object.entries(LINES)) if (c[field]) lines.push(html`<div class="row"><span class="main"><small>${label}</small>${c[field]}</span><button type="button" class="text" data-do="card-drop" data-arg="${field}" data-value="${c[field]}" aria-label="删除${label}">${icon('close')}</button></div>`);
  return lines;
}

/** Everything about the person in app.ui.member. */
export function memberSide(app) {
  const m = app.ui.member, d = m?.data;
  if (m?.error) return empty('无法载入', m.error, button('重试', 'member-again'));
  if (!d) return waiting();
  const c = d.card, a = d.affinity || {}, bio = [...(d.biography?.background || []), ...(d.biography?.recent || [])];
  const seen = c && impression(app, c);
  return html`<div class="id">${picture(pic(d.avatar), d.name, 72)}<b>${d.name || '群友'}</b><small>${[d.is_july ? '主人' : ROLE[d.role], a.label].filter(Boolean).join('，')}</small></div>
    ${group('印象', html`${seen?.length ? seen : html`<div class="pad sub">${c ? '暂无记录。' : '暂无印象。互动增多后会自动记录。'}</div>`}
      ${c ? html`<label class="row"><span class="main">聊天时参考<small>${c.hidden ? '当前未使用，也不会更新。' : `${when(c.updated, app.now, app.zone)}更新`}</small></span>${said(app, 'card-use')}<input class="switch" type="checkbox" role="switch" data-change="card-use" aria-label="聊天时参考"${attr('checked', !c.hidden)}></label>` : ''}`,
      {aside: html`${said(app, 'card')}${text('编辑', 'card-edit')}`, key: 'card'})}
    ${group('关系', html`<div class="row"><span class="main">好感度<small>${a.score == null ? '互动较少。' : '在此群聊中经常互动会提高，长期不互动会逐渐降低。'}</small></span><span class="value num">${a.score == null ? '暂无' : `${a.score} / 100`}</span></div>`)}
    ${d.topics?.length ? group('可以继续的话题', d.topics.map(t => html`<div class="row"><span class="main">${t.label}<small>${when(t.ts, app.now, app.zone)}提及</small></span></div>`)) : ''}
    <div class="card" style="margin-top:20px">
      ${app.route.page === 'chat' ? html`<button type="button" class="row" data-do="member-said">${icon('search')}<span class="main">查看 TA 的消息</span>${icon('go', 'go')}</button>` : ''}
      ${bio.length ? fold('早期记录', html`${bio.map(x => html`<div class="found"><p><b>${x.title}</b> ${x.text}</p><small>${when(x.ts, app.now, app.zone)}</small> ${text('删除', 'bio-forget', x.id, {cls: 'bad'})}</div>`)}
        <p class="sub">聊天时不再参考这些内容。</p>${said(app, 'bio')}`, {key: 'bio'}) : ''}
    </div>`;
}

function editor(app) {
  const c = app.ui.member?.data?.card || {}, n = app.note('card');
  return html`<form data-submit="card-save"><h2>她对${app.ui.member?.data?.name || ' TA '}的印象</h2><p>手动修改的内容不会被自动覆盖。</p>
    ${Object.entries(LISTS).map(([k, [label, many, max]]) => html`<label class="field"><span>${label}</span><input class="input" name="${k}" value="${(c[k] || []).join('，')}" placeholder="用逗号分隔，最多 ${many} 个，每个不超过 ${max} 个字" autocomplete="off"></label>`)}
    ${Object.entries(LINES).map(([k, [label, max]]) => html`<label class="field"><span>${label}${k === 'now' ? '（7 天后自动清除）' : ''}</span>${k === 'note' ? html`<textarea class="area" name="${k}" maxlength="${max}" placeholder="仅供她参考，不会在聊天中直接引用">${c[k] || ''}</textarea>` : html`<input class="input" name="${k}" value="${c[k] || ''}" maxlength="${max}" autocomplete="off">`}</label>`)}
    <div class="foot">${n.error ? html`<span class="said err" role="alert">${n.error}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', n.busy)}>保存</button></div></form>`;
}

export const memberActions = {
  'member-again': app => openMember(app, app.ui.member.room, app.ui.member.speaker),
  'card-edit': app => { app.notes.delete('card'); app.open(() => editor(app)); },
  'card-save': async (app, form) => {
    const old = app.ui.member?.data?.card || {}, card = {};
    for (const k of Object.keys(LISTS)) {
      const next = form.elements[k].value.split(/[,，、\n]/).map(x => x.trim()).filter(Boolean);
      if (JSON.stringify(next) !== JSON.stringify(old[k] || [])) card[k] = next;
    }
    for (const k of Object.keys(LINES)) { const next = form.elements[k].value.trim().replace(/\s*\n\s*/g, ' '); if (next !== (old[k] || '')) card[k] = next; }
    if (!Object.keys(card).length || await change(app, 'card', 'card', {op: 'edit', card}, '已保存')) app.close();
  },
  'card-drop': async (app, el) => {
    const {arg: field, value} = el.dataset;
    if (await app.confirm({title: `要删除“${value}”吗？`, text: '她将忘记此内容，以后也不会重新记录。', yes: '删除', bad: true})) change(app, 'card', 'card', {op: 'drop', field, value}, '已删除');
  },
  'card-use': (app, el) => change(app, 'card-use', 'card', {op: el.checked ? 'show' : 'hide'}, '已保存'),
  'bio-forget': async (app, el) => { if (await app.confirm({title: '要删除此记录吗？', text: '此操作无法撤销。', yes: '删除', bad: true})) change(app, 'bio', 'forget', {id: el.dataset.arg}, '已删除'); },
};
