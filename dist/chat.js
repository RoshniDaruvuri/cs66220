/* Chat panel. The server (buzzplan/chat.py) turns a message into a reply and vetted actions; this file applies the
   actions with the normal scheduler and reports what really happened. app.js calls mount() with the hooks it needs. */
(() => {
'use strict';
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'], SHORT = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'];
const P = window.BuzzPlanner;
const clock = m => `${Math.floor(m / 60) % 12 || 12}${m % 60 ? ':' + String(m % 60).padStart(2, '0') : ''} ${m < 720 ? 'AM' : 'PM'}`;
const times = s => s.meetings.map(m => `${m.days.map(d => SHORT[d]).join('/')} ${clock(m.start)}`).join(', ') || 'no set time';
const sameTimes = (a, b) => times(a) === times(b);
const idOf = code => code.replace(/[^A-Za-z0-9]/g, '').toUpperCase();
const ok = text => ({ok: true, text}), no = text => ({ok: false, text});

/* ---- actions: each returns {ok, text} and changes nothing unless it works ---- */
function actionsFor(app) {
  const {state} = app;
  const hours = () => `${clock(state.prefs.earliest)}–${clock(state.prefs.latest)}${state.prefs.freeDay >= 0 ? ', ' + DAYS[state.prefs.freeDay] + ' free' : ''}`;
  const within = a => s => s.meetings.every(m => (a.earliest == null || m.start >= a.earliest) && (a.latest == null || m.end <= a.latest) && !m.days.includes(a.avoid_day));
  const asked = a => a.earliest != null || a.latest != null || a.avoid_day != null ? ' at the times you asked for' : '';
  const named = code => { const c = app.course(idOf(code)); return c?.title ? `${code} (${c.title})` : code; };
  /* Said by code, not the LLM: does the new course count toward the degree? */
  const counts = id => { if (!state.audit) return ''; const names = app.fills(id); return names.length ? ` It fills ${names.join(', ')}.` : ' It doesn’t count toward any remaining requirement on your audit.'; };
  const section = id => state.sections.find(s => s.courseId === id);

  /* Put one course in an acceptable section. Keeps every other class where it is if possible, else reschedules them. */
  function place(ids, id, accept) {
    const others = state.sections.filter(s => s.courseId !== id && ids.includes(s.courseId));
    const kept = P.placeCourse(others, id, state.prefs, accept);
    const plans = P.generate(ids, {...state.prefs, allow: {[id]: accept}});
    if (kept) return [{sections: kept}, ...plans.filter(p => p.sections.some(s => !kept.includes(s)))].slice(0, 5);
    return plans;
  }
  function show(ids, plans) {
    const before = state.sections;
    const order = s => ids.indexOf(s.courseId);
    plans = plans.map(p => ({...p, sections: [...p.sections].sort((a, b) => order(a) - order(b))}));
    app.show(ids, plans);
    return before;
  }
  const movedText = (before, except = []) => {
    const moved = state.sections.filter(s => !except.includes(s.courseId)).map(s => [before.find(b => b.courseId === s.courseId), s])
      .filter(([a, b]) => a && !sameTimes(a, b)).map(([a, b]) => `${b.code} moved from ${times(a)} to ${times(b)}`);
    return moved.length ? ' ' + moved.join('. ') + '.' : '';
  };
  const creditsOf = ids => ids.reduce((n, id) => n + (section(id)?.credits ?? app.course(id)?.credits ?? 0), 0);

  function addable(id, code, ids) {
    const c = app.course(id);
    if (!c) return state.mode === 'sample' ? `${code} isn’t in the demo data. Load the Spring 2027 timetable under Data & sources first.` : `${code} isn’t in the timetable.`;
    if (!c.sections.length) return `${code} has no section BuzzPlan can schedule.`;
    if (ids.length >= 8) return 'A plan can have at most 8 courses.';
    const limit = app.creditLimit(), total = creditsOf(ids) + c.credits;
    return total > limit ? `Adding ${code} would make ${total} credits, over your limit of ${limit}.` : null;
  }

  return {
    move_course(a) {
      const id = idOf(a.course), now = section(id);
      if (!now) return no(`${a.course} isn’t on your calendar.`);
      const meets = within(a);
      if (asked(a) && meets(now)) return ok(`${a.course} already fits: ${times(now)}.`);
      const plans = place(state.selected, id, s => meets(s) && !sameTimes(s, now));
      if (!plans.length) {
        if (app.course(id).sections.every(s => sameTimes(s, now))) return no(`${a.course} is only offered ${times(now)}, so it can’t move. You could replace it with another course.`);
        const any = app.course(id).sections.some(s => meets(s) && !sameTimes(s, now));
        return no(any ? `${a.course} has other sections, but none fits with your other classes and your hours (${hours()}). It stays at ${times(now)}.`
          : `${a.course} has no other section like that. It stays at ${times(now)}.`);
      }
      const before = show(state.selected, plans);
      return ok(`${a.course} moved from ${times(now)} to ${times(section(id))}.${movedText(before, [id])}`);
    },
    add_course(a) {
      const id = idOf(a.course), ids = state.selected;
      if (ids.includes(id)) return no(`${a.course} is already in your plan.`);
      const problem = addable(id, a.course, ids);
      if (problem) return no(problem);
      const plans = place([...ids, id], id, within(a));
      if (!plans.length) return no(`${named(a.course)} doesn’t fit${asked(a)} with your other classes and your hours (${hours()}).`);
      const before = show([...ids, id], plans);
      return ok(`Added ${named(a.course)}, ${times(section(id))}.${counts(id)}${movedText(before, [id])}`);
    },
    remove_course(a) {
      const id = idOf(a.course);
      if (!state.selected.includes(id)) return no(`${a.course} isn’t in your plan.`);
      const ids = state.selected.filter(x => x !== id), rest = state.sections.filter(s => s.courseId !== id);
      show(ids, ids.length ? [{sections: rest}] : []);
      return ok(`Removed ${a.course}. You have ${creditsOf(ids)} credits.`);
    },
    replace_course(a) {
      const out = idOf(a.course), id = idOf(a.with_course), ids = state.selected.filter(x => x !== out);
      if (!state.selected.includes(out)) return no(`${a.course} isn’t in your plan.`);
      if (ids.includes(id)) return no(`${a.with_course} is already in your plan.`);
      const problem = addable(id, a.with_course, ids);
      if (problem) return no(problem + ` ${a.course} stays.`);
      const plans = place([...ids, id], id, within(a));
      if (!plans.length) return no(`${named(a.with_course)} doesn’t fit${asked(a)} with your other classes and your hours (${hours()}). ${a.course} stays.`);
      const before = show([...ids, id], plans);
      return ok(`Replaced ${a.course} with ${named(a.with_course)}, ${times(section(id))}.${counts(id)}${movedText(before, [id])}`);
    },
    set_preferences(a) {
      const next = {...state.prefs}, said = [];
      if (a.earliest != null) { next.earliest = a.earliest; said.push(`no classes before ${clock(a.earliest)}`); }
      if (a.latest != null) { next.latest = a.latest; said.push(`done by ${clock(a.latest)}`); }
      if (a.free_day != null) { next.freeDay = a.free_day; said.push(a.free_day < 0 ? 'any weekday is fine' : `${DAYS[a.free_day]} free`); }
      if (a.pace) { next.gapWeight = a.pace; said.push(`${a.pace} pace`); }
      const what = said.join(', ');
      if (next.earliest >= next.latest) return no(`Those hours don’t leave any time for class (${what}).`);
      const check = P.analyze(state.sections, next);
      if (state.sections.length && !a.pace && !check.conflicts.length && !check.preferenceIssues.length) {
        app.setPrefs(next);
        return ok(`Set: ${what}. Your schedule already fits.`);
      }
      const plans = P.generate(state.selected, next);
      if (state.selected.length && !plans.length) {
        const stuck = state.selected.filter(id => !P.generate([id], next).length).map(app.code);  // can't fit even on its own
        return no(`No schedule works with ${what}${stuck.length ? `: ${stuck.join(' and ')} ${stuck.length > 1 ? 'have' : 'has'} no section at those times` : ', because your classes would overlap'}. Your preferences are unchanged.`);
      }
      app.setPrefs(next);
      const before = show(state.selected, plans);
      return ok(`Set: ${what}.${movedText(before) || ' No class had to move.'}`);
    },
    async plan_semester(a) {
      if (!state.audit) return no('Import your DegreeWorks audit on the Degree progress page first.');
      const given = a.subjects.length || a.goals.length;
      if (given) app.setInterests({goals: a.goals, subjects: a.subjects, notes: ''});
      if (a.credits) app.setPrefs({...state.prefs, targetCredits: a.credits});
      const combo = await app.planFromAudit();
      if (!combo.courses.length) return no('Nothing you’re eligible for fits yet. Try wider hours.');
      const list = combo.courses.map(p => `${p.course} (${p.requirement || 'registered'})`).join(', ');
      return state.plans.length ? ok(`Planned ${combo.credits} credits: ${list}.`) : no(`These courses were picked, but no schedule fits your hours: ${list}.`);
    },
  };
}

/* ---- panel ---- */
function mount(app) {
  const {esc, icon, state} = app, actions = actionsFor(app), history = [];
  const IDEAS = ['Swap my earliest class', 'No classes before 10 AM', 'Why is each course in my plan?', 'Which courses fit machine learning?'];
  const root = document.createElement('div');
  root.innerHTML = `<button class="chat-open" id="chat-open" aria-expanded="false" aria-controls="chat-panel">${icon('sparkles')} Ask BuzzPlan</button>
<section class="chat-panel hidden" id="chat-panel" role="dialog" aria-label="Ask BuzzPlan">
<header><div><strong>Ask BuzzPlan</strong><small id="chat-mode">Change your schedule or ask about it</small></div><button class="icon-btn" id="chat-close" aria-label="Close chat">${icon('close')}</button></header>
<div class="chat-log" id="chat-log" role="log" aria-live="polite"></div>
<form id="chat-form"><input id="chat-input" maxlength="1000" autocomplete="off" placeholder="e.g. swap the 8am class" aria-label="Message"><button class="primary-button" id="chat-send">Send</button></form>
<p class="chat-note">If an AI model is set up, your messages, plan, completed course codes and interests are sent to it. Never your name, ID or grades, unless you type them.</p></section>`;
  document.body.append(root);
  const $ = s => root.querySelector(s), log = $('#chat-log'), input = $('#chat-input');
  let busy = false;

  function bubble(who, html) {
    const div = document.createElement('div');
    div.className = 'chat-msg ' + who;
    div.innerHTML = html;
    log.append(div);
    log.scrollTop = log.scrollHeight;
    return div;
  }
  function open(on) {
    $('#chat-panel').classList.toggle('hidden', !on);
    $('#chat-open').classList.toggle('hidden', on);
    $('#chat-open').setAttribute('aria-expanded', on);
    if (!on) return $('#chat-open').focus();
    if (!log.children.length) {
      const first = bubble('bot', `<p>Hi! I can change your schedule, or explain why a course is in it.</p><div class="chat-ideas">${IDEAS.map(x => `<button type="button">${esc(x)}</button>`).join('')}</div>`);
      first.querySelectorAll('button').forEach(b => b.onclick = () => send(b.textContent));
      fetch('/api/health').then(r => r.json()).then(h => { $('#chat-mode').textContent = h.llm ? 'Change your schedule or ask about it' : 'Basic mode: common requests only, no AI model'; }).catch(() => {});
    }
    input.focus();
  }
  async function send(text) {
    text = text.trim();
    if (!text || busy) return;
    busy = true; input.value = ''; $('#chat-send').disabled = true;
    bubble('user', `<p>${esc(text)}</p>`);
    history.push({role: 'user', content: text});
    const wait = bubble('bot waiting', '<p>Thinking…</p>');
    try {
      const res = await fetch('/api/chat', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
        ...app.studentBody(), messages: history.slice(-10), interests: app.interests(), prefs: state.prefs,
        plan: state.selected.map(id => { const s = state.sections.find(x => x.courseId === id); return {course: app.code(id), section: s?.label || '', meetings: (s?.meetings || []).map(m => ({days: m.days, start: m.start, end: m.end}))}; })})});
      if (!(res.headers.get('content-type') || '').includes('application/json')) throw Error('no-server');
      const answer = await res.json();
      if (!res.ok) throw Error(answer.error);
      const saved = app.snapshot(), results = answer.problems.map(no);
      for (const a of answer.actions) results.push(await actions[a.type](a));
      const changed = results.some(r => r.ok) && app.changedSince(saved);
      wait.remove();
      const div = bubble('bot', `<p>${esc(answer.reply).replace(/\n+/g, '<br>')}</p>${results.map(r => `<p class="chat-result ${r.ok ? 'ok' : 'bad'}">${r.ok ? '✓' : '✗'} ${esc(r.text)}</p>`).join('')}${answer.sources?.length ? `<p class="chat-sources">${esc([...new Set(answer.sources.map(s => s.source))].join(', '))}: ${answer.sources.map(s => `<span title="${esc(s.title || '')}">${esc(s.course)}</span>`).join(', ')}</p>` : ''}${changed && saved.mode === state.mode ? '<button type="button" class="inline-link chat-undo">Undo</button>' : ''}${answer.llm_error ? '<p class="chat-result bad">The AI model was unavailable, so this used basic mode.</p>' : ''}`);
      const undo = div.querySelector('.chat-undo');
      if (undo) {
        log.querySelectorAll('.chat-undo').forEach(b => { if (b !== undo) b.remove(); });  // only the latest change can be undone
        undo.onclick = () => { app.restore(saved); undo.replaceWith('Undone.'); history.push({role: 'assistant', content: '[The student undid the last change.]'}); };
      }
      history.push({role: 'assistant', content: answer.reply + (results.length ? `\n[App result: ${results.map(r => (r.ok ? 'done: ' : 'not done: ') + r.text).join(' ')}]` : '')});
    } catch (e) {
      wait.remove();
      history.pop();
      bubble('bot', `<p class="chat-result bad">${e.message === 'no-server' || e instanceof TypeError ? 'Chat needs the BuzzPlan server. Start it with <code>./run.sh</code>, then open <code>http://127.0.0.1:8000</code>.' : esc(e.message)}</p>`);
    } finally {
      busy = false; $('#chat-send').disabled = false; input.focus();
    }
  }
  $('#chat-open').onclick = () => open(true);
  $('#chat-close').onclick = () => open(false);
  $('#chat-form').onsubmit = e => { e.preventDefault(); send(input.value); };
  root.addEventListener('keydown', e => { if (e.key === 'Escape') open(false); });
}
window.BuzzPlanChat = {mount};
})();
