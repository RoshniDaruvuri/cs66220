/* Longer-range advice on top of the planner: semester-by-semester pathways to finishing the audit.
   The server does the planning (buzzplan/pathway.py); app.js passes in the hooks used here. */
(() => {
'use strict';

async function post(path, body) {
  const res = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  if (!(res.headers.get('content-type') || '').includes('application/json')) throw Error('no-server');
  const data = await res.json();
  if (!res.ok) throw Error(data.error || 'Request failed.');
  return data;
}
const problem = (app, e) => `<div class="dialog-note error-text">${e.message === 'no-server' || e instanceof TypeError ? 'This needs the BuzzPlan server. Start it with <code>./run.sh</code>, then open <code>http://127.0.0.1:8000</code>.' : app.esc(e.message)}</div>`;

function mount(app) {
  const {esc, state, dialog} = app, $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
  let summers = false;

  /* ---- pathways ---- */
  async function openPathways() {
    if (!state.audit) return app.openImport();
    dialog('Your path to the finish', 'Planning each semester from your audit.', '<p class="check-source">Checking prerequisites and when each course has been taught…</p>');
    try {
      await app.ensureSnapshot();
      const r = await post('/api/pathways', {...app.studentBody(), target_credits: state.prefs.targetCredits || 15, interests: app.planInterests(),
        graduation_term: state.profile.graduation || null, summers});
      show(r, 0);
    } catch (e) { dialog('Couldn’t plan ahead', 'Nothing in your plan was changed.', problem(app, e)); }
  }
  const offering = c => c.offering.confidence === 'listed' ? '' : `<span class="path-odds ${esc(c.offering.confidence)}" title="${esc(c.offering.text)}">${esc({high: 'likely offered', medium: 'probably offered', low: 'may not be offered', unknown: 'no offering record'}[c.offering.confidence] || c.offering.confidence)}</span>`;
  const why = c => c.kind === 'prerequisite' ? `Prerequisite for ${c.prerequisite_for.join(', ')}` : c.requirement ? `Fills ${c.requirement}` : c.reason;
  function show(r, k) {
    const p = r.pathways[k];
    const controls = `<label class="path-summers"><input type="checkbox" id="path-summers" ${summers ? 'checked' : ''}> Include summers</label>`;
    if (!p) {
      dialog('Your path to the finish', r.message || 'No pathway could be planned.', controls);
      return wire(r);
    }
    const tabs = r.pathways.length > 1 ? `<div class="combo-tabs" role="tablist">${r.pathways.map((x, j) => `<button role="tab" aria-selected="${j === k}" class="combo-tab ${j === k ? 'on' : ''}" data-path="${j}"><strong>${esc(x.title)}</strong><span>${x.semesters} terms · done ${esc(x.finish_label)}</span></button>`).join('')}</div>` : '';
    const terms = p.terms.map(t => `<section class="path-term"><h3>${esc(t.label)} <span>${t.credits} credits · ${t.timetable === 'published' ? 'real timetable' : 'estimate'}</span></h3>${t.courses.map(c => `<div class="path-course"><strong>${esc(c.course)}</strong> ${esc(c.title)} ${offering(c)}<small>${esc(why(c))}${c.repeat ? ' · retake for a higher grade' : ''}</small>${c.notes.map(n => `<small>${esc(n)}</small>`).join('')}</div>`).join('')}</section>`).join('');
    const list = (title, items) => items.length ? `<h3 class="audit-h">${title}</h3>${items.map(x => `<p class="audit-note">${x}</p>`).join('')}` : '';
    const goal = state.profile.graduation && p.meets_graduation_term !== null ? `<p class="${p.meets_graduation_term ? 'oscar-ok' : 'req-warn'}">${p.meets_graduation_term ? '✓ Finishes by' : '⚠ Finishes after'} your goal of ${esc(state.profile.graduation)}.</p>` : '';
    dialog('Your path to the finish', `${p.total_credits} credits over ${p.semesters} terms · finishes ${esc(p.finish_label)}`,
      `${tabs}<p class="combo-summary">${esc(p.tradeoff)}</p>${goal}${r.message ? `<p class="req-warn">⚠ ${esc(r.message)}</p>` : ''}<div class="dialog-note" style="margin-top:0">${esc(r.estimate_note)} This covers what your audit still lists, not total graduation credits. Confirm it with your advisor.</div>${controls}${terms}${p.first_term_note ? `<p class="audit-note">${esc(p.first_term_note)}</p>` : ''}${list('Couldn’t be planned', p.unplanned.map(u => `<strong>${esc(u.requirement)}</strong>: ${esc(u.reason)}`))}${list('Watch out for', p.risks.filter(x => !/^Finishes after your goal/.test(x.text)).map(x => esc(x.text)))}<p class="audit-omitted">${[...p.assumptions, 'Not checked: ' + r.not_checked.join(', ') + '.'].map(esc).join(' ')}</p>`);
    wire(r);
  }
  function wire(r) {
    $$('[data-path]').forEach(b => b.onclick = () => show(r, +b.dataset.path));
    $('#path-summers').onchange = e => { summers = e.target.checked; openPathways(); };
  }

  /* ---- threads ---- */
  let goalText = '';
  function openThreads() {
    const i = app.interests(), picked = [...i.goals, ...i.subjects];
    dialog('Which threads fit you?', 'Compare your goals with Georgia Tech’s official CS threads.', `<label class="field-label" for="thread-goal" style="margin-top:0">What do you want to do?</label><textarea id="thread-goal" class="text-area" style="min-height:64px" maxlength="400" placeholder="e.g. low-level systems engineering at a chip company">${esc(goalText)}</textarea>${picked.length ? `<p class="audit-omitted" style="margin:0!important">Also using your interests: ${esc(picked.join(', '))}.</p>` : ''}<div class="dialog-actions"><button class="primary-button" id="thread-go">Compare threads</button></div><div id="thread-result" role="status" aria-live="polite"></div>`);
    $('#thread-go').onclick = compare;
  }
  async function compare() {
    const out = $('#thread-result'), button = $('#thread-go');
    goalText = $('#thread-goal').value.trim();
    button.disabled = true;
    out.innerHTML = '<p class="check-source">Reading thread and course descriptions… This can take several seconds with an AI model.</p>';
    try {
      const {completed, in_progress} = app.studentBody();
      const r = await post('/api/threads', {goal_text: goalText, interests: app.planInterests(), completed, in_progress});
      const pair = r.suggested_pair;
      out.innerHTML = `${r.message ? `<p class="req-warn">${esc(r.message)}</p>` : ''}${pair ? `<h3 class="audit-h">A pair to consider</h3><div class="req-card"><strong>${pair.names.map(esc).join(' + ')}</strong><p>${esc(pair.why)}</p>${pair.differences.concat(pair.notes).map(n => `<p class="audit-note">${esc(n)}</p>`).join('')}<p><a href="${esc(pair.url)}" target="_blank" rel="noopener">Official requirements ↗</a></p></div>` : ''}<h3 class="audit-h">Closest threads</h3>${r.threads.map(thread).join('')}<p class="audit-omitted">${r.source === 'rules' ? 'Matched by keywords, no AI model.' : 'Explained by ' + esc(r.source) + '; threads, courses and progress checked by code.'} ${esc(r.disclaimer)}</p>`;
    } catch (e) { out.innerHTML = problem(app, e); }
    button.disabled = false;
  }
  const thread = t => `<div class="req-card"><strong>${esc(t.name)}</strong><span class="req-block">${t.progress.completed + t.progress.in_progress} of ${t.progress.total} thread courses done or in progress</span><p>${esc(t.why)}</p>${t.courses.map(c => `<p><span class="req-course">${esc(c.course)}</span> ${esc(c.title)}${c.offered ? '' : ' <em class="req-tag off">not offered next term</em>'}${c.concept ? `<br><small>“${esc(c.concept)}”</small>` : ''}</p>`).join('')}<details class="thread-more"><summary>What’s left</summary>${t.progress.groups.filter(g => g.left).map(g => `<p>${g.left} of: ${g.options.map(o => esc(o.course)).join(', ')} <small>(${esc(g.name)})</small></p>`).join('') || '<p>Nothing left in this thread.</p>'}</details></div>`;

  /* ---- course overview, shown inside the course dialog ---- */
  async function showOverview(code, out) {
    out.innerHTML = '<p class="check-source">Reading the catalog description…</p>';
    try {
      const r = await post('/api/overview', {course: code});
      out.innerHTML = `<div class="overview">${r.summary ? `<p class="combo-summary">${esc(r.summary)}</p>` : ''}${r.sections.filter(s => s.text || s.items.length).map(s => `<h3 class="audit-h">${esc(s.title)}</h3>${s.text ? `<p>${esc(s.text)}</p>` : ''}${s.items.length ? `<ul>${s.items.map(x => `<li>${esc(x.text)}</li>`).join('')}</ul>` : ''}${s.note ? `<p class="audit-omitted" style="margin-top:2px!important">${esc(s.note)}</p>` : ''}`).join('')}<h3 class="audit-h">When it’s taught</h3><p>${esc(r.past_offerings)}, going by past terms.</p><p class="audit-omitted">${esc(r.label)}</p></div>`;
    } catch (e) { out.innerHTML = problem(app, e); }
  }
  return {openPathways, openThreads, showOverview};
}
window.BuzzPlanAdvisor = {mount};
})();
