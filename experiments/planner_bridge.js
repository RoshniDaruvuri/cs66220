/* Runs the browser scheduler (dist/planner.js), unchanged, for the evaluation.
   stdin:  {"feed": path, "jobs": [{"ids": ["CS3510"], "prefs": {...}}]}
   stdout: {"loadMs", "sections": {course the app can plan: [[CRN, lab CRN], ...]},
            "results": [{"schedules": [{"crns", "daysOnCampus", "gapMinutes"}], "visits", "truncated", "ms"}]} */
const fs = require('fs');
const path = require('path');
require(path.join(__dirname, '..', 'dist', 'planner.js'));

const P = globalThis.BuzzPlanner;
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const t0 = performance.now();
const term = P.normalizeLiveTerm(JSON.parse(fs.readFileSync(input.feed, 'utf8')), '202702');
P.setCourses(term.courses);
const loadMs = performance.now() - t0;

const results = input.jobs.map(job => {
  const start = performance.now();
  const plans = P.generate(job.ids, job.prefs);
  const ms = performance.now() - start;
  return {
    ms, visits: plans.visits ?? 0, truncated: !!plans.truncated,
    schedules: plans.map(p => ({
      crns: p.sections.flatMap(s => s.crns), daysOnCampus: p.metrics.daysOnCampus, gapMinutes: p.metrics.gapMinutes,
    })),
  };
});
const sections = Object.fromEntries(term.courses.filter(c => c.sections.length).map(c => [c.code, c.sections.map(s => s.crns)]));
process.stdout.write(JSON.stringify({loadMs, sections, results}));
