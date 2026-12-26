const fs = require('fs');
const path = require('path');
const { createRequire } = require('module');

const root = path.resolve(__dirname, '../../..');
const frontendRequire = createRequire(path.join(root, 'frontend', 'package.json'));
const ts = frontendRequire('typescript');

function loadTypeScript(relativePath) {
  const source = fs.readFileSync(path.join(root, relativePath), 'utf8');
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const moduleUnderTest = { exports: {} };
  new Function('module', 'exports', 'require', output)(
    moduleUnderTest,
    moduleUnderTest.exports,
    frontendRequire,
  );
  return moduleUnderTest.exports;
}

const { evaluateExpression, evaluateAcceptance } = loadTypeScript('frontend/src/lib/acceptance.ts');
const { canonicalize } = loadTypeScript('frontend/src/lib/canonical.ts');
const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const mismatches = [];

for (const item of cases) {
  let actual;
  try {
    const result = item.kind === 'expression'
      ? evaluateExpression(item.expression, item.value)
      : evaluateAcceptance(item.rule, item.value);
    actual = { result, canonical: canonicalize(result) };
  } catch (error) {
    actual = { error: error.constructor.name };
  }
  const expected = item.expected;
  const matches = expected.error
    ? Boolean(actual.error)
    : !actual.error && actual.canonical === expected.canonical;
  if (!matches) mismatches.push({ item, actual });
}

console.log(JSON.stringify({
  cases: cases.length,
  mismatches: mismatches.length,
  examples: mismatches.slice(0, 20),
}, null, 2));
if (mismatches.length > 0) process.exit(1);
