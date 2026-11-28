// Qualify the experiment's expected diagnostics, not a production checker lane.
const fs = require('fs');
const result = JSON.parse(fs.readFileSync('pyright-result.json', 'utf8'));
const expected = new Set(fs.readFileSync('cases/rejected.py', 'utf8').split('\n')
  .flatMap((line, index) => line.includes('# EXPECT:') ? [index] : []));
const seen = new Set();
for (const finding of result.generalDiagnostics) {
  if (finding.severity !== 'error' || !finding.file.endsWith('/cases/rejected.py')) {
    throw new Error('Unexpected diagnostic: ' + JSON.stringify(finding));
  }
  const line = finding.range.start.line;
  if (!expected.has(line)) throw new Error('Unexpected rejection at line ' + (line + 1));
  seen.add(line);
}
if (seen.size !== expected.size || result.summary.errorCount !== expected.size) {
  throw new Error('Some intended bad constructions were not rejected');
}
console.log(JSON.stringify({checker: result.version, rejected_cases: expected.size,
  accepted_files: ['schemas.py', 'cases/accepted.py', 'cases/remaining_checks.py'],
  limit: 'Placeholder legality and exact scalar validation require separate checks.'}, null, 2));
