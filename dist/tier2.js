(() => {
  'use strict';
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const button = document.createElement('button');
  button.id = 'complete-plan';
  button.className = 'secondary-button check-plan-button';
  button.textContent = 'Explore completion & threads';
  document.querySelector('#check-plan').after(button);
  button.onclick = async () => {
    const saved = JSON.parse(localStorage.getItem('buzzplan-v1') || '{}');
    const selected = saved.selected || ['CS1332','CS2050','CS2110','MATH2550','ENGL1102'];
    const completed = saved.completed || ['CS1301','CS1331','MATH1551','MATH1552','ENGL1101'];
    const code = id => id.replace(/^([A-Z]+)([0-9X].*)$/, '$1 $2');
    const content = document.querySelector('#dialog-content');
    content.innerHTML = '<div class="dialog-header"><div><h2>Complete mode</h2><p>Prerequisites and selected thread groups</p></div><button class="icon-btn" id="close-dialog" aria-label="Close">×</button></div><div class="dialog-body" id="complete-result">Loading…</div>';
    document.querySelector('#close-dialog').onclick = () => document.querySelector('#app-dialog').close();
    document.querySelector('#app-dialog').showModal();
    try {
      const response = await fetch('/api/complete', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({targets:selected.map(code), completed:completed.map(code)})});
      const result = await response.json();
      if (!response.ok) throw Error(result.error);
      const groups = result.thread_groups.groups.map(g => `<p><strong>${escape(g.name)}</strong>: ${g.completed.length} completed, ${g.planned.length} planned, ${g.remaining} still needed. Other options: ${escape(g.options.join(', ') || 'none')}</p>`).join('');
      const courses = result.courses.filter(c => result.targets.includes(c.course)).map(c => `<p><strong>${escape(c.course)}</strong> · ${escape(c.status)}${c.missing.length ? ' · ' + escape(c.missing.join('; ')) : ''}</p>`).join('');
      document.querySelector('#complete-result').innerHTML = `<h3>Prerequisite graph</h3><p>${result.nodes.length} courses · ${result.edges.length} links</p>${courses}<h3>${escape(result.thread_groups.name)}</h3>${groups}<p class="dialog-note">${escape(result.thread_groups.note)} ${result.missing_data.length ? 'Missing prerequisite data: ' + escape(result.missing_data.join(', ')) + '.' : ''} ${result.cycles.length ? 'Cycles: ' + escape(result.cycles.map(c => c.join(' → ')).join('; ')) + '.' : ''} <a href="${escape(result.thread_groups.source)}" target="_blank" rel="noopener">Catalog source ↗</a></p>`;
    } catch (error) { document.querySelector('#complete-result').textContent = error.message || 'Complete mode is unavailable.'; }
  };
})();
