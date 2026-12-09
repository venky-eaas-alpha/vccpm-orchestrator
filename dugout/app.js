/* VCCPM Dugout — inbox, approvals and scorecard with voice prompts. */
const S = {
  token: store('tok'), items: [], cur: null, pending: null,
  voice: store('voice') !== 'off', listening: false,
};
const $ = s => document.querySelector(s);
const view = $('#view');
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
const IOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
const STANDALONE = matchMedia('(display-mode: standalone)').matches || navigator.standalone;
const KIND = {
  stale: 'Out of date: refresh before approving', plan: 'Team sheet: waiting for your go', held: 'On hold: usage limit', critical: 'PR blocked: critical finding', proposal: 'Proposal to confirm', ready: 'Ready to approve',
  high: 'High finding: needs fix', env: 'Checks paused: a service is not running', wicket: 'Wicket: blocked', retired: 'Retired hurt', maiden: 'Maiden over',
};

function store(k, v) {
  try { if (v === undefined) return localStorage.getItem(k); if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); }
  catch (_) { return null; }
}
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
function toast(msg, ms = 3500) { const t = $('#toast'); t.textContent = msg; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => t.hidden = true, ms); }

async function api(path, opts = {}) {
  const r = await fetch(path, {
    ...opts, headers: { 'Content-Type': 'application/json', ...(S.token ? { Authorization: 'Bearer ' + S.token } : {}) },
  });
  let j = {}; try { j = await r.json(); } catch (_) {}
  if (r.status === 401 && S.token) { S.token = null; store('tok', null); route(); }
  if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
  $('#conn').textContent = 'online';
  return j;
}

