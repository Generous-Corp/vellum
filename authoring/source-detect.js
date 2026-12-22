/** Deterministic, side-effect-free source detection for design imports. */

function text(value) {
  return typeof value === 'string' ? value : '';
}

function lower(value) {
  return text(value).toLowerCase();
}

function frontmatterKeys(markdown) {
  const match = text(markdown).match(/^\s*---\s*\r?\n([\s\S]*?)\r?\n---(?:\s|$)/);
  if (!match) return new Set();
  const keys = new Set();
  for (const line of match[1].split(/\r?\n/)) {
    const key = line.match(/^\s*([A-Za-z][\w-]*)\s*:/);
    if (key) keys.add(key[1].toLowerCase());
  }
  return keys;
}

function score(source, format, clauses, confidenceFloor = 0) {
  const matchedClauses = clauses.filter(clause => clause.ok);
  const confidencePct = clauses.length
    ? Math.floor(100 * matchedClauses.length / clauses.length)
    : 0;
  return {
    source,
    formatVersion: format,
    matchedClauses: matchedClauses.length,
    totalClauses: clauses.length,
    confidencePct,
    matchedKinds: [...new Set(matchedClauses.map(clause => clause.kind))],
    confidenceFloor,
    accepted: confidenceFloor
      ? matchedClauses.length === clauses.length && confidencePct >= confidenceFloor
      : matchedClauses.length > 0,
  };
}

export function detectSource(input, options = {}) {
  if (input && typeof input === 'object' && !Array.isArray(input)) {
    options = input;
    input = options.input ?? options.text ?? '';
  }
  const sourceText = text(input);
  const filename = options.filename ?? '';
  const files = new Set((options.files ?? []).map(file => String(file).toLowerCase()));
  const html = lower(sourceText);
  const keys = frontmatterKeys(sourceText);
  const candidates = [];
  const add = (source, format, clauses, confidenceFloor = 0) => {
    candidates.push(score(source, format, clauses, confidenceFloor));
  };

  add('claude', '2024.10', [
    {kind: 'html-script-type', ok: /<script\b[^>]*\btype\s*=\s*["']__bundler\/template["']/i.test(sourceText)},
  ]);
  add('designmd', 'alpha', [
    {kind: 'filename', ok: /^design\.md$/i.test(filename)},
    {kind: 'frontmatter-fence', ok: /^\s*---\s*\r?\n/.test(sourceText)},
    {kind: 'frontmatter-key', ok: keys.has('name')},
    {kind: 'frontmatter-key', ok: ['colors', 'typography', 'rounded', 'spacing', 'components'].some(key => keys.has(key))},
  ], 95);
  add('stitch', '2025.04', [
    {kind: 'directory-files', ok: ['code.html', 'design.md', 'screen.png'].every(name => files.has(name))},
    {kind: 'html-script-src', ok: /cdn\.tailwindcss\.com\?plugins=forms,container-queries/i.test(sourceText)},
    {kind: 'tailwind-config-token', ok: /surface-container|on-primary/i.test(sourceText)},
  ]);
  add('react-native', '1', [
    {kind: 'react-native-import', ok: /from\s+["']react-native["']/.test(sourceText)},
    {kind: 'react-native-element', ok: /\b(?:View|Text|Pressable|Touchable\w*|ScrollView|TextInput)\b/.test(sourceText)},
  ]);
  add('v0', '1', [
    {kind: 'tsx', ok: /\.tsx?$/i.test(filename) || /<\w[\s\S]*\/>?/.test(sourceText)},
    {kind: 'react-import', ok: /from\s+["']react["']/.test(sourceText)},
    {kind: 'tailwind-or-jsx', ok: /className\s*=|export\s+default\s+function/.test(sourceText)},
  ]);
  add('pencil', '1', [
    {kind: 'pencil-marker', ok: /pencil|openpencil/i.test(sourceText)},
    {kind: 'react-import', ok: /from\s+["']react["']/.test(sourceText)},
  ]);

  const viable = candidates.filter(candidate => candidate.accepted && candidate.matchedClauses > 0);
  viable.sort((a, b) =>
    b.confidencePct - a.confidencePct
    || a.totalClauses - b.totalClauses
    || b.matchedClauses - a.matchedClauses
    || a.source.localeCompare(b.source)
  );
  const best = viable[0] ?? {
    source: '', formatVersion: '', parserVersion: '', matchedClauses: 0,
    totalClauses: 0, confidencePct: 0, matchedKinds: [],
  };
  return {
    ...best,
    parserVersion: best.source === 'claude' ? '2.1' : best.source === 'stitch' ? '1.0' : best.source ? '0.1' : '',
    candidates,
  };
}

export const detect = detectSource;
