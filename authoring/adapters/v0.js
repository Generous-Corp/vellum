const unsupportedMarkers = [
  'classname', '@/components', '@radix-ui', 'radix-ui', 'shadcn',
  'next/', 'next\\', 'lucide-react', 'framer-motion', 'clsx(', 'cva(',
  'cn(', 'fetch(', 'xmlhttprequest', 'localstorage', 'sessionstorage',
  'indexeddb', 'websocket', 'serviceworker', 'sharedworker', 'new worker',
  'broadcastchannel', 'settimeout(', 'setinterval(', 'document.', 'window.',
  'navigator.', 'history.', 'location.', 'dangerouslysetinnerhtml', '<form',
  '<select', '<textarea', '<iframe',
];

const supportedTags = new Set([
  'div', 'span', 'button', 'canvas', 'svg', 'path', 'rect', 'circle',
  'image', 'input', 'img', 'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
]);

function sourceText(input) {
  return typeof input === 'string' ? input : input?.input ?? '';
}

function projectFiles(source) {
  const files = [];
  const pattern = /\[V0_FILE\]tsx:file="([^"]+)"\n([\s\S]*?)(?=\n\[V0_FILE\]|$)/g;
  for (const match of source.matchAll(pattern)) {
    files.push({path: match[1], body: match[2].trim()});
  }
  return files;
}

function chooseComponent(source) {
  const files = projectFiles(source);
  if (files.length === 0) return source.trim();
  const reactFile = files.find(file => /\.(tsx?|jsx?)$/i.test(file.path));
  return reactFile?.body ?? '';
}

function importsOnlyReact(source) {
  if (/\bimport\s*["']/.test(source)) return false;
  const modules = [...source.matchAll(/\bimport\s+[\s\S]*?\bfrom\s+["']([^"']+)["']/g)]
    .map(match => match[1]);
  return modules.length > 0 && modules.every(module => module === 'react');
}

function usesSupportedSurfaces(source) {
  const lower = source.toLowerCase();
  if (!importsOnlyReact(source) || lower.includes('tailwind')) return false;
  if (unsupportedMarkers.some(marker => lower.includes(marker))) return false;
  if (/\bimport\s*\(/.test(source)) return false;

  const inputs = [...source.matchAll(/<input\b[^>]*>/gi)];
  const typedInputs = inputs.filter(match => /\btype\s*=\s*["']([^"']+)["']/i.test(match[0]));
  if (typedInputs.length !== inputs.length) return false;
  if (typedInputs.some(match => !/\btype\s*=\s*["']range["']/i.test(match[0]))) return false;

  for (const match of source.matchAll(/<\/?([A-Za-z][A-Za-z0-9]*)(?=[\s/>])/g)) {
    const tag = match[1];
    if (tag[0] === tag[0].toUpperCase()) continue;
    if (!supportedTags.has(tag.toLowerCase())) return false;
  }
  return true;
}

export function adaptV0(input) {
  const source = sourceText(input);
  const component = chooseComponent(source);
  if (!/export\s+default/.test(component) || !/<[A-Za-z][\s\S]*>/.test(component)) {
    return {ok: false, code: 'invalid-v0'};
  }
  if (!usesSupportedSurfaces(component)) {
    return {ok: false, code: 'unsupported-v0-surface'};
  }
  const componentName = component.match(/function\s+([A-Z][\w]*)|const\s+([A-Z][\w]*)\s*=/)?.[1] ?? 'V0RuntimeImport';
  return {
    ok: true,
    source: 'v0',
    formatVersion: '1',
    parserVersion: '0.1',
    payload: {
      tsx: component,
      componentName,
      projectFiles: projectFiles(source).map(file => file.path),
      constrained: true,
    },
  };
}

export default adaptV0;