/* ── voice ─────────────────────────────────────────────────────────── */
function speak(text) {
  if (!S.voice || !('speechSynthesis' in window)) return Promise.resolve();
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.rate = 1.02; u.lang = navigator.language || 'en-US';
  return new Promise(res => { u.onend = res; u.onerror = res; speechSynthesis.speak(u); });
}
function listen() {
  return new Promise((res, rej) => {
    if (!SR) return rej(new Error('Voice commands are not supported in this browser — use the buttons.'));
    const r = new SR(); let done = false;
    r.lang = navigator.language || 'en-US'; r.interimResults = false; r.maxAlternatives = 4;
    r.onresult = e => { done = true; res([...e.results[0]].map(a => a.transcript.toLowerCase())); };
    r.onerror = e => { if (!done) { done = true; rej(new Error(e.error === 'not-allowed' ? 'Microphone permission denied' : e.error)); } };
    r.onend = () => { if (!done) { done = true; res([]); } };
    r.start();
  });
}
function intent(alts) {
  const t = alts.join(' | ');
  const has = re => re.test(t);
  if (S.pending) {
    if (has(/\b(yes|yeah|yep|confirm|approve|do it|go ahead|proceed|sure)\b/)) return 'yes';
    if (has(/\b(no|cancel|stop|don'?t|abort|wait)\b/)) return 'no';
  }
  if (has(/\b(re-?check|re-?run (the )?checks?|check again)\b/)) return 'recheck';
  if (has(/\b(start|go|play|bat)\b/)) return 'go';
  if (has(/\bapprov/)) return 'approve';
  if (has(/\bconfirm/)) return 'confirm';
  if (has(/\b(refresh|rebase|update it)\b/)) return 'refresh';
  if (has(/\b(hold|park|later)\b/)) return 'hold';
  if (has(/\b(reject|send (it )?back|decline)\b/)) return 'reject';
  if (has(/\b(drs|review|third umpire|challenge|appeal)\b/)) return 'drs';
  if (has(/\b(fix|fix it|repair)\b/)) return 'fix';
  if (has(/\b(retry|try again|replay|bat again)\b/)) return 'retry';
  if (has(/\b(detail|details|diff|summary|more|read)\b/)) return 'details';
  if (has(/\b(next|skip)\b/)) return 'next';
  if (has(/\b(score|scorecard|status)\b/)) return 'score';
  if (has(/\b(inbox|home|back|list)\b/)) return 'inbox';
  return null;
}
async function micPressed() {
  if (S.listening) return;
  const mic = $('#mic'); S.listening = true; mic.classList.add('listening');
  speechSynthesis && speechSynthesis.cancel();
  try {
    const alts = await listen();
    const it = intent(alts);
    if (!alts.length) { toast('Didn\'t catch that — tap the mic and try again'); return; }
    toast(`Heard: “${alts[0]}”`);
    await handleIntent(it, alts[0]);
  } catch (e) { toast(e.message, 5000); }
  finally { S.listening = false; mic.classList.remove('listening'); }
}
async function handleIntent(it, heard) {
  if (S.pending) {
    if (it === 'yes') return runPending();
    if (it === 'no') { closeSheet(); return speak('Cancelled.'); }
    return speak('Say yes to go ahead, or no to cancel.');
  }
  if (it === 'score') { location.hash = '#/score'; return; }
  if (it === 'inbox') { location.hash = '#/inbox'; return; }
  if (!S.cur) {                                   // on the inbox
    if (!S.items.length) return speak('Nothing needs you right now.');
    if (it === 'next' || it === 'details' || it === null) { location.hash = `#/task/${S.items[0].id}?speak=1`; return; }
    return speak('Open a task first. Say next.');
  }
  if (it === 'details') return speakTask(S.cur, true);
  if (it === 'next') { const i = S.items.findIndex(x => x.id === S.cur.id); const n = S.items[i + 1];
    if (n) { location.hash = `#/task/${n.id}?speak=1`; return; } return speak('That was the last one.'); }
  if (it && S.cur.actions.includes(it)) return stage(it, true);
  return speak(`I heard ${heard}. You can say ${S.cur.actions.join(', or ')}.`);
}
function diffWords(stat) {
  const last = (stat || '').trim().split('\n').pop() || '';
  return last.replace(/\(\+\)|\(-\)/g, '').trim();
}
function findingsHtml(t, kind, title) {
  const f = (t.findings || []).filter(x => (x.kind || 'security') === kind);
  return f.length ? `<h2>${title}</h2>` + f.map(x => `
      <div class="finding ${esc(x.severity)}"><b>${esc(x.severity.toUpperCase())}</b> · #${x.id} ${esc(x.title)}<br>
      <span class="muted">${esc(x.file || '')}${x.line ? ':' + x.line : ''} · ${esc(x.status)}</span><br>${esc((x.detail || '').slice(0, 600))}</div>`).join('') : '';
}
function speakTask(t, long = false) {
  const blk = (t.findings || []).filter(x => x.severity === 'blocking').length, reg = ((t.checks || {}).regressions || []).length;
  const f = (t.findings || []).filter(x => (x.kind || 'security') === 'security');
  const crit = f.filter(x => x.severity === 'critical').length, high = f.filter(x => x.severity === 'high').length;
  const parts = [`${t.team_name}. ${KIND[t.kind] || t.status}.`, t.title + '.'];
  if (t.diffstat) parts.push(diffWords(t.diffstat) + '.');
  if (crit || high) parts.push(`${crit ? crit + ' critical' : ''}${crit && high ? ' and ' : ''}${high ? high + ' high' : ''} security finding${crit + high > 1 ? 's' : ''}.`);
  if (blk) parts.push(`${blk} blocking review issue${blk > 1 ? 's' : ''}.`);
  if (reg) parts.push(`${reg} new check failure${reg > 1 ? 's' : ''}.`);
  if (!crit && !high && !blk && !reg && t.kind === 'ready') parts.push('Checks and reviews found no blocking issues.');
  if (long) {
    if (t.proposal && t.proposal.summary) parts.push('Proposal: ' + t.proposal.summary);
    if (t.report && t.report.summary) parts.push('Fielder says: ' + t.report.summary);
    if (crit || high) parts.push('Top finding: ' + f[0].title);
  }
  parts.push(`Say ${t.actions.join(', or ')}.`);
  return speak(parts.join(' '));
}

/* ── views ─────────────────────────────────────────────────────────── */
async function route() {
  const [path, query] = location.hash.replace(/^#/, '').split('?');
  const parts = (path || '/inbox').split('/').filter(Boolean);
  document.querySelectorAll('.tabs a').forEach(a => a.classList.toggle('on', a.dataset.tab === parts[0]));
  closeSheet(true);
  if (!S.token) return pairView();
  $('#tabs').hidden = false; $('#mic').hidden = false;
  S.cur = null;
  try {
    if (parts[0] === 'task' && parts[1]) return await taskView(decodeURIComponent(parts[1]), /speak=1/.test(query || ''));
    if (parts[0] === 'score') return await scoreView();
    if (parts[0] === 'live') return await liveView();
    if (parts[0] === 'backlog') return await backlogView(parts[1]);
    if (parts[0] === 'settings') return settingsView();
    return await inboxView();
  } catch (e) { view.innerHTML = `<div class="empty">${esc(e.message)}</div>`; $('#conn').textContent = 'offline'; }
}

function pairView() {
  $('#tabs').hidden = true; $('#mic').hidden = true;
  view.innerHTML = `
    <h1>Pair this phone</h1>
    <p class="muted">On your Mac, run <b>vccpm pair</b> and enter the 6-digit code it shows. The code works once and expires in 10 minutes.</p>
    <input id="code" class="big" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="••••••">
    <input id="dname" class="big" style="font-size:16px;letter-spacing:0;margin-top:10px" placeholder="Device name (e.g. Pixel, iPhone)">
    <div class="btns"><button class="primary" id="pairBtn" style="flex:1">Pair</button></div>
    ${IOS && !STANDALONE ? '<p class="muted">On iPhone: tap Share → <b>Add to Home Screen</b> first, then open Dugout from the home screen so notifications work.</p>' : ''}`;
  $('#pairBtn').onclick = async () => {
    try {
      const j = await api('/api/pair', { method: 'POST', body: JSON.stringify({ code: $('#code').value.trim(), name: $('#dname').value.trim() || (IOS ? 'iPhone' : 'Android') }) });
      S.token = j.token; store('tok', j.token); toast('Paired. Now enable notifications in Settings.'); location.hash = '#/settings'; route();
    } catch (e) { toast(e.message, 5000); }
  };
}

async function inboxView() {
  view.innerHTML = '<div class="empty">Loading…</div>';
  const j = await api('/api/inbox');
  S.items = j.items;
  maybeHoldPopup(j.holds);
  if (!S.items.length) { view.innerHTML = '<h1>Inbox</h1><div class="empty">Nothing needs you. The teams are batting.</div>'; return; }
  const planned = {};
  S.items.filter(t => t.kind === 'plan').forEach(t => { (planned[t.team] = planned[t.team] || { name: t.team_name, n: 0 }).n++; });
  const startAll = Object.entries(planned).filter(([, v]) => v.n > 1).map(([k, v]) =>
    `<button class="primary" data-goall="${esc(k)}" style="width:100%;margin-bottom:10px">Start all ${v.n} planned for ${esc(v.name)}</button>`).join('');
  view.innerHTML = '<h1>Needs you</h1>' + startAll + S.items.map(t => `
    <a class="card" href="#/task/${encodeURIComponent(t.id)}">
      <div class="top"><span class="badge k-${t.kind}">${esc(KIND[t.kind])}</span><span>${esc(t.team_name)}</span><span>${esc(t.priority)}</span><span>${esc(t.id)}</span></div>
      <div class="title">${esc(t.title)}</div>
      <div class="top" style="margin-top:6px"><span>${esc(t.repo)}${t.position ? ' · ' + esc(t.position) : ''}</span>
        ${Object.entries(t.findings || {}).map(([k, v]) => `<span class="badge">${v} ${esc(k)}</span>`).join('')}</div>
    </a>`).join('');
  view.querySelectorAll('[data-goall]').forEach(btn => btn.onclick = async () => {
    if (!btn.dataset.armed) { btn.dataset.armed = 1; btn.textContent = 'Tap again to start them all'; btn.classList.add('danger'); return; }
    try { await api(`/api/team/${btn.dataset.goall}/go`, { method: 'POST', body: JSON.stringify({ confirmed: true }) });
      toast('Started — fielders are batting. Watch the Live tab.'); speak('Started. The fielders are batting.'); location.hash = '#/live'; }
    catch (e) { toast(e.message, 5000); }
  });
}

function diffHtml(d) {
  return esc(d).split('\n').map(l => l.startsWith('+') && !l.startsWith('+++') ? `<span class="add">${l}</span>`
    : l.startsWith('-') && !l.startsWith('---') ? `<span class="del">${l}</span>` : l.startsWith('@@') ? `<span class="hunk">${l}</span>` : l).join('\n');
}

async function taskView(id, autoSpeak) {
  view.innerHTML = '<div class="empty">Loading…</div>';
  const t = await api('/api/task/' + encodeURIComponent(id));
  S.cur = t;
  if (!S.items.length) { try { S.items = (await api('/api/inbox')).items; } catch (_) {} }
  const prop = t.proposal, rep = t.report;
  const LABEL = { refresh: 'Refresh', hold: 'Hold', release: 'Release', resume: 'Resume now', go: 'Start', confirm: 'Confirm proposal', approve: 'Approve', reject: 'Reject', drs: 'DRS review', retry: 'Bat again', fix: 'Fix findings', recheck: 'Re-run checks' };
  view.innerHTML = `
    <div class="top card" style="box-shadow:none;border:0;padding:0;background:none"><span class="badge k-${t.kind}">${esc(KIND[t.kind] || t.status)}</span>
      <span class="muted">${esc(t.team_name)} · ${esc(t.id)} · ${esc(t.priority)}</span></div>
    <h1>${esc(t.title)}</h1>
    <dl class="kv">
      <dt>Repo</dt><dd>${esc(t.repo)}${t.subrepo ? '/' + esc(t.subrepo) : ''} (${esc(t.repo_mode)}${t.confirm_first ? ', confirm-first' : ''})</dd>
      <dt>Fielder</dt><dd>${esc(t.position || '—')}</dd>
      ${t.branch ? `<dt>Branch</dt><dd>${esc(t.branch)}</dd>` : ''}
      ${t.wip.changed + t.wip.untracked ? `<dt>Your WIP</dt><dd>${t.wip.changed} changed, ${t.wip.untracked} untracked (seeded)</dd>` : ''}
    </dl>
    <div class="btns">${t.actions.map(a => `<button class="${a === 'reject' ? '' : a === 'drs' ? '' : 'primary'}" data-act="${a}">${LABEL[a]}</button>`).join('')}
      <button data-speak>🔊 Read aloud</button></div>
    ${t.checks && t.checks.summary ? `<h2>Third Man checks</h2><div class="card"><p>${esc(t.checks.summary)}</p>
      ${(t.checks.regressions || []).map(r => `<div class="finding blocking"><b>NEW FAILURE</b> · ${esc(r.check)}${(r.new || []).length ? '<br><span class="muted">' + r.new.map(esc).join('<br>') + '</span>' : ''}</div>`).join('')}
      ${(t.checks.already_failing || []).length ? `<p class="muted">Already failing before this change: ${t.checks.already_failing.map(esc).join(', ')}</p>` : ''}</div>` : ''}
    ${findingsHtml(t, 'quality', 'Square Leg review')}
    ${findingsHtml(t, 'security', 'Security appeals')}
    ${prop ? `<h2>Proposal</h2><div class="card"><p>${esc(prop.summary || prop.text || '')}</p>
      ${(prop.files || []).map(f => `<div class="muted">• ${esc(f.path)} — ${esc(f.change)}</div>`).join('')}
      ${prop.risk ? `<p class="muted">Risk: ${esc(prop.risk)} ${esc(prop.risk_notes || '')}</p>` : ''}${prop.test_plan ? `<p class="muted">Tests: ${esc(prop.test_plan)}</p>` : ''}</div>` : ''}
    ${rep && rep.summary ? `<h2>Fielder report</h2><div class="card"><p>${esc(rep.summary)}</p>${rep.tests ? `<p class="muted">Tests: ${esc(rep.tests)}</p>` : ''}</div>` : ''}
    ${(t.docs || []).length ? '<h2>Documents written</h2>' + t.docs.map((d, k) => `<details class="card" ${k === 0 ? 'open' : ''}><summary>📄 ${esc(d.path)}</summary><div style="font-size:15px;line-height:1.5">${md(d.content)}</div></details>`).join('') : ''}
    ${t.diffstat ? `<h2>Changes</h2><pre>${esc(t.diffstat)}</pre><details><summary>Full diff</summary><pre>${diffHtml(t.diff)}</pre></details>` : ''}
    ${t.brief ? `<details><summary>Captain's brief</summary><p class="muted" style="white-space:pre-wrap">${esc(t.brief)}</p></details>` : ''}`;
  view.querySelectorAll('[data-act]').forEach(b => b.onclick = () => stage(b.dataset.act, false));
  view.querySelector('[data-speak]').onclick = () => speakTask(t, true);
  if (autoSpeak) speakTask(t).catch(() => {});
}

/* ── staged actions (second confirmation) ─────────────────────────── */
function closeSheet(silent) { $('#sheet').hidden = true; $('#sheet').innerHTML = ''; S.pending = null; if (!silent) speechSynthesis && speechSynthesis.cancel(); }

function stage(action, byVoice) {
  const t = S.cur; if (!t) return;
  const git = t.repo_mode !== 'sandbox';
  const opts = {
    approve: git ? [
      ['apply_local', 'Apply to my local repo', 'Lands as uncommitted changes next to your own work', true],
      ['commit', `Commit on ${t.branch || 'its branch'}`, 'Only the fielder\'s change', true],
      ...(t.wip.changed + t.wip.untracked ? [['include_wip', 'Include my uncommitted work if the change needs it', `${t.wip.changed + t.wip.untracked} files of yours`, false]] : []),
      ['push', 'Push the branch and open a PR', '', false],
      ...(t.kind === 'high' ? [['accept_high', 'Accept the open HIGH / blocking findings', 'Only if you have reviewed them (incl. new check failures)', false]] : []),
      ['mark_todo', 'Mark done in TODO.md', '', true],
    ] : [
      ['apply_sandbox', `Apply to ${t.repo}`, 'Copies the change into the real folder', true],
      ['mark_todo', 'Mark done in TODO.md', '', true],
    ],
  }[action] || [];
  const sayText = {
    approve: `Approve ${t.title}? ${opts.filter(o => o[3]).map(o => o[1]).join(', ')}. Say yes to go ahead.`,
    confirm: `Confirm the proposal for ${t.title}? A fielder will build it in a private workspace. Say yes to go ahead.`,
    reject: `Reject ${t.title} and send it back to the captain? Say yes to go ahead.`,
    drs: `Send the critical and high findings on ${t.title} to the Third Umpire? Say yes to go ahead.`,
    refresh: `Refresh ${t.title}? Its change is merged onto the latest code; if anything clashes the fielder resolves it, then Short Leg re-reviews. Say yes to go ahead.`,
    hold: `Put ${t.title} on hold? It leaves the plan and captains skip it until you release it. Say yes to go ahead.`,
    resume: `Resume ${t.title} now? Short Leg reviews the finished work. Say yes to go ahead.`,
    go: `Start ${t.title}? The ${t.position || 'fielder'} bats in a private workspace, then Short Leg reviews. Say yes to go ahead.`,
    retry: `Send a fielder to bat again on ${t.title}? Say yes to go ahead.`,
    fix: `Send ${t.title} back to the fielder to fix the security findings, then Short Leg reviews again? Say yes to go ahead.`,
    recheck: `Re-run the automatic checks and both reviews on ${t.title}, without sending it back to the fielder? Say yes to go ahead.`,
  }[action];
  S.pending = { action, id: t.id };
  const sh = $('#sheet');
  sh.innerHTML = `<h1 style="font-size:19px">${esc({ refresh: 'Refresh', hold: 'Hold', resume: 'Resume', go: 'Start task', approve: 'Approve', confirm: 'Confirm proposal', reject: 'Reject', drs: 'DRS review', retry: 'Bat again', fix: 'Fix findings', recheck: 'Re-run checks' }[action])}</h1>
    <p class="muted">${esc(t.id)} · ${esc(t.title)}</p>
    ${opts.map(o => `<label class="opt"><input type="checkbox" data-opt="${o[0]}" ${o[3] ? 'checked' : ''}><span>${esc(o[1])}${o[2] ? `<small>${esc(o[2])}</small>` : ''}</span></label>`).join('')}
    ${action === 'reject' || action === 'drs' || action === 'hold' ? '<input id="reason" class="big" style="font-size:16px;letter-spacing:0;margin-top:10px" placeholder="Reason (optional)">' : ''}
    <div class="btns"><button id="go" class="${action === 'reject' ? 'danger' : 'primary'}" style="flex:1">${action === 'approve' ? 'Approve' : 'Continue'}</button><button id="cancel">Cancel</button></div>
    <p class="muted" id="hint">${SR ? 'Or tap the mic and say “yes”.' : ''}</p>`;
  sh.hidden = false;
  const go = $('#go');
  go.onclick = () => {
    if (go.dataset.armed) return runPending();
    go.dataset.armed = '1'; go.textContent = 'Tap again to confirm'; go.classList.add('danger');
  };
  $('#cancel').onclick = () => closeSheet();
  speak(sayText).then(() => { if (byVoice && !IOS && SR) micPressed(); });
}

async function runPending() {
  const p = S.pending; if (!p) return;
  const options = {}; document.querySelectorAll('[data-opt]').forEach(i => options[i.dataset.opt] = i.checked);
  const reason = ($('#reason') || {}).value;
  const sh = $('#sheet');
  sh.innerHTML = `<h1 style="font-size:19px">Working…</h1><pre class="log" id="log"></pre>`;
  S.pending = null;
  try {
    let job = await api(`/api/task/${encodeURIComponent(p.id)}/action`, { method: 'POST', body: JSON.stringify({ action: p.action, options, reason, confirmed: true }) });
    speak(p.action === 'recheck' ? 'On it. Re-running the checks and reviews; I\'ll notify you when they finish.'
      : ['confirm', 'retry', 'fix', 'go', 'resume', 'refresh'].includes(p.action) ? 'On it. The fielder is batting; I\'ll notify you when it\'s ready.' : 'On it.');
    while (job.status === 'running') {
      await new Promise(r => setTimeout(r, 1500));
      job = await api('/api/job/' + job.id);
      $('#log') && ($('#log').textContent = job.lines.join('\n'));
      if (['confirm', 'retry', 'fix', 'recheck', 'go', 'resume', 'refresh'].includes(p.action)) break;     // long-running: don't hold the sheet open
    }
    const last = (job.lines.filter(Boolean).pop() || '').replace(/[✓✗🔔]/g, '').trim();
    const msg = job.status === 'running' ? 'Started.' : job.status === 'done' ? `Done. ${last}` : /OUT OF DATE/.test(last) ? `Not applied — out of date. ${last.replace('OUT OF DATE: ', '')}` : `${job.status === 'refused' ? 'Not done' : job.status}: ${last}`;
    sh.innerHTML += `<p>${esc(msg)}</p><div class="btns"><button class="primary" id="ok" style="flex:1">OK</button></div>`;
    $('#ok').onclick = () => { closeSheet(); location.hash = '#/inbox'; };
    speak(msg);
  } catch (e) { toast(e.message, 6000); closeSheet(true); speak('That failed. ' + e.message); }
}

async function scoreView() {
  const j = await api('/api/scorecard');
  S.score = j;
  const rows = Object.values(j.teams);
  view.innerHTML = `<h1>Scorecard</h1>
    <table class="score"><thead><tr><th>Team</th><th>Target</th><th>Runs</th><th>Await</th><th>Wkts</th><th>Overs</th><th>Lessons</th><th>Sec C/H</th></tr></thead>
    <tbody>${rows.map(d => `<tr><td>${esc(d.name)}</td><td>${d.target}</td><td>${d.runs_vccpm ?? 0}</td><td>${d.awaiting_approval + d.proposals_awaiting}</td>
      <td>${d.wickets}</td><td>${d.overs}</td><td>${(d.lessons || {}).active ?? 0}</td><td>${d.security.critical || 0}/${d.security.high || 0}</td></tr>`).join('')}</tbody></table>
    <p class="muted">Target = pending TODO items · Runs = delivered by VCCPM · Await = needs you · Wkts = blocked · Lessons = learned by the Coach.</p>
    <h2>Coach · lessons learned</h2>
    <p class="muted">The Coach turns Short Leg findings, umpire blocks, your rejections and feedback into short lessons. Every captain brief, fielder and Short Leg review then follows the ones that fit it, so the same mistake isn't made twice.</p>
    ${rows.map(d => { const l = d.lessons || {}; const rep = l.repeats || 0;
      return `<div class="card"><div class="top"><b style="color:var(--ink)">${esc(d.name)}</b><span>${l.active || 0} lessons</span><span>+${l.new_7d || 0} this week</span>
      <span style="color:${rep ? 'var(--bad)' : 'var(--good)'}">${rep ? rep + ' mistakes repeated' : 'no mistakes repeated'}</span><span>${l.served ? 'used ' + l.served + '× in prompts' : 'not in a prompt yet (no session since)'}</span>${l.proposed ? `<span style="color:var(--warn)">${l.proposed} to approve</span>` : ''}
      <span>coached ${l.last_coached ? new Date(l.last_coached).toLocaleDateString([], { day: 'numeric', month: 'short' }) : 'never'}</span></div>
      ${(l.latest || []).map(x => `<div class="title" style="font-weight:400;font-size:14px">L${x.id} · ${esc(x.text.length > 140 ? x.text.slice(0, 137) + '…' : x.text)}</div>`).join('') || '<p class="muted">No lessons yet: the Coach runs before each play once there is new evidence.</p>'}</div>`; }).join('')}
    <p class="muted">Repeated = a mistake made again after its lesson was already in the prompts (aim: 0). ${(rows[0] && rows[0].lessons && rows[0].lessons.series) || 0} more lessons apply to every team. Manage them with <code>vccpm lessons list</code>.</p>
    <h2>Usage limits</h2>
    ${(j.usage || []).map(u => { const pct = Math.round((u.utilization || 0) * 100); const col = pct >= 90 ? 'var(--bad)' : pct >= 80 ? 'var(--warn)' : 'var(--good)';
      return `<div class="card"><div class="top"><b style="color:var(--ink)">${esc(u.account)}</b><span>${u.window === 'five_hour' ? '5-hour' : u.window === 'seven_day' ? 'weekly' : esc(u.window)}</span>
      <span>${pct}%</span><span>resets ${u.resets_at ? new Date(u.resets_at * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '?'}</span>
      <span>as of ${new Date(u.ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span></div>
      <div style="height:8px;border-radius:4px;background:var(--chip);margin-top:8px"><div style="height:8px;border-radius:4px;width:${Math.min(pct, 100)}%;background:${col}"></div></div></div>`; }).join('') || '<p class="muted">No usage data yet.</p>'}
    <div class="btns"><button id="usageNow" style="flex:1">↻ Refresh usage now</button></div>
    <p class="muted">Refreshed every 10 minutes and right after a window resets. Alerts at 80% and 90%; new sessions pause at ${Math.round((j.stop_at || .95) * 100)}% until the window resets.</p>
    <div class="btns"><button id="shareScore" class="primary" style="flex:1">📤 Share scorecard</button><button id="readScore" style="flex:1">🔊 Read the score</button></div>`;
  $('#shareScore').onclick = shareScoreSheet;
  $('#usageNow').onclick = async () => { const b = $('#usageNow'); b.disabled = true; b.textContent = 'Checking each account…';
    try { await api('/api/usage/refresh', { method: 'POST', body: '{}' }); toast('Usage refreshed'); scoreView(); } catch (e) { toast(e.message); b.disabled = false; } };
  $('#readScore').onclick = () => speak(rows.map(d => `${d.name}: ${d.runs_vccpm ?? 0} runs, target ${d.target}, ${d.awaiting_approval + d.proposals_awaiting} waiting on you, ${d.wickets} wickets${d.security.critical ? ', ' + d.security.critical + ' critical findings' : ''}, ${(d.lessons || {}).active || 0} lessons learned${(d.lessons || {}).repeats ? ', ' + d.lessons.repeats + ' repeated mistakes' : ''}.`).join(' ')
    + ' ' + (j.usage || []).map(u => `${u.account} ${u.window === 'five_hour' ? 'five hour' : 'weekly'} usage ${Math.round((u.utilization || 0) * 100)} percent.`).join(' '));
}

/* ── share the scorecard: the whole page drawn as one PNG on a canvas (no libraries; works in iOS Safari) ── */
function scoreImage(j) {
  const cs = getComputedStyle(document.documentElement), v = n => cs.getPropertyValue(n).trim();
  const C = { bg: v('--bg'), card: v('--card'), ink: v('--ink'), muted: v('--muted'), line: v('--line'), pitch: v('--pitch'),
    good: v('--good'), warn: v('--warn'), bad: v('--bad'), chip: v('--chip') };
  const W = 540, P = 20, SC = 2, FONT = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
  const rows = Object.values(j.teams || {});
  const when = new Date().toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  function paint(ctx) {
    const font = (w, px) => { ctx.font = `${w} ${px}px ${FONT}`; };
    const text = (t, x, y, col, align = 'left') => { ctx.fillStyle = col; ctx.textAlign = align; ctx.fillText(String(t), x, y); return ctx.measureText(String(t)).width; };
    const box = (x, y, w, h, fill, r = 0, edge) => { ctx.beginPath(); ctx.roundRect ? ctx.roundRect(x, y, w, h, r) : ctx.rect(x, y, w, h);
      ctx.fillStyle = fill; ctx.fill(); if (edge) { ctx.strokeStyle = edge; ctx.lineWidth = 1; ctx.stroke(); } };
    const fit = (t, max) => { t = String(t); if (ctx.measureText(t).width <= max) return t; while (t && ctx.measureText(t + '…').width > max) t = t.slice(0, -1); return t + '…'; };
    const wrap = (t, max, limit = 99) => { const out = []; let line = '';
      for (const w of String(t).split(/\s+/)) { const tryL = line ? line + ' ' + w : w;
        if (ctx.measureText(tryL).width > max && line) { out.push(line); line = w; } else line = tryL; }
      if (line) out.push(line);
      if (out.length > limit) { out.length = limit; out[limit - 1] = fit(out[limit - 1] + ' …', max); }
      return out; };
    box(0, 0, W, 20000, C.bg);
    box(0, 0, W, 64, C.pitch); font('700', 19); text('🏏 Dugout · VCCPM Scorecard', P, 39, '#ffffff');
    font('400', 12); text(when, W - P, 39, 'rgba(255,255,255,.8)', 'right');
    let y = 100; font('700', 22); text('Scorecard', P, y, C.ink); y += 22;
    const cols = ['Target', 'Runs', 'Await', 'Wkts', 'Overs', 'Lessons', 'Sec C/H'], cx = i => 142 + 54 * (i + 1);
    font('600', 12); text('Team', P, y + 16, C.muted); cols.forEach((c, i) => text(c, cx(i), y + 16, C.muted, 'right'));
    y += 26; box(P, y, W - 2 * P, 1, C.line);
    for (const d of rows) {
      const vals = [d.target, d.runs_vccpm ?? 0, d.awaiting_approval + d.proposals_awaiting, d.wickets, d.overs,
        (d.lessons || {}).active ?? 0, `${d.security.critical || 0}/${d.security.high || 0}`];
      font('600', 14); text(fit(d.name, 118), P, y + 22, C.ink);
      font('400', 14); vals.forEach((x, i) => text(x, cx(i), y + 22, C.ink, 'right'));
      y += 34; box(P, y, W - 2 * P, 1, C.line);
    }
    y += 22; font('400', 12);
    for (const l of wrap('Target = pending TODO items · Runs = delivered by VCCPM · Await = needs you · Wkts = blocked · Lessons = learned by the Coach · Sec = open critical/high findings', W - 2 * P)) { text(l, P, y, C.muted); y += 17; }
    y += 18; font('600', 16); text('Coach · lessons learned', P, y, C.muted); y += 26; font('400', 13);
    for (const l of wrap("The Coach turns Short Leg findings, umpire blocks, your rejections and feedback into short lessons. Every captain brief, fielder and Short Leg review then follows the ones that fit it, so the same mistake isn't made twice.", W - 2 * P)) { text(l, P, y, C.muted); y += 18; }
    y += 6;
    for (const d of rows) {
      const l = d.lessons || {}, rep = l.repeats || 0;
      font('400', 13); const lines = (l.latest || []).map(x => wrap(`L${x.id} · ${x.text}`, W - 2 * P - 28, 2));
      const h = 58 + lines.reduce((a, ls) => a + ls.length * 18 + 6, 0) + (lines.length ? 4 : 18);
      box(P, y, W - 2 * P, h, C.card, 12, C.line);
      font('700', 15); text(d.name, P + 14, y + 24, C.ink);
      font('400', 12); let x = P + 14; const sy = y + 44;
      x += text(`${l.active || 0} lessons · +${l.new_7d || 0} this week · `, x, sy, C.muted);
      x += text(rep ? `${rep} mistakes repeated` : 'no mistakes repeated', x, sy, rep ? C.bad : C.good);
      text(` · ${l.served ? 'used ' + l.served + '× in prompts' : 'not in a prompt yet'}`, x, sy, C.muted);
      let ly = y + 68; font('400', 13);
      for (const ls of lines) { for (const s of ls) { text(s, P + 14, ly, C.ink); ly += 18; } ly += 6; }
      if (!lines.length) text('No lessons yet.', P + 14, ly, C.muted);
      y += h + 10;
    }
    font('400', 12);
    for (const l of wrap(`Repeated = a mistake made again after its lesson was already in the prompts (aim: 0). ${(rows[0] && rows[0].lessons && rows[0].lessons.series) || 0} more lessons apply to every team.`, W - 2 * P)) { text(l, P, y + 6, C.muted); y += 17; }
    y += 28; font('600', 16); text('Usage limits', P, y, C.muted); y += 12;
    for (const u of (j.usage || [])) {
      const pc = Math.round((u.utilization || 0) * 100), col = pc >= 90 ? C.bad : pc >= 80 ? C.warn : C.good;
      box(P, y, W - 2 * P, 58, C.card, 12, C.line);
      font('700', 14); const aw = text(u.account, P + 14, y + 22, C.ink);
      font('400', 13); text(`${u.window === 'five_hour' ? '5-hour' : u.window === 'seven_day' ? 'weekly' : u.window} · ${pc}%`, P + 24 + aw, y + 22, C.muted);
      text(`resets ${u.resets_at ? new Date(u.resets_at * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '?'}`, W - P - 14, y + 22, C.muted, 'right');
      box(P + 14, y + 36, W - 2 * P - 28, 8, C.chip, 4); box(P + 14, y + 36, (W - 2 * P - 28) * Math.min(pc, 100) / 100, 8, col, 4);
      y += 68;
    }
    y += 16; font('400', 11); text(`Shared from Dugout · VCCPM · ${when}`, W / 2, y, C.muted, 'center');
    return y + 24;
  }
  const H = Math.ceil(paint(document.createElement('canvas').getContext('2d')));
  const cv = document.createElement('canvas'); cv.width = W * SC; cv.height = H * SC;
  const ctx = cv.getContext('2d'); ctx.scale(SC, SC); paint(ctx);
  return new Promise((res, rej) => cv.toBlob(b => b ? res({ blob: b, w: cv.width, h: cv.height }) : rej(new Error('could not make the image')), 'image/png'));
}

async function shareScoreSheet() {
  const sh = $('#sheet');
  sh.innerHTML = '<h1 style="font-size:19px">Share scorecard</h1><p class="muted">Preparing the image…</p>'; sh.hidden = false;
  try {
    const j = S.score || await api('/api/scorecard');
    const { blob, w, h } = await scoreImage(j);
    const name = `vccpm-scorecard-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-')}.png`;
    const file = new File([blob], name, { type: 'image/png' });
    const url = URL.createObjectURL(blob);
    const canShare = !!(navigator.canShare && navigator.canShare({ files: [file] }));
    sh.innerHTML = `<h1 style="font-size:19px">Share scorecard</h1>
      <p class="muted">The whole scorecard as one PNG (${w}×${h}px, ${Math.round(blob.size / 1024)} KB).${canShare ? '' : ' Your browser can’t share files, so download it instead.'}</p>
      <img src="${url}" alt="The VCCPM scorecard as an image" style="width:100%;border-radius:12px;border:1px solid var(--line);display:block">
      <div class="btns">${canShare ? '<button class="primary" id="shareGo" style="flex:1">Share…</button>' : ''}
        <a class="btn" href="${url}" download="${name}" style="flex:1;text-align:center;text-decoration:none">Download PNG</a>
        <button id="shareClose">Close</button></div>`;
    if (canShare) $('#shareGo').onclick = async () => {
      try { await navigator.share({ files: [file], title: 'VCCPM scorecard' }); }
      catch (e) { if (e.name !== 'AbortError') toast('Could not share: ' + e.message, 5000); } };
    $('#shareClose').onclick = () => { closeSheet(true); setTimeout(() => URL.revokeObjectURL(url), 1000); };
  } catch (e) { closeSheet(true); toast('Could not make the image: ' + e.message, 6000); }
}

/* ── tiny, safe Markdown renderer for fielder-written docs ─────────── */
function mdInline(t) {
  return esc(t).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
    .replace(/(^|[^*])\*([^*]+)\*/g, '$1<i>$2</i>').replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, txt, url) =>
      /^https?:/.test(url) ? `<a href="${url}" target="_blank" rel="noopener">${txt}</a>` : `<u>${txt}</u>`);
}
function md(src) {
  const out = []; const lines = String(src || '').split('\n'); let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^```/.test(l)) { const buf = []; i++; while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]); i++;
      out.push(`<pre>${esc(buf.join('\n'))}</pre>`); continue; }
    const h = l.match(/^(#{1,4})\s+(.*)/); if (h) { const n = Math.min(h[1].length + 1, 4); out.push(`<h${n} style="margin:18px 0 6px">${mdInline(h[2])}</h${n}>`); i++; continue; }
    if (/^\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const row = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
      const head = row(l); i += 2; const body = [];
      while (i < lines.length && /^\|.*\|\s*$/.test(lines[i])) body.push(row(lines[i++]));
      out.push(`<div style="overflow-x:auto"><table class="score" style="font-size:13px"><thead><tr>${head.map(c => `<th style="text-align:left">${mdInline(c)}</th>`).join('')}</tr></thead><tbody>${body.map(r => `<tr>${r.map(c => `<td style="text-align:left;vertical-align:top">${mdInline(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`); continue; }
    if (/^\s*([-*]|\d+\.)\s+/.test(l)) { const ordered = /^\s*\d+\./.test(l); const items = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*([-*]|\d+\.)\s+/, ''));
      out.push(`<${ordered ? 'ol' : 'ul'} style="padding-left:20px">${items.map(x => `<li>${mdInline(x)}</li>`).join('')}</${ordered ? 'ol' : 'ul'}>`); continue; }
    if (/^>\s?/.test(l)) { const buf = []; while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ''));
      out.push(`<div class="finding" style="border-color:var(--accent)">${mdInline(buf.join(' '))}</div>`); continue; }
    if (/^---+\s*$/.test(l)) { out.push('<hr style="border:0;border-top:1px solid var(--line)">'); i++; continue; }
    if (!l.trim()) { i++; continue; }
    const buf = []; while (i < lines.length && lines[i].trim() && !/^(#|```|\||\s*([-*]|\d+\.)\s|>)/.test(lines[i])) buf.push(lines[i++]);
    if (!buf.length) { buf.push(lines[i++]); }
    out.push(`<p>${mdInline(buf.join(' '))}</p>`);
  }
  return out.join('');
}

/* ── accounts: limit pop-up, switching, remote sign-in ─────────────── */
S.dismissed = S.dismissed || {};
function pct(x) { return x == null ? '—' : Math.round(x * 100) + '%'; }
function whenTs(ts) { return ts ? new Date(ts * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '?'; }
async function maybeHoldPopup(holdsList) {
  const h = (holdsList || []).find(x => !S.dismissed[x.team + x.resets_at] && !(x.auto_resume && !x.held.length));
  if (!h || !$('#sheet').hidden) return;
  let accs = [];
  try { accs = (await api('/api/accounts')).accounts; } catch (_) {}
  const others = accs.filter(a => a.name !== h.account);
  const sh = $('#sheet');
  sh.innerHTML = `<h1 style="font-size:19px">⛔ ${esc(h.team_name)} is on hold</h1>
    <p>Its account <b>${esc(h.account)}</b> is at ${pct(h.utilization)} of the ${h.window === 'five_hour' ? '5-hour' : 'weekly'} limit (resets ${whenTs(h.resets_at)}).
    ${h.held.length ? `${h.held.length} approved task(s) are waiting: ${h.held.map(esc).join(', ')}.` : ''}</p>
    <h2>Continue on another account</h2>
    ${others.map(a => `<button class="${a.logged_in ? 'primary' : ''}" data-switch="${esc(a.name)}" style="width:100%;margin:4px 0;text-align:left" ${a.logged_in ? '' : 'disabled'}>
      ${esc(a.label || a.name)}<br><small>${a.logged_in ? `5-hour ${pct(a.five_hour)} · weekly ${pct(a.weekly)}` : 'not signed in'}${a.teams.length ? ' · used by ' + a.teams.map(esc).join(', ') : ''}</small></button>`).join('') || '<p class="muted">No other accounts yet.</p>'}
    <button id="newAcc" style="width:100%;margin:8px 0">+ Sign in another Claude account</button>
    <div class="btns"><button id="waitBtn" style="flex:1">Wait — ${h.auto_resume ? 'already set to resume' : 'resume'} automatically after the reset</button></div>
    <p class="muted">Switching bills ${esc(h.team_name)}'s work to the chosen subscription until you switch back (Settings → Accounts).</p>`;
  sh.hidden = false;
  speak(`${h.team_name} is on hold: ${h.account} reached its limit. Choose another account, sign one in, or wait for the reset.`);
  sh.querySelectorAll('[data-switch]').forEach(b => b.onclick = async () => {
    if (!b.dataset.armed) { b.dataset.armed = 1; b.innerHTML = `Tap again: move ${esc(h.team_name)} to ${esc(b.dataset.switch)}${h.held.length ? ' and resume' : ''}`; b.classList.add('danger'); return; }
    try { const j = await api(`/api/team/${h.team}/account`, { method: 'POST', body: JSON.stringify({ account: b.dataset.switch, resume: true, confirmed: true }) });
      closeSheet(true); toast(`${h.team_name} now runs on ${j.account}${j.job ? ' — held tasks resumed' : ''}`, 5000); speak(`${h.team_name} moved to ${j.account}.`); }
    catch (e) { toast(e.message, 6000); }
  });
  $('#newAcc').onclick = () => loginSheet(h);
  $('#waitBtn').onclick = async () => {
    S.dismissed[h.team + h.resets_at] = 1;
    try { await api(`/api/team/${h.team}/wait`, { method: 'POST', body: '{}' });
      toast(`${h.team_name} will resume by itself after ${whenTs(h.resets_at)} — you'll get a notification.`, 6000);
      speak(`OK. ${h.team_name} will resume automatically after the reset.`); } catch (e) { toast(e.message, 5000); }
    closeSheet(true);
  };
}
function loginSheet(h) {
  const sh = $('#sheet');
  sh.innerHTML = `<h1 style="font-size:19px">Sign in a Claude account</h1>
    <p class="muted">Use a Claude subscription (Pro/Max/Team). VCCPM keeps it as a separate profile on the Mac; your other logins are not touched.</p>
    <input id="accName" class="big" style="font-size:16px;letter-spacing:0;text-align:left" placeholder="Short name, e.g. personal2" maxlength="30" autocapitalize="none">
    <input id="accEmail" class="big" style="font-size:16px;letter-spacing:0;text-align:left;margin-top:10px" placeholder="Email for that account (optional, pre-fills sign-in)" autocapitalize="none" inputmode="email">
    <div class="btns"><button class="primary" id="startLogin" style="flex:1">Continue</button><button id="cancelLogin">Cancel</button></div>`;
  sh.hidden = false;
  $('#cancelLogin').onclick = () => closeSheet();
  $('#startLogin').onclick = async () => {
    try {
      let L = await api('/api/accounts/login', { method: 'POST', body: JSON.stringify({ name: $('#accName').value.trim(), email: $('#accEmail').value.trim(), confirmed: true }) });
      sh.innerHTML = `<h1 style="font-size:19px">Signing in ${esc(L.account)}…</h1><p class="muted" id="lmsg">Preparing the sign-in link…</p><div id="lbody"></div>`;
      for (let i = 0; i < 40 && !L.url && L.status !== 'error'; i++) { await new Promise(r => setTimeout(r, 750)); L = await api('/api/accounts/login/' + L.id); }
      if (!L.url) throw new Error('Could not start sign-in: ' + (L.message || L.status));
      $('#lmsg').textContent = '1) Open the sign-in page and sign in with that account. 2) Copy the code it shows. 3) Paste it here.';
      $('#lbody').innerHTML = `<a class="btn primary" href="${esc(L.url)}" target="_blank" rel="noopener" style="display:block;text-align:center;text-decoration:none;margin:8px 0">Open Claude sign-in</a>
        <input id="lcode" class="big" style="font-size:16px;letter-spacing:0;text-align:left" placeholder="Paste the code here" autocapitalize="none" autocomplete="off">
        <div class="btns"><button class="primary" id="lsend" style="flex:1">Finish sign-in</button><button id="lcancel">Cancel</button></div>`;
      $('#lcancel').onclick = () => closeSheet();
      $('#lsend').onclick = async () => {
        try {
          L = await api(`/api/accounts/login/${L.id}/code`, { method: 'POST', body: JSON.stringify({ code: $('#lcode').value }) });
          $('#lbody').innerHTML = '<p>Verifying…</p>';
          for (let i = 0; i < 40 && !['done', 'error', 'expired'].includes(L.status); i++) { await new Promise(r => setTimeout(r, 1000)); L = await api('/api/accounts/login/' + L.id); }
          if (L.status === 'wrong_account') throw new Error(`That was a different Claude account — ${L.account} was signed back out. Sign in with the expected email.`);
          if (L.status !== 'done') throw new Error(`Sign-in ${L.status}${L.message ? ': ' + L.message : ''}`);
          toast(`${L.account} is signed in`, 4000); speak(`${L.account} is signed in.`);
          if (h) { closeSheet(true); S.dismissed = {}; const j = await api('/api/inbox'); maybeHoldPopup(j.holds); } else { closeSheet(true); route(); }
        } catch (e) { toast(e.message, 7000); }
      };
    } catch (e) { toast(e.message, 6000); }
  };
}
async function accountsCard() {
  const el = $('#accounts'); if (!el) return;
  try {
    const j = await api('/api/accounts');
    el.innerHTML = j.accounts.map(a => `<div class="opt" style="display:block"><b>${esc(a.label || a.name)}</b> <span class="muted">(${esc(a.name)})</span><br>
      <small class="muted">${a.identity_ok ? `signed in · 5-hour ${pct(a.five_hour)} · weekly ${pct(a.weekly)}` : a.signed_in_as ? `⚠️ signed in as ${esc(a.signed_in_as)}, expected ${esc(a.expected)}` : 'not signed in'}${a.teams.length ? ' · teams: ' + a.teams.map(esc).join(', ') : ''}</small>
      ${a.identity_ok ? '' : `<br><button data-relogin="${esc(a.name)}" data-email="${esc(a.expected || '')}" style="margin-top:6px">Sign in ${esc(a.name)}</button>`}</div>`).join('')
      + `<h2>Account per team</h2>` + j.teams.map(t => `<label class="opt" style="display:block"><span>${esc(t.name)}${t.account !== t.home_account ? ` <span class="badge k-high">switched from ${esc(t.home_account)}</span>` : ''}</span>
        <select data-team="${esc(t.key)}" class="big" style="font-size:15px;letter-spacing:0;text-align:left;margin-top:6px">
        ${j.accounts.map(a => `<option value="${esc(a.name)}" ${a.name === t.account ? 'selected' : ''} ${a.logged_in ? '' : 'disabled'}>${esc(a.label || a.name)}${a.name === t.home_account ? ' (home)' : ''}</option>`).join('')}</select></label>`).join('')
      + `<div class="btns"><button id="addAcc" style="flex:1">+ Sign in another account</button></div>`;
    el.querySelectorAll('[data-team]').forEach(sel => sel.onchange = async () => {
      if (!confirm(`Run ${sel.dataset.team} on ${sel.value}? Its work will bill to that subscription.`)) { accountsCard(); return; }
      try { const r = await api(`/api/team/${sel.dataset.team}/account`, { method: 'POST', body: JSON.stringify({ account: sel.value, resume: true, confirmed: true }) });
        toast(`${sel.dataset.team} now runs on ${r.account}${r.job ? ' — held tasks resumed' : ''}`); accountsCard(); } catch (e) { toast(e.message, 5000); accountsCard(); }
    });
    $('#addAcc').onclick = () => loginSheet(null);
    el.querySelectorAll('[data-relogin]').forEach(b => b.onclick = () => { loginSheet(null); $('#accName').value = b.dataset.relogin; $('#accEmail').value = b.dataset.email; });
  } catch (e) { el.textContent = e.message; }
}

/* ── backlog: every pending task + add new ones ────────────────────── */
async function backlogView(team) {
  const j = await api('/api/backlog');
  if (!location.hash.startsWith('#/backlog')) return;
  const cur = j.teams.find(t => t.key === team) || j.teams[0];
  const ST = { pending: '', planned: 'planned', maiden: 'maiden', retired_hurt: 'retired' };
  view.innerHTML = `<h1>Backlog</h1>
    <div class="chips">${j.teams.map(t => `<a class="badge ${t.key === cur.key ? 'k-proposal' : ''}" style="text-decoration:none;padding:6px 12px" href="#/backlog/${esc(t.key)}">${esc(t.name)} · ${t.tasks.length}</a>`).join('')}</div>
    <div class="btns" style="margin-top:4px"><button class="primary" id="addBtn" style="flex:1">+ Add task</button><button id="planBtn" style="flex:1">Captain: plan next 2</button></div>
    <p class="muted">Tick tasks to have the captain brief exactly those; each still waits for your Start.</p>
    ${(cur.done || []).length ? `<details class="card"><summary>Recently completed · ${cur.done.length}</summary>${cur.done.map(x =>
      `<a style="display:block;padding:8px 0;color:inherit;border-bottom:1px solid var(--line)" href="#/task/${encodeURIComponent(x.id)}">✓ ${esc(x.id)} · ${esc(x.title)}<br><small class="muted">${esc(x.repo)} · ${esc((x.updated || '').slice(0, 16).replace('T', ' '))}</small></a>`).join('')}</details>` : ''}
    ${['P0', 'P1', 'P2'].map(pr => { const rows = cur.tasks.filter(x => x.priority === pr); return rows.length ? `<h2>${pr} · ${rows.length}</h2>` + rows.map(x => `
      <label class="card opt" style="padding:12px;border-bottom:1px solid var(--line)"><input type="checkbox" data-pick="${esc(x.id)}" ${x.status === 'planned' ? 'disabled' : ''}>
      <span><span class="muted" style="font-size:12px">${esc(x.id)} · ${esc(x.repo)}${x.subrepo ? '/' + esc(x.subrepo) : ''}${ST[x.status] ? ' · ' + ST[x.status] : ''}${x.owner && x.owner !== '—' ? ' · ' + esc(x.owner) : ''}</span><br>${esc(x.title)}
      ${x.owner === 'on hold' ? `<br><button data-release="${esc(x.id)}" style="margin-top:6px;min-height:36px;padding:6px 12px">Release</button>` : ''}</span></label>`).join('') : ''; }).join('')}`;
  view.querySelectorAll('[data-release]').forEach(b => b.onclick = async ev => { ev.preventDefault();
    try { await api(`/api/task/${b.dataset.release}/action`, { method: 'POST', body: JSON.stringify({ action: 'release', confirmed: true }) });
      toast('Released — captains may pick it again'); setTimeout(() => backlogView(cur.key), 600); } catch (e) { toast(e.message); } });
  const picked = () => [...document.querySelectorAll('[data-pick]:checked')].map(i => i.dataset.pick);
  const syncPlan = () => { const n = picked().length; $('#planBtn').textContent = n ? `Captain: brief ${n} selected` : 'Captain: plan next 2'; };
  document.querySelectorAll('[data-pick]').forEach(i => i.onchange = syncPlan);
  $('#planBtn').onclick = async () => {
    const ids = picked();
    try { await api(`/api/team/${cur.key}/plan`, { method: 'POST', body: JSON.stringify({ tasks: ids }) });
      toast('Captain is setting the field — the picks will appear in your Inbox to Start.', 5000); speak('The captain is planning. I will let you know when the team sheet is ready.'); }
    catch (e) { toast(e.message, 5000); }
  };
  $('#addBtn').onclick = () => addTaskSheet(cur);
}
function addTaskSheet(team) {
  const sh = $('#sheet');
  sh.innerHTML = `<h1 style="font-size:19px">Add a task · ${esc(team.name)}</h1>
    <input id="tTitle" class="big" style="font-size:16px;letter-spacing:0;text-align:left" placeholder="Short imperative title, e.g. Add rate limiting to /login" maxlength="200">
    <label class="muted" style="display:block;margin-top:10px">Repo</label>
    <select id="tRepo" class="big" style="font-size:16px;letter-spacing:0;text-align:left">${team.repos.map(r => `<option value="${esc(r.key)}" ${r.primary ? 'selected' : ''}>${esc(r.key)}${r.linked ? ' (only when another task needs it)' : r.confirm_first ? ' (confirm-first)' : ''}${r.mode === 'umbrella' ? ' (umbrella)' : ''}</option>`).join('')}</select>
    <input id="tFor" class="big" style="font-size:16px;letter-spacing:0;text-align:left;margin-top:10px" placeholder="Needed for task ID (e.g. FO-d5c934)" hidden>
    <input id="tSub" class="big" style="font-size:16px;letter-spacing:0;text-align:left;margin-top:10px" placeholder="Sub-repo (umbrella only, e.g. identity-service)" hidden>
    <label class="muted" style="display:block;margin-top:10px">Priority</label>
    <div class="chips">${['P0', 'P1', 'P2'].map(pr => `<label class="badge" style="padding:8px 14px"><input type="radio" name="tPri" value="${pr}" ${pr === 'P1' ? 'checked' : ''}> ${pr}</label>`).join('')}</div>
    <textarea id="tNote" class="big" rows="3" style="font-size:15px;letter-spacing:0;text-align:left" placeholder="Notes for the captain: context, files, acceptance criteria (optional)"></textarea>
    <div class="btns"><button class="primary" id="tSave" style="flex:1">Add to backlog</button><button id="tCancel">Cancel</button></div>
    ${SR ? '<button id="tVoice" style="width:100%;margin-top:8px">🎙 Dictate the title</button>' : ''}`;
  sh.hidden = false;
  const repoSel = $('#tRepo');
  const sub = () => { const r = team.repos.find(x => x.key === repoSel.value); $('#tSub').hidden = !(r && r.mode === 'umbrella'); $('#tFor').hidden = !(r && r.linked); };
  repoSel.onchange = sub; sub();
  $('#tCancel').onclick = () => closeSheet();
  if ($('#tVoice')) $('#tVoice').onclick = async () => { try { const alts = await listen(); if (alts[0]) $('#tTitle').value = alts[0].charAt(0).toUpperCase() + alts[0].slice(1); } catch (e) { toast(e.message); } };
  $('#tSave').onclick = async () => {
    const body = { team: team.key, title: $('#tTitle').value.trim(), repo: repoSel.value, subrepo: $('#tSub').value.trim(),
      priority: (document.querySelector('[name=tPri]:checked') || {}).value || 'P1', note: $('#tNote').value.trim(), for_task: $('#tFor').value.trim(), confirmed: true };
    try { const j = await api('/api/task/add', { method: 'POST', body: JSON.stringify(body) }); closeSheet(true);
      toast(`Added ${j.id} to ${j.repo}/TODO.md`); speak('Added to the backlog.'); backlogView(team.key); }
    catch (e) { toast(e.message, 5000); }
  };
}

/* ── live dashboard ────────────────────────────────────────────────── */
const ROLE = { captain: '🧢 Captain setting the field', cover: '🏏 Cover batting', slip: '🏏 Slip batting', wicketkeeper: '🧤 Keeper batting',
  deep: '🏏 Deep batting', gully: '🏏 Gully batting', shortleg: '🪖 Short Leg reviewing', proposal: '📝 Writing proposal',
  squareleg: '📐 Square Leg reviewing', coach: '🧑‍🏫 Coach learning', scout: '🔭 Captain scouting',
  umpire3: '📺 Third Umpire', analyst: '📊 Analyst writing', referee: '🧑‍⚖️ Referee reporting', ping: '· ping', probe: '· usage probe' };
const STATUS = { in_progress: 'batting', ready: 'ready', needs_fix: 'needs fix', checks_held: 'checks paused', blocked_security: 'PR blocked', blocked: 'wicket',
  proposed: 'proposal', confirmed: 'confirmed', maiden: 'maiden', retired_hurt: 'retired hurt', committed: 'committed', pending: 'pending' };
function ago(ts) { const s = Math.max(0, (Date.now() - Date.parse(ts)) / 1000); return s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${Math.round(s / 60)}m` : `${Math.floor(s / 3600)}h ${Math.round(s % 3600 / 60)}m`; }
function hhmm(ts) { return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }); }
async function liveView() {
  const j = await api('/api/live');
  if (!location.hash.startsWith('#/live')) return;
  const use = acc => (j.usage || []).filter(u => u.account === acc);
  const meter = u => { const p = Math.round((u.utilization || 0) * 100); const c = p >= 90 ? 'var(--bad)' : p >= 80 ? 'var(--warn)' : 'var(--good)';
    return `<div class="muted" style="font-size:12px;margin-top:6px">${u.window === 'five_hour' ? '5-hour' : 'weekly'} ${p}%</div><div class="meter"><div style="width:${Math.min(p, 100)}%;background:${c}"></div></div>`; };
  const active = j.teams.reduce((n, t) => n + t.sessions.filter(s => !['ping', 'probe'].includes(s.role)).length, 0);
  view.innerHTML = `<h1>${active ? '<span class="dot"></span>' : ''}Live — ${active} on the field</h1>
    ${j.teams.map(t => {
      const sess = t.sessions.filter(s => !['ping', 'probe'].includes(s.role));
      const c = t.counts;
      return `<div class="card"><div class="teamhead"><b>${esc(t.name)}</b><span class="muted">${esc(t.account)}</span></div>
        <div class="chips">${[['in_progress', 'batting'], ['ready', 'ready'], ['proposed', 'proposals'], ['needs_fix', 'needs fix'], ['blocked_security', 'PR blocked'],
          ['blocked', 'wickets'], ['maiden', 'maidens'], ['pending', 'pending'], ['done', 'done']].filter(([k]) => c[k]).map(([k, l]) =>
          `<span class="badge ${k === 'blocked_security' ? 'k-critical' : k === 'ready' ? 'k-ready' : k === 'in_progress' ? 'k-proposal' : ''}">${c[k]} ${l}</span>`).join('')}</div>
        ${sess.length ? sess.map(s => `<div class="sess ${esc(s.role)}"><b>${esc(ROLE[s.role] || s.role)}</b>${s.task ? ` · ${esc(s.task)}` : ''} · ${ago(s.started)}${s.account ? ` · <span class="badge">on ${esc(s.account)}</span>` : ''}
          ${s.title ? `<div>${esc(s.title)}</div>` : ''}<div class="last">${s.balls} balls${s.last ? ' · last: ' + esc(s.last) : ''} (${ago(s.last_ts)} ago)</div></div>`).join('')
          : ((t.between || []).length ? '' : '<p class="muted">Nobody on the field.</p>')}
        ${(t.between || []).map(x => `<div class="sess ${x.stuck ? 'stuck' : 'waiting'}"><b>${esc(x.what)}</b> · <a href="#/task/${encodeURIComponent(x.task)}" style="color:inherit">${esc(x.task)}</a> · ${ago(x.since)}
          <div>${esc(x.title)}</div>${x.stuck ? `<div class="last">⚠ ${esc(x.hint)}</div>` : ''}</div>`).join('')}
        ${t.recent.filter(r => r.status !== 'in_progress').length ? `<details><summary class="muted">Recent results</summary>${t.recent.filter(r => r.status !== 'in_progress').map(r =>
          `<a class="muted" style="display:block;padding:4px 0;color:inherit" href="#/task/${encodeURIComponent(r.id)}">${esc(STATUS[r.status] || r.status)} · ${esc(r.id)} · ${esc(r.title)}</a>`).join('')}</details>` : ''}
        ${use(t.account).map(meter).join('')}
      </div>`; }).join('')}
    <h2>Ball by ball</h2>
    <div class="card feed">${j.feed.map(e => `<div><span class="t">${hhmm(e.ts)}</span><b>${esc(e.team || '')}</b> ${esc(e.task || '')} · ${esc(e.role)} · ${esc(e.kind.replace('_', ' '))}${e.detail ? ' — ' + esc(e.detail) : ''}</div>`).join('') || '<div class="muted">Quiet so far.</div>'}</div>
    <p class="muted">Updates every 5 seconds · ${hhmm(j.at)}</p>`;
}
setInterval(() => { if (S.token && location.hash.startsWith('#/score') && document.visibilityState === 'visible' && $('#sheet').hidden) scoreView().catch(() => {}); }, 30000);
setInterval(() => { if (S.token && location.hash.startsWith('#/live') && document.visibilityState === 'visible' && !S.pending) liveView().catch(() => {}); }, 5000);

function b64u(s) { const p = '='.repeat((4 - s.length % 4) % 4); const b = atob((s + p).replace(/-/g, '+').replace(/_/g, '/')); return Uint8Array.from([...b].map(c => c.charCodeAt(0))); }

function settingsView() {
  const pushOk = 'serviceWorker' in navigator && 'PushManager' in window;
  view.innerHTML = `<h1>Settings</h1>
    <div class="card"><b>Notifications</b>
      <p class="muted">${pushOk ? 'Get an alert whenever a team needs you.' : IOS && !STANDALONE ? 'On iPhone, add Dugout to your Home Screen (Share → Add to Home Screen) and open it from there to enable notifications.' : 'This browser does not support push notifications.'}</p>
      <div class="btns"><button class="primary" id="pushOn" ${pushOk ? '' : 'disabled'}>Enable notifications</button><button id="pushTest" ${pushOk ? '' : 'disabled'}>Send a test</button></div></div>
    <div class="card"><b>Voice</b>
      <label class="opt"><input type="checkbox" id="voiceOn" ${S.voice ? 'checked' : ''}><span>Read requests aloud<small>Spoken summary when you open a task from a notification</small></span></label>
      <p class="muted">Voice commands: ${SR ? 'available — tap the mic and say approve, confirm, reject, DRS, details, next or score.' : 'not supported in this browser; use the buttons.'}</p>
      <div class="btns"><button id="voiceTest">🔊 Test voice</button></div></div>
    <div class="card"><b>Claude accounts</b><div id="accounts" class="muted">Loading…</div></div>
    <div class="card"><b>This device</b><p class="muted" id="me">…</p><p class="muted">Dugout version ${esc(VERSION)}</p><div class="btns"><button class="danger" id="unpair">Unpair</button></div></div>`;
  accountsCard();
  api('/api/me').then(m => $('#me').textContent = `Paired as “${m.device}” since ${m.since.slice(0, 10)}`).catch(() => {});
  $('#voiceOn').onchange = e => { S.voice = e.target.checked; store('voice', S.voice ? 'on' : 'off'); };
  $('#voiceTest').onclick = () => { const was = S.voice; S.voice = true; speak('Dugout voice is working. Howzat!').then(() => S.voice = was); };
  $('#pushOn').onclick = async () => {
    try {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') throw new Error('Notifications were not allowed');
      const reg = await navigator.serviceWorker.ready;
      const { key } = await api('/api/push/key');
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64u(key) });
      await api('/api/push/subscribe', { method: 'POST', body: JSON.stringify({ subscription: sub.toJSON() }) });
      toast('Notifications enabled');
    } catch (e) { toast(e.message, 6000); }
  };
  $('#pushTest').onclick = async () => { try { const j = await api('/api/push/test', { method: 'POST', body: '{}' }); toast(j.sent ? 'Test sent' : 'No subscription yet — enable notifications first'); } catch (e) { toast(e.message); } };
  $('#unpair').onclick = async () => { if (!confirm('Unpair this phone?')) return; try { await api('/api/unpair', { method: 'POST', body: '{}' }); } catch (_) {} S.token = null; store('tok', null); route(); };
}

$('#mic').onclick = micPressed;
window.addEventListener('hashchange', route);
if ('serviceWorker' in navigator) {
  // pick up new Dugout versions automatically: check on launch and whenever the app comes back to the foreground
  let reloaded = false;
  navigator.serviceWorker.addEventListener('controllerchange', () => { if (!reloaded) { reloaded = true; location.reload(); } });
  navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' }).then(reg => {
    reg.update();
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') reg.update(); });
  }).catch(() => {});
}
const VERSION = (document.querySelector('script[src*="app.js"]').src.split('v=')[1] || 'dev');
setInterval(() => { if (S.token && !S.cur && location.hash.startsWith('#/inbox') && document.visibilityState === 'visible') inboxView().catch(() => {}); }, 30000);
route();
