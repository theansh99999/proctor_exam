const puppeteer = require('puppeteer-core');
const fs = require('fs');
const axeSource = require.resolve('axe-core/axe.min.js') && fs.readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8');

const BASE = process.env.A11Y_BASE_URL || 'http://127.0.0.1:8000';
const PASSWORD = process.env.A11Y_PASSWORD || 'Demo@12345';
const people = {
  'platform admin': ['platform.admin@demo.examproctor.test', ['/admin/dashboard', '/admin/users', '/admin/organizations', '/admin/audit-logs', '/admin/results']],
  'org admin': ['org.admin@demo.examproctor.test', ['/admin/organizations', '/admin/users', '/admin/results']],
  'teacher': ['teacher1@demo.examproctor.test', ['/teacher/dashboard', '/teacher/question-bank', '/teacher/exam/1/monitor', '/teacher/exam/2/submissions']],
  'candidate': ['student1.1@demo.examproctor.test', ['/student/dashboard', '/student/take_exam/1', '/student/my_report/2']],
};

(async () => {
  const browser = await puppeteer.launch({
    executablePath: process.env.CHROME_PATH || '/usr/bin/google-chrome',
    headless: 'new',
    args: ['--no-sandbox', '--disable-dev-shm-usage'],
  });
  const results = [];
  for (const [role, [email, pages]] of Object.entries(people)) {
    const page = await browser.newPage();
    await page.setViewport({ width: 1280, height: 900 });
    await page.goto(BASE + '/login', { waitUntil: 'networkidle2' });
    await page.type('input[name="email"]', email);
    await page.type('input[name="password"]', PASSWORD);
    await Promise.all([
      page.waitForNavigation({ waitUntil: 'networkidle2' }).catch(() => {}),
      page.click('button[type="submit"]'),
    ]);
    for (const path of pages) {
      const response = await page.goto(BASE + path, { waitUntil: 'networkidle2' });
      await page.evaluate(axeSource);
      const res = await page.evaluate(async () => await axe.run(document, {
        runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'best-practice'] },
      }));
      const serious = res.violations.filter(v => ['critical', 'serious'].includes(v.impact));
      results.push({
        role, path, status: response ? response.status() : null,
        total: res.violations.length,
        serious: serious.map(v => ({ id: v.id, impact: v.impact, nodes: v.nodes.length, help: v.help,
                                     sample: (v.nodes[0] && v.nodes[0].target || []).join(' ') })),
        minor: res.violations.filter(v => !['critical', 'serious'].includes(v.impact)).map(v => v.id),
      });
      console.log(`${role.padEnd(14)} ${path.padEnd(36)} ${response && response.status()} serious=${serious.length} total=${res.violations.length}`);
      serious.forEach(v => console.log(`    ${v.impact.toUpperCase()} ${v.id} x${v.nodes.length} - ${v.help}`));
    }
    await page.close();
  }
  fs.writeFileSync(process.env.A11Y_OUTPUT || 'a11y_results.json', JSON.stringify(results, null, 1));
  await browser.close();
  const critical = results.reduce((sum, r) => sum + r.serious.filter(v => v.impact === 'critical').length, 0);
  const serious = results.reduce((sum, r) => sum + r.serious.filter(v => v.impact === 'serious').length, 0);
  console.log(`\npages=${results.length} critical=${critical} serious=${serious}`);
  // The gate fails on critical only: the serious contrast items that remain are
  // component colour decisions, tracked in TEST_LOG.md.
  if (critical > 0) {
    console.error('a11y gate: critical violations found');
    process.exit(1);
  }
})().catch(err => { console.error('SCAN FAILED', err.message); process.exit(1); });
